# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Scheduler: which admitted sources are due, run one source end to end, reschedule.

Phase 1 uses growth/backoff only (no bandit): changed -> base interval; unchanged -> x1.5 up to
max; error -> base x 2^fail up to max; +-jitter. Follow-ups are limited to two rounds and are
always templated from identifiers by the adapter.

G43 (``Addresses``): a 401/403/404/410 from an address the adapter planned is that address's own business (it waits by
itself, is never asked before that wait ends, and is gone after five in a row); every other failure of a run, and a
401/403/404/410 from a follow-up link, backs the whole source off as above. ``main``'s rule stays as a floor under both
(``Scheduler._floor_reached``): ``fail_count`` of five or more in a run with any 401/403/404/410 makes the source broken,
so these rules can only bring ``broken`` sooner, never later.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import errno
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from . import admission, clockwatch, control, heartbeat, lockfile, sdnotify
from .adapters.base import Adapter, FetchPlan, all_adapters, get_adapter, reader_version, source_hosts
from .boards import OVERLAY
from .config import Config, ConfigError, SourceConfig, load_config
from .db import UNREADABLE_SOURCES, j, ledger_estimated, ledger_sum, one, rows, uj, unreadable_sources, unreadable_text
from .fetch import RETRY_AFTER_WAIT_MAX_S, STOPPED, Fetcher, reachable
from .ingest import Ingestor, IngestReport
from .live import HUB, LiveSocket, current_source
from .pageview import VIEWS
from .policy import Policy, host_of

BROKEN_STATUSES = {401, 403, 404, 410}  # 401 and 403: the site said no; five in a row make that ADDRESS gone (see Addresses)
BROKEN_AFTER = 5
CLOCK_AHEAD_S = 86400  # a last run dated further ahead than this is no clock correction or time-zone slip
MAX_FOLLOWUP_ROUNDS = 2
ADDRESSES = "addresses"  # the key in a source's ``state`` that holds the per-address streaks
FOLLOWUPS = "followups"  # the key that holds the source's streak of runs with a refused follow-up link (``note_followups``)
OTHER_RUNS = "other_failed_runs"  # how many runs of the current streak of failed runs had a failure that is no refusal (``note_other_run``)
FAILED = "failed"  # the key that says a source's last run raised, and in which setting if one can be told (``_source_failed``)
NO_ANSWER = "no_answer"  # the key that holds the source's streak of runs without one good answer (``note_no_answer``)
FLOOR = "floor"  # the key that says the source was made broken by the floor (``note_floor``), so ``health`` can say why


def _queue(followups: list[FetchPlan], seen_keys: set[str], nxt: list[FetchPlan]) -> None:
    """Add to the next round the follow-ups not yet asked in this one."""
    for fp in followups:
        if fp.key not in seen_keys:
            seen_keys.add(fp.key)
            nxt.append(fp)


def raised_at(e: BaseException) -> str:
    """``file.py:line`` of the innermost frame of an exception."""
    tb = e.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    return f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}" if tb else "unknown"


def unusable_setting(src: SourceConfig) -> tuple[str, str] | None:
    """(setting, why) when ``src`` can't even be set up, so that no run of it can start, or None. Never the value."""
    if src.adapter not in all_adapters():
        return "adapter", "its adapter is not one this version has"
    try:
        j(src.params)
    except (TypeError, ValueError):
        return "params", "its params can't be stored: every key must be text"
    stored = {"owner": None, "owner_url": None, "terms_url": None, "licence": None, "rate_limit": None, "reviewed_by": None,
              "expected_content_type": src.expected_content_type, "schema": src.schema_id}
    for key, value in stored.items():  # each is one column of the source's row
        value = src.trust.get(key) if value is None else value
        if value is not None and not isinstance(value, (str, int, float, date)):
            return f"trust.{key}", f"its trust.{key} must be a single value, not a list or a mapping"
    return None


def unusable_text(name: str, why: str) -> str:
    return f"Source {name} is not being read: {why}. Correct it in config.yaml."


def wrong_setting(adapter, src: SourceConfig, state: dict, now: float) -> str | None:
    """None when the adapter can plan with ``src.params``, so the failure is elsewhere. Otherwise the one key without which
    it plans, or ``""`` when no single key is to blame. Only the key's name is ever said."""
    def planned(params: dict) -> list | None:
        try:
            return list(adapter.plan(replace(src, params=params), copy.deepcopy(state), now))
        except Exception:  # noqa: BLE001 - the question is only whether it raises
            return None

    if planned(src.params) is not None:
        return None
    without = {k: planned({n: v for n, v in src.params.items() if n != k}) for k in src.params}
    found = [k for k, p in without.items() if p] or [k for k, p in without.items() if p is not None]
    return found[0] if len(found) == 1 and re.fullmatch(r"[a-z0-9_]{1,40}", str(found[0])) else ""


def failed_text(name: str, state: dict) -> str | None:
    """The sentence ``health`` shows for a source whose last run raised, or None."""
    rec = state.get(FAILED)
    if not isinstance(rec, dict):
        return None
    setting = rec.get("setting")  # None: planning works; "": it raises, and no one key is to blame
    failed = f"it failed ({rec.get('error')} at {rec.get('where')})"
    what = (f"its setting params.{setting} can't be used; correct it in config.yaml" if setting
            else f"{failed}; its params in config.yaml may be wrong" if setting == "" else failed)
    return f"Source {name} is not being read: {what}. `ninshubur run --source {name}` tries it again."


# What is wrong with one feed's answer and says nothing against the others: its encoding or its size. Every other integrity
# finding (another content type, a redirect off the site, a bomb, a bad certificate) still quarantines the whole source.
ONE_FEED_CODES = frozenset({"invalid_utf8", "body_too_large"})
UNREAD_FEEDS = "unread_feeds"  # state: {address: {"code", "since"}} of the feeds left out for one of those
DROPPED_EVENTS = "dropped_events"  # state: {uid: {"host", "code", "since", "start"}} of the coming events no longer asked


def shown_feed(address: str) -> str:
    """A feed's address as a message names it: host and path only, since a private feed keeps its key in the query."""
    return str(address).split("://", 1)[-1].split("?", 1)[0].split("#", 1)[0][:200]


def unread_feeds_text(name: str, state: dict, *, full: bool = False) -> str | None:
    """The sentence ``health`` and ``sources review`` show for a source's feeds left out, or None. A feed is named by its host
    and a short mark of its address, because ``/healthz`` shows the sentence and a private feed keeps its key in the path or
    the query; ``full`` (the terminal) adds the path."""
    found = state.get(UNREAD_FEEDS)
    if not isinstance(found, dict) or not found:
        return None
    named = []
    for address, rec in sorted(found.items())[:MAX_GONE_LISTED]:
        why = "over the size limit" if rec.get("code") == "body_too_large" else "not UTF-8 and not declared as Latin-1"
        since = time.gmtime(rec["since"])
        mark = hashlib.sha256(str(address).encode()).hexdigest()[:8]
        named.append(f"{shown_feed(address) if full else host_of(str(address))} [{mark}] ({why}, {rec.get('code')}, since "
                     f"{since.tm_mday} {time.strftime('%b', since)})")
    more = f"; and {len(found) - MAX_GONE_LISTED} more" if len(found) > MAX_GONE_LISTED else ""
    return f"Source {name} leaves out {'a feed' if len(found) == 1 else 'feeds'}: {'; '.join(named)}{more}."


def read_marks(value: str | None) -> dict | None:
    """``fetch_state.read_by`` as {source: reader}: a source reads an unchanged answer once, whoever else read it. None
    for what an older version wrote (the reader alone) and for an answer nobody has read."""
    if not value or not value.startswith("{"):
        return None
    try:
        marks = json.loads(value)
    except ValueError:
        return None
    return marks if isinstance(marks, dict) else None


def failure_text(report: RunReport) -> str:
    """What the line of ``run`` says of the requests that failed: the first one's cause, how many more there were, and the
    next step. Empty when none did."""
    if not report.failed:
        return ""
    what, cause = report.failed[0]
    more = f" and {len(report.failed) - 1} more" if len(report.failed) > 1 else ""
    if what == "address":
        then = f"sources review {report.source} --clear" if report.health == "broken" else f"sources test {report.source}"
        step = f"if the address is wrong, correct the source in config.yaml, then `ninshubur {then}`"
    elif what == "event":
        step = f"`ninshubur sources review {report.source}` lists the event sites that keep failing"
    elif what == "flagged":
        step = f"`ninshubur sources review {report.source}` shows what was found"
    elif report.health in ("ok", "suspect"):
        step = "a run after the next date asks again"
    else:
        step = f"`ninshubur sources review {report.source}` shows why the source stopped"
    return f"{cause}{more}; {step}"


class SourcePaused(Exception):
    """A run named a source that a person paused: it is refused, and nothing is asked."""


@dataclass
class RunReport:
    source: str
    fetched: int = 0
    changed: int = 0
    unchanged: int = 0
    reread: int = 0  # of ``unchanged``: answers read all the same, because this version of the reader had not read them
    refused: int = 0
    held_off: int = 0  # of those, requests not sent because the host's Retry-After has not passed: no failure of the source
    errors: int = 0
    ingests: list[IngestReport] = field(default_factory=list)
    health: str = "ok"
    next_due_at: float = 0.0
    note: str = ""
    own_refusals: int = 0  # of ``errors``: answers 401/403/404/410 from an address the adapter planned (its own business, G43)
    followup_refusals: int = 0  # of ``errors``: answers 401/403/404/410 from a follow-up link, which count against the source
    followup_status: int = 0  # the status of the last of those
    refused_status: int = 0  # the status of the last 401/403/404/410 of the run, from an address or a follow-up link
    stopped: bool = False  # the global STOP file refused the fetch: not a failure of the source, so it is not backed off
    good: int = 0  # answers that were read, or that said nothing changed
    last_bad: str = ""  # the code of the last answer that was not: ``http_500``, ``refused:robots``, a finding's code
    unadmitted: bool = False  # no current admission record (admission.py): nothing was asked, the source is left as it was
    own_flagged: int = 0  # of ``errors``: feeds left out for their own encoding or size (``ONE_FEED_CODES``)
    failed: list[tuple[str, str]] = field(default_factory=list)  # (what, cause) of each request behind ``errors``: see failure_text

    @property
    def stored(self) -> int:
        return sum(i.stored for i in self.ingests)

    @property
    def dropped(self) -> int:
        return sum(i.dropped for i in self.ingests)

    @property
    def held(self) -> int:
        return sum(i.held for i in self.ingests)


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**9


FORGET_AFTER_S = 30 * 86400  # a record of an address that is neither gone nor waiting, and was not planned for this long, goes


