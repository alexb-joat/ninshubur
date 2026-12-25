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
NIGHT_S = 86400.0      # a stretch without a heartbeat before a restart is named when it is longer: a night switched off is no news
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
    # The last beat before the window of each stream that was silent as the window opened, with its missing cycles from there
    # to its first beat in the window (or to the end, when there is none: it is in ``silent_since`` then).
    lead: dict[str, tuple[float, int]] = field(default_factory=dict)
    silent_since: dict[str, float] = field(default_factory=dict)
    explorer_only_h: float = 0.0    # hours in ``excused_h`` that excuse the explorer and not the daemon
    contradicted: int = 0           # explorer runs that said offline while the daemon was online
    # The last beat of either stream, when nothing at all was written for a while up to the end: asleep or dead, who knows.
    dark_since: float | None = None
    # Hours before a restart of the machine in which nothing was written: off, or on with nothing of ours running. Excused once
    # something is written after the restart; until then lost, and ``restarted_at`` is that restart.
    restart_h: float = 0.0
    restart_long: tuple[float, float] | None = None  # the longest single stretch of ``restart_h``, when it is over ``NIGHT_S``
    restart_lost_h: float = 0.0
    restarted_at: float | None = None
    lead_dark: set[str] = field(default_factory=set)  # of ``lead``: the other stream was silent as well, for most of that time

    def as_json(self) -> dict:
        out = {"days": self.days, "since": self.since, "until": self.until, "excused_hours": round(self.excused_h, 2),
               "streams": {k: {"share": None if s.share is None else round(s.share, 4), "n": s.n, "worked": s.worked,
                               "lost": s.lost, "credited": s.credited, "idle": s.idle,
                               "excused": s.excused, "paused": s.paused} for k, s in self.streams.items()},
               "why_lost": dict(self.why_lost),
               "pauses": [{"who": p.who, "at": p.at, "gap_s": round(p.gap_s, 1), "cycles": p.cycles, "cause": p.cause,
                           "cause_s": p.cause_s} for p in self.pauses]}
        if self.silent_since:
            out["silent_since"] = dict(self.silent_since)
        if self.restart_h or self.restart_lost_h:
            out["restart_hours"] = round(self.restart_h + self.restart_lost_h, 2)
        if self.unsure_runs:
            out["unsure_runs"] = self.unsure_runs
        if self.reconstructed is not None:
            out["reconstructed"] = {"source": uptime_backfill.SOURCE, "awake_known": False, **self.reconstructed.as_json()}
        return out


