# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A small record per daemon tick and per explorer run: was the machine awake and online, was something due, did the
work happen, and if not, why not. ``ninshubur uptime`` counts these; ``ninshubur health`` reads the same folder.

One file per UTC day in ``logs/beats/`` (the daemon) and in ``explorer/logs/beats/`` (the explorer, whose systemd unit
may write only its own folder), one JSON line per beat, mode 0600, appended and never rewritten; when a new day's file is
made, the files more than ``KEEP_DAYS`` older than the last day but one before it are removed (``_prune``). The clock is a parameter (``now``), so a test
passes its own. Writing is best effort: a beat that cannot be written never stops a tick or a run.

``why`` is a short code (lower case letters, digits, ``_`` ``:`` ``-``), never free text: it can reach a page and a
command's output. ``slept_s`` is how long the machine was suspended since the same process's previous beat
(``SleepMeter``); the interval ``[at - slept_s, at]`` is time that ``uptime`` and ``health`` excuse. ``boot`` is when the
machine last started (Linux: its uptime; None where that is not known): a beat with a later ``boot`` than the one before it,
of either process, means the machine was off between the two, and that stretch is excused too. Explorer beats carry it from
25 Dec 2026 on; where older ones went on hourly in the stretch, the machine was on and only the daemon was gone.
"""
from __future__ import annotations

import calendar
import json
import re
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from .logs import append_line

DIR = "logs/beats"
EXPLORER_DIR = "explorer/logs/beats"  # inside ReadWritePaths= of deploy/linux/install-explorer.sh; DIR is read-only there
KEEP_DAYS = 35
WHO = ("daemon", "explorer")
WHY_MAX = 40
EXPLORER_PERIOD_S = 3600.0  # the explorer's timer fires hourly (deploy/linux/install-explorer.sh)
MIN_SLEEP_S = 60.0  # wall-clock fallback only: less than this over the monotonic clock is a clock correction, not a suspend
BOOT_MIN_SLEEP_S = 1.0  # with the boot clock: less than this is the moment between two clock reads, not a suspend
_WHY_BAD = re.compile(r"[^a-z0-9_:\-]+")


def beat_dir(home: Path, who: str = "daemon") -> Path:
    """Where ``who`` writes its beats: the explorer in its own folder, which is all its sandbox lets it write."""
    return Path(home) / (EXPLORER_DIR if who == "explorer" else DIR)


def utc_day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))


def day_file(home: Path, at: float, who: str = "daemon") -> Path:
    return beat_dir(home, who) / (utc_day(at) + ".jsonl")


def clean_why(why: str) -> str:
    """A reason as a short code: lower case, no spaces and no ``/``, so no URL or page text gets through."""
    return _WHY_BAD.sub("_", str(why).lower()).strip("_")[:WHY_MAX]


def beat(home: Path, who: str, *, now: float, due: bool, worked: bool, period_s: float, why: str = "",
         online: bool | None = None, awake: bool = True, slept_s: float = 0.0, boot: float | None = None,
         took_s: float | None = None, slow: str = "", slow_s: float = 0.0, began: float | None = None) -> None:
    """Append one beat. ``online`` is None when the process did not ask. ``period_s`` is how often this process expects
    to beat (the daemon's tick; the explorer's timer), which is how ``uptime`` knows how many beats are missing.
    ``took_s`` (the daemon's: how long its tick ran before this beat) and ``slow``/``slow_s`` (the tick's slowest step and
    its seconds, a ``StepClock``'s) are written only when ``took_s`` is given: ``uptime`` names a pause's cause by them.
    ``began`` (the explorer's: when its run started) is written only when given."""
    if who not in WHO:
        raise ValueError(f"who must be one of {WHO}")
    rec = {"at": round(float(now), 3), "who": who, "awake": bool(awake), "online": online, "due": bool(due),
           "worked": bool(worked), "why": clean_why(why), "period_s": float(period_s), "slept_s": round(float(slept_s), 1),
           "boot": None if boot is None else round(float(boot))}
    if took_s is not None:
        rec.update(took_s=round(float(took_s), 1), slow=clean_why(slow), slow_s=round(float(slow_s), 1))
    if began is not None:
        rec["began"] = round(float(began), 3)
    try:
        path = day_file(home, now, who)
        new_day = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        append_line(path, json.dumps(rec, separators=(",", ":")) + "\n")
        if new_day:
            _prune(path.parent, now)
    except OSError:
        pass


def halt_code(halted: str | None) -> str:
    """A short code for why an explorer cycle ended early (its ``halted`` sentence), for the beat's ``why``."""
    text = (halted or "").lower()
    for needle, code in (("stop file", "stop_file"), ("offline", "offline"), ("byte budget", "byte_budget"),
                         ("sandbox", "sandbox"), ("unexpected error", "too_many_errors")):
        if needle in text:
            return code
    return "halted" if text else ""


def explorer_beat(home: Path, *, now: float, due: bool, worked: bool, why: str = "", online: bool | None = None,
                  began: float | None = None, boot: float | None = None) -> None:
    """One beat for one ``explore run``: ``due`` is whether there was a URL it may read now, ``worked`` whether it read a page.
    Before 25 Dec 2026 ``due`` was any queued URL, also one held back by its site's pages a day or a paused order; those beats
    have no ``began``."""
    beat(home, "explorer", now=now, due=due, worked=worked, why=why, online=online, period_s=EXPLORER_PERIOD_S, began=began,
         boot=boot)


UPTIME_FILE = "/proc/uptime"


def _since_boot() -> float | None:
    """The seconds since the machine started from the kernel's clock, suspended time included. None where there is no such clock."""
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    try:
        return None if clock is None else time.clock_gettime(clock)
    except OSError:
        return None


def boot_time(now: float, *, uptime_file: str | None = None) -> float | None:
    """When this machine started, from the seconds it has been up (Linux counts suspended time too, so a suspend does
    not move it). The explorer's unit hides ``/proc/uptime`` (``ProcSubset=pid``), so without a file named the kernel's clock
    is asked instead. None where neither is there."""
    try:
        with open(uptime_file or UPTIME_FILE, encoding="ascii") as f:
            return now - float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        up = None if uptime_file else _since_boot()
        return None if up is None else now - up


def boot_seen(now: float) -> float | None:
    """``boot_time`` as one more sighting beside the beats, for a question about the present; None when ``now`` is another
    time, about which this machine's start says nothing."""
    return boot_time(now) if abs(now - time.time()) < 60 else None


def _merge(iv: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(x for x in iv if x[1] > x[0]):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


BOOT_JITTER_S = 120.0  # two boot times read at different moments differ by this much without a restart in between


def _seen_on(beats: list[dict]) -> list[tuple[float, float]]:
    """The stretches between two explorer runs in a row, at most a period and a half apart: the machine was on in them,
    whatever the daemon did. Oldest first, not merged. ``beats`` are oldest first."""
    mine = [b for b in beats if b["who"] == "explorer"]
    return [(float(x["at"]), float(y["at"])) for x, y in zip(mine, mine[1:], strict=False)
            if 0 < y["at"] - x["at"] <= 1.5 * float(y["period_s"])]


def _off(a: float, boot: float, on: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """``a`` to ``boot`` without the stretches of ``on`` that ended before the boot. One that holds the boot is a restart
    between two runs and takes nothing out."""
    out: list[tuple[float, float]] = []
    for s, z in on:
        if z <= a or z > boot:
            continue
        out.append((a, s))   # dropped by ``_merge`` when it is empty
        a = z
    return [*out, (a, boot)]


def _daemon_online(beats: list[dict]) -> list[tuple[float, float]]:
    """The stretches between two daemon beats in a row, at most a period and a half apart, that both found a network. One such
    beat alone says nothing about the time before it: the network may have come back that second."""
    mine = [b for b in beats if b["who"] == "daemon"]
    return _merge([(float(x["at"]), float(y["at"])) for x, y in zip(mine, mine[1:], strict=False)
                   if x.get("online") is True and y.get("online") is True and y["at"] - x["at"] <= 1.5 * float(y["period_s"])])


def _without(iv: tuple[float, float], out_of: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """``iv`` less the stretches ``out_of`` (merged, oldest first)."""
    a, z = iv
    left = []
    for s, e in out_of:
        if e <= a or s >= z:
            continue
        left.append((a, s))
        a = e
    return [(s, e) for s, e in [*left, (a, z)] if e > s]


def contradicted(beats: list[dict]) -> int:
    """How many explorer runs said the machine was offline while a daemon beat around them says it was online."""
    online = _daemon_online(beats)
    return sum(1 for b in beats if b["who"] == "explorer" and b.get("online") is False
               and any(s <= b["at"] <= z for s, z in online))


def _is_number(x) -> bool:
    return type(x) in (int, float)


def _restarted(a: float, was: float, at: float, boot: float, on: list[tuple[float, float]], clock: bool) -> list[tuple[float, float]]:
    """What a later boot time (``was`` seen at ``a``, ``boot`` seen at ``at``) excuses. A start after ``a``: the machine was off,
    from ``a`` to then. A start that lies before ``a``, when the machine was seen running, moved by no more than the time between
    the two: the clock was set forward, and by that much the stretch is longer than it was (left out without ``clock``)."""
    moved = boot - was
    if moved <= BOOT_JITTER_S:
        return []
    if boot > a:
        return _off(a, min(boot, at), on)
    return [(max(a, at - moved), at)] if clock and moved <= at - a + BOOT_JITTER_S else []


def restarts(beats: list[dict], now: float, boot: float | None = None) -> list[tuple[float, float]]:
    """The stretches before a restart of the machine in which nothing was written: it was off, or it was on and nothing of ours ran.
    The beats can't tell. With ``boot`` (``boot_seen``) only the one before a start since which nothing was written."""
    beats = sorted(beats, key=lambda r: r["at"])
    seen = [b for b in beats if _is_number(b.get("boot"))]
    if boot is not None:
        return _off(seen[-1]["at"], boot, _seen_on(beats)) if (
            seen and beats[-1]["at"] < boot <= now and boot - seen[-1]["boot"] > BOOT_JITTER_S) else []
    return _merge([s for x, y in zip(seen, seen[1:], strict=False) if x["at"] < y["boot"] <= y["at"] and y["boot"] - x["boot"] > BOOT_JITTER_S
                   for s in _off(float(x["at"]), float(y["boot"]), _seen_on(beats))])


def excused(beats: list[dict], now: float, who: str | None = None, *, boot: float | None = None,
            clock: bool = True) -> list[tuple[float, float]]:
    """The stretches the beats show as not the process's fault, merged and oldest first: the machine suspended
    (``slept_s``), offline or not awake (a beat that says so covers the period before it), or off (``boot`` moved
    between two beats of either stream: from the earlier beat to the new boot, less the time in which the explorer kept
    running, because a daemon that died hours before the machine went off was not off). ``boot`` is the machine's start as seen
    at ``now`` (``boot_seen``), for the time before the first beat after a start. A clock set forward adds time that never
    was; it is excused as well unless ``clock`` is False.

    An offline explorer run is one look an hour, so the hour before it is excused for the explorer only, less the time a
    daemon beat calls online; with ``who`` "daemon" it excuses nothing."""
    iv: list[tuple[float, float]] = []
    prev: dict | None = None
    beats = sorted(beats, key=lambda r: r["at"])
    on, online = _seen_on(beats), _daemon_online(beats)
    for b in beats:
        at = float(b["at"])
        if (b.get("slept_s") or 0) > 0:
            iv.append((at - float(b["slept_s"]), at))
        if b.get("awake") is False or b.get("online") is False:
            if b["who"] == "daemon":
                iv.append((at - float(b["period_s"]), at))
            elif who != "daemon":
                iv.extend(_without((at - float(b["period_s"]), at), online))
        if _is_number(b.get("boot")):
            if prev is not None:
                iv.extend(_restarted(float(prev["at"]), prev["boot"], at, float(b["boot"]), on, clock))
            prev = b
        elif b["who"] == "daemon":  # a daemon that could not tell; an explorer beat without it is an older version's
            prev = None
    if boot is not None and prev is not None and boot > prev["at"]:
        iv.extend(_restarted(float(prev["at"]), prev["boot"], now, boot, on, clock))
    return _merge([(a, min(z, now)) for a, z in iv])


def awake_s(excused_iv: list[tuple[float, float]], a: float, b: float) -> float:
    """Seconds from ``a`` to ``b`` that are not in an excused stretch."""
    if b <= a:
        return 0.0
    gone = sum(max(0.0, min(z, b) - max(s, a)) for s, z in excused_iv)
    return max(0.0, (b - a) - gone)


def _prune(folder: Path, now: float) -> None:
    """The age is counted from the third newest day with beats, not from ``now``: a clock that jumped ahead makes one new
    day, or two around midnight, and neither makes the days before it old. A computer that was off for months deletes its
    old files on the third day it runs again."""
    today = utc_day(now)
    try:
        files = sorted(p for p in folder.glob("*.jsonl") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem) and p.stem <= today)
        if len(files) < 3:
            return
        keep_from = (date.fromisoformat(files[-3].stem) - timedelta(days=KEEP_DAYS)).isoformat()
        for p in files:
            if p.stem < keep_from:
                p.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def _valid(rec) -> bool:
    return (isinstance(rec, dict) and rec.get("who") in WHO and type(rec.get("at")) in (int, float)
            and type(rec.get("period_s")) in (int, float))


def read(home: Path, since: float, until: float | None = None, whose: tuple[str, ...] = WHO) -> list[dict]:
    """The beats of ``whose`` with ``since <= at <= until``, oldest first. Lines that are not whole, or not beats, are skipped."""
    until = time.time() if until is None else until
    out: list[dict] = []
    for who in whose:
        day = int(since // 86400) * 86400
        while day <= until:
            try:
                with open(day_file(home, day, who), "rb") as f:
                    for line in f:
                        try:
                            rec = json.loads(line.decode("utf-8"))
                        except ValueError:
                            continue
                        if _valid(rec) and rec["who"] == who and since <= rec["at"] <= until:
                            out.append(rec)
            except OSError:
                pass
            day += 86400
    return sorted(out, key=lambda r: r["at"])


def last_before(home: Path, who: str, t: float) -> dict | None:
    """The newest beat of ``who`` before ``t`` that is still on disk, however old (a folder nobody writes to is not pruned)."""
    try:
        days = sorted((p.stem for p in beat_dir(home, who).glob("*.jsonl") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)
                       and p.stem <= utc_day(t)), reverse=True)
    except OSError:
        return None
    for day in days:
        start = float(calendar.timegm(time.strptime(day, "%Y-%m-%d")))
        found = [b for b in read(home, start, min(start + 86399.999, t)) if b["who"] == who and b["at"] < t]
        if found:
            return found[-1]
    return None


class SleepMeter:
    """How long the machine was suspended between two laps of one process: what a clock that runs through a suspend
    gained over the monotonic one, which (on Linux) stops. Linux has such a clock that no time correction moves
    (``CLOCK_BOOTTIME``), so there any suspend of ``BOOT_MIN_SLEEP_S`` or longer is read exactly. Elsewhere the wall
    clock stands in, and a gain under ``MIN_SLEEP_S`` may be a correction and reads as 0. The first lap says 0."""

    def __init__(self, wall: Callable[[], float] | None = None, mono: Callable[[], float] | None = None):
        boot_clock = getattr(time, "CLOCK_BOOTTIME", None)
        self.floor = MIN_SLEEP_S
        if wall is None and boot_clock is not None:
            wall, self.floor = (lambda: time.clock_gettime(boot_clock)), BOOT_MIN_SLEEP_S
        self.wall, self.mono = wall or time.time, mono or time.monotonic
        self._last: tuple[float, float] | None = None

    def lap(self) -> float:
        w, m = self.wall(), self.mono()
        last, self._last = self._last, (w, m)
        if last is None:
            return 0.0
        gap = (w - last[0]) - (m - last[1])
        return float(gap) if gap >= self.floor else 0.0


class StepClock:
    """How long one daemon tick took and which of its steps took longest: ``mark(name)`` after each step charges it the
    time since the previous mark (or the start). The clock is a parameter (``time.monotonic`` by default)."""

    def __init__(self, clock: Callable[[], float] | None = None):
        self.clock = clock or time.monotonic
        self.start = self.last = self.clock()
        self.slow, self.slow_s = "", 0.0

    def mark(self, name: str) -> None:
        now = self.clock()
        spent, self.last = now - self.last, now
        if spent > self.slow_s or not self.slow:
            self.slow, self.slow_s = name, spent

    def took(self) -> float:
        return self.clock() - self.start