def _stamp(v) -> bool:
    """A time as the records hold it: a number that ``time.gmtime`` can show."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v < 10**11


def _seen(rec: dict) -> float:
    """When the address was last planned: ``rec["seen"]`` when it is a time, else the streak's own time (a record from
    before round 4, or one not in the shape the crawler writes, which must never raise)."""
    seen = rec.get("seen")
    return float(seen if _stamp(seen) else rec["at"])


def _good_streak(r) -> bool:
    return isinstance(r, dict) and _int(r.get("n")) and _int(r.get("status")) and _stamp(r.get("since")) and _stamp(r.get("at"))


def read_records(state) -> tuple[dict[str, dict], int, dict | None, int]:
    """``(streaks, planned, followups, bad)``: what ``state["addresses"]`` and ``state["followups"]`` hold, read so that a
    record that is not in the shape the crawler writes never raises. A malformed entry is left out alone and counted in
    ``bad``; the rest of the record stands. Never changes ``state``."""
    streaks: dict[str, dict] = {}
    planned, follow, bad = 0, None, 0
    if not isinstance(state, dict):
        return streaks, planned, follow, bad
    rec = state.get(ADDRESSES)
    if rec is not None:
        if not isinstance(rec, dict):
            bad += 1
            rec = {}
        raw = rec.get("streaks")
        if raw is not None and not isinstance(raw, dict):
            bad += 1
            raw = {}
        for address, r in (raw or {}).items():
            if _good_streak(r):
                streaks[address] = r
            else:
                bad += 1
        if "planned" in rec:
            if _int(rec["planned"]):
                planned = rec["planned"]
            else:
                bad += 1
    f = state.get(FOLLOWUPS)
    if f is not None:
        if _good_streak(f):
            follow = f
        else:
            bad += 1
    return streaks, planned, follow, bad


class Addresses:
    """Guardrail G43, counted per address and in this one place. Each address a source plans (keyed by what the fetch log
    shows for it, ``plan.log_url or plan.url``) keeps a streak of answers 401, 403, 404 or 410. A 200 or 304 from it ends the
    streak; a network error or any other status neither adds to it nor ends it. With a streak the address waits by itself
    (the source's base interval times 2, 4, 8, up to its maximum) and is never asked before that wait ends, whatever else
    the run does. At ``BROKEN_AFTER`` in a row it is gone: not asked again until ``sources review --clear``, or until it
    leaves the config. Only this answer from a planned address is the address's own business; every other failure of a run
    backs the whole source off (``Scheduler._reschedule``). The record is ``state["addresses"]``:
    ``{"planned": n, "streaks": {address: {"n", "status", "since", "at"}}}``, there only while some address has a streak."""

    def __init__(self, state: dict, *, base: int, mx: int, now: float, policy_log, source: str, params: dict | None = None):
        self.state, self.base, self.mx, self.now, self.log, self.source = state, base, mx, now, policy_log, source
        # what the source's params were when the record was written: an address that is not planned has left the config only
        # when these changed (see ``plan``); a plan that is short for another reason leaves every record as it is
        self.config = hashlib.sha256(json.dumps(params or {}, sort_keys=True, default=str).encode()).hexdigest()[:16]
        self.planned: set[str] = set()
        self.pending: list[dict] = []  # ``address_gone`` lines, written by ``flush`` once the state that holds them is saved
        self.kept_planned = 0  # how many addresses the record said the source planned, when its params are unchanged
        self.held_back = False  # a planned address that is still waiting out its own wait was left out of this run (not a gone one)
        streaks, planned, follow, bad = read_records(state)
        if bad:  # a record not in the shape this code writes: keep what is good, drop the rest, say so once (no text of it)
            state.pop(ADDRESSES, None)
            state.pop(FOLLOWUPS, None)
            if streaks:
                state[ADDRESSES] = {"planned": planned, "streaks": streaks}
            if follow:
                state[FOLLOWUPS] = follow
            self.log.write({"event": "address_record_bad", "source": source, "dropped": bad})

    @staticmethod
    def key(plan: FetchPlan) -> str:
        return plan.log_url or plan.url

    @property
    def streaks(self) -> dict[str, dict]:
        return (self.state.get(ADDRESSES) or {}).get("streaks") or {}

    def is_gone(self, address: str) -> bool:
        return int((self.streaks.get(address) or {}).get("n", 0)) >= BROKEN_AFTER

    def wait_s(self, n: int) -> int:
        return min(self.mx, self.base * 2 ** min(n, 8))

    def waiting(self, address: str) -> bool:
        rec = self.streaks.get(address)
        return bool(rec) and self.now < float(rec["at"]) + self.wait_s(int(rec["n"]))

    def _event(self, change: str, address: str, rec: dict) -> None:
        self.pending.append({"event": "address_gone", "change": change, "source": self.source, "address": address,
                             "status": rec.get("status"), "since": rec.get("since")})

    def flush(self) -> None:
        """Write the pending ``address_gone`` lines. Called right after the source's state was saved, so a run that is
        stopped half way (nothing saved, the same answers asked again later) never says the same thing twice."""
        pending, self.pending = self.pending, []
        for line in pending:
            self.log.write(line)

    def is_planned(self, plan: FetchPlan) -> bool:
        return self.key(plan) in self.planned

    def next_due(self) -> float:
        """The earliest moment a waiting address's own wait ends (only meaningful while some live address waits)."""
        return min(float(rec["at"]) + self.wait_s(int(rec["n"])) for a, rec in self.streaks.items()
                   if a in self.planned and not self.is_gone(a))

    def plan(self, queue: list[FetchPlan]) -> list[FetchPlan]:
        """Take this run's planned addresses into account and return the plans to ask. The record of an address that is not
        planned goes only when the source's params changed since the record was written (it left the config); a run that plans
        none, or a part of its list (``event_sites`` once its day's budget is spent), keeps every record and ends no streak.
        A gone address is left out, and so is every one that is still waiting: no fallback, so the list may be
        empty while the source is not broken (the run then asks nothing; see ``Scheduler._run_source``)."""
        self.planned = {self.key(p) for p in queue}
        record = self.state.get(ADDRESSES)
        stored = record.get("config") if isinstance(record, dict) else None
        self.kept_planned = int(record.get("planned", 0)) if stored == self.config and isinstance(record, dict) else 0
        if stored != self.config:  # the source's params changed (or the record is from before this was kept): what is not planned left
            for address in [a for a in self.streaks if a not in self.planned]:
                rec = self.streaks.pop(address)
                if int(rec["n"]) >= BROKEN_AFTER:
                    self._event("left_config", address, rec)
        for address, rec in list(self.streaks.items()):
            if address in self.planned:
                rec["seen"] = self.now  # planned in this run: the record is live
            elif not self.is_gone(address) and not self.waiting(address) and self.now - _seen(rec) > FORGET_AFTER_S:
                del self.streaks[address]  # an address that stopped being planned (an event site's moves on) and has nothing to wait for
        ask = [p for p in queue if not self.is_gone(self.key(p)) and not self.waiting(self.key(p))]
        # only an address that still waits stands for a refusal ``main`` would have had again: a gone address is not asked and
        # answers nothing, and ``main`` would have had it refused on every run only until the source was broken
        self.held_back = any(self.waiting(self.key(p)) and not self.is_gone(self.key(p)) for p in queue)
        return ask

    def standing_status(self) -> int:
        """The status of the latest streak of an address planned in this run that is still waiting (not a gone one), or 0."""
        recs = [r for a, r in self.streaks.items() if a in self.planned and not self.is_gone(a)]
        return int(max(recs, key=lambda r: float(r["at"]))["status"]) if recs else 0

    def answer(self, plan: FetchPlan, status: int | None) -> None:
        """One answer from ``plan``'s address, in the run. Only an address the adapter planned has a record."""
        address = self.key(plan)
        if not self.is_planned(plan):
            return
        if status in BROKEN_STATUSES:
            rec = self.state.setdefault(ADDRESSES, {}).setdefault("streaks", {}).setdefault(address, {"n": 0, "since": self.now})
            rec.update(n=int(rec["n"]) + 1, status=status, at=self.now)
            if rec["n"] == BROKEN_AFTER:
                self._event("gone", address, rec)
        elif status in (200, 304):
            self.streaks.pop(address, None)

    def all_gone(self) -> bool:
        return bool(self.planned) and all(self.is_gone(a) for a in self.planned)

    def finish(self) -> None:
        """Keep the record only while some address has a streak, with how many addresses the source plans."""
        if self.streaks:
            self.state[ADDRESSES]["planned"] = max(len(self.planned), self.kept_planned)
            self.state[ADDRESSES]["config"] = self.config
        else:
            self.state.pop(ADDRESSES, None)


def gone_addresses(state: dict) -> tuple[int, list[dict]]:
    """``(planned, gone)`` read from a source's state: how many addresses it planned in its last run, and the gone ones
    (``address``, ``status``, ``since``), oldest first. Used by status, health, the page and ``sources review --clear``."""
    streaks, planned, _, _ = read_records(state)
    gone = [{"address": a, "status": r["status"], "since": r["since"]} for a, r in streaks.items() if r["n"] >= BROKEN_AFTER]
    return planned, sorted(gone, key=lambda g: (g["since"] or 0, g["address"]))


MAX_GONE_LISTED = 3


def dropped_text(state: dict, now: float) -> str | None:
    """The line ``status`` prints for the coming events whose site is no longer asked, or None. ``health`` stays as it is while
    the source's other sites answer (24 Dec 2026: one dead event site is no alarm)."""
    found = state.get(DROPPED_EVENTS)
    coming = [d for d in found.values() if d["start"] >= now] if isinstance(found, dict) else []
    if not coming:
        return None
    coming.sort(key=lambda d: d["start"])
    named = ", ".join(f"{d['host']} ({d['code'] or 'no code'})" for d in coming[:MAX_GONE_LISTED])
    more = f" and {len(coming) - MAX_GONE_LISTED} more" if len(coming) > MAX_GONE_LISTED else ""
    return f"{len(coming)} coming event{'' if len(coming) == 1 else 's'} no longer asked: {named}{more}"


def gone_text(state: dict) -> str | None:
    """The one line that says which addresses of a source are gone, or None: ``1 of 24 addresses gone: host/path, 404 since
    3 Dec`` (at most ``MAX_GONE_LISTED`` named). Shown by ``status``, the page and ``health``, always this text."""
    planned, gone = gone_addresses(state)
    if not gone:
        return None

    def one_(g: dict) -> str:
        shown = str(g["address"]).split("://", 1)[-1]
        since = time.gmtime(g["since"]) if g["since"] else None
        return f"{shown}, {g['status']}" + (f" since {since.tm_mday} {time.strftime('%b', since)}" if since else "")

    named = "; ".join(one_(g) for g in gone[:MAX_GONE_LISTED])
    more = f"; and {len(gone) - MAX_GONE_LISTED} more" if len(gone) > MAX_GONE_LISTED else ""
    of = f" of {planned}" if planned >= len(gone) else ""
    return f"{len(gone)}{of} address{'' if len(gone) == 1 and not of else 'es'} gone: {named}{more}"


def note_followups(state: dict, report: RunReport, now: float, *, integrity: bool = False) -> None:
    """The source's streak of runs with a refused follow-up link (401/403/404/410 from a link found in a page, which no
    adapter planned): a run with at least one adds one, a run with a good answer and no error ends it (``main``'s own reset
    rule), any other run (refused as a whole, nothing asked, or failing some other way) neither adds nor ends it. Kept in
    ``state["followups"]`` as ``{"n", "status", "since", "at"}``."""
    if report.followup_refusals:
        rec = dict(read_records(state)[2] or {"n": 0, "since": now})
        rec.update(n=rec["n"] + 1, status=report.followup_status, at=now)
        state[FOLLOWUPS] = rec
    elif report.changed + report.unchanged > 0 and not report.errors and not integrity:
        state.pop(FOLLOWUPS, None)


def note_no_answer(state: dict, report: RunReport, now: float, *, others_answer: bool = False) -> None:
    """The source's streak of runs that asked and got nothing usable (errors, refusals, answers we could not read), kept in
    ``state["no_answer"]`` as ``{"n", "since", "last"}`` (``last`` is a code) so ``health`` can say so. One good answer ends
    it: ``fail_count`` also counts a run where one of many addresses failed, and that source still brings something in.
    ``others_answer``: the adapter knows that this run says nothing against the source (``still_answers`` of ``event_sites``)."""
    if report.good or others_answer:
        state.pop(NO_ANSWER, None)
    elif report.errors or report.refused:
        rec = no_answer(state) or {"n": 0, "since": now}
        state[NO_ANSWER] = {"n": rec["n"] + 1, "since": rec["since"], "last": report.last_bad}


def no_answer(state) -> dict | None:
    """The streak ``note_no_answer`` keeps (``n``, ``since``, ``last``), or None (also for a record that makes no sense)."""
    rec = state.get(NO_ANSWER) if isinstance(state, dict) else None
    if not isinstance(rec, dict) or type(rec.get("n")) is not int or type(rec.get("since")) not in (int, float) or rec["n"] < 1:
        return None
    return rec


def note_other_run(state: dict, fail_count: int, other: bool) -> None:
    """How many of the runs in the source's current streak of failed runs (``fail_count``) had a failure that is not a
    401/403/404/410 (a network error, another status, a finding), kept in ``state["other_failed_runs"]`` while the streak
    lasts, so that the floor can say whether the streak was all refusals."""
    if fail_count <= 0:
        state.pop(OTHER_RUNS, None)
    elif other:
        state[OTHER_RUNS] = min(int(state.get(OTHER_RUNS) or 0) + 1, fail_count)


def note_floor(state: dict, status: int, fail: int, now: float) -> None:
    """The floor (the old rule, kept under the per-address rules): the source is broken. Kept in ``state["floor"]`` as
    ``{"n", "status", "since", "at"}`` (plus ``"other"``, how many of those runs had a failure that is no refusal) so that
    ``health`` can say why; ``sources review --clear`` forgets it."""
    other = state.pop(OTHER_RUNS, None)
    state[FLOOR] = {"n": fail, "status": status, "since": now, "at": now,
                    **({"other": min(other, fail)} if isinstance(other, int) and not isinstance(other, bool) and other > 0 else {})}


def floor_text(state) -> str | None:
    """When the floor made the source broken, else None: ``5 consecutive 401/403/404/410 responses`` if no run of the streak
    had another failure, else ``5 failed runs in a row, 4 with errors other than 401/403/404/410 (the latest refusal 403)``."""
    rec = state.get(FLOOR) if isinstance(state, dict) else None
    if not _good_streak(rec):
        return None
    other = rec.get("other")
    if not (isinstance(other, int) and not isinstance(other, bool)) or other <= 0:
        return f"{rec['n']} consecutive 401/403/404/410 responses"
    return f"{rec['n']} failed runs in a row, {other} with errors other than 401/403/404/410 (the latest refusal {rec['status']})"


def followups_text(state: dict) -> str | None:
    """``follow-up pages refused: 403 on 5 runs in a row`` once the streak has reached ``BROKEN_AFTER``, else None: the
    reason a source is ``broken`` for it, shown by ``status``, the page and ``health`` like the gone line."""
    rec = followups(state)
    return f"follow-up pages refused: {rec['status']} on {rec['n']} runs in a row" if rec and rec["n"] >= BROKEN_AFTER else None


def followups(state) -> dict | None:
    """The source's streak of runs with a refused follow-up link (``n``, ``status``, ``since``, ``at``), or None."""
    return read_records(state)[2]


# The dead-daemon guardrail (Alex, 19 Dec 2026): under systemd (deploy/linux/install.sh: WatchdogSec=600) the daemon pings
# the watchdog after every tick that is not a lost cycle. This many lost ticks in a row, or a daemon that hangs and beats
# nothing, and systemd kills it (SIGABRT; PYTHONFAULTHANDLER prints each thread's stack) and Restart=on-failure starts it.
WATCHDOG_LOST_TICKS = 20
# What a crawl writes about its source in ``sources``; a replay puts each of them back.
CRAWL_COLUMNS = ("interval_s", "next_due_at", "last_run_at", "last_change_at", "fail_count", "reputation", "health", "health_reason",
                 "state")

# Due and not worked, but not the daemon's fault, so a restart would not help: the machine is offline, or another
# process holds the crawl (a manual `run`), or the disk is full. ``uptime`` counts the last two as lost; the watchdog
# does not. After another storage error (``store_error``) it does: a new process opens the database anew.
WATCHDOG_EXCUSED = frozenset({"offline", "crawl_busy", "disk_full"})


STORE_WAIT_S = 300.0       # after a crawl that this computer could not store: 5 minutes, then twice as long each time,
STORE_WAIT_MAX_S = 3600.0  # up to an hour. What a page answered is lost each time, so each try downloads it whole again


def storage_code(e: Exception) -> str:
    """``disk_full`` for a database or a file that can't grow (no space, a quota), else ``store_error``."""
    full = (getattr(e, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_FULL if isinstance(e, sqlite3.Error)
            else getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT))
    return "disk_full" if full else "store_error"


def feeds_watchdog(*, due: bool, worked: bool, why: str) -> bool:
    """Whether a tick pings the watchdog: it worked, or it did not fail and nothing was due, or what stopped it is in
    ``WATCHDOG_EXCUSED``. A tick that failed before it knew what was due counts as lost here, though ``uptime`` skips it."""
    if worked:
        return True
    if why.startswith("tick_error"):
        return False
    return not due or why in WATCHDOG_EXCUSED


def watchdog_usec(tick: float) -> int:
    return int(round(WATCHDOG_LOST_TICKS * tick * 1_000_000))


def watchdog_retune(tick: float) -> str | None:
    """Under a watchdog whose wait is not ``WATCHDOG_LOST_TICKS`` ticks (``scheduler.tick_s`` changed from 30), ask
    systemd for that wait and return the message sent; else None. Outside a watchdog nothing is sent."""
    have = os.environ.get("WATCHDOG_USEC", "")
    want = watchdog_usec(tick)
    if not have.isdigit() or int(have) == want:
        return None
    msg = f"WATCHDOG_USEC={want}"
    sdnotify.notify(msg)
    return msg


CRAWL_LOCK = "crawl.lock"  # in the data folder: one crawl at a time, whichever process starts it
CRAWL_RENEW_S = 60.0       # a crawl can outlast lockfile.STALE_S, so its lock is touched this often
FIRST_CRAWL_BEAT = 0.4     # a crawl's first beat comes this share of a tick after the tick's sleep (see first_crawl_beat_wait)


class CrawlBusy(Exception):
    """Another process on this data folder is crawling: it holds ``crawl.lock``. The argument is the lock's path."""

    def __init__(self, path: str):
        super().__init__(path)
        try:  # read now: the holder may let go before anyone asks
            self._holder = Path(path).read_text(encoding="utf-8", errors="replace")[:64].strip()
        except OSError:
            self._holder = ""

    def holder(self) -> str:
        """What the lock file said about its holder ("pid 1234"), or "" when it couldn't be read."""
        return self._holder


class Scheduler:
    def __init__(self, conn: sqlite3.Connection, policy: Policy, cfg: Config, home: Path, fetcher: Fetcher,
                 ingestor: Ingestor, now: Callable[[], float] = time.time, rng: random.Random | None = None,
                 reachable: Callable[[str], bool] = reachable):
        self.conn = conn
        self.policy = policy
        self.cfg = cfg
        self.home = home
        self.fetcher = fetcher
        fetcher.long_chain_is_a_failure = True  # a crawl asks again later; `order try` and the explorer are not scheduled
        self.ingestor = ingestor
        self._inbox = None  # the explorer hand-off's reader, made at the first tick (read_explorer_inbox)
        self.now = now
        self.rng = rng or random.Random()  # noqa: S311 — scheduling jitter / resampling, not security
        self.reachable = reachable
        self.offline_since: float | None = None
        self.replayed: dict[str, dict | None] | None = None  # `run --replay`: each page's row of fetch_state before it
        self.jitter = float(cfg.get("scheduler", "jitter", default=0.10))
        self.max_concurrent = int(cfg.get("scheduler", "max_concurrent_sources", default=4))
        self.adapters: dict[str, Adapter] = {}
        self.readers = {n: reader_version(n) for n in all_adapters()}  # taken now: the code this process loaded
        self.after_tick = None  # optional callable run after each successful tick (digests, sinks)
        self.machine = clockwatch.machine
        self.ended: str | None = None  # "person": nobody misses this daemon when it is gone (the demo's)
        self.watch_clock = True  # the demo's daemon turns it off: its data is invented
        self.before_suggest = None  # optional coroutine function awaited just before after_tick (new items' embeddings)
        self.crawl_busy = False  # the last tick found another process crawling (said once per wait in policy.jsonl)
        self._store_failed: tuple[int, str, float] | None = None  # (crawls in a row not stored, storage_code, when)
        self._unadmitted: set[str] = set()  # sources already named in policy.jsonl as lacking an admission record
        self._unusable: set[str] = set()  # sources already said to be impossible to set up
        self._unreadable: set[str] = set()  # sources already said to have a row that can't be read
        self._config_stamp = self._stamp()

    def _reader(self, adapter: Adapter, src: SourceConfig) -> str:
        """What reads this source's answers: the code's version and, for an adapter that names them (``read_params``), the source's
        parameters that decide what is made of an answer. Either one changed, and an unchanged answer is read again once."""
        code = self.readers.get(adapter.spec.name, "")
        given = {k: src.params[k] for k in getattr(adapter, "read_params", ()) if src.params.get(k) is not None}
        if not given:
            return code
        return f"{code}+{hashlib.sha256(json.dumps(given, sort_keys=True, default=str).encode()).hexdigest()[:8]}"

    def _mark_read(self, plan: FetchPlan, name: str, adapter: Adapter, src: SourceConfig) -> None:
        row = one(self.conn, "SELECT read_by FROM fetch_state WHERE key=?", (plan.key,))
        if row is None:
            return
        marks = read_marks(row["read_by"]) or {}
        marks[name] = self._reader(adapter, src)
        self.conn.execute("UPDATE fetch_state SET read_by=? WHERE key=?", (json.dumps(marks, sort_keys=True), plan.key))

    def adapter(self, name: str) -> Adapter:
        if name not in self.adapters:
            self.adapters[name] = get_adapter(name)
        return self.adapters[name]

    # -- registry sync --------------------------------------------------------------------------
    def _stamp(self) -> tuple | None:
        """config.yaml's (mtime, size), plus boards.yaml's when it exists: a board added with `sources boards --watch`
        while the daemon runs is followed like a config edit."""
        try:
            st = self.cfg.path.stat() if self.cfg.path else None
        except OSError:
            return None
        if not st:
            return None
        try:
            b = (self.home / OVERLAY).stat()
            boards = (b.st_mtime_ns, b.st_size)
        except OSError:
            boards = None
        return (st.st_mtime_ns, st.st_size, boards)

    def reload_sources(self) -> bool:
        """Follow edits to config.yaml made while the daemon runs (`sources enable/disable`, `sources add`, a hand
        edit), which it used to undo on its next tick. Only the sources are reloaded; a change to any other setting is
        logged as needing a restart. A file that no longer loads keeps the running sources and is logged too."""
        stamp = self._stamp()
        if stamp is None or stamp == self._config_stamp:
            return False
        self._config_stamp = stamp
        try:
            new = load_config(self.home, path=self.cfg.path, policy=self.policy)
        except ConfigError as e:
            self.ingestor.policy_log.write({"event": "config_reload_failed", "detail": str(e)[:200]})
            return False
        changed = sorted(n for n in set(new.sources) | set(self.cfg.sources) if new.sources.get(n) != self.cfg.sources.get(n))
        restart = sorted(k for k in set(new.data) | set(self.cfg.data) if k != "sources" and new.data.get(k) != self.cfg.data.get(k))
        self.cfg.sources = new.sources
        self.cfg.watched = new.watched
        self.cfg.data["sources"] = new.data.get("sources") or {}
        self.ingestor.policy_log.write({"event": "config_reloaded", "sources": changed,
                                        **({"restart_needed_for": restart} if restart else {})})
        return True

    # -- profiles.yaml, followed the way config.yaml's sources are -------------------------------------------
    def watch_profiles(self, profiles: dict, on_change: Callable[[], object] | None = None) -> None:
        """Hand the daemon the profiles dict the rest of the process reads (the suggester's), so ``reload_profiles`` can
        put new profiles in it. ``on_change`` runs after each reload (the suggester rebuilds what it derived from them)."""
        from .profiles import ProfileError, profiles_path
        self.profiles, self._profiles_on_change = profiles, on_change
        try:
            path = profiles_path(self.home)
        except ProfileError:
            path = None
        self._profiles_seen = self._profiles_stamp(path)

    @staticmethod
    def _profiles_stamp(path: Path | None) -> tuple | None:
        try:
            st = path.stat() if path else None
            if st is None:
                return None
            import hashlib
            return (str(path), st.st_mtime_ns, st.st_size, hashlib.sha256(path.read_bytes()).hexdigest())
        except OSError:
            return None

    def reload_profiles(self) -> bool:
        """Follow edits to profiles.yaml made while the daemon runs (the page's prompt editor, a hand edit). When the file's
        modification time or size moved and its SHA-256 differs, it is loaded again and its profiles replace the old ones in
        place, logged as ``profiles_reloaded``. A file that no longer loads, or is gone, keeps the old profiles in use and is
        logged as ``profiles_reload_failed`` (the first line of the loader's message only). Nothing happens until
        ``watch_profiles`` was called."""
        profiles = getattr(self, "profiles", None)
        if profiles is None:
            return False
        from .profiles import ProfileError, load_profiles, profiles_path
        try:
            path = profiles_path(self.home)
        except ProfileError:  # the file NINSHUBUR_PROFILES names is gone while the daemon runs: the old profiles stay
            path = None
        seen = self._profiles_seen
        if path is not None and seen is not None and seen[0] == str(path):
            try:
                st = path.stat()
            except OSError:
                st = None
            if st is not None and (st.st_mtime_ns, st.st_size) == seen[1:3]:
                return False
        stamp = self._profiles_stamp(path)
        if stamp == seen or (stamp and seen and stamp[0] == seen[0] and stamp[3] == seen[3]):
            self._profiles_seen = stamp  # touched, not changed
            return False
        self._profiles_seen = stamp
        if stamp is None:
            self.ingestor.policy_log.write({"event": "profiles_reload_failed", "detail": "no profiles.yaml any more; the old profiles stay in use"})
            return False
        try:
            new = load_profiles(path=path)
        except ProfileError as e:
            first = (str(e).splitlines() or [""])[0]
            self.ingestor.policy_log.write({"event": "profiles_reload_failed", "detail": first[:200]})
            return False
        changed = sorted(n for n in set(new) | set(profiles) if new.get(n) != profiles.get(n))
        profiles.clear()
        profiles.update(new)
        if self._profiles_on_change is not None:
            self._profiles_on_change()
        self.ingestor.policy_log.write({"event": "profiles_reloaded", "profiles": changed})
        return True

    def sync_sources(self) -> list[str]:
        names = []
        bad = unreadable_sources(self.conn)
        for name, column in bad.items():
            if name not in self._unreadable:  # once, not once per tick
                self.ingestor.policy_log.write({"event": "source_row_unreadable", "source": name,
                                                "detail": unreadable_text(name, column)})
        self._unreadable = set(bad)
        for src in self.cfg.sources.values():
            if src.name in bad or not self._usable(src):
                continue
            self.ingestor.ensure_source(src, self.adapter(src.adapter).spec)
            names.append(src.name)
        for row in rows(self.conn, "SELECT name, adapter, health FROM sources"):
            if row["adapter"] == "explorer":  # the explorer's inbox source: never fetched, not in config by design
                continue
            if row["name"] not in self.cfg.sources and row["name"] not in bad:
                self.ingestor.set_enabled(row["name"], False, "removed from config")
                if row["health"] == "ok":  # a suspicion, a quarantine or a lapsed review stays on record
                    self.ingestor.set_health(row["name"], "disabled", "removed from config")
        return names

    def _usable(self, src: SourceConfig) -> bool:
        """False for a source no run can start for. Said once in policy.jsonl, then quiet until it is put right."""
        found = unusable_setting(src)
        if found is None:
            self._unusable.discard(src.name)
        elif src.name not in self._unusable:
            self._unusable.add(src.name)
            self.ingestor.policy_log.write({"event": "source_unusable", "source": src.name, "setting": found[0], "detail": found[1]})
        return found is None

    def due(self, now: float | None = None, force: bool = False, admitted_only: bool = False) -> list[dict]:
        """Enabled, fetchable sources whose next run is due (every one with ``force``). ``admitted_only`` (the daemon) also
        leaves out a source with no current admission record: it would only be refused, every tick, after taking the
        crawl lock and asking whether the network is up. ``run`` keeps it, so its report names the source and the fix."""
        now = self.now() if now is None else now
        out = []
        for row in rows(self.conn, "SELECT * FROM sources WHERE enabled=1 AND health IN ('ok','suspect') "  # noqa: S608
                                   f"AND name NOT IN ({UNREADABLE_SOURCES}) ORDER BY next_due_at"):
            src = self.cfg.sources.get(row["name"])
            if src is None or not self._usable(src):
                continue
            due_at = src.review_due_at()
            if due_at is not None and due_at <= now:
                if due_at <= self.ingestor.age_now():  # else not asked, and not stopped either: the clock may be wrong
                    self.ingestor.review_lapsed(row["name"])
                continue
            if self.adapter(src.adapter).spec.on_demand:   # asked by a command (gold build), never by a run
                continue
            if admitted_only and self.admission_refusal(src) is not None:  # said once in policy.jsonl, then quiet
                continue
            if force or row["next_due_at"] <= now or self._booked_by_a_clock_ahead(row, now):
                out.append(row)
        return out

    def _booked_by_a_clock_ahead(self, row: dict, now: float) -> bool:
        """True, once, for a source that a run under a clock far ahead booked further off than its own intervals reach:
        it is due now. Only an ordinary booking after a good run is pulled back. With anything that may be a wait a site
        asked for (a failed run, an address with a streak, refused follow-up links) the booking stays: how much of that
        wait has passed can't be known. A Retry-After is kept by the fetcher whatever the booking says."""
        longest = max(int(row["interval_s"] or 0), int(row["max_interval_s"] or 0)) * (1 + self.jitter)
        ran = row["last_run_at"]  # more than a day in the future: the proof that the clock that booked was ahead of this one
        if not (ran and ran > now + CLOCK_AHEAD_S and row["next_due_at"] - now > longest and not int(row["fail_count"])):
            return False
        streaks, _, followups_rec, _ = read_records(uj(row["state"]))
        if streaks or followups_rec:
            return False
        self.conn.execute("UPDATE sources SET next_due_at=?, last_run_at=NULL WHERE name=?", (now, row["name"]))
        row["next_due_at"], row["last_run_at"] = now, None
        self.ingestor.policy_log.write({"event": "clock_was_ahead", "source": row["name"],
                                        "detail": "its last run is dated in the future; due now"})
        return True

    def admission_refusal(self, src: SourceConfig) -> str | None:
        """Why ``src`` may not be fetched for want of a current admission record, or None. The one gate every
        configured-source fetch of the scheduler (daemon, ``run``, ``lookup``) goes through; the first refusal of a source
        is written to policy.jsonl, then it stays quiet until the source has been admitted again. A replay run is let
        through: its fetcher (marked ``offline`` by ``use_replay``) serves local files and opens no connection."""
        if getattr(self.fetcher, "offline", False):  # a replay (use_replay): fixtures only, nothing leaves the machine
            return None
        if admission.current(self.conn, src) is not None:
            self._unadmitted.discard(src.name)
            return None
        why = admission.refusal(src.name)
        if src.name not in self._unadmitted:
            self._unadmitted.add(src.name)
            self.ingestor.policy_log.write({"event": "source_not_admitted", "source": src.name, "detail": why})
        return why

    # -- one source -----------------------------------------------------------------------------
    async def run_source(self, name: str, *, force: bool = False, boosted: bool = False) -> RunReport:
        token = current_source.set(name)
        try:
            try:
                report = await self._run_source(name, force=force, boosted=boosted)
            except (sqlite3.Error, OSError):  # the database or this computer (a full disk), not this source: the tick
                raise                         # reports it and the next one tries again
            except Exception as e:  # noqa: BLE001 - a wrong setting, or a bug of ours: this source backs off, the others go on
                report = self._source_failed(name, e)
        finally:
            current_source.reset(token)
        if HUB.on:
            HUB.emit("done", source=name, verdict="stopped" if report.stopped
                     else "refused" if report.unadmitted or report.note.startswith("not fetchable") else "ok",
                     reason=report.note or None, fetched=report.fetched, changed=report.changed,
                     unchanged=report.unchanged, refused=report.refused, errors=report.errors, stored=report.stored,
                     held=report.held, dropped=report.dropped, health=report.health, next_due_at=report.next_due_at or None)
        return report

    def _source_failed(self, name: str, e: Exception) -> RunReport:
        """A run that raised counts as a failed run of its source. The error's own text can quote a setting or a page, so
        it is not kept: its type, where it was raised, and the setting's name."""
        src = self.cfg.sources[name]
        adapter = self.adapter(src.adapter)
        state = uj(self.ingestor.ensure_source(src, adapter.spec)["state"])
        now = self.now()
        try:
            events = {"events": self.events_for(adapter.spec)} if "events" in adapter.spec.needs else {}
            setting = wrong_setting(adapter, src, {**state, **events}, now)
        except sqlite3.Error:
            raise
        except Exception:  # noqa: BLE001 - naming the setting is a help, never a second way to fail
            setting = None
        state[FAILED] = {"setting": setting, "error": type(e).__name__, "where": raised_at(e), "at": now}
        self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), name))
        self.ingestor.policy_log.write({"event": "source_failed", "source": name, "setting": setting,
                                        "error": type(e).__name__, "where": raised_at(e)})
        report = RunReport(source=name, errors=1, note=failed_text(name, state))
        self._reschedule(src, adapter.spec, report)
        row = self.ingestor.source(name)
        report.health, report.next_due_at = row["health"], float(row["next_due_at"])
        return report

    async def _run_source(self, name: str, *, force: bool = False, boosted: bool = False) -> RunReport:
        src = self.cfg.sources[name]
        adapter = self.adapter(src.adapter)
        spec = adapter.spec
        # The crawl read the config at its start, and has applied it to the rows: paused now means paused since then.
        if (row := self.ingestor.source(name)) is not None and not row["enabled"]:
            return RunReport(source=name, health=row["health"], note="not fetchable: paused")
        row = self.ingestor.ensure_source(src, spec)
        report = RunReport(source=name, health=row["health"])
        now = self.now()
        if spec.on_demand:   # `run --source NAME` too: a page source plans one admission probe page, not a crawl
            report.note = f"not fetchable: {spec.name} pages are asked for by a command (`ninshubur gold build`), not by a run"
            return report
        if row["health"] not in ("ok", "suspect"):
            report.note = f"not fetchable: health={row['health']}"
            if row["health"] == "quarantined":
                report.note += (f"; `ninshubur sources review {name}` shows why, and "
                                f"`ninshubur sources review {name} --clear` releases it")
            return report
        if (why := self.admission_refusal(src)) is not None:
            report.note, report.unadmitted, report.next_due_at = why, True, float(row["next_due_at"])
            return report
        state = uj(row["state"])
        extra_hosts: set[str] = set()
        if "events" in spec.needs:
            # an event on a denied host takes no place in the run: it is refused, which says nothing about its site
            state["events"] = [ev for ev in self.events_for(spec) if not self.policy.host_denied(host_of(ev["url"]))]
        if spec.dynamic_hosts:
            extra_hosts = {host_of(ev["url"]) for ev in state.get("events", []) if ev.get("url")}
        extra_hosts |= source_hosts(adapter, src)  # hosts the person wrote into this source's params (feed): the same one gate
        queue: list[FetchPlan] = list(adapter.plan(src, state, now))
        events = state.pop("events", [])  # not persisted
        self.ingestor.drop_cut_addresses(name, src.params, [p.key for p in queue])
        state.pop(FAILED, None)  # planned again: what failed before is gone (a failure later in this run says so anew)
        problems = getattr(adapter, "plan_problems", lambda s: [])(src)
        if problems:
            report.note = "; ".join(problems)[:300]
        if not queue:
            report.note = report.note or "adapter produced no plans (check params)"
        addrs = Addresses(state, base=int(row["base_interval_s"]), mx=int(row["max_interval_s"]), now=now,
                          policy_log=self.ingestor.policy_log, source=name,
                          params=src.params)
        queue = addrs.plan(queue)  # a gone address, or one still waiting out its own wait, is not asked this run
        if addrs.all_gone():  # nothing left to ask: the source is broken (a held-over state, or every address went at once)
            self.ingestor.set_health(name, "broken", f"all {len(addrs.planned)} addresses answered 401/403/404/410 {BROKEN_AFTER} times in a row")
            self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), name))
            addrs.flush()
            report.health, report.note = "broken", "every address is gone"
            return report
        if addrs.planned and not queue:  # every live address is waiting: ask none, no failure, due when the first wait ends
            due_at = addrs.next_due()
            self.conn.execute("UPDATE sources SET next_due_at=?, updated_at=? WHERE name=?", (due_at, now, name))
            addrs.finish()
            self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), name))
            addrs.flush()
            report.note, report.next_due_at = "every address is waiting out its own wait", due_at
            return report
        integrity = await self._crawl(src, adapter, spec, state, queue, extra_hosts, report, boosted, now, addrs=addrs)
        if report.stopped:  # no backoff, due again after the resume; only how the requests that did go out went is kept
            if "answers" in state:  # or an old label is called the newest after a newer one failed
                kept = {**uj(self.ingestor.source(name)["state"]), "answers": state["answers"]}
                self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(kept), name))
            report.note = "all fetching is stopped"
            return report
        note_followups(state, report, now, integrity=integrity)
        still_answers = getattr(adapter, "still_answers", None)
        others_answer = bool(still_answers) and still_answers(src, state, events, now, asked=bool(queue))
        note_no_answer(state, report, now, others_answer=others_answer)
        if still_answers and not queue and not others_answer and no_answer(state) is None and (rec := adapter.given_up(state, events, now)):
            state[NO_ANSWER] = rec
        self._reschedule(src, spec, report)
        self._wait_for_addresses(name, addrs)
        note_other_run(state, int(self.ingestor.source(name)["fail_count"]), report.errors > report.own_refusals + report.followup_refusals)
        if addrs.all_gone():  # broken follows from the streaks alone: every address the source plans is gone
            self.ingestor.set_health(name, "broken", f"all {len(addrs.planned)} addresses answered 401/403/404/410 {BROKEN_AFTER} times in a row")
        elif (text := followups_text(state)):  # as on main: five runs in a row with a refused follow-up link
            self.ingestor.set_health(name, "broken", text)
        elif self._floor_reached(name, report, addrs):
            fail = int(self.ingestor.source(name)["fail_count"])
            note_floor(state, report.refused_status or addrs.standing_status(), fail, now)
            self.ingestor.set_health(name, "broken", floor_text(state))
        addrs.finish()
        if UNREAD_FEEDS in state:  # a feed that left the config is not reported any more
            state[UNREAD_FEEDS] = {a: r for a, r in state[UNREAD_FEEDS].items() if a in addrs.planned}
            if not state[UNREAD_FEEDS]:
                del state[UNREAD_FEEDS]
        if hasattr(adapter, "dropped_events"):
            known = state.get(DROPPED_EVENTS) or {}
            state[DROPPED_EVENTS] = adapter.dropped_events(state, events, now)
            for uid, d in state[DROPPED_EVENTS].items():
                if uid not in known:
                    self.ingestor.policy_log.write({"event": "event_dropped", "source": name, "uid": uid, "host": d["host"], "code": d["code"]})
            if not state[DROPPED_EVENTS]:
                del state[DROPPED_EVENTS]
            elif not addrs.planned and not problems:
                report.note = "nothing to ask: every event was read lately, is over or is no longer asked"
        self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), name))
        addrs.flush()
        cur = self.ingestor.source(name)
        report.health = cur["health"] if cur else "ok"
        report.next_due_at = float(cur["next_due_at"]) if cur else 0.0
        return report

    def _wait_for_addresses(self, name: str, addrs: Addresses) -> None:
        """When every live address the source plans now has a streak, nothing can be asked before the earliest of their own
        waits ends, so the source is not due before then: jitter on the source's interval must not bring a run that asks
        nothing (it would count as a run, and ``main`` counts every run it asks). Never moves a due time earlier."""
        live = [a for a in addrs.planned if not addrs.is_gone(a)]
        if live and all(a in addrs.streaks for a in live):
            self.conn.execute("UPDATE sources SET next_due_at=MAX(next_due_at, ?) WHERE name=?", (addrs.next_due(), name))

    def _floor_reached(self, name: str, report: RunReport, addrs: Addresses) -> bool:
        """``main``'s rule, kept as a floor under the per-address and follow-up rules: ``fail_count`` of ``BROKEN_AFTER`` or
        more, in a run that had any 401/403/404/410. An address still waiting out its own wait, or gone, is not asked, but
        its standing refusal counts as this run's: ``main`` would have asked it and had it refused again. These rules can
        only make a source broken sooner, never later."""
        row = self.ingestor.source(name)
        return bool(row) and self._refused(report, addrs) and int(row["fail_count"]) >= BROKEN_AFTER

    @staticmethod
    def _refused(report: RunReport, addrs: Addresses) -> bool:
        """The run had a refusal ``main`` would have counted: an answer 401/403/404/410 from a planned address or a follow-up
        link, or an address that still waits (``main`` would have asked it and been refused again). A gone one is not one."""
        return report.own_refusals + report.followup_refusals > 0 or addrs.held_back

    async def _crawl(self, src: SourceConfig, adapter, spec, state: dict, queue: list[FetchPlan], extra_hosts: set[str],
                     report: RunReport, boosted: bool, now: float, *, dry_run: bool = False, collect: list | None = None,
                     addrs: Addresses | None = None) -> bool:
        """Fetch a queue of plans with follow-ups (<= MAX_FOLLOWUP_ROUNDS), under every policy gate.
        ``dry_run`` parses but never ingests; parsed results go to ``collect``. ``addrs`` (a source's own run, not a lookup)
        takes each address's answer into its streaks. Returns whether an integrity finding ended the crawl."""
        name = src.name
        resting = getattr(adapter, "resting", None) if addrs is not None else None
        integrity = False
        seen_keys = {p.key for p in queue}
        followed: dict[str, int] = {}  # derived links let through, per page they were found on
        for round_no in range(MAX_FOLLOWUP_ROUNDS + 1):
            nxt: list[FetchPlan] = []
            for at, plan in enumerate(queue):
                row = self.ingestor.source(name)
                health = row["health"] if row else "ok"
                if plan.derived_from:
                    if resting and resting(state, plan, now):  # it failed run after run: left alone for a while
                        continue
                    r = self.policy.allow_derived_link(plan.url, base_url=plan.derived_from, adapter=spec.name, anchor_text=plan.anchor_text,
                                                       already=followed.get(plan.derived_from, 0))
                    if r:
                        self.fetcher.refuse(plan, name, r)
                        report.refused += 1
                        continue
                    followed[plan.derived_from] = followed.get(plan.derived_from, 0) + 1
                seen = one(self.conn, "SELECT * FROM fetch_state WHERE key=?", (plan.key,))
                if self.replayed is not None:
                    self.replayed.setdefault(plan.key, seen)
                marks = read_marks(seen["read_by"]) if seen is not None else None
                unread = seen is not None and (marks.get(name) if marks is not None else seen["read_by"]) != self._reader(adapter, src)
                f = await self.fetcher.fetch(plan, src, spec, health=health, boosted=boosted, review_due_at=src.review_due_at(),
                                             extra_hosts=extra_hosts, unconditional=unread)  # a 304 would bring nothing to read
                if f.error == STOPPED or (f.error and self.fetcher.stopped):
                    report.stopped = True
                    return integrity
                report.fetched += 1
                codes = tuple(x.code for x in f.findings)
                if f.error and f.error.startswith("refused:"):
                    report.refused += 1
                    if f.error in ("refused:retry_after", "refused:waits_unreadable"):  # nothing was asked: the page has not failed
                        report.held_off += 1
                    else:
                        self._bad(adapter, state, plan, report, codes=(f.error,), now=now)
                    continue
                own = addrs is not None and addrs.is_planned(plan)
                shown = (plan.log_url or plan.url)[:200]
                if addrs is not None and not f.error and not f.findings:  # a 200 with a finding is not a good answer (G43, A)
                    addrs.answer(plan, f.status)
                address = Addresses.key(plan)
                if spec.name == "feed" and f.findings and {x.code for x in f.findings} <= ONE_FEED_CODES:
                    code = f.findings[0].code
                    report.errors += 1
                    report.own_flagged += 1
                    report.failed.append(("flagged", f"{shown_feed(address)} not read ({code}), only that feed"))
                    known = state.get(UNREAD_FEEDS, {}).get(address)
                    if not dry_run and (not known or known.get("code") != code):  # one line, not one a run
                        self.ingestor.flag_address(src, f)
                        state.setdefault(UNREAD_FEEDS, {})[address] = {"code": code, "since": now}
                    self._bad(adapter, state, plan, report, codes=codes, now=now)
                    continue
                if any(x.severity == "integrity" for x in f.findings):
                    if spec.dynamic_hosts:
                        report.errors += 1
                        report.failed.append(("event", f"an answer that failed a safety check ({', '.join(codes)}) from {shown}"))
                        self.ingestor.policy_log.write({"event": "event_flagged", "source": name, "url": plan.log_url or plan.url,
                                                        "codes": list(codes), "detail": [x.detail for x in f.findings][:3]})
                        for x in f.findings:
                            if x.code == "off_host_redirect" and x.detail and "." in x.detail and not self.policy.host_denied(x.detail):
                                self.conn.execute(
                                    """INSERT INTO candidates(host, example_url, found_in_source, reason, count, first_seen, last_seen)
                                       VALUES (?,?,?,?,1,?,?) ON CONFLICT(host, found_in_source) DO UPDATE SET count=count+1, last_seen=excluded.last_seen""",
                                    (x.detail.lower(), plan.url, name, "event site moved to another host", now, now))
                        if not dry_run:
                            report.ingests.append(self.ingestor.ingest(src, spec, _flagged(f), f))
                        self._bad(adapter, state, plan, report, codes=codes, now=now)
                        continue
                    if not dry_run:
                        report.ingests.append(self.ingestor.integrity_event(src, f))
                    integrity = True
                    for i, left in enumerate(queue[at:]):  # the adapter hears of this one and of those no longer asked
                        self._note(adapter, state, left, ok=False, codes=("not_asked" if i else "quarantined",), now=now)
                    break
                if f.findings:
                    report.errors += 1
                    report.failed.append(("flagged", f"an answer that failed a check ({', '.join(codes)}) from {shown}"))
                    if not dry_run:
                        report.ingests.append(self.ingestor.ingest(src, spec, _flagged(f), f))
                    self._bad(adapter, state, plan, report, codes=codes, now=now)
                    continue
                if f.error or f.status is None:
                    report.errors += 1
                    report.failed.append(("event" if spec.dynamic_hosts else "later",
                                          f"no answer from {shown} ({f.error or 'no status'})"))
                    self._bad(adapter, state, plan, report, codes=(f.error or "no_status",), now=now)
                    continue
                if f.status in (200, 304):
                    state.get(UNREAD_FEEDS, {}).pop(address, None)
                if f.status == 304 or (f.status == 200 and not f.changed and not dry_run and not unread):
                    if seen is not None and marks is None and not unread and not dry_run:  # an older version's mark
                        self._mark_read(plan, name, adapter, src)
                    report.unchanged += 1
                    report.good += 1
                    self._note(adapter, state, plan, ok=True, codes=(), now=now)
                    # The same page still links to the same subpages, and those may have changed: ask them all the same.
                    if f.status == 200 and spec.name in VIEWS and round_no < MAX_FOLLOWUP_ROUNDS:
                        with contextlib.suppress(Exception):  # nothing is stored from this: it was read before
                            _queue(adapter.parse(src, f, now).followups, seen_keys, nxt)
                    continue
                if f.status != 200:
                    report.errors += 1
                    report.failed.append(("event" if spec.dynamic_hosts else "address" if own and f.status in BROKEN_STATUSES
                                          else "later", f"HTTP {f.status} from {shown}"))
                    if f.status in BROKEN_STATUSES:
                        report.refused_status = f.status
                        if own:  # the planned address's own business (G43)
                            report.own_refusals += 1
                        else:  # a follow-up link: counts against the source, as before
                            report.followup_refusals += 1
                            report.followup_status = f.status
                    self._bad(adapter, state, plan, report, codes=(f"http_{f.status}",), now=now)
                    continue
                if f.changed or dry_run:
                    report.changed += 1
                else:  # the site changed nothing, so its interval still grows; only our reading is new
                    report.unchanged += 1
                    report.reread += 1
                try:
                    parsed = adapter.parse(src, f, now)
                    if parsed.left_out:
                        report.note = "; ".join(filter(None, [report.note, parsed.left_out]))[:300]
                    if HUB.on:
                        emit_parse(src.name, plan, parsed)
                    if collect is not None:
                        collect.append((plan, f, parsed))
                    if dry_run:
                        codes_after: tuple = tuple(x.code for x in parsed.findings)
                    else:
                        ing = self.ingestor.ingest(src, spec, parsed, f)
                        report.ingests.append(ing)
                        codes_after = tuple(ing.codes)
                        self._mark_read(plan, name, adapter, src)
                except sqlite3.Error:  # the database, not this answer: the tick reports it
                    raise
                except Exception as e:  # noqa: BLE001 - a bug of ours on one answer: the source backs off, the others go on
                    report.errors += 1
                    report.note = f"reading failed: {type(e).__name__} at {raised_at(e)}"
                    # The answer stays unread, so the next visit reads it. The error's own text can quote the page: not logged.
                    self.ingestor.policy_log.write({"event": "read_error", "source": name, "url": plan.log_url or plan.url,
                                                    "error": type(e).__name__, "where": raised_at(e)})
                    self._bad(adapter, state, plan, report, codes=("read_error",), now=now)
                    continue
                report.good += 1
                self._note(adapter, state, plan, ok=True, codes=codes_after, now=now)
                if round_no < MAX_FOLLOWUP_ROUNDS:
                    _queue(parsed.followups, seen_keys, nxt)
            if integrity or not nxt:
                break
            queue = nxt
        return integrity

    async def crawl_event(self, name: str, event: dict, *, dry_run: bool = False) -> tuple[RunReport, list]:
        """`lookup`: crawl one event now, outside the daily cap but under every other rule."""
        src = self.cfg.sources[name]
        adapter = self.adapter(src.adapter)
        spec = adapter.spec
        row = self.ingestor.ensure_source(src, spec)
        report = RunReport(source=name, health=row["health"])
        state = uj(row["state"])
        if row["health"] not in ("ok", "suspect"):
            report.note = f"not fetchable: health={row['health']}"
            if row["health"] == "quarantined":
                report.note += (f"; `ninshubur sources review {name}` shows why, and "
                                f"`ninshubur sources review {name} --clear` releases it")
            return report, []
        if (why := self.admission_refusal(src)) is not None:
            report.note, report.unadmitted = why, True
            return report, []
        plan = FetchPlan(url=event["url"], key=f"event_sites:{event['uid']}:home", max_bytes=2_000_000,
                         expected_content_type="text/html", purpose=f"event homepage: {event.get('title', '')[:60]}")
        collected: list = []
        now = self.now()
        gone = read_records(state)[0].get(Addresses.key(plan))
        if gone and gone["n"] >= BROKEN_AFTER:  # G43: an address the crawler stopped asking is not asked by a lookup either
            line = gone_text({ADDRESSES: {"planned": 0, "streaks": {Addresses.key(plan): gone}}})
            report.note = f"{line}; `ninshubur sources review {name} --clear` asks again"
            return report, []
        # "crawl now" means re-read the pages: forget conditional-request state for this event first
        self.conn.execute("DELETE FROM fetch_state WHERE key LIKE ?", (f"event_sites:{event['uid']}:%",))
        if dry_run:
            # a dry run leaves no trace beyond the fetch log and byte ledger
            saved = dict(state)
            await self._crawl(src, adapter, spec, state, [plan], {host_of(event["url"])}, report, False, now, dry_run=True, collect=collected)
            self.conn.execute("DELETE FROM fetch_state WHERE key LIKE ?", (f"event_sites:{event['uid']}:%",))
            state = saved
        else:
            await self._crawl(src, adapter, spec, state, [plan], {host_of(event["url"])}, report, False, now, collect=collected)
            if not report.stopped:
                self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), name))
        cur = self.ingestor.source(name)
        report.health = cur["health"] if cur else "ok"
        return report, collected

    def _bad(self, adapter, state: dict, plan: FetchPlan, report: RunReport, *, codes: tuple, now: float) -> None:
        report.last_bad = str(codes[0]) if codes else ""
        self._note(adapter, state, plan, ok=False, codes=codes, now=now)

    @staticmethod
    def _note(adapter, state: dict, plan: FetchPlan, *, ok: bool, codes: tuple, now: float) -> None:
        hook = getattr(adapter, "update_state", None)
        if hook:
            hook(state, plan, ok=ok, codes=tuple(codes), now=now)

    def events_for(self, spec) -> list[dict]:
        """Events from the items table for a dynamic-host adapter: uid, url, title, dates, place."""
        out = []
        for r in rows(self.conn, """SELECT i.uid, i.url, i.title, i.attrs,
                                           (SELECT at FROM item_dates d WHERE d.item_id=i.id AND d.kind='event_start') AS start,
                                           (SELECT end_at FROM item_dates d WHERE d.item_id=i.id AND d.kind='event_start') AS end
                                    FROM items i WHERE i.kind='event' AND i.url IS NOT NULL AND i.url<>'' AND i.held=0 AND i.tainted=0"""):
            a = uj(r["attrs"])
            out.append({"uid": r["uid"], "url": r["url"], "title": r["title"], "start": r["start"], "end": r["end"],
                        "city": a.get("city"), "country": a.get("country"), "online": a.get("online")})
        return out

    def _reschedule(self, src: SourceConfig, spec, report: RunReport) -> None:
        row = self.ingestor.source(src.name)
        if row is None:
            return
        base = int(row["base_interval_s"])
        mx = int(row["max_interval_s"])
        interval = int(row["interval_s"]) or base
        fail = int(row["fail_count"])
        now = self.now()
        errors = report.errors
        if report.changed + report.unchanged:  # another address answered well: an address's own refusal (G43) is not the source's
            errors -= report.own_refusals + report.own_flagged  # failure, nor is a feed left out for its encoding or size
        if report.changed > 0 and errors == 0:
            interval, fail = base, 0
        elif errors > 0 or report.refused == report.fetched and report.fetched > report.held_off:  # all waiting: not a failure
            fail += 1
            interval = min(mx, base * (2 ** min(fail, 8)))
        elif report.unchanged > 0:
            interval, fail = min(mx, max(base, int(interval * 1.5))), 0
        else:
            interval = min(mx, max(base, interval))
        jittered = interval * (1 + self.rng.uniform(-self.jitter, self.jitter))
        if src.base_interval_s:  # jitter never brings a run forward of the wait the person set
            jittered = max(jittered, base)
        last_change = now if report.changed else row["last_change_at"]
        self.conn.execute("UPDATE sources SET interval_s=?, next_due_at=?, last_run_at=?, last_change_at=?, fail_count=?, updated_at=? WHERE name=?",
                          (interval, now + jittered, now, last_change, fail, now, src.name))

    # -- ticks ----------------------------------------------------------------------------------
    async def run_once(self, *, force: bool = False, only: str | None = None, admitted_only: bool = False) -> list[RunReport]:
        """Fetch the due sources (or ``only``, which must not be paused: SourcePaused). Raises CrawlBusy while another process on this data folder crawls: the
        daemon's tick and a manual ``run`` never crawl at once. ``look`` and ``lookup`` take no lock: they fetch one page
        or one event, and the shared clock (pace.py) spaces their requests with the crawl's."""
        if control.stop_path(self.home).exists():  # fail closed: a stopped crawler plans nothing
            return []
        with lockfile.held(self.home / CRAWL_LOCK, CrawlBusy, renew_s=CRAWL_RENEW_S):
            return await self._run_once(force=force, only=only, admitted_only=admitted_only)

    async def _run_once(self, *, force: bool, only: str | None, admitted_only: bool = False) -> list[RunReport]:
        self.sync_sources()
        names = [only] if only else [r["name"] for r in self.due(force=force, admitted_only=admitted_only)]
        if only and only not in self.cfg.sources:
            raise KeyError(f"unknown source {only!r}")
        if only and not self.cfg.sources[only].enabled:
            raise SourcePaused(f"source {only} is paused; `ninshubur sources enable {only}` resumes it")
        unusable = []  # named in a person's run; the daemon says it once in policy.jsonl
        for n in ([only] if only else [] if admitted_only else list(self.cfg.sources)):
            src = self.cfg.sources[n]
            if (only or src.enabled) and (found := unusable_setting(src)) is not None:
                unusable.append(RunReport(source=n, health="-", note=unusable_text(n, found[1])))
        names = [n for n in names if n in self.cfg.sources and unusable_setting(self.cfg.sources[n]) is None]
        bad = unreadable_sources(self.conn)
        if not admitted_only:  # named in a person's run, as above
            unusable += [RunReport(source=n, health="-", note=unreadable_text(n, c)) for n, c in bad.items()
                         if n == only or not only]
        names = [n for n in names if n not in bad]
        sem = asyncio.Semaphore(max(1, self.max_concurrent))

        async def one_source(n: str) -> RunReport:
            async with sem:
                return await self.run_source(n, force=force)

        # Sources whose adapter needs data from other sources (event_sites needs the events) run after the rest,
        # so a first run already has something to plan from.
        before = {n: self.ingestor.source(n) for n in names} if self.replayed is not None else {}
        dependent = [n for n in names if self.adapter(self.cfg.sources[n].adapter).spec.needs]
        primary = [n for n in names if n not in dependent]
        try:
            reports = list(await asyncio.gather(*(one_source(n) for n in primary)))
            reports += list(await asyncio.gather(*(one_source(n) for n in dependent)))
        finally:
            self._forget_replay(before)
        return unusable + reports

    def _forget_replay(self, before: dict[str, dict | None]) -> None:
        """Put back what the replay wrote about its sources and pages: saved answers say nothing about when the live site
        is due, whether it answers, or what it last served. Pausing stays as it is now, a person may have changed it."""
        for name, row in before.items():
            if row is not None:
                self.conn.execute(f"UPDATE sources SET {', '.join(f'{c}=?' for c in CRAWL_COLUMNS)} WHERE name=?",  # noqa: S608 - constants
                                  (*(row[c] for c in CRAWL_COLUMNS), name))
        for key, row in (self.replayed or {}).items():
            self.conn.execute("DELETE FROM fetch_state WHERE key=?", (key,))
            if row is not None:
                self.conn.execute(f"INSERT INTO fetch_state({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608 - its own columns
                                  tuple(row.values()))
        if self.replayed:
            self.replayed.clear()

    async def network_ready(self) -> bool:
        """Whether a fixed host of any enabled source, or a host its params name (feed), is reachable. A laptop that
        wakes from sleep runs the daemon before Wi-Fi is back; fetching then would fail every due source and back each
        one off for days."""
        hosts = sorted({h for s in self.cfg.sources.values() if s.enabled and unusable_setting(s) is None and not self.adapter(s.adapter).spec.on_demand
                        for h in self.adapter(s.adapter).spec.hosts | source_hosts(self.adapter(s.adapter), s)})
        if not hosts:
            return True
        for host in hosts:
            if await asyncio.to_thread(self.reachable, host):
                if self.offline_since is not None:
                    self.ingestor.policy_log.write({"event": "online", "waited_s": int(self.now() - self.offline_since)})
                    self.offline_since = None
                return True
        if self.offline_since is None:
            self.offline_since = self.now()
            self.ingestor.policy_log.write({"event": "offline", "detail": f"none of {len(hosts)} source hosts is reachable; "
                                                                          "due sources wait for the network"})
        return False

    def read_explorer_inbox(self):
        """Store what the explorer handed off since the last tick (capped JSONL files only; held, Tier 3). A broken
        or missing explorer never stops the tick: the reader skips what it can't use, and a failure is logged."""
        from .explorer.handoff import Inbox
        try:
            if self._inbox is None:  # one reader for the daemon's life: a tick with nothing new opens no file
                self._inbox = Inbox(self.conn, self.policy, self.home, ingestor=self.ingestor, now=self.now)
            return self._inbox.read(self.cfg)
        except Exception as e:  # noqa: BLE001 - the explorer's output must never take main down
            self.ingestor.policy_log.write({"event": "explorer_inbox_error", "error": type(e).__name__, "detail": str(e)[:200]})
            return None

    def look_at_clock(self, tick: float) -> None:
        """The daemon's, before anything that goes by age (``clockwatch``). The sweep, lapsing reviews and expiring
        suggestions go by the time it believes; right after a long gap the tick ends (``ClockWait``)."""
        if not self.watch_clock:
            return
        state, said = clockwatch.look(self.conn, self.now(), tick, self.machine())
        self.ingestor.known_time = state.known
        if said:
            self.ingestor.policy_log.write({"event": f"clock_{said}", **({"days": round(state.jump / 86400, 1)} if state.hold else {})})
        if state.hold:
            raise clockwatch.ClockWait

    def retention_sweep(self) -> dict | None:
        """Policy ``retention``, enforced once per ``sweep_every_s`` (an hour): see erase.sweep. None when not due."""
        from .erase import sweep_if_due
        gone = sweep_if_due(self.conn, self.policy, self.ingestor.age_now(), self.ingestor.policy_log, self.home, at=self.now())
        clockwatch.went(self.conn, gone or {})
        return gone

    def idle_event(self) -> dict:
        """What a viewer sees between fetches: nothing fetching, and which source is due next."""
        row = one(self.conn, "SELECT name, next_due_at FROM sources WHERE enabled=1 AND health IN ('ok','suspect') "  # noqa: S608
                             f"AND name NOT IN ({UNREADABLE_SOURCES}) ORDER BY next_due_at LIMIT 1")
        stopped = control.stop_path(self.home).exists()
        return {"step": "idle", "ts": round(time.time(), 3), "source": None, "verdict": "stopped" if stopped else "idle",
                "reason": "all fetching is stopped" if stopped else "nothing fetching",
                "next_source": row["name"] if row else None, "next_due_at": float(row["next_due_at"]) if row else None}

    async def daemon(self, *, stop: asyncio.Event | None = None, tick_s: float | None = None) -> None:
        live = LiveSocket(self.home, hello=self.idle_event, log=self.ingestor.policy_log.write)
        await live.start()
        try:
            await self._daemon(stop=stop, tick_s=tick_s)
        finally:
            await live.close()

    def _progress(self) -> tuple[int, bool]:
        """What a running crawl shows of itself, read without touching ``fetch.py``: the newest row of ``fetches`` (a
        request that finished leaves one) and whether a wait it can name is on (a host's Retry-After, or its pacing gap)."""
        try:
            row = self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM fetches").fetchone()
            gate = self.fetcher.gate
            now = self.now()
            waiting = any(0 < gate.held(host) <= RETRY_AFTER_WAIT_MAX_S or st.last_request_at + gate.min_gap > now  # held: stored too
                          for host, st in list(gate.hosts.items()))
            return int(row[0]), waiting
        except (sqlite3.Error, AttributeError, TypeError):
            return -1, False   # unreadable: no progress is claimed

    async def _crawl_with_beats(self, tick: float, sleep: heartbeat.SleepMeter, online: bool | None,
                                since_beat: float | None = None) -> list[RunReport]:
        """``run_once`` for the daemon's tick. A crawl that outlasts a period beats once per period while it runs: ``worked``
        if a request finished (or a wait it can name is on) since the previous beat, else ``crawl_stalled``. A crawl that
        ends inside the period beats nothing here; the tick's own beat follows."""
        crawl = asyncio.ensure_future(self.run_once(admitted_only=True))
        seen = self._progress()
        # The first beat comes early enough that it and the previous beat are less than one and a half periods apart,
        # which is what ``uptime`` counts as lost (``since_beat``: the seconds since that beat, None on the first tick).
        # That first window is partial, so it is not judged: the crawl is running, and the next beat judges a full period.
        wait, judged = first_crawl_beat_wait(tick, since_beat), False
        try:
            while True:
                done, _ = await asyncio.wait({crawl}, timeout=wait)
                if done:
                    return crawl.result()
                now_p = self._progress()
                moved = (now_p[0] != seen[0] or now_p[1] or seen[1]) if judged else True
                seen, wait, judged = now_p, tick, True
                heartbeat.beat(self.home, "daemon", now=self.now(), due=True, worked=bool(moved),
                               why="" if moved else "crawl_stalled", online=online, slept_s=sleep.lap(), period_s=tick,
                               boot=heartbeat.boot_time(self.now()))
                if moved:
                    control.write_heartbeat(self.home, tick, now=self.now(), ended=self.ended)  # a long crawl is a daemon that is there; a hung one is not
                    sdnotify.notify("WATCHDOG=1")
        finally:
            if not crawl.done():
                crawl.cancel()

    def _store_wait(self) -> str:
        """The code of a storage error the daemon still waits out before it asks a site again, or "". A clock set back
        ends the wait early rather than stretching it."""
        if self._store_failed is None:
            return ""
        n, code, at = self._store_failed
        return code if 0 <= self.now() - at < min(STORE_WAIT_MAX_S, STORE_WAIT_S * 2 ** min(n - 1, 10)) else ""

    async def _daemon(self, *, stop: asyncio.Event | None = None, tick_s: float | None = None) -> None:
        tick = float(tick_s or self.cfg.get("scheduler", "tick_s", default=30))
        stop = stop or asyncio.Event()
        was_stopped = False
        sleep = heartbeat.SleepMeter()
        beat_at = None  # time.monotonic() of this loop's last beat: a crawl counts its first beat from it
        watchdog_retune(tick)
        while not stop.is_set():
            due = online = worked = None  # what this tick's heartbeat records; None: not asked
            why = ""
            steps = heartbeat.StepClock()  # the beat names the tick's slowest step, so a long gap between beats has a cause
            control.write_heartbeat(self.home, tick, now=self.now(), ended=self.ended)  # the page tells "running" from "not running" by this
            try:
                self.look_at_clock(tick)
                self.reload_sources()
                self.reload_profiles()
                self.sync_sources()
                stopped = control.stop_path(self.home).exists()
                if stopped != was_stopped:  # one line per change, not one per tick
                    was_stopped = stopped
                    self.ingestor.policy_log.write({"event": "daemon_fetching_stopped" if stopped else "daemon_fetching_resumed"})
                steps.mark("reload")
                # While the global STOP file exists the tick fetches nothing and does not even ask whether the network is
                # up (that check opens connections); the local work after it (decay, hand-off, sweep, sinks) goes on.
                due = not stopped and bool(self.due(admitted_only=True))
                why = "stop_file" if stopped else self._store_wait() if due else ""
                steps.mark("due")
                if not why and (not due or (online := await self.network_ready())):
                    self.look_at_clock(tick)  # asking for the network can take seconds
                    try:
                        await self._crawl_with_beats(tick, sleep, online,
                                                     None if beat_at is None else time.monotonic() - beat_at)
                        self.crawl_busy = False
                        worked = due
                        if due:
                            self._store_failed = None
                    except CrawlBusy as e:  # a manual `run` (or a second daemon) is crawling: this tick's sources wait
                        if not self.crawl_busy:  # one line per wait, not one per tick
                            self.ingestor.policy_log.write({"event": "daemon_tick_waits_for_crawl", "holder": e.holder()})
                        self.crawl_busy = True
                        why = "crawl_busy"
                    except (sqlite3.Error, OSError) as e:  # not the source's fault, so it stays due: the daemon waits instead
                        self._store_failed = ((self._store_failed[0] if self._store_failed else 0) + 1, storage_code(e), self.now())
                        raise
                elif online is False:
                    why = "offline"
                steps.mark("crawl")
                self.look_at_clock(tick)  # the crawl can take minutes
                self.ingestor.decay()
                steps.mark("decay")
                self.read_explorer_inbox()
                steps.mark("explorer_inbox")
                self.look_at_clock(tick)
                self.retention_sweep()
                steps.mark("sweep")
                if self.before_suggest:
                    await self.before_suggest()
                    steps.mark("embed")
                if self.after_tick:
                    self.after_tick()
                    steps.mark("suggest")
            except clockwatch.ClockWait:
                why = why or "clock_jump"
                steps.mark("clock")
            except Exception as e:  # noqa: BLE001 - a daemon must survive a bad tick
                self.ingestor.policy_log.write({"event": "tick_error", "error": type(e).__name__, "detail": str(e)[:200]})
                if isinstance(e, (sqlite3.Error, OSError)) and storage_code(e) == "disk_full":
                    # Whichever write failed. With nothing free it is the first one (the sources' rows), so no site is asked.
                    why = "disk_full"
                    due = bool(due) or self._store_failed is not None  # the crawl that could not be stored is still due
                why = why or "tick_error:" + type(e).__name__
                steps.mark("error")
            heartbeat.beat(self.home, "daemon", now=self.now(), due=bool(due), worked=bool(worked), why=why,
                           online=online, slept_s=sleep.lap(), period_s=tick, boot=heartbeat.boot_time(self.now()),
                           took_s=steps.took(), slow=steps.slow, slow_s=steps.slow_s)
            beat_at = time.monotonic()
            if feeds_watchdog(due=bool(due), worked=bool(worked), why=why):
                sdnotify.notify("WATCHDOG=1")
            if HUB.on:
                try:
                    ev = self.idle_event()
                    HUB.emit("idle", **{k: v for k, v in ev.items() if k not in ("step", "ts", "source")})
                except sqlite3.Error:
                    pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=tick)
            except TimeoutError:
                pass