def compute(beats: list[dict], now: float, days: float, fetch_at: list[float] | None = None,
            before: dict[str, dict] | None = None, boot: float | None = None) -> Report:
    """The uptime of ``beats`` (oldest first) over the ``days`` before ``now``. ``fetch_at`` (epoch seconds of the fetch-log
    lines, oldest first) credits the daemon's stretches that have no beat; None credits nothing. ``before`` holds the last beat of each stream
    before the window: a stream that was silent as the window opened is counted from there, so a dead one is not left out.
    ``boot`` is when the machine started, as seen at ``now`` (``heartbeat.boot_seen``): while nothing was written since, the time
    before it stays lost, because a machine that was on without a daemon looks the same as one that was off; the report says so."""
    start = now - days * 86400
    beats = [b for b in beats if start <= b["at"] <= now]
    rep = Report(days=days, until=now)
    before = before or {}
    if not beats and not before:
        return rep
    rep.since = beats[0]["at"] if beats else None
    known = sorted([*before.values(), *beats], key=lambda b: b["at"])
    away = {who: heartbeat.excused(known, now, who) for who in heartbeat.WHO}
    rep.contradicted = heartbeat.contradicted(beats)
    counted_from = rep.since if rep.since is not None else start
    for who in heartbeat.WHO:
        excused = away[who]
        mine = [b for b in beats if b["who"] == who]
        last = before.get(who)
        # a short stretch across the window's start is left out, as it always was: only a silence is counted
        silent = last is not None and (mine[0]["at"] if mine else now) - last["at"] > max(PAUSE_MAX_S, 1.5 * last["period_s"])
        if not mine and not silent:
            continue
        st = rep.streams[who] = Stream(who)
        if silent:
            counted_from = start
            st.lost = lost_within(excused, last, mine[0] if mine else None, now, start, now + 1.0)
            rep.lead[who] = (last["at"], st.lost)
            end = mine[0]["at"] if mine else now
            times = [last["at"], *(b["at"] for b in known if last["at"] < b["at"] < end), end]
            if max(z - a for a, z in zip(times, times[1:], strict=False)) > 0.5 * (end - last["at"]):
                rep.lead_dark.add(who)
            if not mine:
                rep.silent_since[who] = last["at"]
            if st.lost:
                rep.why_lost["no_beat"] = rep.why_lost.get("no_beat", 0) + st.lost
        for i, b in enumerate(mine):
            kind = kind_of(b)
            setattr(st, kind, getattr(st, kind) + 1)
            if kind == "lost":
                rep.why_lost[b.get("why") or "unknown"] = rep.why_lost.get(b.get("why") or "unknown", 0) + 1
                if who == "explorer" and not b.get("why") and "began" not in b and not b.get("reconstructed"):
                    rep.unsure_runs += 1
            after = mine[i + 1] if i + 1 < len(mine) else None
            frm, nxt = span(b, after, now)
            period = float(b["period_s"]) or 1.0
            gone = _missing(excused, frm, nxt, period)
            got = _credit(fetch_at, frm, nxt, period, gone) if who == CREDITED_WHO and gone else 0
            st.credited += got
            if gone - got and is_pause(b["at"], after):
                st.paused += gone - got
                rep.pauses.append(_pause(who, b["at"], after, gone - got))
            elif gone - got:
                st.lost += gone - got
                rep.why_lost["no_beat"] = rep.why_lost.get("no_beat", 0) + gone - got

    def hours(who: str) -> float:
        return sum(max(0.0, min(b, now) - max(a, counted_from)) for a, b in away[who]) / 3600
    rep.excused_h = hours("explorer")
    rep.explorer_only_h = max(0.0, rep.excused_h - hours("daemon"))

    def dark(iv: list[tuple[float, float]]) -> float:
        return sum(max(0.0, min(z, now) - max(a, counted_from)) for a, z in iv if z - a > PAUSE_MAX_S) / 3600
    gone_before = [(a, z) for a, z in heartbeat.restarts(known, now) if z > counted_from]
    rep.restart_h = dark(gone_before)
    longest = max(gone_before, key=lambda iv: iv[1] - iv[0], default=(0.0, 0.0))
    rep.restart_long = longest if longest[1] - longest[0] > NIGHT_S else None
    if boot is not None:
        rep.restart_lost_h = dark(heartbeat.restarts(known, now, boot))
        rep.restarted_at = boot if rep.restart_lost_h else None
    newest = float(known[-1]["at"])
    if now - newest > 1.5 * heartbeat.EXPLORER_PERIOD_S:
        rep.dark_since = newest
    return rep


def kind_of(beat: dict) -> str:
    """Which count of a ``Stream`` a beat belongs to: ``excused``, ``idle``, ``worked`` or ``lost``."""
    if beat.get("awake") is False or beat.get("online") is False:
        return "excused"
    if not beat.get("due"):
        return "idle"
    return "worked" if beat.get("worked") else "lost"


def span(beat: dict, after: dict | None, now: float) -> tuple[float, float]:
    """The stretch from ``beat`` to the next one (``after``; None: up to ``now``) in which cycles may be missing. An explorer
    beats as its run ends, and a run may take half an hour, so two runs that both say when they began are measured from start
    to start: on time means started on time."""
    if after is None:
        return float(beat["at"]), now
    a, z = beat.get("began"), after.get("began")
    if type(a) in (int, float) and type(z) in (int, float) and a <= beat["at"] and a <= z <= after["at"]:
        return float(a), float(z)
    return float(beat["at"]), float(after["at"])


def lost_within(excused: list[tuple[float, float]], beat: dict, after: dict | None, now: float, a: float, b: float) -> int:
    """Of the lost cycles between ``beat`` and the next one (``after``; None: up to ``now``), how many fell due in [a, b).
    The k-th missing cycle was due after k periods of awake time, so the parts of a stretch cut at midnights add up to
    what ``compute`` counts for the whole of it. A pause has none."""
    at, end = span(beat, after, now)
    period = float(beat["period_s"]) or 1.0
    if end <= a or at >= b or end - at < 1.5 * period or is_pause(float(beat["at"]), after):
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
    last = {who: b for who in heartbeat.WHO if (b := heartbeat.last_before(home, who, start)) is not None}
    # as far back as ``score`` reads: a stream nobody has run for longer than beats are kept is named, and has no share
    before = {who: b for who, b in last.items() if b["at"] >= start - heartbeat.KEEP_DAYS * 86400}
    rep = compute(beats, now, days, fetch_times(home, start, now), before, heartbeat.boot_seen(now))
    for who in last.keys() - rep.streams.keys():
        rep.silent_since[who] = last[who]["at"]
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
    if heartbeat.last_before(home, "explorer", start) is not None:   # real explorer beats began before the window: nothing to rebuild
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
    if rep.since is None and not rep.silent_since:
        none = [f"uptime, last {days}: no heartbeat yet; the daemon and `explore run` write one each tick and run, "
                "so the count starts with the next one"]
        return none + _reconstructed_lines(rep, fmt)
    return _real_lines(rep, fmt, days) + _reconstructed_lines(rep, fmt)


