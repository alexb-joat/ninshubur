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

import json
import os
import time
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


def write_heartbeat(home: Path, tick_s: float, *, now: float | None = None) -> None:
    """The daemon calls this at every tick, and once per tick during a long crawl. Best effort: a heartbeat that cannot be written never stops a tick."""
    p = heartbeat_path(home)
    beat = {"at": round(now if now is not None else time.time(), 3), "tick_s": float(tick_s), "pid": os.getpid()}
    if clock := awake_clock(beat["at"]):  # so ``health`` can tell a daemon that stopped from a machine that slept or was off
        beat["boot_id"], beat["awake_s"] = clock[0], round(clock[1], 3)
    _put_heartbeat(p, beat)


def end_heartbeat(home: Path, how: str = "person", *, anyone: bool = False) -> bool:
    """This process's daemon ends on purpose: its last heartbeat says so, and ``health`` doesn't miss it. ``how`` is ``person`` (Ctrl-C,
    or ``health --no-daemon``, which marks ``anyone``'s: not missed until a daemon runs again) or ``signal`` (SIGTERM, SIGHUP: not
    missed until the machine restarts, since a service should come back then). The next daemon's first heartbeat drops the mark."""
    p = heartbeat_path(home)
    try:
        beat = json.loads(p.read_bytes()[:4096])
    except (OSError, ValueError):
        return False
    if not isinstance(beat, dict) or not (anyone or beat.get("pid") == os.getpid()):
        return False
    return _put_heartbeat(p, {**beat, "ended": how})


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
    (None from an older version), ``ended`` is how it was ended on purpose (``end_heartbeat``), else None."""
    try:
        beat = json.loads(heartbeat_path(home).read_bytes()[:4096])
    except (OSError, ValueError):
        return None
    if not isinstance(beat, dict) or type(beat.get("at")) not in (int, float):
        return None
    tick = beat.get("tick_s")
    return {"at": float(beat["at"]), "tick_s": float(tick) if type(tick) in (int, float) else None,
            "pid": beat.get("pid") if type(beat.get("pid")) is int else None,
            "boot_id": beat.get("boot_id") if isinstance(beat.get("boot_id"), str) else "",
            "awake_s": float(beat["awake_s"]) if type(beat.get("awake_s")) in (int, float) else None,
            "ended": beat.get("ended") if beat.get("ended") in ("person", "signal") else None}