def first_crawl_beat_wait(tick: float, since_beat: float | None) -> float:
    """Seconds a crawl waits for its first beat, so that the beat comes ``1 + FIRST_CRAWL_BEAT`` periods after the previous
    one: under the one and a half that ``uptime`` counts as lost. ``since_beat`` is how long ago the previous beat was when
    the crawl began: the tick's sleep, plus what the tick did before the crawl (reading the config, asking whether the
    network is up, which can take seconds on a slow resolver). That extra time comes off the wait, down to no wait at all.
    None (the daemon's first tick) and a beat less than a period ago give the full share of a tick."""
    first = tick * FIRST_CRAWL_BEAT
    if since_beat is None:
        return first
    return min(first, max(0.0, tick + first - since_beat))


def emit_parse(source: str, plan: FetchPlan, parsed) -> None:
    """The ``parse`` step: what the adapter made of a page (items, rows dropped, fields that failed, document findings)."""
    p = parsed.projection
    found = parsed.findings
    HUB.emit("parse", source=source, url=plan.log_url or plan.url, verdict="flagged" if found else "ok",
             reason="; ".join(f"{x.code}: {x.detail}" if x.detail else x.code for x in found)[:300] or None,
             items=len(parsed.items), dropped_rows=(p.dropped_rows if p else 0) + len(parsed.dropped_rows),
             violations=p.violations if p else 0, checked=p.checked if p else 0, followups=len(parsed.followups),
             notes=[str(n)[:160] for n in parsed.notes[:5]])


