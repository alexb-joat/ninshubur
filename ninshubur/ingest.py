# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Ingest: turn a ParseResult into stored rows while applying the fallback ladder.

F1 item: medium taint -> stored ``tainted``; high taint -> dropped + quarantine row (hashes only).
F2 source: high taint or schema drift -> ``suspect`` (new items ``held``); integrity, 3 taint
events in 24 h or reputation < quarantine_below -> ``quarantined`` (no fetching). A medium item
already stored as tainted adds no event on later fetches unless its text changes or it gains a
detector code.
F6 recovery: clean documents become the source's last-good snapshot.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import admission, cutpage, detectors, eventlist
from .adapters.base import AdapterSpec, Fetched, ParseResult
from .boards import names_board
from .config import Config, SourceConfig
from .db import UNREADABLE_SOURCES, j, one, rows, uj
from .erase import Forgotten
from .items import Item
from .live import HUB
from .logs import JsonlLog, read_jsonl
from .policy import Policy
from .selfoffer import NOT_STORED

REVIEW_LAPSED = "trust review overdue (H8)"  # how the reason of ``review_overdue`` begins; the health it had follows
_LAPSED = re.compile(re.escape(REVIEW_LAPSED) + r"; reviewed_at (\S+); it was (ok|suspect)(?:: (.*))?", re.S)
RESUMED = "resumed_at"  # the key in a source's ``state`` that says when it was last started again
INTEGRITY_CODES = frozenset({"cert_error", "off_host_redirect", "content_type_mismatch", "body_too_large",
                             "decompression_bomb", "invalid_utf8"})


@dataclass
class IngestReport:
    source: str
    stored: int = 0
    updated: int = 0
    dropped: int = 0
    tainted: int = 0
    held: int = 0
    candidates: int = 0
    boards: int = 0
    health_before: str = "ok"
    health_after: str = "ok"
    reputation: float = 0.0
    codes: list[str] = field(default_factory=list)
    snapshot: bool = False
    gone: int = 0  # jobs this reading of their board came without, for the first time


def _h(s: str | None) -> str | None:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:32] if s else None


def _day(ts: float | None) -> str:
    """A review date as it is compared and kept: ``2026-10-12``, or ``-`` for none, which sorts before any date."""
    return "-" if ts is None else time.strftime("%Y-%m-%d", time.gmtime(ts))


