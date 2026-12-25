# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The learning loop, proposals only: what your own recorded decisions suggest a learnable setting should be.

Reads, never writes. The only input is the ``feedback`` table (every accept, dismiss and done you recorded, joined to the
kind of its suggestion), plus the effective settings and the settings audit log to know where each key stands. Nothing
crawled, no model output, no other source. The output is a list of proposals; applying one is always your own
``ninshubur settings apply ... --yes`` (or the page's Apply), never this module.

Two families of key are proposed, and no other:

- ``base_value_usd.<kind>``: every decision on a suggestion of that kind is a vote. Accepted (or done) is a yes, dismissed
  is a no, and each one marked done casts a second vote: won (outcome won, meeting or reply) is a yes, lost or none a no.
  The share of yes votes over one half raises the value, under one half lowers it, in proportion (75% yes: x1.5). Only
  decisions made since ``settings`` last changed that key count, so the same decisions never push it twice. The evidence
  check comes first: a value is proposed only when the 95% Wilson interval of the yes share leaves out one half, so a
  lean that chance alone could explain moves nothing (5 votes need 5 to 0, 10 need 9 to 1, 20 need 15 to 5).
- ``costs.minutes.<kind>``: the median of the minutes you logged on ``done`` for that kind, once per suggestion.

Either way the proposal stays inside the key's bounds and at most ``STEP`` (25%) from the current effective value, so one
odd week cannot swing it, and a key with fewer than ``MIN_DECISIONS`` decisions gets "not enough decisions yet" instead of
a number. Guardrail keys and ``exploration_share`` are never proposed.
"""
from __future__ import annotations

import math
import sqlite3
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .db import connect_readonly, db_path
from .settings import LEARNABLE, REGISTRY, Layers, Setting, check_value, history, read_audit, read_layers
from .stats import wilson

STEP = 0.25           # the most a proposal moves from the current value in one round, as a share of it
MIN_DECISIONS = 5     # fewer decisions than this on a key: no number, only how many there are
WON = ("won", "meeting", "reply")   # the outcomes feedback.done counts as a win (the calibration table's "won")


@dataclass(frozen=True)
class Decision:
    """One row of the ``feedback`` table, with the kind of the suggestion it is about."""
    suggestion_id: int
    kind: str
    at: float
    status: str               # accepted | dismissed | done
    outcome: str | None = None
    minutes: int | None = None


@dataclass
class Proposal:
    key: str
    family: str               # "value" (base_value_usd.<kind>) | "minutes" (costs.minutes.<kind>)
    kind: str
    current: Any
    source: str               # where the current value comes from: default | config | overlay
    bounds: tuple[float, float]
    status: str               # proposal | steady | held | unclear (the evidence check) | too_few | unreadable
    proposed: int | None = None    # the new value (status "proposal" only)
    target: float | None = None    # where the decisions point before the step limit and rounding
    counts: dict = field(default_factory=dict)
    since: str | None = None       # the audit line the counted decisions start after, e.g. "apply #3 (2026-11-20)"
    interval: list[float] | None = None   # 95% Wilson interval of the yes share (base values from 5 decisions on)
    why: str = ""
    preview: str | None = None     # the exact command that previews it (status "proposal" only)

    def to_json(self) -> dict:
        d = asdict(self)
        d["bounds"] = list(self.bounds)
        return d


def candidates() -> list[Setting]:
    """The keys the loop may propose: base_value_usd.<kind> and costs.minutes.<kind>, nothing else."""
    out = [s for s in LEARNABLE if s.path[0] == "base_value_usd" or s.path[:2] == ("costs", "minutes")]
    assert all(s.key in REGISTRY for s in out)  # noqa: S101 — a registry invariant, also tested
    return out


# --- reading -------------------------------------------------------------------------------------
def decisions_from(conn: sqlite3.Connection) -> list[Decision]:
    """Every recorded decision, in the order they were stored, so a clock that was set back can't bring an older one
    in front. A decision whose suggestion is gone (forgotten) has no kind and is left out."""
    q = ("SELECT f.suggestion_id, s.kind, f.at, f.status, f.outcome, f.minutes_spent FROM feedback f "
         "JOIN suggestions s ON s.id = f.suggestion_id ORDER BY f.id")
    return [Decision(int(r[0]), str(r[1]), float(r[2]), str(r[3]), r[4], r[5]) for r in conn.execute(q)]


def read_decisions(home: Path) -> tuple[list[Decision], str | None]:
    """The decisions in ``home``'s database, read-only, and a plain line when they cannot be read (None when they can)."""
    path = db_path(home)
    try:
        conn = connect_readonly(path=path)
    except FileNotFoundError:
        return [], f"no database yet ({path.name}), so no decisions are recorded"
    try:
        return decisions_from(conn), None
    except sqlite3.Error as e:
        return [], f"the decisions in {path.name} cannot be read ({e}); nothing is proposed"
    finally:
        conn.close()


def _epoch(ts: Any) -> float | None:
    try:
        return datetime.strptime(str(ts), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


def round_starts(records: list[dict]) -> dict[str, tuple[float, str]]:
    """Per key, when ``settings`` last changed it (an apply or undo that took effect): (epoch, label). A key it never
    changed has no entry: all its decisions count. A line whose time cannot be read is skipped, never guessed."""
    acts, _ = history(records)
    out: dict[str, tuple[float, str]] = {}
    for r in acts:
        at = _epoch(r.get("ts"))
        if at is None:
            continue
        label = f"{r['event']} #{r['id']} ({str(r.get('ts'))[:10]})"
        for e in r.get("keys") or ():
            if isinstance(e, dict) and isinstance(e.get("key"), str):
                out[e["key"]] = (at, label)
    return out


# --- the method ----------------------------------------------------------------------------------
def _latest(decisions: list[Decision]) -> dict[int, Decision]:
    """Each suggestion's latest decision (accepted then dismissed is a dismissal)."""
    out: dict[int, Decision] = {}
    for d in decisions:
        out[d.suggestion_id] = d
    return out


def vote_counts(decisions: list[Decision]) -> dict:
    latest = _latest(decisions).values()
    dismissed = sum(d.status == "dismissed" for d in latest)
    kept = sum(d.status in ("accepted", "done") for d in latest)
    done = sum(d.status == "done" for d in latest)
    won = sum(d.status == "done" and d.outcome in WON for d in latest)
    return {"decided": kept + dismissed, "accepted": kept, "dismissed": dismissed, "done": done, "won": won,
            "yes_votes": kept + won, "votes": kept + dismissed + done}


def stepped(setting: Setting, current: float, target: float) -> int | None:
    """``target`` as a whole number, held inside the setting's bounds and at most STEP from ``current``; None when no whole
    number other than ``current`` fits in that range (a current value of 0, or one too small for a 25% step to reach 1)."""
    lo = math.ceil(max(setting.minimum, current * (1 - STEP)) - 1e-9)
    hi = math.floor(min(setting.maximum, current * (1 + STEP)) + 1e-9)
    if lo > hi:
        return None
    value = min(max(whole(target), lo), hi)
    return None if value == current else value


def whole(x: float) -> int:
    """The nearest whole number, halves up (10.5 -> 11), the way a person rounds; Python's round() would give 10."""
    return math.floor(x + 0.5)


def _pct(a: float, b: float) -> str:
    return f"{100 * a / b:.0f}%"


def _fmt(v: Any) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


def propose_one(setting: Setting, layers: Layers, decisions: list[Decision], starts: dict[str, tuple[float, str]]) -> Proposal:
    family = "value" if setting.path[0] == "base_value_usd" else "minutes"
    kind = setting.path[-1]
    current = layers.effective.get(setting.key)
    p = Proposal(setting.key, family, kind, current, layers.source.get(setting.key, "default"), (setting.minimum, setting.maximum),
                 status="too_few")
    mine = [d for d in decisions if d.kind == kind]
    if family == "value":
        if setting.key in starts:
            at, p.since = starts[setting.key]
            mine = [d for d in _latest(mine).values() if d.at > at]  # the latest first: an older one must not stand in for it
        c = p.counts = vote_counts(mine)
        n = c["decided"]
    else:
        # Once per suggestion that is done now: a corrected `done` replaces the minutes, one without --minutes keeps them.
        given = {d.suggestion_id: d.minutes for d in mine if d.status == "done" and isinstance(d.minutes, int) and d.minutes >= 0}
        logged = [given[sid] for sid, d in _latest(mine).items() if d.status == "done" and sid in given]
        p.counts = {"done_with_minutes": len(logged)}
        n = len(logged)
    since = f" since {p.since}" if p.since else ""
    if n < MIN_DECISIONS:
        what = "" if family == "value" else " done with minutes logged"
        p.why = f"not enough decisions yet ({n} of {MIN_DECISIONS}{what}{since})"
        return p
    if check_value(setting, current) is not None:
        p.status = "unreadable"
        p.why = f"the current value {current!r} cannot be read as {setting.noun}, so no step can be taken from it"
        return p
    if family == "value":
        rate = c["yes_votes"] / c["votes"]
        lo, hi = wilson(c["yes_votes"], c["votes"])
        p.interval = [round(lo, 4), round(hi, 4)]
        p.why = (f"{c['decided']} decided{since}: {c['accepted']} accepted or done, {c['dismissed']} dismissed; {c['done']} done, "
                 f"{c['won']} won; {c['yes_votes']} of {c['votes']} votes yes ({_pct(c['yes_votes'], c['votes'])}), "
                 f"95% interval {lo:.0%}–{hi:.0%}")
        if lo <= 0.5 <= hi:
            # The evidence check: an interval that holds one half means chance alone could give this record, so no number.
            p.status = "unclear"
            p.why += ": not enough evidence to move it (the interval holds 50%)"
            return p
        p.target = round(current * 2 * rate, 2)
        p.why += f", so x{2 * rate:.2f}"
    else:
        median = statistics.median(logged)
        p.target = float(median)
        p.counts["median"] = median
        p.why = f"median of the {len(logged)} done with minutes logged: {_fmt(median)} min"
    new = stepped(setting, current, p.target)
    if new is None:
        if whole(p.target) == current:
            p.status = "steady"
            p.why += "; the current value already matches" if p.target == current else "; that rounds to the current value"
        else:
            p.status = "held"
            p.why += (f"; a step of at most {STEP:.0%} from {_fmt(current)} cannot reach another whole number, so set it by hand "
                      f"with `ninshubur settings apply` if you agree")
        return p
    p.status, p.proposed = "proposal", new
    if whole(p.target) != new:
        at_step = new in (math.floor(current * (1 + STEP) + 1e-9), math.ceil(current * (1 - STEP) - 1e-9))
        p.why += f"; held to {STEP:.0%} by the step limit" if at_step else "; held to the setting's bounds"
    p.preview = f"ninshubur settings preview {setting.key}={new}"
    return p


def propose(layers: Layers, decisions: list[Decision], records: list[dict]) -> list[Proposal]:
    """One entry per candidate key, in the registry's order. Pure: everything it needs is passed in."""
    starts = round_starts(records)
    return [propose_one(s, layers, decisions, starts) for s in candidates()]


@dataclass
class Report:
    proposals: list[Proposal]
    problem: str | None       # the decisions could not be read (None when they could)
    decisions: int            # how many decision rows were read
    uncovered: dict[str, int] = field(default_factory=dict)   # kind -> suggestions decided on that no candidate key covers

    def to_json(self) -> dict:
        return {"method": {"step": STEP, "min_decisions": MIN_DECISIONS, "evidence": "wilson95_excludes_half", "source": "feedback"},
                "problem": self.problem, "decisions": self.decisions, "uncovered": self.uncovered,
                "keys": [p.to_json() for p in self.proposals]}


def uncovered(decisions: list[Decision]) -> dict[str, int]:
    """Suggestions decided on, per kind, for the kinds no base value or minutes key covers (an older or newer kind)."""
    covered = {s.path[-1] for s in candidates()}
    out: dict[str, set[int]] = {}
    for d in decisions:
        if d.kind not in covered:
            out.setdefault(d.kind, set()).add(d.suggestion_id)
    return {k: len(v) for k, v in sorted(out.items())}


def report(home: Path) -> Report:
    """Read the decisions, the layers and the audit log of ``home`` (read-only) and propose."""
    decisions, problem = read_decisions(home)
    return Report(propose(read_layers(home), decisions, read_audit(home)), problem, len(decisions), uncovered(decisions))


# --- output --------------------------------------------------------------------------------------
ORDER = {"proposal": 0, "held": 1, "steady": 2, "unclear": 3, "unreadable": 4, "too_few": 5}


def render(rep: Report) -> str:
    lines = ["settings propose (from your recorded decisions only; nothing is written)"]
    if rep.problem:
        lines.append(f"note: {rep.problem}")
    shown = sorted(rep.proposals, key=lambda p: ORDER[p.status])
    silent = [p for p in shown if p.status == "too_few" and not any(p.counts.values()) and not p.since]
    for p in shown:
        if p in silent:
            continue
        head = f"{p.key}  {_fmt(p.current)} ({p.source})"
        if p.status == "proposal":
            head += f"  ->  {p.proposed}"
        lines.append(head)
        lines.append(f"    {p.why}")
        if p.preview:
            lines.append(f"    preview: {p.preview}")
    if silent:
        lines.append(f"{len(silent)} more key(s) have no decisions yet: " + ", ".join(p.key for p in silent))
    if rep.uncovered:
        lines.append("decided on kinds no setting covers, so not counted: " + ", ".join(f"{k} {n}" for k, n in rep.uncovered.items()))
    n = sum(p.status == "proposal" for p in rep.proposals)
    if n:
        lines.append(f"{n} proposal(s). Preview one with the line under it; apply with `ninshubur settings apply KEY=VALUE --yes`.")
    elif any(p.status == "unclear" for p in rep.proposals):
        lines.append(f"0 proposals: a key needs {MIN_DECISIONS} decisions (accept, dismiss, done), and a base value a yes share whose "
                     "95% interval leaves out 50%, before a number is proposed.")
    else:
        lines.append(f"0 proposals: a key needs {MIN_DECISIONS} decisions (accept, dismiss, done) before a number is proposed.")
    return "\n".join(lines)