def _flagged(f):
    """Wrap transport-level non-integrity findings (e.g. binary magic) as a document finding."""
    from .adapters.base import ParseResult
    from .schemas import Projection
    p = Projection()
    p.findings.extend(f.findings)
    return ParseResult(projection=p)


def health_label(row: dict) -> str:
    """Health as shown to a person: a paused source keeps its health, so "quarantined (paused)" stays visible."""
    if row["enabled"] or row["health"] == "disabled":
        return row["health"]
    return "paused" if row["health"] == "ok" else f"{row['health']} (paused)"


def status_summary(conn: sqlite3.Connection, now: float) -> dict:
    srcs = rows(conn, "SELECT name, adapter, tier, reputation, enabled, health, health_reason, interval_s, next_due_at, last_run_at, "
                      "last_change_at, fail_count, reviewed_at, review_every_days, state FROM sources ORDER BY name")
    for s in srcs:
        if s["name"] in (bad := unreadable_sources(conn)):  # shown, with nothing of its row that could fail to print
            s.update(dict.fromkeys(("tier", "reputation", "enabled", "interval_s", "next_due_at", "fail_count"), 0),
                     adapter="?",
                     last_run_at=None, last_change_at=None, reviewed_at=None, review_every_days=None, state="{}",
                     health="unreadable", health_reason=unreadable_text(s["name"], bad[s["name"]]))
    by_health: dict[str, int] = {}
    for s in srcs:
        state = uj(s.pop("state"))
        s["gone"], s["dropped"] = gone_text(state), dropped_text(state, now)  # the adapter's own state stays out of the summary
        by_health[health_label(s)] = by_health.get(health_label(s), 0) + 1
    held = one(conn, "SELECT COUNT(*) AS n FROM items WHERE held=1")
    tainted = one(conn, "SELECT COUNT(*) AS n FROM items WHERE tainted=1")
    quarantine = one(conn, "SELECT COUNT(*) AS n FROM quarantine WHERE ts>=?", (now - 7 * 86400,))
    cands = one(conn, "SELECT COUNT(*) AS n FROM candidates WHERE status='new'")
    sugg = rows(conn, "SELECT status, COUNT(*) AS n FROM suggestions GROUP BY status")
    return {"sources": srcs, "by_health": by_health, "items_held": held["n"] if held else 0,
            "items_tainted": tainted["n"] if tainted else 0, "quarantine_7d": quarantine["n"] if quarantine else 0,
            "candidates_new": cands["n"] if cands else 0, "suggestions": {r["status"]: r["n"] for r in sugg}}


