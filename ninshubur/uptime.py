"""``ninshubur uptime --days N``: of the cycles that fell due while the machine was awake and online, the share that
did their work, how many cycles that was (n), and the hours that were excused.

Counted per stream (``daemon``: one cycle per tick; ``explorer``: one per timer run), from the heartbeats
(``heartbeat.py``), so the count starts at the first heartbeat in the window and never reaches back before it:

* a beat that was ``due`` and ``worked`` is a worked cycle; ``due`` and not worked (a STOP file, a tripwire, a quota,
  a missing sandbox, an error) is a lost cycle;
* a beat with nothing due is not counted, and neither is a beat that found the machine offline (excused);
* a stretch with no beat at all, longer than one and a half periods, is as many lost cycles as fit into its awake
  time: the process that should have run was not there. Time the machine was suspended, offline or off is excused
  (``heartbeat.excused``), so it is not lost and not worked; it is printed beside the number.

The share is worked over worked plus lost. A stream with no countable cycle has no share.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import heartbeat, uptime_backfill


@dataclass
class Stream:
    who: str
    worked: int = 0
    lost: int = 0
    idle: int = 0      # beats with nothing due
    excused: int = 0   # beats that found the machine offline

    @property
    def n(self) -> int:
        return self.worked + self.lost

    @property
    def share(self) -> float | None:
        return self.worked / self.n if self.n else None


@dataclass
class Report:
    days: float
    since: float | None = None      # the first heartbeat in the window (None: there is none)
    until: float = 0.0
    excused_h: float = 0.0
    streams: dict[str, Stream] = field(default_factory=dict)
    why_lost: dict[str, int] = field(default_factory=dict)  # codes of the beats that were due and did not work
    # The part of the window before the first real explorer heartbeat, rebuilt by ``uptime_backfill`` from the explorer's
    # frontier. Counted on its own, never added to the real streams above. None when no reconstruction was made.
    reconstructed: Report | None = None

    def as_json(self) -> dict:
        out = {"days": self.days, "since": self.since, "until": self.until, "excused_hours": round(self.excused_h, 2),
               "streams": {k: {"share": None if s.share is None else round(s.share, 4), "n": s.n, "worked": s.worked,
                               "lost": s.lost, "idle": s.idle, "excused": s.excused} for k, s in self.streams.items()},
               "why_lost": dict(self.why_lost)}
        if self.reconstructed is not None:
            out["reconstructed"] = {"source": uptime_backfill.SOURCE, "awake_known": False, **self.reconstructed.as_json()}
        return out


def compute(beats: list[dict], now: float, days: float) -> Report:
    """The uptime of ``beats`` (oldest first) over the ``days`` before ``now``."""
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
            if b.get("awake") is False or b.get("online") is False:
                st.excused += 1
            elif not b.get("due"):
                st.idle += 1
            elif b.get("worked"):
                st.worked += 1
            else:
                st.lost += 1
                rep.why_lost[b.get("why") or "unknown"] = rep.why_lost.get(b.get("why") or "unknown", 0) + 1
            nxt = mine[i + 1]["at"] if i + 1 < len(mine) else now
            st.lost += _missing(excused, b["at"], nxt, float(b["period_s"]) or 1.0)
    return rep


def _missing(excused: list[tuple[float, float]], a: float, b: float, period: float) -> int:
    """How many cycles between two beats (or the last beat and now) never happened while the machine was awake."""
    awake = heartbeat.awake_s(excused, a, b)
    return max(0, int(awake / period + 0.5) - 1)


def read(home: Path, now: float, days: float) -> Report:
    """The uptime from the real heartbeats, plus (when ``ninshubur uptime-backfill --write`` was run) the reconstructed
    explorer hours before the first real explorer heartbeat, counted apart in ``Report.reconstructed``."""
    start = now - days * 86400
    beats = heartbeat.read(home, start, now)
    rep = compute(beats, now, days)
    rep.reconstructed = _reconstructed(home, beats, now, start)
    return rep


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
            out.append(f"  {who:<9} {st.share * 100:5.1f}%  worked {st.worked} of {st.n} due cycles (n={st.n}, lost {st.lost})")
    out.append(f"  excused   {rep.excused_h:.1f} h asleep, offline or off (in neither count)")
    if rep.why_lost:
        top = sorted(rep.why_lost.items(), key=lambda kv: -kv[1])[:5]
        out.append("  lost with a reason: " + ", ".join(f"{k} {v}" for k, v in top))
    return out