class Ingestor:
    def __init__(self, conn: sqlite3.Connection, policy: Policy, cfg: Config, home: Path,
                 now: Callable[[], float] = time.time):
        self.conn = conn
        self.policy = policy
        self.cfg = cfg
        self.now = now
        self.policy_log = JsonlLog(home / "logs" / "policy.jsonl")
        self.replaying = False  # `run --replay`: saved answers add rows; a stored item, company or person is never changed, closed or renewed
        self.known_time: float | None = None  # the daemon's: the time ages are judged by (``clockwatch``)
        self.forgotten = Forgotten(conn)  # names `ninshubur forget` erased: never stored again
        self.rep = {k: float(v) for k, v in policy.get("reputation", default={}).items()}

    # -- source rows ----------------------------------------------------------------------------
    def ensure_source(self, src: SourceConfig, spec: AdapterSpec) -> dict:
        t = src.trust
        tier = src.tier
        tier_cfg = self.policy.tier(tier)
        base = int(src.base_interval_s or spec.base_interval_s)
        mx = int(src.max_interval_s or spec.max_interval_s)
        if src.base_interval_s:  # the person's own wait may be longer than the adapter's longest one
            mx = max(mx, base)
        now = self.now()
        row = one(self.conn, "SELECT * FROM sources WHERE name=?", (src.name,))
        if row is not None and base > row["base_interval_s"] and row["last_run_at"]:  # made longer: what was booked is too soon
            self.conn.execute("UPDATE sources SET next_due_at=MAX(next_due_at, ?) WHERE name=?", (row["last_run_at"] + base, src.name))
        if row is None:
            self.conn.execute(
                """INSERT INTO sources(name, adapter, kind, params, enabled, tier, owner, owner_url, terms_url, licence, legal_basis,
                   rate_limit, expected_content_type, schema_id, reviewed_by, reviewed_at, review_every_days, reputation,
                   interval_s, base_interval_s, max_interval_s, next_due_at, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (src.name, src.adapter, spec.kind, j(src.params), int(src.enabled), tier, t.get("owner"), t.get("owner_url"),
                 t.get("terms_url"), t.get("licence"), src.legal_basis, t.get("rate_limit"), src.expected_content_type,
                 src.schema_id, t.get("reviewed_by"), src.reviewed_at_ts(), int(t.get("review_every_days", 0)),
                 float(tier_cfg["reputation"]), base, base, mx, 0, now, now))
            self.conn.execute("INSERT OR IGNORE INTO source_stats(source, alpha, beta, prior_alpha, prior_beta) VALUES (?,?,?,?,?)",
                              (src.name, 1.0, 1.0, 1.0, 1.0))
        else:
            self.conn.execute(
                """UPDATE sources SET adapter=?, kind=?, params=?, tier=?, owner=?, owner_url=?, terms_url=?, licence=?,
                   legal_basis=?, rate_limit=?, expected_content_type=?, schema_id=?, reviewed_by=?, reviewed_at=?,
                   review_every_days=?, base_interval_s=?, max_interval_s=?, updated_at=? WHERE name=?""",
                (src.adapter, spec.kind, j(src.params), tier, t.get("owner"), t.get("owner_url"), t.get("terms_url"),
                 t.get("licence"), src.legal_basis, t.get("rate_limit"), src.expected_content_type, src.schema_id,
                 t.get("reviewed_by"), src.reviewed_at_ts(), int(t.get("review_every_days", 0)), base, mx, now, src.name))
            self.set_enabled(src.name, src.enabled, "re-enabled from config" if src.enabled else "disabled in config")
            if row["health"] == "review_overdue":
                self._review_renewed(row, src)
        return one(self.conn, "SELECT * FROM sources WHERE name=?", (src.name,))  # type: ignore[return-value]

    def age_now(self) -> float:
        """The time by which something may be deleted or stopped for its age: in the daemon the last one believed, else now."""
        return self.now() if self.known_time is None else min(self.known_time, self.now())

    def source(self, name: str) -> dict | None:
        return one(self.conn, "SELECT * FROM sources WHERE name=?", (name,))

    def set_health(self, name: str, health: str, reason: str) -> None:
        row = self.source(name)
        if row is None:
            return
        if row["health"] != health:
            self.policy_log.write({"event": "health", "source": name, "from": row["health"], "to": health, "reason": reason})
        self.conn.execute("UPDATE sources SET health=?, health_reason=?, updated_at=? WHERE name=?",
                          (health, reason, self.now(), name))
        if health in ("ok", "suspect") and row["health"] not in ("ok", "suspect"):
            self._note_resumed(name)

    def _note_resumed(self, name: str) -> None:
        """When a source that was stopped or paused may fetch again. Its due time can lie far back and is left alone;
        ``health`` counts its lateness from here, and its streak of runs without a good answer anew."""
        from .schedule import NO_ANSWER  # schedule imports this module
        state = uj(self.source(name)["state"])
        state.pop(NO_ANSWER, None)
        state[RESUMED] = self.now()
        self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), name))

    def review_lapsed(self, name: str) -> None:
        """Stop a source whose trust review is overdue. The reason keeps the date that lapsed and the health the source had,
        for ``_review_renewed``."""
        row = self.source(name)
        if row is not None and row["health"] != "review_overdue":
            self._stop_for_review(name, _day(row["reviewed_at"]), row["health"], row["health_reason"])

    def _stop_for_review(self, name: str, lapsed: str, health: str, why: str | None) -> None:
        from . import clockwatch
        clockwatch.went(self.conn, {"sources": 1})
        was = f"it was suspect: {why or '-'}" if health == "suspect" else "it was ok"
        self.set_health(name, "review_overdue", f"{REVIEW_LAPSED}; reviewed_at {lapsed}; {was}")

    def _review_renewed(self, row: dict, src: SourceConfig) -> None:
        """End ``review_overdue``, and nothing else, once the config holds a later ``reviewed_at`` than the one that lapsed
        and the source is tested with it. A clock set back changes no date, so it starts nothing. The source gets back the
        health it had, so one that was suspect still has its items held, and its reputation is left alone."""
        name = row["name"]
        m = _LAPSED.fullmatch(row["health_reason"] or "")
        lapsed, health, why = m.groups() if m else self._lapse_of_an_older_version(row)
        day, due_at = _day(src.reviewed_at_ts()), src.review_due_at()
        renewed = day > lapsed and due_at is not None
        if renewed and due_at > self.now():
            if admission.current(self.conn, src) is not None:
                self.set_health(name, health, why or "review renewed")
                return
        elif renewed and due_at <= self.age_now():  # the later date has lapsed too
            lapsed = day
        if not m or lapsed != m[1]:
            self._stop_for_review(name, lapsed, health, why)

    def _lapse_of_an_older_version(self, row: dict) -> tuple[str, str, str | None]:
        """(the date that lapsed, the health before, its reason) for a source stopped by a version whose reason kept neither.
        ``logs/policy.jsonl`` says when it was stopped and what it was; with nothing there it counts as suspect."""
        stops = [e for e in read_jsonl(self.policy_log.path) if isinstance(e, dict) and e.get("event") == "health"
                 and e.get("source") == row["name"] and e.get("to") == "review_overdue"]
        was = stops[-1].get("from") if stops else None
        lapsed = _day(row["reviewed_at"])
        try:
            at = datetime.strptime(stops[-1]["ts"], "%Y-%m-%dT%H:%M:%S%z").timestamp() if stops else None
        except (KeyError, TypeError, ValueError):
            at = None
        if at is not None and row["reviewed_at"] is not None and row["reviewed_at"] + (row["review_every_days"] or 0) * 86400 > at:
            lapsed = "-"  # this date was not overdue at the stop, so it was renewed since: any date is later than "-"
        return lapsed, "ok" if was == "ok" else "suspect", None if was == "ok" else "review renewed; it may have been suspect before"

    def set_enabled(self, name: str, enabled: bool, reason: str) -> None:
        """Pause or resume a source. Its health is left alone, so a quarantine outlasts a pause: only
        `sources review --clear` ends one."""
        row = self.source(name)
        if row is None:
            return
        if bool(row["enabled"]) != enabled:
            self.policy_log.write({"event": "enabled" if enabled else "paused", "source": name, "reason": reason})
        self.conn.execute("UPDATE sources SET enabled=?, updated_at=? WHERE name=?", (int(enabled), self.now(), name))
        if enabled and not row["enabled"]:
            self._note_resumed(name)
        if enabled and row["health"] == "disabled":  # removed from config earlier, or paused by a version that used health
            self.set_health(name, "ok", reason)

    def scale(self, tier: int) -> float:
        """Reputation deltas and thresholds in policy.yaml are written for Tier 0 (0.90). Lower tiers
        start lower, so everything scales by their default / Tier 0 default to stay proportional."""
        return float(self.policy.tier(tier)["reputation"]) / float(self.policy.tier(0)["reputation"])

    def adjust_reputation(self, name: str, delta: float) -> float:
        row = self.source(name)
        if row is None:
            return 0.0
        tier = int(row["tier"])
        default = float(self.policy.tier(tier)["reputation"])
        cap = default + self.rep.get("cap_above_default", 0.05) * self.scale(tier)
        new = max(0.0, min(cap, float(row["reputation"]) + delta * self.scale(tier)))
        self.conn.execute("UPDATE sources SET reputation=? WHERE name=?", (new, name))
        return new

    def taint_events_24h(self, name: str) -> int:
        r = one(self.conn, "SELECT COUNT(*) AS n FROM taint_events WHERE source=? AND ts>=?", (name, self.now() - 86400))
        return int(r["n"]) if r else 0

    def _taint_event(self, name: str, severity: str, codes: tuple[str, ...]) -> None:
        self.conn.execute("INSERT INTO taint_events(ts, source, severity, codes) VALUES (?,?,?,?)",
                          (self.now(), name, severity, ",".join(codes)))
        self.conn.execute("UPDATE source_stats SET taint_events=taint_events+1 WHERE source=?", (name,))

    def _quarantine(self, name: str, url: str | None, codes: tuple[str, ...], severity: str, excerpt: str | None, action: str) -> None:
        self.conn.execute("INSERT INTO quarantine(ts, source, url_hash, detector_codes, severity, excerpt_hash, action) VALUES (?,?,?,?,?,?,?)",
                          (self.now(), name, _h(url), ",".join(codes), severity, _h(excerpt), action))
        self.policy_log.write({"event": "quarantine", "source": name, "url_hash": _h(url), "codes": list(codes),
                               "severity": severity, "action": action})

    def _reevaluate_health(self, name: str, *, integrity: bool = False, high: bool = False, drift: bool = False,
                           cut: bool = False, credit: float = 0.0) -> str:
        """``credit`` is what cut pages took from the reputation of a source that is recovering from them (``cutpage``): it
        counts toward quarantine like any loss, and alone it does not keep the source from recovering."""
        row = self.source(name)
        if row is None:
            return "ok"
        health = row["health"]
        if health in ("disabled", "broken"):
            return health
        rep = float(row["reputation"])
        k = self.scale(int(row["tier"]))
        quarantine_below = self.rep.get("quarantine_below", 0.25) * k
        suspect_below = self.rep.get("suspect_below", 0.40) * k
        events = self.taint_events_24h(name)
        if integrity or rep < quarantine_below or events >= int(self.rep.get("taint_events_24h", 3)):
            reason = "transport integrity failure" if integrity else (f"reputation {rep:.2f}" if rep < quarantine_below
                                                                      else f"{events} taint events in 24h")
            self.set_health(name, "quarantined", reason)
            return "quarantined"
        if health == "quarantined":
            return health  # only `sources review --clear` leaves quarantine
        if high or drift or rep + credit < suspect_below:
            self.set_health(name, "suspect", "high-taint item" if high else ("schema drift" if drift else f"reputation {rep:.2f}"))
            return "suspect"
        if cut:
            self.set_health(name, "suspect", cutpage.REASON)
            return "suspect"
        return health

    # -- the ingest ladder ------------------------------------------------------------------------
    def integrity_event(self, src: SourceConfig, fetched: Fetched) -> IngestReport:
        codes = detectors.codes(fetched.findings)
        rep = IngestReport(source=src.name, codes=list(codes))
        row = self.source(src.name)
        rep.health_before = row["health"] if row else "ok"
        self._quarantine(src.name, fetched.plan.log_url or fetched.plan.url, codes, "integrity", None, "quarantine_source")
        rep.reputation = self.adjust_reputation(src.name, self.rep.get("integrity", -0.30))
        self.conn.execute("UPDATE source_stats SET parse_fail=parse_fail+1 WHERE source=?", (src.name,))
        rep.health_after = self._reevaluate_health(src.name, integrity=True)
        return rep

    def flag_address(self, src: SourceConfig, fetched: Fetched) -> None:
        """One address's answer is kept out and listed by `sources review`; the source's health and reputation stay."""
        self._quarantine(src.name, fetched.plan.log_url or fetched.plan.url, detectors.codes(fetched.findings), "high", None,
                         "address_flagged")

    def ingest(self, src: SourceConfig, spec: AdapterSpec, parsed: ParseResult, fetched: Fetched) -> IngestReport:
        name = src.name
        rep = IngestReport(source=name)
        row = self.source(name)
        rep.health_before = row["health"] if row else "ok"
        url = fetched.plan.log_url or fetched.plan.url
        now = self.now()

        doc_findings = parsed.findings
        drift = any(f.code == "schema_drift" for f in doc_findings)
        doc_high = [f for f in doc_findings if f.severity == "high" and f.code != "schema_drift"]
        probe = self._cut_of(name)
        recovering = bool(probe) and row["health"] == "suspect" and row["health_reason"] == cutpage.REASON
        if (not self.replaying and doc_high and not drift and not parsed.items and rep.health_before in ("ok", "suspect")
                and (recovering or rep.health_before == "ok") and {f.code for f in doc_findings} <= cutpage.CODES
                and cutpage.looks_cut(fetched.body, allowlisted_hosts=tuple(sorted(spec.hosts)))):
            return self._cut_page(rep, fetched, probe, recovering, cutpage.config_mark(src.params))
        if doc_high:
            codes = detectors.codes(doc_high)
            rep.codes.extend(codes)
            self._quarantine(name, url, codes, "high", None, "document_flagged")
            self._taint_event(name, "high", codes)
            self.adjust_reputation(name, self.rep.get("taint_high", -0.25))
        if drift:
            rep.codes.append("schema_drift")
            self._quarantine(name, url, ("schema_drift",), "high", None, "schema_drift")
            self.adjust_reputation(name, self.rep.get("schema_drift", -0.10))

        links = Counter(i.url for i in parsed.items)
        taken = {i.uid for i in parsed.items}  # uids an entry of this reading has, so no second one takes them as its old one
        for it in parsed.items:
            if it.kind == "news" and it.attrs.get("entry"):
                it.uid = self._entry_uid(it, links[it.url] > 1, taken)
                taken.add(it.uid)
        settled = eventlist.Settled([], set())
        if parsed.event_list:
            settled = eventlist.settle(self.conn, name, parsed.items, parsed.event_list, now,
                                       unread=None if doc_findings else parsed.event_list_unread)

        high_items = [i for i in parsed.items if i.taint_severity == "high"]
        medium_items = [i for i in parsed.items if i.taint_severity == "medium" and i.attrs.get("classification") not in NOT_STORED]
        # A comment that is not stored counts against its source all the same, once: the quarantine's hashes know it again.
        medium_dropped = [i for i in parsed.items if i.taint_severity == "medium" and i.attrs.get("classification") in NOT_STORED]
        live = HUB.on
        # A dropped item is never stored, so a re-fetched document (a growing thread) would show it as new each time
        # and one post would quarantine its whole source. It counts once: when its URL and text are first dropped
        # with these codes. An edited post or a new code counts again. Read from the quarantine's hashes, not text.
        new_high = 0
        seen_again = 0
        for it in high_items:
            rep.dropped += 1
            if self._dropped_before(name, it.url, it.taint_codes, it.text or it.title, "dropped_item"):
                seen_again += 1
            else:
                new_high += 1
                self._quarantine(name, it.url, it.taint_codes, "high", it.text or it.title, "dropped_item")
                self._taint_event(name, "high", it.taint_codes)
            if live:
                HUB.emit("item", source=name, verdict="dropped", reason="high taint: " + ", ".join(it.taint_codes),
                         title=it.title[:200], uid=it.uid)
        for url_, codes_, excerpt_ in parsed.dropped_rows:  # hostile rows inside an otherwise kept document
            rep.dropped += 1
            if self._dropped_before(name, url_, tuple(codes_), excerpt_, "dropped_row"):
                seen_again += 1
            else:
                new_high += 1
                self._quarantine(name, url_, tuple(codes_), "high", excerpt_, "dropped_row")
                self._taint_event(name, "high", tuple(codes_))
        if new_high:
            self.adjust_reputation(name, self.rep.get("taint_high", -0.25))
        if seen_again:
            self.policy_log.write({"event": "taint_seen_again", "source": name, "items": seen_again, "action": "dropped"})
        # A re-fetched document (a growing thread) shows the same stored items again: a medium item counts
        # once, when it is new, edited, or carries a code it did not have. Read before the upserts below.
        new_medium = [i for i in medium_items if self._new_taint(i)]
        new_dropped = []
        for it in medium_dropped:
            if not self._dropped_before(name, it.url, it.taint_codes, it.text or it.title, "dropped_comment"):
                self._quarantine(name, it.url, it.taint_codes, "medium", it.text or it.title, "dropped_comment")
                new_dropped.append(it)
        new_medium += new_dropped
        if new_medium:
            self._taint_event(name, "medium", detectors.codes(detectors.Finding("medium", c) for i in new_medium for c in i.taint_codes))
            self.adjust_reputation(name, self.rep.get("taint_medium", -0.10))
        if medium_items:
            self.policy_log.write({"event": "tainted_items", "source": name, "count": len(medium_items),
                                   "new": len(new_medium) - len(new_dropped), "action": "stored_tainted_held"})
        if medium_dropped:
            self.policy_log.write({"event": "tainted_items", "source": name, "count": len(medium_dropped), "new": len(new_dropped),
                                   "action": "dropped"})
        clean_doc = not doc_high and not drift and not high_items
        if clean_doc:
            if not (medium_items or medium_dropped):  # a document that carries tainted content earns no credit, on any sighting
                self.adjust_reputation(name, self.rep.get("parse_ok", 0.01))
            self.conn.execute("UPDATE source_stats SET parse_ok=parse_ok+1 WHERE source=?", (name,))
        elif not (new_high or doc_high or drift):  # read well; it still holds a post that was dropped, and counted, before
            self.conn.execute("UPDATE source_stats SET parse_ok=parse_ok+1 WHERE source=?", (name,))
        else:
            self.conn.execute("UPDATE source_stats SET parse_fail=parse_fail+1 WHERE source=?", (name,))

        health = self._reevaluate_health(name, high=bool(new_high or doc_high), drift=drift,
                                         credit=probe["spent"] if recovering else 0.0)
        probation = recovering and health == "suspect" and self.source(name)["health_reason"] == cutpage.REASON
        if probation and not (self.replaying or new_high or doc_high or drift):
            probation = not self._recovered(name, fetched.plan.key)
            health = "suspect" if probation else "ok"
        if probation:  # asked for in full again: what is not taken now is read after the recovery
            self._ask_in_full(fetched.plan.key)
        hold_all = health in ("suspect", "quarantined")

        skipped = offers = unclear = 0
        for it in parsed.items:
            if it.taint_severity == "high":
                continue
            if it.attrs.get("classification") == "SEEKING_WORK":  # a person offering their own work (``selfoffer``)
                offers += 1
                if live:
                    HUB.emit("item", source=name, verdict="dropped", reason="a person offering their work: not stored", uid=it.uid)
                continue
            if it.attrs.get("classification") == "UNCLEAR":  # a comment that is neither a job ad nor a request to hire
                unclear += 1
                if live:
                    HUB.emit("item", source=name, verdict="dropped", reason="neither a job ad nor a request to hire: not stored", uid=it.uid)
                continue
            if self.forgotten.blocks(it):
                skipped += 1
                if live:
                    HUB.emit("item", source=name, verdict="dropped", reason="forgotten: never collected again", uid=it.uid)
                continue
            if id(it) in settled.stale:
                self.conn.execute("UPDATE items SET last_seen_at=? WHERE uid=?", (now, it.uid))
                rep.updated += 1
                continue
            if self.replaying and one(self.conn, "SELECT 1 FROM items WHERE uid=?", (it.uid,)) is not None:
                rep.updated += 1
                continue
            if (probation and it.taint_severity != "medium"  # a doubted edit is stored and held, as on any source
                    and one(self.conn, "SELECT 1 FROM items WHERE uid=? AND held=0", (it.uid,)) is not None):
                self.conn.execute("UPDATE items SET last_seen_at=? WHERE uid=?", (now, it.uid))  # the last good text stays
                rep.updated += 1
                continue
            held = hold_all or it.taint_severity == "medium"
            if live:
                HUB.emit("item", source=name, verdict="held" if held else "kept", title=it.title[:200], uid=it.uid,
                         reason=("medium taint: " + ", ".join(it.taint_codes)) if it.taint_severity == "medium"
                         else f"source is {health}: new items wait for review" if held else None)
            created = self._store_item(it, src, fetched.fetched_at or now, held=held)
            rep.stored += int(created)
            rep.updated += int(not created)
            rep.tainted += int(bool(it.tainted))
            rep.held += int(held)
        whole = clean_doc and not self.replaying and not probation  # what a saved answer leaves out may well be open today
        if whole and parsed.whole_board and parsed.items:  # an empty board may be a fault of the site: it closes nothing
            rep.gone = self._mark_gone(name, parsed.whole_board, {i.uid for i in parsed.items} | parsed.unlisted)
        if parsed.event_list and whole and parsed.event_list_whole:
            eventlist.leave(self.conn, settled.gone, parsed.event_list, now, empty=not parsed.items)
        if whole and parsed.all_open_incidents:
            self._incidents_left(name, {i.uid for i in parsed.items})
        if skipped:
            self.policy_log.write({"event": "forgotten_skipped", "source": name, "items": skipped})
        if offers:
            self.policy_log.write({"event": "self_offer_skipped", "source": name, "items": offers})
        if unclear:
            self.policy_log.write({"event": "unclear_comment_skipped", "source": name, "items": unclear})
        rep.candidates = self._store_candidates(name, parsed.candidates)
        rep.boards = self.store_boards(name, parsed.boards)
        self.conn.execute("UPDATE source_stats SET items_total=items_total+? WHERE source=?", (rep.stored, name))
        if clean_doc and parsed.items:
            self._snapshot(name, [i for i in parsed.items if i.taint_severity is None and not self.forgotten.blocks(i)
                                  and i.attrs.get("classification") not in NOT_STORED])
            rep.snapshot = True
        rep.health_after = health
        r = self.source(name)
        rep.reputation = float(r["reputation"]) if r else 0.0
        return rep

    # -- storage ----------------------------------------------------------------------------------
    def _dropped_before(self, name: str, url: str | None, codes: tuple[str, ...], excerpt: str | None, action: str) -> bool:
        """True when this source already dropped the same URL and text with every code it carries now. Without both
        hashes there is nothing to match on, so it counts as new (fail closed)."""
        uh, eh = _h(url), _h(excerpt)
        if uh is None or eh is None:
            return False
        for r in rows(self.conn, "SELECT detector_codes FROM quarantine WHERE source=? AND url_hash=? AND excerpt_hash=? AND action=?",
                      (name, uh, eh, action)):
            if set(codes) <= set(filter(None, (r["detector_codes"] or "").split(","))):
                return True
        return False

    def _entry_uid(self, it: Item, shared: bool, taken: set[str]) -> str:
        """The uid of the row this feed entry already has: one with the same link and the same id in its feed (``entry``),
        whichever feed it came from, or stored by a version that made the uid of that id alone. Else its own. No stored
        row changes its uid. A link that several entries of the feed share (one changelog page) says too little: then the
        title has to be the same too. An id that earlier versions cut (``was``) may have stood for several entries, so
        its row is taken only with the same link and title, and only by one entry."""
        row = one(self.conn, "SELECT uid FROM items WHERE source=? AND kind='news' AND url=? AND (uid=? OR uid=? OR "
                             "json_extract(attrs, '$.entry')=?) AND (uid=? OR title=? OR NOT ?) ORDER BY uid=? DESC, id LIMIT 1",
                  (it.source, it.url, it.uid, it.attrs["entry"], it.attrs["entry"], it.uid, it.title, shared, it.uid))
        if row is None and it.was not in taken:  # by uid, its own index; one whose ``entry`` is another id is taken
            row = one(self.conn, "SELECT uid FROM items WHERE uid=? AND source=? AND kind='news' AND url=? AND title=? AND "
                                 "IFNULL(json_extract(attrs, '$.entry'), uid)=uid", (it.was, it.source, it.url, it.title))
        return str(row["uid"]) if row else it.uid

    def _new_taint(self, it: Item) -> bool:
        """True unless this item is already stored as tainted, with the same title and text and every code it
        carries now. An edited post is new content, so it counts again."""
        row = one(self.conn, "SELECT tainted, taint_codes, title, text FROM items WHERE uid=?", (it.uid,))
        if row is None or not row["tainted"] or row["title"] != it.title or row["text"] != it.text:
            return True
        return not set(it.taint_codes) <= set(filter(None, (row["taint_codes"] or "").split(",")))

    def _mark_gone(self, source: str, board: str, listed: set[str]) -> int:
        """Date the stored jobs of ``board`` that this complete reading no longer lists. A job that comes back is open
        again (``_store_item``)."""
        left = [r["id"] for r in rows(self.conn, "SELECT id, uid FROM items WHERE source=? AND kind='hiring' AND gone_at IS NULL "
                                                 "AND json_extract(attrs, '$.board')=?", (source, board)) if r["uid"] not in listed]
        self.conn.executemany("UPDATE items SET gone_at=? WHERE id=?", [(self.now(), i) for i in left])
        return len(left)

    def _incidents_left(self, source: str, listed: set[str]) -> None:
        """Mark the stored open incidents that this complete reading of the status page no longer lists. The page did not
        say how they ended, so ``status`` and ``resolved`` say ``unlisted``: no longer open (what the analysis asks of
        ``resolved``), and not known to be resolved. One that is listed again gets the page's own words back (``_store_item``)."""
        for r in rows(self.conn, "SELECT id, uid, attrs FROM items WHERE source=? AND kind='incident' AND gone_at IS NULL", (source,)):
            old = uj(r["attrs"])
            if r["uid"] in listed or old.get("resolved"):
                continue
            now = self.now()
            attrs = j({**old, "status": "unlisted", "resolved": "unlisted"})
            self.conn.executemany("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,?,?,?)",
                                  [(r["id"], now, k, j(old.get(k)), j("unlisted")) for k in ("resolved", "status")])
            self.conn.execute("UPDATE items SET gone_at=?, attrs=?, attrs_hash=? WHERE id=?",
                              (now, attrs, hashlib.sha256(attrs.encode()).hexdigest()[:16], r["id"]))

    def _reopen_outage(self, item_id: int) -> None:
        """The incident is open again, so the outage suggestions that ended with it are too: the newest of each profile, as
        ``accepted`` when a person had accepted it. The next build writes today's facts into it."""
        self.conn.execute(
            """UPDATE suggestions SET updated_at=?, status=CASE
                 WHEN (SELECT f.status FROM feedback f WHERE f.suggestion_id=suggestions.id ORDER BY f.id DESC LIMIT 1)='accepted' THEN 'accepted'
                 WHEN held_reason IS NOT NULL THEN 'held' ELSE 'new' END
               WHERE status='expired' AND id IN (SELECT MAX(s.id) FROM suggestions s, json_each(s.item_ids) i
                 WHERE s.kind='tool_outage' AND i.value=? GROUP BY s.profile)""", (self.now(), item_id))

    # -- a page that was cut off (cutpage) ----------------------------------------------------------
    def _ask_in_full(self, key: str) -> None:
        """Forget the answer's ETag, date and hash, so the next request is not conditional and its answer is read."""
        self.conn.execute("UPDATE fetch_state SET etag=NULL, last_modified=NULL, content_hash=NULL WHERE key=?", (key,))

    def _cut_of(self, name: str) -> dict:
        """In ``meta``, not ``sources.state``: a run holds that one and writes it back whole after the page is read."""
        row = one(self.conn, "SELECT value FROM meta WHERE key=?", (cutpage.STATE + name,))
        return uj(row["value"]) if row else {}

    def _set_cut(self, name: str, probe: dict) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (cutpage.STATE + name, j(probe)))

    def _cut_page(self, rep: IngestReport, fetched: Fetched, probe: dict, recovering: bool, config: str) -> IngestReport:
        name, key, now = rep.source, fetched.plan.key, self.now()
        cuts = [t for t in probe.get("cuts", []) if now - t < cutpage.WEEK_S]
        pages = probe.get("pages", {}) if recovering else {}
        spent = probe.get("spent", 0.0) if recovering else 0.0
        since = probe.get("since", now) if recovering else now
        if key not in pages or pages[key]["good"]:  # still cut, with no whole read between, is the same fault
            self._quarantine(name, fetched.plan.log_url or fetched.plan.url, ("cut_page",), "high", None, "cut_page")
            self._taint_event(name, "high", ("cut_page",))
            before = float(self.source(name)["reputation"])
            spent += before - self.adjust_reputation(name, self.rep.get("taint_high", -0.25))
            cuts.append(now)
        pages[key] = {"good": 0}
        self._set_cut(name, {"since": since, "cuts": cuts, "spent": spent, "pages": pages, "config": config})
        self._ask_in_full(key)
        self.conn.execute("UPDATE source_stats SET parse_fail=parse_fail+1 WHERE source=?", (name,))
        health = self._reevaluate_health(name, cut=True, credit=spent)
        if health == "suspect" and len(cuts) > cutpage.CUTS_A_WEEK:
            self.set_health(name, "suspect", cutpage.OFTEN)
        rep.codes.append("cut_page")
        rep.health_after = health
        rep.reputation = float(self.source(name)["reputation"])
        return rep

    def drop_cut_addresses(self, name: str, params: dict | None, planned: list[str]) -> None:
        """Stop waiting for a cut address that the source no longer plans, or it stays ``suspect`` for good. With none
        left, every planned address has to be read whole before the source is ``ok`` again."""
        probe = self._cut_of(name)
        pages = probe.get("pages")
        # only after a change of params: some adapters plan other addresses from one run to the next
        if not pages or not planned or set(pages) <= set(planned) or probe.get("config") == cutpage.config_mark(params):
            return
        kept = {k: v for k, v in pages.items() if k in planned}
        if not kept:
            kept = {k: {"good": 0} for k in planned}
            for k in planned:
                self._ask_in_full(k)  # a 304 would never count as a whole read
        self._set_cut(name, {**probe, "pages": kept})

    def _recovered(self, name: str, key: str) -> bool:
        """Count a whole read of a cut address. After ``CLEAN_READS`` of each, the source is ``ok`` again, gets back what
        the cut pages took and releases the items that waited."""
        row = self.source(name)
        probe = self._cut_of(name)
        if key not in probe["pages"]:
            return False
        probe["pages"][key]["good"] += 1
        if min(p["good"] for p in probe["pages"].values()) < cutpage.CLEAN_READS:
            self._set_cut(name, probe)
            return False
        self.adjust_reputation(name, probe["spent"] / self.scale(int(row["tier"])))
        self.set_health(name, "ok", f"recovered after a page cut off on {_day(probe['since'])}")
        released = self.conn.execute("UPDATE items SET held=0 WHERE source=? AND held=1 AND tainted=0 AND fetched_at>=?",
                                     (name, probe["since"])).rowcount
        self._set_cut(name, {"cuts": probe["cuts"]})  # kept a week, to count how often it happens
        self.policy_log.write({"event": "cut_recovered", "source": name, "released": released})
        return True

    def _store_item(self, it: Item, src: SourceConfig, fetched_at: float, *, held: bool) -> bool:
        attrs = dict(it.attrs)
        if it.tier is not None:
            attrs["tier"] = it.tier
        attrs_json = j(attrs)
        attrs_hash = hashlib.sha256(attrs_json.encode()).hexdigest()[:16]
        now = self.now()
        existing = one(self.conn, "SELECT id, kind, title, attrs, attrs_hash, held, tainted FROM items WHERE uid=?", (it.uid,))
        if existing is None:
            cur = self.conn.execute(
                """INSERT INTO items(uid, source, kind, title, url, text, published_at, first_seen_at, last_seen_at, attrs, attrs_hash,
                   legal_basis, person_data, tainted, taint_codes, held, fetched_at, source_url)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (it.uid, src.name, it.kind, it.title, it.url, it.text, it.published_at, now, now, attrs_json, attrs_hash,
                 it.legal_basis, int(it.person_data), int(it.tainted), ",".join(it.taint_codes), int(held), fetched_at, it.url))
            item_id = int(cur.lastrowid)
            created = True
        else:
            item_id = int(existing["id"])
            if existing["attrs_hash"] != attrs_hash:
                old = uj(existing["attrs"])
                if it.kind == "incident" and old.get("resolved") and not attrs.get("resolved"):
                    self._reopen_outage(item_id)
                for k in sorted(set(old) | set(attrs)):
                    if old.get(k) != attrs.get(k):
                        self.conn.execute("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,?,?,?)",
                                          (item_id, now, k, j(old.get(k)), j(attrs.get(k))))
            if existing["title"] != it.title:
                self.conn.execute("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,?,?,?)",
                                  (item_id, now, "title", existing["title"], it.title))
            # the adapter may read the same record differently now (a new role term makes a comment a hiring item)
            if existing["kind"] != it.kind:
                self.conn.execute("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,?,?,?)",
                                  (item_id, now, "kind", existing["kind"], it.kind))
            # a previously clean item never becomes un-held by a later suspect fetch; a held one is released on clean ingest
            # a source that stops telling when it was published ("Posted 30+ Days Ago") does not take the known day away
            self.conn.execute(
                """UPDATE items SET kind=?, title=?, url=?, text=?, published_at=COALESCE(?, published_at), last_seen_at=?, attrs=?, attrs_hash=?,
                   tainted=?, taint_codes=?, held=?, fetched_at=?, gone_at=NULL WHERE id=?""",
                (it.kind, it.title, it.url, it.text, it.published_at, now, attrs_json, attrs_hash, int(it.tainted),
                 ",".join(it.taint_codes), int(held), fetched_at, item_id))
            created = False
        keep = "" if it.published_at is not None or any(d.kind == "posted" for d in it.dates) else " AND kind<>'posted'"
        self.conn.execute(f"DELETE FROM item_dates WHERE item_id=?{keep}", (item_id,))  # noqa: S608 — a constant fragment
        for d in it.dates:
            self.conn.execute("INSERT OR IGNORE INTO item_dates(item_id, kind, at, end_at) VALUES (?,?,?,?)", (item_id, d.kind, d.at, d.end))
        for e in it.entities:
            eid = self._upsert_entity(e, src, fetched_at)
            if eid:
                cur = self.conn.execute("INSERT OR IGNORE INTO item_entities(item_id, entity_id, role) VALUES (?,?,?)",
                                        (item_id, eid, e.role or "subject"))
                if cur.rowcount:
                    self.conn.execute("UPDATE entities SET seen_events=seen_events+1 WHERE id=?", (eid,))
        return created

    def _upsert_entity(self, e, src: SourceConfig, fetched_at: float) -> int | None:
        if self.forgotten.has(e.type, name=e.name, domain=e.domain, key=e.key if e.type == "company" else None):
            return None
        if self.replaying and (had := one(self.conn, "SELECT id FROM entities WHERE key=?", (e.key,))) is not None:
            return int(had["id"])  # a new sample row may link to it; its dates and retention period stay
        if e.type == "person":
            fields, _ = self.policy.allow_store({"name": e.name, "title": e.title, "office_city": e.city, "country": e.country,
                                                 "company_domain": e.domain, "company": e.company, "handle": e.handle},
                                                source_adapter=src.adapter)
            if not fields:
                return None
            name, title, city, country, domain = (fields.get("name", ""), fields.get("title"), fields.get("office_city"),
                                                  fields.get("country"), fields.get("company_domain"))
            company, handle = fields.get("company"), fields.get("handle")
        else:
            name, title, city, country, domain, company, handle = e.name, e.title, e.city, e.country, e.domain, None, None
        retention = self.policy.retention_until(fetched_at) if e.type == "person" else None
        self.conn.execute(
            """INSERT INTO entities(type, key, name, title, domain, office_city, country, source, legal_basis, fetched_at, retention_until,
                                    company, handle, role)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET name=excluded.name, title=COALESCE(excluded.title, entities.title),
                 domain=COALESCE(excluded.domain, entities.domain), office_city=COALESCE(excluded.office_city, entities.office_city),
                 country=COALESCE(excluded.country, entities.country), fetched_at=excluded.fetched_at,
                 retention_until=excluded.retention_until, forgotten_at=NULL, company=COALESCE(excluded.company, entities.company),
                 handle=COALESCE(excluded.handle, entities.handle), role=COALESCE(excluded.role, entities.role)""",
            (e.type, e.key, name, title, domain, city, country, src.name, src.legal_basis, fetched_at, retention, company, handle, e.role))
        r = one(self.conn, "SELECT id FROM entities WHERE key=?", (e.key,))
        return int(r["id"]) if r else None

    def _store_candidates(self, source: str, cands: list[tuple[str, str, str]]) -> int:
        n = 0
        now = self.now()
        for host, example, reason in cands:
            host = host.lower()
            if not host or self.policy.host_denied(host) or self.forgotten.has("company", domain=host):
                continue
            self.conn.execute(
                """INSERT INTO candidates(host, example_url, found_in_source, reason, count, first_seen, last_seen)
                   VALUES (?,?,?,?,1,?,?) ON CONFLICT(host, found_in_source) DO UPDATE SET count=count+1, last_seen=excluded.last_seen""",
                (host, example, source, reason, now, now))
            n += 1
        return n

    def store_boards(self, source: str, boards: list[tuple[str, str, str, str | None]]) -> int:
        """Job boards linked in content, as board candidates (``sources boards``); never fetched from here. One mention
        per (board, page it was found on), so a page fetched again does not count twice. A forgotten company's board is not
        stored, nor a forgotten person's name as the company of one. Returns the new mentions."""
        n = 0
        now = self.now()
        for platform, board, url, company in boards:
            if company and self.forgotten.has("person", name=company):      # a poster's name can stand in for the company's
                company = None
            if self.forgotten.blocks_board(platform, board, company):
                continue
            if self.conn.execute("INSERT OR IGNORE INTO board_mentions(platform, board, url, seen_at) VALUES (?,?,?,?)",
                                 (platform, board, url, now)).rowcount:
                n += 1
                self.conn.execute(
                    """INSERT INTO board_candidates(platform, board, company, example_url, found_in_source, first_seen, last_seen)
                       VALUES (?,?,?,?,?,?,?) ON CONFLICT(platform, board) DO UPDATE SET last_seen=excluded.last_seen,
                       company=coalesce(board_candidates.company, excluded.company)""",
                    (platform, board, company, url, source, now, now))
            # The first company named sticks, unless a later page names one that matches the board and it doesn't
            # (a recruiter's own name first, the company's own post later). A page seen again can still correct it.
            if not (company and names_board(company, board)):
                continue
            had = one(self.conn, "SELECT id, company FROM board_candidates WHERE platform=? AND board=? COLLATE NOCASE",
                      (platform, board))
            if had and not names_board(had["company"], board):
                self.conn.execute("UPDATE board_candidates SET company=? WHERE id=?", (company, had["id"]))
        return n

    def _snapshot(self, source: str, items: list[Item]) -> None:
        payload = [{"uid": i.uid, "kind": i.kind, "title": i.title, "url": i.url, "published_at": i.published_at,
                    "dates": [{"kind": d.kind, "at": d.at, "end": d.end} for d in i.dates], "attrs": i.attrs} for i in items]
        now = self.now()
        self.conn.execute("INSERT INTO snapshots(source, taken_at, items_json, good) VALUES (?,?,?,1)", (source, now, j(payload)))
        # the old ones go in the hourly sweep (``erase.sweep``), which waits when the clock jumped

    def last_good_snapshot(self, source: str) -> dict | None:
        return one(self.conn, "SELECT * FROM snapshots WHERE source=? AND good=1 ORDER BY taken_at DESC LIMIT 1", (source,))

    # -- review -------------------------------------------------------------------------------------
    def clear(self, name: str) -> dict | None:
        row = self.source(name)
        if row is None:
            return None
        default = float(self.policy.tier(int(row["tier"]))["reputation"])
        new = default * float(self.rep.get("clear_factor", 0.8))
        self.conn.execute("UPDATE sources SET reputation=?, fail_count=0 WHERE name=?", (new, name))
        self.conn.execute("DELETE FROM taint_events WHERE source=?", (name,))
        self.conn.execute("DELETE FROM meta WHERE key=?", (cutpage.STATE + name,))
        self.set_health(name, "ok", "cleared by review")
        self.conn.execute("UPDATE items SET held=0 WHERE source=? AND tainted=0", (name,))
        self._forget_addresses(self.source(name))
        self.policy_log.write({"event": "review_clear", "source": name, "reputation": new})
        return self.source(name)

    def _forget_addresses(self, row: dict) -> None:
        """A review clears the per-address streaks, the streak of refused follow-up links, the streak of runs
        without a good answer and the floor's mark too (schedule): every address is asked again,
        and one ``address_gone`` line (change ``cleared``) is written for each that had been gone."""
        from .schedule import ADDRESSES, FLOOR, FOLLOWUPS, NO_ANSWER, gone_addresses  # schedule imports this module
        state = uj(row["state"])
        if not {ADDRESSES, FOLLOWUPS, FLOOR, NO_ANSWER} & state.keys():
            return
        _, gone = gone_addresses(state)
        state.pop(ADDRESSES, None)
        state.pop(FOLLOWUPS, None)
        state.pop(FLOOR, None)
        state.pop(NO_ANSWER, None)
        self.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), row["name"]))
        for g in gone:
            self.policy_log.write({"event": "address_gone", "change": "cleared", "source": row["name"], "address": g["address"],
                                   "status": g["status"], "since": g["since"]})

    def decay(self) -> int:
        """Weekly: reputation moves 10 % toward the tier default. Returns sources touched."""
        n = 0
        now = self.age_now()
        last = one(self.conn, "SELECT value FROM meta WHERE key='last_decay_at'")
        if last and now - float(last["value"]) < 7 * 86400:
            return 0
        for row in self.conn.execute(f"SELECT name, tier, reputation FROM sources WHERE name NOT IN ({UNREADABLE_SOURCES})").fetchall():  # noqa: S608
            default = float(self.policy.tier(int(row["tier"]))["reputation"])
            new = row["reputation"] + (default - row["reputation"]) * self.rep.get("decay_weekly", 0.10)
            self.conn.execute("UPDATE sources SET reputation=? WHERE name=?", (new, row["name"]))
            n += 1
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_decay_at', ?)", (str(now),))
        return n