def budgets(conn: sqlite3.Connection, cfg: Config, now: float) -> dict[str, dict]:
    """What the last 24 hours used of each daily budget: ``{name: {"used": n, "cap": n}}``. ``ninshubur budget``, ``status --json``
    and the web page all read it here. ``estimated`` is the part of a model's ``used`` whose real figure is not known."""
    day = now - 86400
    return {
        "bytes": {"used": ledger_sum(conn, "bytes", day), "cap": cfg.get("budgets", "daily_bytes")},
        "human_minutes": {"used": ledger_sum(conn, "human_minutes", day), "cap": cfg.get("budgets", "daily_human_minutes")},
        "llm_usd": {"used": ledger_sum(conn, "llm_usd", day), "cap": cfg.get("llm", "caps", "daily_usd"),
                    "estimated": ledger_estimated(conn, "llm_usd", day)},
        "llm_tokens": {"used": ledger_sum(conn, "llm_tokens", day), "cap": cfg.get("llm", "caps", "daily_tokens"),
                       "estimated": ledger_estimated(conn, "llm_tokens", day)},
    }


def per_source_stats(conn: sqlite3.Connection, now: float) -> list[dict]:
    """Per source: bytes in the last 24 hours, parse ok and failed, taint events."""
    return rows(conn, "SELECT s.source, s.parse_ok, s.parse_fail, s.taint_events, COALESCE((SELECT SUM(amount) FROM budget_ledger b "
                      "WHERE b.kind='bytes' AND b.ref=s.source AND b.ts>=?),0) AS bytes FROM source_stats s ORDER BY s.source",
                (now - 86400,))
