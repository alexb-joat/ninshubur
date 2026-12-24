# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur uptime --days N``: of the cycles that fell due while the machine was awake and online, the share that
did their work, how many cycles that was (n), and the hours that were excused.

Counted per stream (``daemon``: one cycle per tick; ``explorer``: one per timer run), from the heartbeats
(``heartbeat.py``), so the count starts at the first heartbeat in the window and never reaches back before it:

* a beat that was ``due`` and ``worked`` is a worked cycle; ``due`` and not worked (a STOP file, a tripwire, a quota,
  a missing sandbox, an error) is a lost cycle;
* a beat with nothing due is not counted, and neither is a beat that found the machine offline (excused);
* a stretch with no beat at all, longer than one and a half periods, is as many lost cycles as fit into its awake
  time: the process that should have run was not there. Time the machine was suspended, offline or off is excused
  (``heartbeat.excused``), so it is not lost and not worked; it is printed beside the number. Its lost cycles carry the
  reason ``no_beat``;
* except a pause: a stretch of at most ``PAUSE_MAX_S`` (the systemd watchdog's limit, so the daemon was alive) whose next
  beat looked and found nothing due. Nothing waited, so no due cycle was lost: its cycles are counted in
  ``Stream.paused`` and listed in ``Report.pauses`` with a cause, the slowest step of the tick that ended it (beats from
  21 Dec 2026 on carry it), and never in the share. 15 to 20 Dec 2026 showed five such gaps of 48 to 89 s, counted as
  8 lost due cycles while every cycle with work waiting ran.

Before 9 Dec 2026 the daemon beat once per tick, after the crawl, so a crawl longer than a tick and a half left a
stretch with no beat. From then on it beats once per period while it crawls (``schedule._crawl_with_beats``). For the
older stretches (the daemon's only), each period of a stretch that holds a line of ``logs/fetch.jsonl`` (not a look)
is credited as a worked cycle, up to the cycles that stretch is missing, and only for a stretch of at most
``MAX_CREDIT_S``: a longer one is a daemon that was not there, while a manual ``run`` crawled. Credited cycles are
printed on their own line and counted in ``Stream.credited``, never in ``Stream.worked``.

The share is worked (and credited) over worked plus credited plus lost. A stream with no countable cycle has no share.
"""
from __future__ import annotations

import bisect
import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import heartbeat, uptime_backfill

MAX_CREDIT_S = 600.0   # a stretch with no beat longer than this is never credited from the fetch log
CREDITED_WHO = "daemon"
PAUSE_MAX_S = 600.0    # schedule.WATCHDOG_LOST_TICKS * 30 s: a daemon still silent after this is killed and restarted


@dataclass
class Stream:
    who: str
    worked: int = 0
    lost: int = 0
    credited: int = 0  # cycles in stretches with no beat that the fetch log shows were crawled (never in ``worked``)
    idle: int = 0      # beats with nothing due
    excused: int = 0   # beats that found the machine offline
    paused: int = 0    # missing cycles in pauses: short stretches with no beat and nothing due after them (in neither count)

    @property
    def n(self) -> int:
        return self.worked + self.credited + self.lost

    @property
    def share(self) -> float | None:
        return (self.worked + self.credited) / self.n if self.n else None


@dataclass
class Pause:
    who: str
    at: float               # the beat before the stretch
    gap_s: float            # from it to the beat after
    cycles: int             # the cycles that stretch is missing
    # The slowest step of the tick that ended the stretch; "between ticks" when that tick was quick (the wait itself
    # overran); "not recorded" for a beat without step times. ``cause_s``: that step's seconds, None for the other two.
    cause: str
    cause_s: float | None


@dataclass
class Report:
    days: float
    since: float | None = None      # the first heartbeat in the window (None: there is none)
    until: float = 0.0
    excused_h: float = 0.0
    streams: dict[str, Stream] = field(default_factory=dict)
    why_lost: dict[str, int] = field(default_factory=dict)  # codes of the beats that were due and did not work
    pauses: list[Pause] = field(default_factory=list)
    # The part of the window before the first real explorer heartbeat, rebuilt by ``uptime_backfill`` from the explorer's
    # frontier. Counted on its own, never added to the real streams above. None when no reconstruction was made.
    reconstructed: Report | None = None
    # Lost explorer runs with no reason, from before beats said when a run began: "due" was any queued URL then, so a run with
    # nothing it was allowed to read looks the same as a run that failed. Counted as lost, and said.
    unsure_runs: int = 0

    def as_json(self) -> dict:
        out = {"days": self.days, "since": self.since, "until": self.until, "excused_hours": round(self.excused_h, 2),
               "streams": {k: {"share": None if s.share is None else round(s.share, 4), "n": s.n, "worked": s.worked,
                               "lost": s.lost, "credited": s.credited, "idle": s.idle,
                               "excused": s.excused, "paused": s.paused} for k, s in self.streams.items()},
               "why_lost": dict(self.why_lost),
               "pauses": [{"who": p.who, "at": p.at, "gap_s": round(p.gap_s, 1), "cycles": p.cycles, "cause": p.cause,
                           "cause_s": p.cause_s} for p in self.pauses]}
        if self.unsure_runs:
            out["unsure_runs"] = self.unsure_runs
        if self.reconstructed is not None:
            out["reconstructed"] = {"source": uptime_backfill.SOURCE, "awake_known": False, **self.reconstructed.as_json()}
        return out


def compute(beats: list[dict], now: float, days: float, fetch_at: list[float] | None = None) -> Report:
    """The uptime of ``beats`` (oldest first) over the ``days`` before ``now``. ``fetch_at`` (epoch seconds of the fetch-log
    lines, oldest first) credits the daemon's stretches that have no beat; None credits nothing."""
    start = now - days * 86400
    beats = [b for b in beats if start <= b["at"] <= now]
    rep = Report(days=days, until=now)
    if not beats:
        return rep
    rep.since = beats[0]["at"]
    excused = heartbeat.excused(beats, now)
    rep.excused_h = sum(max(0.0, min(b, now) - max(a, rep.since)) for a, b in excused) / 3600
    for who in heartbeat.WHO:
        mine = [b for b in beats if b["who"] == who]
        if not mine:
            continue
        st = rep.streams[who] = Stream(who)
        for i, b in enumerate(mine):
            kind = kind_of(b)
            setattr(st, kind, getattr(st, kind) + 1)
            if kind == "lost":
                rep.why_lost[b.get("why") or "unknown"] = rep.why_lost.get(b.get("why") or "unknown", 0) + 1
                if who == "explorer" and not b.get("why") and "began" not in b and not b.get("reconstructed"):
                    rep.unsure_runs += 1
            after = mine[i + 1] if i + 1 < len(mine) else None
            nxt = after["at"] if after else now
            period = float(b["period_s"]) or 1.0
            gone = _missing(excused, b["at"], nxt, period)
            got = _credit(fetch_at, b["at"], nxt, period, gone) if who == CREDITED_WHO and gone else 0
            st.credited += got
            if gone - got and is_pause(b["at"], after):
                st.paused += gone - got
                rep.pauses.append(_pause(who, b["at"], after, gone - got))
            elif gone - got:
                st.lost += gone - got
                rep.why_lost["no_beat"] = rep.why_lost.get("no_beat", 0) + gone - got
    return rep


def kind_of(beat: dict) -> str:
    """Which count of a ``Stream`` a beat belongs to: ``excused``, ``idle``, ``worked`` or ``lost``."""
    if beat.get("awake") is False or beat.get("online") is False:
        return "excused"
    if not beat.get("due"):
        return "idle"
    return "worked" if beat.get("worked") else "lost"


def lost_within(excused: list[tuple[float, float]], beat: dict, after: dict | None, now: float, a: float, b: float) -> int:
    """Of the lost cycles between ``beat`` and the next one (``after``; None: up to ``now``), how many fell due in [a, b).
    The k-th missing cycle was due after k periods of awake time, so the parts of a stretch cut at midnights add up to
    what ``compute`` counts for the whole of it. A pause has none."""
    at, end = float(beat["at"]), float(after["at"]) if after else now
    period = float(beat["period_s"]) or 1.0
    if end <= a or at >= b or end - at < 1.5 * period or is_pause(at, after):
        return 0
    gone = _missing(excused, at, end, period)

    def due_before(t: float) -> int:
        return gone if t >= end else min(gone, max(0, math.ceil(heartbeat.awake_s(excused, at, t) / period) - 1))
    return due_before(b) - due_before(a)


def is_pause(at: float, after: dict | None) -> bool:
    """Whether the stretch from a beat at ``at`` to the beat ``after`` is a pause, not lost cycles: at most
    ``PAUSE_MAX_S`` long, and ``after`` looked (awake, online, no reason code such as ``stop_file``) and found nothing due.
    The stretch after the last beat (``after`` None) is never a pause: nothing says the process came back."""
    return (after is not None and float(after["at"]) - at <= PAUSE_MAX_S and not after.get("due")
            and after.get("awake") is not False and after.get("online") is not False and not after.get("why"))


def _pause(who: str, at: float, after: dict, cycles: int) -> Pause:
    gap, period = float(after["at"]) - at, float(after["period_s"]) or 1.0
    took = after.get("took_s")
    if type(took) not in (int, float):
        cause, cause_s = "not recorded", None
    elif took >= gap - 1.5 * period:  # the tick ran long enough to make the gap: its slowest step is the cause
        cause, cause_s = str(after.get("slow") or "unknown"), float(after.get("slow_s") or 0.0)
    else:
        cause, cause_s = "between ticks", None
    return Pause(who, at, gap, cycles, cause, cause_s)


def _credit(fetch_at: list[float] | None, a: float, b: float, period: float, missing: int) -> int:
    """Of ``missing`` cycles in the stretch ``(a, b)``, how many the fetch log shows were crawled: one per period of the
    stretch (counted from ``a``) that holds a line, at most ``missing``; none for a stretch longer than ``MAX_CREDIT_S``."""
    if not fetch_at or b - a > MAX_CREDIT_S:
        return 0
    inside = fetch_at[bisect.bisect_right(fetch_at, a):bisect.bisect_left(fetch_at, b)]
    return min(missing, len({int((t - a) / period) for t in inside}))


def _missing(excused: list[tuple[float, float]], a: float, b: float, period: float) -> int:
    """How many cycles between two beats (or the last beat and now) never happened while the machine was awake."""
    awake = heartbeat.awake_s(excused, a, b)
    return max(0, int(awake / period + 0.5) - 1)


def read(home: Path, now: float, days: float) -> Report:
    """The uptime from the real heartbeats, plus (when ``ninshubur uptime-backfill --write`` was run) the reconstructed
    explorer hours before the first real explorer heartbeat, counted apart in ``Report.reconstructed``."""
    start = now - days * 86400
    beats = heartbeat.read(home, start, now)
    rep = compute(beats, now, days, fetch_times(home, start, now))
    rep.reconstructed = _reconstructed(home, beats, now, start)
    return rep


def fetch_times(home: Path, since: float, until: float) -> list[float]:
    """When the lines of ``logs/fetch.jsonl`` that are not looks were written, in ``[since, until]``, oldest first."""
    out: list[float] = []
    try:
        with open(Path(home) / "logs" / "fetch.jsonl", "rb") as f:
            for line in f:
                if b'"look":true' in line:
                    continue
                try:
                    rec = json.loads(line.decode("utf-8"))
                    at = datetime.strptime(str(rec["ts"]), "%Y-%m-%dT%H:%M:%S%z").timestamp()
                except (ValueError, KeyError, TypeError):
                    continue
                if since <= at <= until:
                    out.append(at)
    except OSError:
        return []
    return sorted(out)


def _reconstructed(home: Path, beats: list[dict], now: float, start: float) -> Report | None:
    first_real = next((b["at"] for b in beats if b["who"] == "explorer"), now)
    before = heartbeat.read(home, now - heartbeat.KEEP_DAYS * 86400, start - 0.001)
    if any(b["who"] == "explorer" for b in before):   # real explorer beats began before the window: nothing to rebuild
        return None
    pseudo = [b for b in uptime_backfill.load(home) if start <= b["at"] < first_real]
    if not pseudo:
        return None
    end = min(first_real, pseudo[-1]["at"] + float(pseudo[-1]["period_s"]))
    # 1e-6 of a day pads the window by under 0.1 s, so a beat on the very edge is not lost to rounding
    return compute(pseudo, end, (end - start) / 86400 + 1e-6)


def _reconstructed_lines(rep: Report, fmt) -> list[str]:
    r = rep.reconstructed
    if r is None:
        return []
    st = r.streams.get("explorer")
    head = "  RECONSTRUCTED, not heartbeats: explorer hours before the first real beat, rebuilt from the pages it read"
    if st is None or r.since is None:
        return [head + "; no cycle to count"]
    share = "no share" if st.share is None else f"{st.share * 100:.1f}%"
    return [f"{head} (from {fmt(r.since)} to {fmt(r.until)})",
            f"  reconstructed: {st.n} cycles, {st.lost} lost, {share} (worked {st.worked}; {st.idle} hours with nothing waiting). "
            "Sleep and off time cannot be known, so lost is an upper bound."]


def lines(rep: Report, local=None) -> list[str]:
    """The report as printed: one line per stream, then the excused hours, then (if any) the reconstructed part."""
    fmt = local or (lambda t: f"{t:.0f}")
    days = f"{rep.days:g} day{'s' if rep.days != 1 else ''}"
    if rep.since is None:
        none = [f"uptime, last {days}: no heartbeat yet; the daemon and `explore run` write one each tick and run, "
                "so the count starts with the next one"]
        return none + _reconstructed_lines(rep, fmt)
    return _real_lines(rep, fmt, days) + _reconstructed_lines(rep, fmt)


def _real_lines(rep: Report, fmt, days: str) -> list[str]:
    out = [f"uptime, last {days}, counted from the first heartbeat at {fmt(rep.since)}"]
    for who in heartbeat.WHO:
        st = rep.streams.get(who)
        if st is None:
            out.append(f"  {who:<9} no heartbeat in this window")
        elif st.share is None:
            out.append(f"  {who:<9} no due cycle (n=0; {st.idle} beats with nothing due)")
        else:
            out.append(f"  {who:<9} {st.share * 100:5.1f}%  worked {st.worked + st.credited} of {st.n} due cycles "
                       f"(n={st.n}, lost {st.lost}"
                       + (f"; includes {st.credited} credited from the fetch log, below" if st.credited else "") + ")")
    if rep.pauses:
        gaps = [p.gap_s for p in rep.pauses]
        causes: dict[str, int] = {}
        for p in rep.pauses:
            causes[p.cause] = causes.get(p.cause, 0) + 1
        n = len(rep.pauses)
        out.append(f"  paused    {sum(p.cycles for p in rep.pauses)} ticks in {n} pause{'s' if n != 1 else ''} of "
                   f"{min(gaps):.0f} to {max(gaps):.0f} s, nothing due after them (in neither count); slowest step: "
                   + ", ".join(f"{k} {v}" for k, v in sorted(causes.items(), key=lambda kv: -kv[1])))
    for who in heartbeat.WHO:
        st = rep.streams.get(who)
        if st is not None and st.credited:
            own = st.worked / (st.n - st.credited) * 100 if st.n > st.credited else 0.0
            out.append(f"  credited  {st.credited} {who} cycles, from the fetch log and not from heartbeats: stretches with "
                       f"no heartbeat that hold requests (older versions beat once per tick, after the crawl). "
                       f"Without them: {own:.1f}%")
    out.append(f"  excused   {rep.excused_h:.1f} h asleep, offline or off (in neither count)")
    if rep.why_lost:
        top = sorted(rep.why_lost.items(), key=lambda kv: -kv[1])[:5]
        out.append("  lost with a reason: " + ", ".join(f"{k} {v}" for k, v in top))
    if rep.unsure_runs:
        out.append(f"  not sure  {rep.unsure_runs} of the explorer's lost runs were written by an older version, which gave no reason: "
                   "they failed, or had nothing they were allowed to read (a site's pages for the day used up, an order paused)")
    return out
