# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The two small files that say what the crawler is doing right now: the global STOP file and the daemon's heartbeat.

``STOP`` (in the data folder, beside ``config.yaml``) is the switch for *all* fetching. It mirrors the explorer's own
kill switch (``explorer/killswitch.py``): the file's existence is the switch, whatever it holds. The fetcher, the daemon,
``ninshubur run``, ``lookup`` and the explorer all look for it before every request and fail closed. It holds a small
JSON note (who, when, why).

The heartbeat is written by the daemon at every tick, and once per tick while a crawl runs longer than one, so a page or a command can tell
"running" from "not running" without asking the service manager (which differs between systems and may not exist).
"""
from __future__ import annotations

import contextlib
import faulthandler
import json
import os
import signal
import time
from contextlib import contextmanager
from pathlib import Path

from .logs import JsonlLog

STOP_NAME = "STOP"
HEARTBEAT = "logs/daemon.json"
NOTE_LIMIT = 300
POLICY_LOG = "logs/policy.jsonl"


def stop_path(home: Path) -> Path:
    return Path(home) / STOP_NAME


def read_note(path: Path) -> dict | None:
    """What a STOP file says (``by``, ``at``, ``reason``), or None when there is no such file. A file with any other
    content still stops: the file's existence is the switch."""
    p = Path(path)
    if not p.exists():
        return None
    try:
        note = json.loads(p.read_bytes()[:4096])
        if isinstance(note, dict):
            at = note.get("at")
            return {"by": str(note.get("by", "?"))[:40], "at": at if type(at) in (int, float) else None,
                    "reason": str(note.get("reason", ""))[:NOTE_LIMIT]}
    except (OSError, ValueError):
        pass
    return {"by": "?", "at": None, "reason": "STOP file present (not written by `ninshubur stop`)"}


def read_stop(home: Path) -> dict | None:
    """What the global STOP file says, or None when fetching is not stopped."""
    return read_note(stop_path(home))


def stopped_line(home: Path, local=None) -> str:
    """One plain line saying fetching is stopped, by whom, when and why, and how to start it again."""
    note = read_stop(home) or {}
    at = note.get("at")
    when = f" at {local(at)}" if local and isinstance(at, (int, float)) else ""
    why = f": {note['reason']}" if note.get("reason") else ""
    return (f"all fetching is stopped (by {note.get('by', '?')}{when}{why}); "
            "`ninshubur resume` starts it again")


def refuse_if_stopped(home: Path, local=None) -> str | None:
    """None when fetching may go on; otherwise the line to print before refusing."""
    return stopped_line(home, local) if stop_path(home).exists() else None


def stop(home: Path, reason: str, *, by: str = "alex", now: float | None = None) -> dict:
    """Write the global STOP file (atomically, 0600) and put one line in the policy log. Stopping what is already
    stopped keeps the first note."""
    current = read_stop(home)
    if current:
        return current
    note = {"by": str(by)[:40], "at": round(now if now is not None else time.time(), 3), "reason": str(reason)[:NOTE_LIMIT]}
    p = stop_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".STOP.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(note, f)
    os.replace(tmp, p)
    JsonlLog(Path(home) / POLICY_LOG).write({"event": "fetching_stopped", **note})
    return note


def resume(home: Path, *, by: str = "alex", now: float | None = None) -> dict | None:
    """Remove the global STOP file and log it; return the note it held (None if fetching was not stopped)."""
    note = read_stop(home)
    if note is None:
        return None
    stop_path(home).unlink(missing_ok=True)
    JsonlLog(Path(home) / POLICY_LOG).write({"event": "fetching_resumed", "by": str(by)[:40],
                                             "at": round(now if now is not None else time.time(), 3),
                                             "was": note["reason"][:200], "stopped_by": note["by"]})
    return note


def heartbeat_path(home: Path) -> Path:
    return Path(home) / HEARTBEAT


def awake_clock(now: float) -> tuple[str, float] | None:
    """(which start of the machine this is, the seconds it has been awake since): a clock no time correction moves. "" where a start has no
    name (not Linux); on Windows the seconds count sleep too. None when ``now`` is another time than the present, about which it says nothing."""
    if abs(now - time.time()) >= 60:
        return None
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        boot = ""
    return boot, time.monotonic()


def write_heartbeat(home: Path, tick_s: float, *, now: float | None = None, ended: str | None = None) -> None:
    """The daemon calls this at every tick, and once per tick during a long crawl. Best effort: a heartbeat that cannot be written never stops a tick.
    ``ended`` is for the demo's daemon, which nobody misses when it is gone."""
    p = heartbeat_path(home)
    beat = {"at": round(now if now is not None else time.time(), 3), "tick_s": float(tick_s), "pid": os.getpid()}
    if ended:
        beat["ended"] = ended
    _put_heartbeat(p, {**beat, **_awake_fields(beat["at"])})


def _awake_fields(now: float) -> dict:
    """So ``health`` can tell a daemon that stopped from a machine that slept or was off."""
    clock = awake_clock(now)
    return {"boot_id": clock[0], "awake_s": round(clock[1], 3)} if clock else {}