def _silent(rep: Report, who: str, fmt) -> str:
    return f"; no heartbeat since {fmt(rep.silent_since[who])}" if who in rep.silent_since else ""


def _real_lines(rep: Report, fmt, days: str) -> list[str]:
    out = [f"uptime, last {days}, counted from the first heartbeat at {fmt(rep.since)}" if rep.since is not None else
           f"uptime, last {days}: no heartbeat in this window, " + (
               "so its cycles are counted from the ones before it" if rep.streams else "nor for a long time before it")]
    early = [who for who, (_, lost) in rep.lead.items() if lost]
    if early and rep.since is not None:  # silent as the window opened, so its cycles count from there
        out[0] += f" (the {' and the '.join(early)} from the window's start)"
    for who in heartbeat.WHO:
        st = rep.streams.get(who)
        if st is None:
            out.append(f"  {who:<9} " + (_silent(rep, who, fmt).removeprefix("; ") or "no heartbeat in this window"))
        elif st.share is None:
            out.append(f"  {who:<9} no due cycle (n=0; {st.idle} beats with nothing due)" + _silent(rep, who, fmt))
        else:
            out.append(f"  {who:<9} {st.share * 100:5.1f}%  worked {st.worked + st.credited} of {st.n} due cycles "
                       f"(n={st.n}, lost {st.lost}"
                       + (f"; includes {st.credited} credited from the fetch log, below" if st.credited else "") + ")"
                       + _silent(rep, who, fmt))
    for who, (at, lost) in rep.lead.items():
        if lost and who not in rep.silent_since:
            out.append(f"  before    the {who} was silent since {fmt(at)}, before this window: {lost} of its lost cycles fell due "
                       "in the window before its first heartbeat there"
                       + ("; not sure: a machine asleep or off all that time would look the same" if who in rep.lead_dark else ""))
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
    out.append(f"  excused   {rep.excused_h:.1f} h asleep, offline or off (in neither count)"
               + (f"; {rep.explorer_only_h:.1f} h of it for the explorer only: its runs found no network, which says nothing "
                  "about the daemon" if rep.explorer_only_h >= 0.05 and "daemon" in rep.streams else ""))
    if rep.contradicted:
        one = rep.contradicted == 1
        out.append(f"  not sure  {rep.contradicted} explorer run{'' if one else 's'} said offline while the daemon was online; "
                   f"{'it is' if one else 'they are'} in neither count, though something may keep the explorer from the network")
    if rep.restart_long is not None:
        a, z = rep.restart_long
        out.append(f"  not sure  from {fmt(a)} to {fmt(z)}, when the machine started again, there is no heartbeat; the time is excused, "
                   "but it was off, or it was on and nothing ran: the heartbeats can't tell")
    if rep.restarted_at is not None:
        out.append(f"  not sure  the machine started at {fmt(rep.restarted_at)} and there is no heartbeat since; the {rep.restart_lost_h:.1f} h "
                   "without one before that count as lost, but a machine that was off would look the same")
    elif rep.dark_since is not None and any(s.lost for s in rep.streams.values()):
        out.append(f"  not sure  nothing was written after {fmt(rep.dark_since)}; the cycles since then count as lost, but a machine "
                   "asleep all that time would look the same")
    if rep.why_lost:
        top = sorted(rep.why_lost.items(), key=lambda kv: -kv[1])[:5]
        out.append("  lost with a reason: " + ", ".join(f"{k} {v}" for k, v in top))
    if rep.unsure_runs:
        out.append(f"  not sure  {rep.unsure_runs} of the explorer's lost runs were written by an older version, which gave no reason: "
                   "they failed, or had nothing they were allowed to read (a site's pages for the day used up, an order paused)")
    return out