def _raw_heartbeat(home: Path) -> dict | None:
    try:
        beat = json.loads(heartbeat_path(home).read_bytes()[:4096])
    except (OSError, ValueError):
        return None
    return beat if isinstance(beat, dict) else None


def end_heartbeat(home: Path, *, anyone: bool = False) -> bool:
    """A person ended the daemon: its last heartbeat says so, and ``health`` doesn't miss it until one is started again. This process's
    daemon (Ctrl-C), or ``anyone``'s (``health --no-daemon``)."""
    beat = _raw_heartbeat(home)
    if beat is None or not (anyone or beat.get("pid") == os.getpid()):
        return False
    return _put_heartbeat(heartbeat_path(home), {**beat, "ended": "person"})


def stop_mark(home: Path, pid: int) -> Path:
    """The file SIGTERM and SIGHUP write to as they end the daemon ``pid`` (``mark_stop_signals``): empty while it runs."""
    return Path(home) / f"logs/daemon.{pid}.stop"


@contextmanager
def mark_stop_signals(home: Path):
    """While the daemon runs, SIGTERM (``systemctl stop``) and SIGHUP (a closed terminal) leave a mark that it was ended on purpose, and
    end it as they always did: at once, with the same status. A Python handler would wait for the running database call, so the mark is a
    traceback that ``faulthandler``'s own handler writes. An ignored signal (``nohup``) stays ignored. Not on Windows."""
    signals = [s for name in ("SIGTERM", "SIGHUP") if hasattr(faulthandler, "register")
               and (s := getattr(signal, name, None)) is not None and signal.getsignal(s) == signal.SIG_DFL]
    path = stop_mark(home, os.getpid())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600) if signals else None
    except OSError:
        fd = None  # no mark, then: the daemon runs all the same
    if fd is None:
        yield
        return
    for s in signals:
        faulthandler.register(s, file=fd, all_threads=False, chain=True)
    try:
        yield
    finally:
        for s in signals:
            faulthandler.unregister(s)
        os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()


def daemon_starts(home: Path, *, now: float | None = None) -> None:
    """The first thing a daemon's start does, before the config or the database can refuse it: a start is the opposite of a stop on
    purpose, so the mark goes, and ``health`` counts from here (``tried``). A heartbeat without a mark stays as it is, so a service
    that fails again and again gives no sign of life. One of an older version could not hold a mark, and counts from here too."""
    now = time.time() if now is None else now
    beat = _raw_heartbeat(home)
    ended = (read_heartbeat(home) or {}).get("ended")
    gone = {os.getpid(), beat.get("pid")} if beat and ended else {os.getpid()}  # a number can come again, in a container always
    if beat and (ended or "awake_s" not in beat):
        beat.pop("ended", None)
        _put_heartbeat(heartbeat_path(home), {**beat, "pid": os.getpid(), "tried": round(now, 3), **_awake_fields(now)})
    for old in Path(home).glob("logs/daemon.*.stop"):
        pid = old.name.split(".")[1]
        if pid.isdigit() and (int(pid) in gone or _alive(int(pid)) is False):
            with contextlib.suppress(OSError):
                old.unlink()


def _alive(pid: int) -> bool | None:
    """Whether a process has this number; None where that can't be asked (on Windows ``os.kill`` would end it)."""
    if os.name != "posix":
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return None
    return True


def daemon_process(pid: int) -> bool | None:
    """Whether ``pid`` is a daemon that still exists. None where only its number can be seen, which another process may have by now."""
    try:
        return b"--daemon" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False if _alive(pid) is False else None


def _put_heartbeat(p: Path, beat: dict) -> bool:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".daemon.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(beat, f)
        os.replace(tmp, p)
    except OSError:
        return False
    return True


def read_heartbeat(home: Path) -> dict | None:
    """The daemon's last heartbeat, or None if it never wrote one or it is unreadable. ``boot_id`` and ``awake_s`` are ``awake_clock``'s
    (None from an older version), ``ended`` is how it was ended on purpose: ``person``
    (``end_heartbeat``), ``signal`` (``mark_stop_signals``) or None; ``tried`` when a start took such a mark away and no heartbeat came since."""
    try:
        beat = json.loads(heartbeat_path(home).read_bytes()[:4096])
    except (OSError, ValueError):
        return None
    if not isinstance(beat, dict) or type(beat.get("at")) not in (int, float):
        return None
    ended = "person" if beat.get("ended") == "person" else None
    if ended is None and type(beat.get("pid")) is int:
        with contextlib.suppress(OSError):
            ended = "signal" if stop_mark(home, beat["pid"]).stat().st_size else None
    tick = beat.get("tick_s")
    return {"at": float(beat["at"]), "tick_s": float(tick) if type(tick) in (int, float) else None,
            "pid": beat.get("pid") if type(beat.get("pid")) is int else None,
            "boot_id": beat.get("boot_id") if isinstance(beat.get("boot_id"), str) else "",
            "awake_s": float(beat["awake_s"]) if type(beat.get("awake_s")) in (int, float) else None,
            "ended": ended, "tried": float(beat["tried"]) if type(beat.get("tried")) in (int, float) else None}
