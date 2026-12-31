# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Suggestion builders (Phase 1: rules only) and the suggestions table.

A suggestion is never executed by the machine. It carries steps, reasons, evidence (exact
extracted fields with fetched_at), confidence, value, cost and timing; a human accepts,
dismisses or marks it done. Suggestions built on tainted or held evidence, or on a single
Tier >= 2 source above the corroboration value, are ``held`` and never leave the machine.
"""
from __future__ import annotations

import hashlib
import math
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..companies import AliasesError, Resolver, aliases_path, display_name, load_aliases, rollup
from ..config import Config
from ..db import UNREADABLE_SOURCES, j, one, rows, uj
from ..home import data_home
from ..logs import JsonlLog
from ..policy import Policy
from ..profiles import Profile
from . import embed, timing, value
from . import relevance as rel

DAY = 86400.0
OPEN_DAYS = {"hiring_signal_outreach": 30, "service_request_lead": 7}  # how long a posting counts from the day it was posted (or first seen)
TOP = 20              # `ninshubur suggest`'s list length; the exports and the page mark exploring against the same cut
LIVE = ("new", "held")
DECIDED = ("accepted", "dismissed", "done")
EVIDENCE_CAP = 5  # postings shown per company suggestion (the newest); the reasons give the total


@dataclass
class Suggestion:
    kind: str
    profile: str | None
    title: str
    steps: list[str]
    reasons: list[str]
    evidence: list[dict]
    confidence: float
    est_value: float
    est_cost: float
    cost_parts: dict
    deadline: float | None
    best_window: tuple[float, float] | None
    expires_at: float
    entity_keys: list[str]
    item_ids: list[int]
    status: str = "new"
    held_reason: str | None = None
    fingerprint: str = ""
    id: int | None = None

    @property
    def roi(self) -> float:
        return (self.est_value - self.est_cost) / max(self.est_cost, 1.0)


def fingerprint(kind: str, profile: str | None, entity_keys: list[str], generation: int = 0) -> str:
    """What a suggestion is about and for whom, no time in it. ``generation`` counts the rows that were there before: see
    ``Suggester._company_fingerprint`` (hiring) and ``Suggester._match_stored`` (every other kind) for when a new one starts."""
    raw = f"{kind}|profile:{profile or ''}|{'|'.join(sorted(entity_keys))}|g{generation}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _covered(date: str | None, decided: dict) -> bool:
    """Whether a decision still holds for the event as it is dated now: always, unless the date moved to a later day. A
    conference a person accepted and still has to act on is news on an earlier day too."""
    if date and decided["date"] and decided.get("kind") == "conference_prospecting" and decided.get("status") == "accepted":
        return date == decided["date"]
    return not (date and decided["date"] and date > decided["date"])


def _evidence(item: dict, src: dict | None, values: dict) -> dict:
    return {"url": item.get("url"), "fetched_at": item.get("fetched_at"), "source": item["source"],
            "tier": int(uj(item.get("attrs")).get("tier", src["tier"] if src else 3)),
            "values": {k: v for k, v in values.items() if v not in (None, "")}}


def _since(item: dict) -> tuple[float, str]:
    """The day an item counts from and what it is: "posted", or "first seen" when its source gives no date."""
    if item.get("published_at"):
        return item["published_at"], "posted"
    return item["first_seen_at"], "first seen"


def _where(attrs: dict) -> str | None:
    """Where a job is: ``location`` from a job board, ``place`` from a page the explorer read."""
    return attrs.get("location") or attrs.get("place")


def _short_places(where: str | None, most: int = 3) -> str | None:
    """The first places of a job open in many, for a sentence; the evidence keeps them all."""
    places = [p for p in (where or "").split("; ") if p]
    return where if len(places) <= most else f"{'; '.join(places[:most])} and {len(places) - most} more"


class Suggester:
    def __init__(self, conn: sqlite3.Connection, policy: Policy, cfg: Config, profiles: dict[str, Profile],
                 now: Callable[[], float] = time.time, home: Path | None = None):
        self.conn = conn
        self.policy = policy
        self.cfg = cfg
        self.profiles = profiles
        self.now = now
        self.corroboration_usd = float(min(cfg.get("corroboration_value_usd", default=300),
                                           policy.get("corroboration", "value_usd", default=300)))
        self._sources: dict[str, dict] = {}
        self.home = home
        self._aliases_mtime: float | None = None
        self._aliases_good: dict = {}
        self.aliases_error: str | None = None
        self.resolver: Resolver = self._load_resolver()
        self.last_regroup: dict = {}
        self._new_company_rows: dict[str, int] = {}
        self._rekey: dict[int, str] = {}   # stored row -> the key its company has now (``former_key``); written by build_all
        self._retire: set[int] = set()     # the spare live rows of a company that was stored as two; written by build_all

    def _load_resolver(self) -> Resolver:
        """Config, profiles and the aliases file; the file is read again when it changes (a running daemon).
        A malformed file never stops crawling or suggestions: the last good aliases (or none) stay in use,
        the error is printed once on stderr, logged once to logs/policy.jsonl, and kept in ``aliases_error``
        for `check` and `companies`."""
        path = aliases_path(self.home)
        try:
            mtime: float | None = path.stat().st_mtime
        except OSError:
            mtime = None
        self._aliases_mtime = mtime
        try:
            aliases = load_aliases(path)
        except AliasesError as e:
            msg = str(e)
            if msg != self.aliases_error:
                print(f"warning: {msg} (using the last good aliases until it is fixed)", file=sys.stderr)
                JsonlLog((self.home or data_home()) / "logs" / "policy.jsonl").write(
                    {"event": "aliases_error", "path": str(path), "detail": msg[:300]})
            self.aliases_error = msg
            aliases = self._aliases_good
        else:
            self.aliases_error = None
            self._aliases_good = aliases
        return Resolver(self.cfg, self.profiles, aliases, aliases_file=path)

    def refresh_resolver(self) -> Resolver:
        try:
            mtime: float | None = aliases_path(self.home).stat().st_mtime
        except OSError:
            mtime = None
        if mtime != self._aliases_mtime:
            self.resolver = self._load_resolver()
        return self.resolver

    # -- helpers --------------------------------------------------------------------------------
    def source(self, name: str) -> dict | None:
        if name not in self._sources:
            self._sources[name] = one(self.conn, f"SELECT * FROM sources WHERE name=? AND name NOT IN ({UNREADABLE_SOURCES})", (name,))  # noqa: S608
        return self._sources[name]

    def _tier(self, item: dict) -> int:
        t = uj(item.get("attrs")).get("tier")
        if t is not None:
            return int(t)
        s = self.source(item["source"])
        return int(s["tier"]) if s else 3

    def _reputation(self, item: dict) -> float:
        s = self.source(item["source"])
        return float(s["reputation"]) if s else 0.3

    def _calibration(self, kind: str) -> float:
        r = one(self.conn, "SELECT multiplier FROM calibration WHERE kind=?", (kind,))
        return float(r["multiplier"]) if r else 1.0

    def _items(self, kind: str, since: float | None = None) -> list[dict]:
        sql = ("SELECT i.*, GROUP_CONCAT(d.kind || ':' || d.at || ':' || COALESCE(d.end_at, '')) AS dates "
               "FROM items i LEFT JOIN item_dates d ON d.item_id=i.id WHERE i.kind=?")
        params: list = [kind]
        if since is not None:
            sql += " AND COALESCE(i.published_at, i.first_seen_at)>=?"
            params.append(since)
        sql += " GROUP BY i.id"
        return rows(self.conn, sql, params)

    @staticmethod
    def _dates(item: dict) -> dict[str, tuple[float, float | None]]:
        out: dict[str, tuple[float, float | None]] = {}
        for part in (item.get("dates") or "").split(","):
            if not part:
                continue
            k, at, end = part.split(":")
            out[k] = (float(at), float(end) if end else None)
        return out

    def _hold_reason(self, items: list[dict], tier: int, est_value: float, n_sources: int | None = None) -> str | None:
        if any(i["tainted"] for i in items):
            return "evidence_tainted"
        if any(i["held"] for i in items):
            return "source_suspect"
        n = len({i["source"] for i in items}) if n_sources is None else n_sources
        if tier >= 2 and n <= 1 and est_value > self.corroboration_usd:
            return "needs_corroboration"
        return None

    def _finish(self, s: Suggestion, items: list[dict], tier: int, n_sources: int | None = None) -> Suggestion:
        s.fingerprint = fingerprint(s.kind, s.profile, s.entity_keys)
        reason = self._hold_reason(items, tier, s.est_value, n_sources)
        if reason:
            s.status, s.held_reason = "held", reason
        return s

    def _profile_items(self, kind: str, profile: Profile, since: float | None, threshold_key: str = "relevance") -> list[tuple[dict, rel.Relevance]]:
        out = []
        now = self.now()
        items = self._items(kind, since)
        vecs: dict[int, list[float]] = {}
        anchors: list[list[float]] = []
        scale = None
        if self.cfg.get("relevance", "embeddings", "enabled", default=False):
            model = str(self.cfg.get("llm", "local", "embed_model", default="") or "")
            query, document = embed.prefixes(self.cfg)
            scale = embed.scale(self.conn, model, profile, prefix=query)  # no scale: the lexical formula, never a raw cosine
            anchors = embed.anchor_vectors(self.conn, model, profile, prefix=query) if scale else []
            vecs = embed.cached(self.conn, model, items, prefix=document) if anchors else {}
        for it in items:
            text = f"{it['title']} {it.get('text') or ''} {' '.join(str(v) for v in uj(it.get('attrs')).values() if isinstance(v, str))}"
            r = rel.score(text, it["kind"], it.get("published_at"), self._reputation(it), profile, now,
                          embedding=embed.rescale(embed.similarity(vecs.get(int(it["id"])), anchors), scale))
            if r.score >= profile.thresholds.get(threshold_key, 0.55):
                out.append((it, r))
        return out

    # -- builders -------------------------------------------------------------------------------
    def build_cfp_submit(self, profile: Profile) -> list[Suggestion]:
        now = self.now()
        out = []
        for it in self._items("event"):
            d = self._dates(it)
            if "cfp_deadline" not in d:
                continue
            deadline = d["cfp_deadline"][0]
            if not (now + 3 * DAY <= deadline <= now + 90 * DAY):
                continue
            attrs = uj(it["attrs"])
            topic_hit = attrs.get("topic") in {t.lower() for t in profile.topics}
            geo_hit = profile.matches_city(attrs.get("city")) or profile.matches_country(attrs.get("country"))
            lex, matched, _ = rel.lexical(it["title"], profile)
            if not (topic_hit or geo_hit or lex > 0):
                continue
            w = timing.cfp(deadline, now)
            tier = self._tier(it)
            conf = value.confidence(self._reputation(it), 1.0, 1, tier, self.policy)
            relevance = max(0.6 if topic_hit else 0.0, 0.5 if geo_hit else 0.0, lex)
            est = value.estimate("cfp_submit", cfg=self.cfg, policy=self.policy, tier=tier, profile_weight=profile.weight("cfp_submit"),
                                 relevance=relevance, conf=conf, timing_factor=w.factor(now), minutes=value.minutes_for("cfp_submit", self.cfg, 120),
                                 calibration=self._calibration("cfp_submit"))
            reasons = [f"CFP closes {_d(deadline)} ({(deadline - now) / DAY:.0f} days)",
                       (f"match: {'topic ' + str(attrs.get('topic')) if topic_hit else ''}{' city/country' if geo_hit else ''}"
                        f"{' keywords ' + ', '.join(matched) if matched else ''}").strip(),
                       est.formula]
            s = Suggestion(kind="cfp_submit", profile=profile.name, title=f"Submit a talk to {it['title']}",
                           steps=[f"Draft an abstract from the top pains: {', '.join(profile.pains[:3]) or 'see profile'}",
                                  f"Submit via {attrs.get('cfpUrl') or it['url']} before {_d(deadline - DAY)}",
                                  "Note the decision date in the calendar feed"],
                           reasons=reasons, evidence=[_evidence(it, self.source(it["source"]), {
                               "name": it["title"], "cfpEndDate": _d(deadline),
                               "startDate": _d(d.get("event_start", (0, None))[0]) if "event_start" in d else None,
                               "city": attrs.get("city"), "cfpUrl": attrs.get("cfpUrl")})],
                           confidence=conf, est_value=est.value, est_cost=est.cost, cost_parts=est.cost_parts, deadline=deadline,
                           best_window=(w.start, w.end), expires_at=deadline, entity_keys=[f"event:{it['uid']}"], item_ids=[it["id"]])
            out.append(self._finish(s, [it], tier))
        return out

    def _prospects(self, event_uid: str) -> tuple[list[dict], list[dict], list[dict]]:
        """(pages, persons, orgs) crawled for an event: entities linked to its prospect_page items."""
        pages = rows(self.conn, "SELECT * FROM items WHERE kind='prospect_page' AND json_extract(attrs, '$.event_uid')=? ORDER BY id", (event_uid,))
        if not pages:
            return [], [], []
        ids = [p["id"] for p in pages]
        q = f"""SELECT e.*, ie.role AS link_role, i.held AS page_held, i.tainted AS page_tainted FROM entities e
                JOIN item_entities ie ON ie.entity_id=e.id JOIN items i ON i.id=ie.item_id
                WHERE ie.item_id IN ({','.join('?' * len(ids))}) AND e.forgotten_at IS NULL"""  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
        ents = rows(self.conn, q, ids)
        persons = [e for e in ents if e["type"] == "person"]
        orgs = [e for e in ents if e["type"] == "company"]
        return pages, persons, orgs

    def build_conference_prospecting(self, profile: Profile) -> list[Suggestion]:
        now = self.now()
        out = []
        for it in self._items("event"):
            d = self._dates(it)
            if "event_start" not in d:
                continue
            start, end = d["event_start"]
            end = end or start
            attrs = uj(it["attrs"])
            if now <= start <= now + 90 * DAY:
                phase = "upcoming"
                w = timing.Window(max(now, start - 28 * DAY), max(now, start - 7 * DAY), min(start, max(now + DAY, start - 7 * DAY)))
                expires = end + DAY
            elif end + (DAY if end % DAY == 0 else 0) <= now and now - end <= 180 * DAY:  # a day alone lasts to its end
                phase = "held"
                w = timing.Window(now, now + 21 * DAY, None)
                expires = now + 45 * DAY
            else:
                continue
            pages, persons, orgs = self._prospects(it["uid"])
            if not pages or (len(orgs) < 1 and len(persons) < 3):
                continue
            city_hit = profile.matches_city(attrs.get("city"))
            country_hit = profile.matches_country(attrs.get("country"))
            topic_hit = str(attrs.get("topic", "")).lower() in {t.lower() for t in profile.topics}
            geo_rel = 1.0 if city_hit else (0.85 if country_hit else (0.7 if topic_hit else 0.5))
            matched_orgs = [o for o in orgs if profile.company_by_name(o["name"]) or (o.get("domain") and profile.company_by_key(f"company:{o['domain']}"))]
            matched_people = [p for p in persons if p.get("title") and any(rel.title_in(t, p["title"]) for t in profile.titles)]
            paid = [o for o in orgs if o.get("link_role") in ("sponsor", "exhibitor", "partner")]
            n_matched = len(matched_orgs) + len(matched_people)
            match_ratio = min(1.0, 0.5 + 0.5 * n_matched / max(1, len(paid) + len(persons)) + 0.1 * min(5, n_matched))
            scale = min(2.0, math.log2(1 + len(paid) + len(orgs) + len(persons) / 5))
            tier = 2
            agree = max([int(e.get("seen_events") or 1) for e in orgs + persons] + [1])
            conf = value.confidence(self._reputation(pages[0]), 0.9, agree, tier, self.policy)
            minutes = min(120.0, value.minutes_for("conference_prospecting", self.cfg, 20) + 3 * n_matched)
            est = value.estimate("conference_prospecting", cfg=self.cfg, policy=self.policy, tier=tier,
                                 profile_weight=profile.weight("conference_prospecting"), relevance=round(geo_rel * match_ratio * scale / 2, 3),
                                 conf=conf, timing_factor=w.factor(now), minutes=minutes, calibration=self._calibration("conference_prospecting"))
            where = attrs.get("city") or attrs.get("country") or "online"
            matched_note = f" ({', '.join(o['name'] for o in matched_orgs[:5])} match the profile)" if matched_orgs else ""
            if phase == "upcoming":
                title = f"Prospect {it['title']} ({where}, {_d(start)}): {len(paid)} paying companies, {len(persons)} speakers"
                steps = [f"Shortlist the sponsors/exhibitors{matched_note}",
                         f"Pick speakers with profile titles{' (' + ', '.join(p['name'] for p in matched_people[:5]) + ')' if matched_people else ''}",
                         f"Send a short pre-event note between {_d(w.start)} and {_d(w.end)}; verify each contact before writing",
                         "Offer a meeting during the event week; mark done with the outcome"]
                reason0 = f"{it['title']} starts {_d(start)} in {where}; {len(paid)} companies paid for presence, {len(persons)} speakers listed"
            else:
                title = f"Follow up {it['title']} ({where}, held {_d(end)}): {len(paid)} paying companies, {len(persons)} speakers"
                steps = [f"Shortlist the companies that paid for a stand or sponsorship{matched_note}",
                         "Angle: measurable pipeline versus what the event cost them; ask what the event delivered",
                         f"Send between {_d(w.start)} and {_d(w.end)}; follow up two weeks later",
                         "Speakers with profile titles are secondary targets; verify each contact before writing"]
                reason0 = f"{it['title']} was held {_d(end)} in {where}; {len(paid)} companies paid for presence, {len(persons)} speakers listed"
            reasons = [reason0,
                       f"profile match: {len(matched_orgs)} target companies, {len(matched_people)} speakers with target titles; "
                       f"geo/topic factor {geo_rel:.2f}",
                       "every prospect is unverified (Tier 2 page content): confirm role and company before contact",
                       est.formula]
            evidence = [_evidence(pg, self.source(pg["source"]), {"page": pg["url"], "persons": uj(pg["attrs"]).get("persons"),
                                                                 "orgs": uj(pg["attrs"]).get("orgs"), "layer": uj(pg["attrs"]).get("layer")})
                        for pg in pages]
            evidence.insert(0, _evidence(it, self.source(it["source"]), {"name": it["title"], "startDate": _d(start), "city": attrs.get("city"),
                                                                        "country": attrs.get("country")}))
            s = Suggestion(kind="conference_prospecting", profile=profile.name, title=title, steps=steps, reasons=reasons, evidence=evidence,
                           confidence=conf, est_value=est.value, est_cost=est.cost, cost_parts=est.cost_parts, deadline=w.deadline,
                           best_window=(w.start, w.end), expires_at=expires, entity_keys=[f"event:{it['uid']}", phase],
                           item_ids=[it["id"]] + [pg["id"] for pg in pages])
            out.append(self._finish(s, [it] + pages, tier))
        return out

    def build_service_request_lead(self, profile: Profile) -> list[Suggestion]:
        now = self.now()
        out = []
        for it, r in self._profile_items("service_request", profile, now - OPEN_DAYS["service_request_lead"] * DAY):
            posted, how = _since(it)
            w = timing.social_request(posted, now)
            tier = self._tier(it)
            conf = value.confidence(self._reputation(it), 0.8, 1, tier, self.policy)
            est = value.estimate("service_request_lead", cfg=self.cfg, policy=self.policy, tier=tier,
                                 profile_weight=profile.weight("service_request_lead"), relevance=r.score, conf=conf,
                                 timing_factor=w.factor(now), minutes=value.minutes_for("service_request_lead", self.cfg, 10),
                                 calibration=self._calibration("service_request_lead"))
            attrs = uj(it["attrs"])
            s = Suggestion(kind="service_request_lead", profile=profile.name, title=f"Reply to a request: {it['title'][:70]}",
                           steps=["Read the post and reply only through the contact method given in the post itself",
                                  "Lead with the matching pain and one concrete result; no attachments, no tracking links",
                                  f"Send before {_d(w.end)}; mark done with the outcome"],
                           reasons=[f"matched {', '.join(r.matched)} (relevance {r.score:.2f})",
                                    f"{how} {_d(posted)} by {attrs.get('author', '?')}; classification {attrs.get('classification', '?')}",
                                    est.formula],
                           evidence=[_evidence(it, self.source(it["source"]), {
                               "author": attrs.get("author"), "created_at" if how == "posted" else "first_seen": _d(posted),
                               "classification": attrs.get("classification")})],
                           confidence=conf, est_value=est.value, est_cost=est.cost, cost_parts=est.cost_parts, deadline=w.deadline,
                           best_window=(w.start, w.end), expires_at=w.deadline or now + 7 * DAY, entity_keys=[f"item:{it['uid']}"], item_ids=[it["id"]])
            out.append(self._finish(s, [it], tier))
        return out

    def build_hiring_signal_outreach(self, profile: Profile) -> list[Suggestion]:
        """One suggestion per company and profile, over every qualifying posting of the last 30 days."""
        now = self.now()
        resolver = self.resolver
        targets: dict[str, dict] = {}
        for t in profile.target_companies:
            k = resolver.key_for_target(t)
            if k:
                targets.setdefault(k, t)
        groups: dict[str, list[dict]] = {}
        for it in self._items("hiring", now - OPEN_DAYS["hiring_signal_outreach"] * DAY):
            if it["gone_at"] is not None:  # it left its board: not an open posting any more
                continue
            res = resolver.resolve(it)
            if res is None:
                continue
            attrs = uj(it["attrs"])
            posted, how = _since(it)
            company = targets.get(res.key)
            lex, matched, negatives = rel.lexical(it["title"], profile)
            title_hit = any(rel.title_in(t, it["title"]) for t in profile.titles)
            roles = [r for r in (attrs.get("roles") or []) if isinstance(r, str)]
            if not (company or lex > 0 or title_hit or roles) or negatives:
                continue
            groups.setdefault(res.key, []).append({
                "it": it, "res": res, "attrs": attrs, "company": company, "matched": matched, "lex": lex, "title_hit": title_hit,
                "roles": roles, "posted": posted, "how": how,
                "relevance": max(0.75 if company else 0.0, lex, 0.6 if title_hit else 0.0, 0.5 if roles else 0.0)})
        known = self._company_rows(profile.name)
        for key, group in sorted(groups.items()):   # what was decided under the company's former key stays with it
            for old in sorted({k for x in group if (k := resolver.former_key(x["it"]))} - groups.keys()):
                if moved := known.pop(j([old]), []):
                    self._rekey.update({int(r["id"]): key for r in moved})
                    here = known.get(j([key]), [])
                    # Stored as two: one live row stays, and a decision on either of the two wins over a new one.
                    decided_here, decided_there = (any(r["status"] in DECIDED for r in side) for side in (here, moved))
                    spare = here if decided_there and not decided_here else (
                        moved if decided_here or any(r["status"] in LIVE for r in here) else [])
                    lost = {int(r["id"]) for r in spare if here and r["status"] in LIVE}
                    self._retire |= lost
                    known[j([key])] = sorted(({**r, "status": "expired"} if r["id"] in lost else r for r in here + moved),
                                             key=lambda r: -r["id"])
        out = []
        for key in sorted(groups):
            # A held job the explorer found speaks for a company only when no other source does: beside a job board's own
            # postings it is mostly the same job read twice, and it would put the whole suggestion on hold.
            others = [x for x in groups[key] if not (x["it"]["source"] == "explorer" and x["it"]["held"])]
            g = sorted(others or groups[key], key=lambda x: (-x["posted"], x["it"]["id"]))  # newest first
            newest, n = g[0], len(g)
            best = max(g, key=lambda x: x["relevance"])  # ties: the newest
            items = [x["it"] for x in g]
            tiers = {x["it"]["id"]: self._tier(x["it"]) for x in g}
            # Untrusted items (a domain or name read from a post) join for grouping and evidence but never move
            # trust: with trusted items, tier, reputation and corroboration come from those only; without, from
            # the least trusted posting, and claims never corroborate each other (one source).
            trusted = [x for x in g if x["res"].trusted]
            basis = [x["it"] for x in trusted] or items
            tier = max(tiers[i["id"]] for i in basis)
            sources = sorted({i["source"] for i in items})
            n_sources = len({i["source"] for i in basis}) if trusted else 1
            conf = value.confidence(min(self._reputation(i) for i in basis), 1.0, n_sources, tier, self.policy)
            relevance = best["relevance"]
            posted, how = newest["posted"], newest["how"]
            w = timing.hiring_post(posted)
            est = value.estimate("hiring_signal_outreach", cfg=self.cfg, policy=self.policy, tier=tier,
                                 profile_weight=profile.weight("hiring_signal_outreach"), relevance=relevance, conf=conf,
                                 timing_factor=w.factor(now), minutes=value.minutes_for("hiring_signal_outreach", self.cfg, 15),
                                 calibration=self._calibration("hiring_signal_outreach"))
            company = next((x["company"] for x in g if x["company"]), None)
            name = (company or {}).get("name") or display_name([(x["res"], float(x["it"]["first_seen_at"]), int(x["it"]["id"])) for x in g])
            matched = sorted({m for x in g for m in x["matched"]})
            roles = sorted({r for x in g for r in x["roles"]})
            where = _short_places(_where(newest["attrs"])) or "unknown location"
            shown = g[:EVIDENCE_CAP]
            weakest = max(g, key=lambda x: (tiers[x["it"]["id"]], x["posted"]))
            if tiers[weakest["it"]["id"]] > max(tiers[x["it"]["id"]] for x in shown):
                shown = shown + [weakest]  # the badge must show the least trusted evidence

            def values(x: dict, name: str = name, trusted: bool = trusted) -> dict:
                v = {"title": x["it"]["title"], "location": _where(x["attrs"]), x["how"].replace(" ", "_"): _d(x["posted"]), "company": name}
                if trusted and not x["res"].trusted:
                    v["match"] = "name only, unverified"
                return v
            s = Suggestion(kind="hiring_signal_outreach", profile=profile.name,
                           title=f"{name} is hiring: {newest['it']['title']}" if n == 1 else f"{name} is hiring: {n} roles ({best['it']['title']})",
                           steps=[f"Reference the posting ({newest['it']['url']}) and what the hire implies about their pipeline",
                                  "Offer the service the hire implies (e.g. outsourced outbound while they staff up)",
                                  f"Send between {_d(w.start)} and {_d(w.end)}, Tue-Thu morning local time"],
                           reasons=[("target company " + name) if company
                                    else (f"title matches profile ({', '.join(matched) or 'title'})" if any(x["lex"] > 0 or x["title_hit"] for x in g)
                                          else f"hiring for {', '.join(roles)}: roles that imply an outbound need"),
                                    f"{how} {_d(posted)} in {where}" if n == 1 else
                                    (f"{n} open postings in 30 days from {', '.join(sources)}; newest {how} {_d(posted)} in {where}"
                                     + (f"; evidence lists the {len(shown)} most recent" if n > len(shown) else "")),
                                    est.formula],
                           evidence=[_evidence(x["it"], self.source(x["it"]["source"]), values(x)) for x in shown],
                           confidence=conf, est_value=est.value, est_cost=est.cost, cost_parts=est.cost_parts, deadline=w.deadline,
                           best_window=(w.start, w.end), expires_at=w.deadline or now + 30 * DAY,
                           entity_keys=[key], item_ids=sorted(i["id"] for i in items))
            self._finish(s, items, tier, n_sources)  # any tainted or held posting in the group still holds it
            s.fingerprint = self._company_fingerprint(s, known.get(j(s.entity_keys)), basis)
            out.append(s)
        return out

    def _company_rows(self, profile: str) -> dict[str, list[dict]]:
        """Per-company hiring rows of one profile, newest first, with the time of the last human decision."""
        out: dict[str, list[dict]] = {}
        for r in rows(self.conn, """SELECT s.id, s.fingerprint, s.status, s.entity_keys, s.updated_at, (SELECT MAX(f.at) FROM feedback f
                                    WHERE f.suggestion_id=s.id) AS decided_at FROM suggestions s
                                    WHERE s.kind='hiring_signal_outreach' AND s.profile=? ORDER BY s.id DESC""", (profile,)):
            if not any(k.startswith("job:") for k in uj(r["entity_keys"], [])):
                out.setdefault(r["entity_keys"], []).append(r)
        return out

    @staticmethod
    def _company_fingerprint(s: Suggestion, known: list[dict] | None, items: list[dict]) -> str:
        """One live suggestion per company and profile. The fingerprint has no week bucket, so a new posting
        updates the live row instead of adding one. After a person decided (accepted, dismissed, done) the
        decision sticks until a posting first seen after it arrives (``items``: the trusted postings when the
        group has any, so a name-only post cannot resurface a dismissed company); after an expiry, any
        qualifying posting is new. Then a new generation starts, as a new posting started a new suggestion
        before. A decision without a feedback row counts from the row's last update."""
        gen = len(known or [])
        if known:
            # a row that only expired does not hide a decision before it
            latest = next((r for r in known if r["status"] != "expired"), known[0])
            if latest["status"] in LIVE:
                return latest["fingerprint"]
            if latest["status"] != "expired":
                decided = float(latest["decided_at"] or latest["updated_at"] or 0.0)
                if not any(float(i["first_seen_at"]) > decided for i in items):
                    return latest["fingerprint"]
        return fingerprint(s.kind, s.profile, s.entity_keys, gen)

    def build_tool_outage(self, profile: Profile) -> list[Suggestion]:
        now = self.now()
        out = []
        tools = profile.tool_ids()
        for it in self._items("incident"):
            attrs = uj(it["attrs"])
            provider = str(attrs.get("provider", "")).lower()
            if attrs.get("resolved") or attrs.get("impact") not in ("major", "critical"):
                continue
            if not any(t and (t in provider or provider in t) for t in tools):
                continue
            w = timing.outage(now)
            tier = self._tier(it)
            conf = value.confidence(self._reputation(it), 1.0, 1, tier, self.policy)
            est = value.estimate("tool_outage", cfg=self.cfg, policy=self.policy, tier=tier, profile_weight=profile.weight("tool_outage"),
                                 relevance=1.0, conf=conf, timing_factor=1.0, minutes=value.minutes_for("tool_outage", self.cfg, 0),
                                 calibration=self._calibration("tool_outage"))
            at, how = _since(it)
            if "incident_started" in (d := self._dates(it)):
                at, how = d["incident_started"][0], "posted"
            how = "started" if how == "posted" else how
            s = Suggestion(kind="tool_outage", profile=profile.name, title=f"{provider} incident: {it['title']}",
                           steps=["Pause work that depends on this provider or switch to the configured fallback",
                                  f"Watch {it['url']} for resolution; this suggestion expires itself when the incident resolves"],
                           reasons=[f"{attrs.get('impact')} impact, status {attrs.get('status')}, {how} {_d(at)}", est.formula],
                           evidence=[_evidence(it, self.source(it["source"]), {
                               "name": it["title"], "status": attrs.get("status"),
                               "impact": attrs.get("impact"), "created_at" if how == "started" else "first_seen": _d(at)})],
                           confidence=conf, est_value=est.value, est_cost=est.cost, cost_parts=est.cost_parts, deadline=None,
                           best_window=(w.start, w.end), expires_at=now + 3 * DAY, entity_keys=[f"incident:{it['uid']}"], item_ids=[it["id"]])
            out.append(self._finish(s, [it], tier))
        return out

    BUILDERS = ("build_cfp_submit", "build_conference_prospecting", "build_service_request_lead", "build_hiring_signal_outreach", "build_tool_outage")

    # -- orchestration ----------------------------------------------------------------------------
    def build_all(self, *, age_now: float | None = None) -> list[Suggestion]:
        """Build and store every suggestion, then retire the old ones. The daemon passes the time it believes
        (``clockwatch``), by which they expire: an expired suggestion does not come back."""
        rollup(self.conn, self.refresh_resolver(), self.policy, self.now())  # company signals first, cheap and idempotent
        built: list[Suggestion] = []
        for profile in self.profiles.values():
            for name in self.BUILDERS:
                built.extend(getattr(self, name)(profile))
        self._new_company_rows = {}
        for sid, key in self._rekey.items():
            self.conn.execute("UPDATE suggestions SET entity_keys=? WHERE id=?", (j([key]), sid))
        for sid in self._retire:
            self.conn.execute("UPDATE suggestions SET status='expired', updated_at=? WHERE id=? AND status IN ('new','held')",
                              (self.now(), sid))
        self._rekey, self._retire = {}, set()
        self._upsert(built)
        self._cap_accepted()
        self.last_regroup = self.regroup(built)
        self.expire(age_now)
        return built

    def regroup(self, built: list[Suggestion] | None = None, *, dry_run: bool = False) -> dict:
        """Retire hiring rows the per-company suggestions replace.

        Per-posting rows of earlier versions (``entity_keys`` with a ``job:`` key) still ``new``/``held`` whose
        posting a company suggestion of the same profile now covers are expired. So are live company rows
        whose postings all moved to a different key (an alias added later). Never deleted, never a row a
        person decided. ``dry_run`` builds in memory and only counts, including the company rows the
        rebuild will create (per profile) and the old rows already past their own expiry date."""
        if built is None:
            self.refresh_resolver()
            built = [s for p in self.profiles.values() for s in self.build_hiring_signal_outreach(p)]
        built = [s for s in built if s.kind == "hiring_signal_outreach"]
        now = self.now()
        cover: dict[tuple[str | None, int], str] = {}
        for s in built:
            for iid in s.item_ids:
                cover[(s.profile, iid)] = s.entity_keys[0]
        built_keys = {(s.profile, s.entity_keys[0]) for s in built}
        allrows = rows(self.conn, "SELECT id, fingerprint, profile, status, entity_keys, item_ids, expires_at FROM suggestions "
                                  "WHERE kind='hiring_signal_outreach' ORDER BY id")
        old, moved = [], []
        for r in allrows:
            keys = [str(k) for k in uj(r["entity_keys"], [])]
            if any(k.startswith("job:") for k in keys):
                old.append(r)
            elif int(r["id"]) not in self._rekey and r["status"] in LIVE and keys and (r["profile"], keys[0]) not in built_keys:
                ids = [int(i) for i in uj(r["item_ids"], [])]
                if ids and all(cover.get((r["profile"], i)) not in (None, keys[0]) for i in ids):
                    moved.append(r)
        live = [r for r in old if r["status"] in LIVE]
        expire: list[int] = []
        companies: set[str] = set()
        for r in live:
            keys = {cover.get((r["profile"], int(i))) for i in uj(r["item_ids"], [])} - {None}
            if keys:
                expire.append(int(r["id"]))
                companies |= keys  # type: ignore[arg-type]
        rest = [r for r in live if int(r["id"]) not in expire]
        by_date = sum(1 for r in rest if r["expires_at"] < now)
        if dry_run:
            existing = {r["fingerprint"] for r in allrows}
            new_rows: dict[str, int] = {}
            for s in built:
                if s.fingerprint not in existing:
                    new_rows[str(s.profile)] = new_rows.get(str(s.profile), 0) + 1
        else:
            new_rows = dict(self._new_company_rows)
        ids = expire + [int(r["id"]) for r in moved]
        if ids and not dry_run:
            self.conn.execute(f"UPDATE suggestions SET status='expired', updated_at=? WHERE status IN ('new','held') "  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                              f"AND id IN ({','.join('?' * len(ids))})", [now, *ids])
        return {"live_per_posting": len(live), "expire": len(expire), "companies": len(companies),
                "new_rows": dict(sorted(new_rows.items())), "moved": len(moved),
                "stay_live": len(rest) - by_date, "past_expiry": by_date,
                "decided_untouched": sum(1 for r in old if r["status"] in DECIDED)}

    def _event_rows(self) -> dict[tuple, list[dict]]:
        """The stored rows of every kind but hiring, newest first, by kind, profile and what they are about. ``date`` is the day
        that makes it another occasion when it moves later: a call's deadline, a conference's start. It is read from the first
        evidence, which on a decided row stays the one decided on (:meth:`_follow_deadline`). ``decided``: a person decided it,
        also when the outage it was about ended later."""
        judged = {int(r["suggestion_id"]) for r in rows(self.conn, "SELECT DISTINCT suggestion_id FROM feedback")}
        out: dict[tuple, list[dict]] = {}
        for r in rows(self.conn, """SELECT id, fingerprint, kind, profile, status, entity_keys, deadline,
                                    CASE kind WHEN 'conference_prospecting' THEN json_extract(evidence, '$[0].values.startDate')
                                              WHEN 'cfp_submit' THEN json_extract(evidence, '$[0].values.cfpEndDate') END AS date
                                    FROM suggestions WHERE kind!='hiring_signal_outreach' ORDER BY id DESC"""):
            if r["date"] is None and r["kind"] == "cfp_submit" and r["deadline"]:
                r["date"] = _d(r["deadline"])
            r["decided"] = r["status"] in DECIDED or (r["status"] == "expired" and int(r["id"]) in judged)
            out.setdefault((r["kind"], r["profile"], *sorted(uj(r["entity_keys"], []))), []).append(r)
        return out

    def _match_stored(self, built: list[Suggestion]) -> set[str]:
        """One suggestion per event and profile: give each built one the fingerprint of the stored row it continues, and
        return those rows that are expired but were never decided (they come back as themselves).

        A decision holds until the event's date moves to a later day, or an accepted conference to any other day; then a new
        suggestion starts, once. An undecided row
        follows the event, whatever its date does. Matching reads the event and the profile from the row, not its
        fingerprint, so rows of earlier versions (one per week, fingerprints without the profile) are continued as they are.
        The live copies those versions left are expired here, never deleted, also for events nothing was built for today."""
        stored = self._event_rows()
        revive: set[str] = set()
        keep: dict[tuple, str] = {}
        for s in built:
            if s.kind == "hiring_signal_outreach":
                continue
            key = (s.kind, s.profile, *sorted(s.entity_keys))
            known = stored.get(key, [])
            date = s.evidence[0]["values"].get("startDate") if s.kind == "conference_prospecting" else (
                _d(s.deadline) if s.kind == "cfp_submit" else None)
            decided = [r for r in known if r["decided"] and _covered(date, r)]
            # an accepted row first: its calendar entry has to follow the event
            row = (next((r for r in decided if r["status"] == "accepted"), None) or next(iter(decided), None)
                   or next((r for r in known if r["status"] in LIVE), None)
                   or next((r for r in known if r["status"] == "expired" and not r["decided"]), None))
            if row and row["status"] == "accepted" and s.kind == "cfp_submit" and s.status == "held":
                row = self._follow_held(s, row, known, decided)
            s.fingerprint = row["fingerprint"] if row else fingerprint(s.kind, s.profile, s.entity_keys, len(known))
            if row and row["status"] == "expired" and not row["decided"]:
                revive.add(s.fingerprint)
            keep[key] = s.fingerprint
        copies = []
        for key, known in stored.items():
            live = [r for r in known if r["status"] in LIVE]
            if key not in keep:
                open_ = [r for r in live if not any(d["decided"] and _covered(r["date"], d) for d in known)]
                keep[key] = open_[0]["fingerprint"] if open_ else ""
            copies += [r["id"] for r in live if r["fingerprint"] != keep[key]]
        if copies:  # one statement, so also thousands of them are one write
            self.conn.execute("UPDATE suggestions SET status='expired', updated_at=? WHERE status IN ('new','held') "
                              "AND id IN (SELECT value FROM json_each(?))", (self.now(), j(copies)))
        return revive

    def _follow_held(self, s: Suggestion, row: dict, known: list[dict], decided: list[dict]) -> dict | None:
        """The stored row that a held call ``s`` continues when the person accepted the call (``row``), None for a new one.

        An earlier deadline gets into the accepted row, or the calendar would show a day that is too late: only the date, a
        parsed number, never text of a source on hold. A later one doesn't, so nobody loses the day they planned with. Either
        way the held suggestion is stored beside the accepted one while its day differs, unless a person decided that too."""
        day, shown = _d(s.deadline), _d(row["deadline"])
        if day < shown and s.best_window:
            old = one(self.conn, "SELECT steps, reasons FROM suggestions WHERE id=?", (row["id"],)) or {}
            before, after = f" before {_d(row['deadline'] - DAY)}", f" before {_d(s.deadline - DAY)}"
            steps = [x.removesuffix(before) + after if x.endswith(before) else x for x in uj(old.get("steps"), [])]
            reasons = [s.reasons[0] if x.startswith("CFP closes ") else x for x in uj(old.get("reasons"), [])]
            self.conn.execute("UPDATE suggestions SET deadline=?, best_window_end=?, expires_at=?, steps=?, reasons=?, updated_at=? "
                              "WHERE id=? AND status='accepted'",
                              (s.deadline, s.best_window[1], s.expires_at, j(steps), j(reasons), self.now(), row["id"]))
        if day == shown == row["date"]:
            return row
        later = next((r for r in decided if r["status"] != "accepted" and r["id"] > row["id"]), None)
        return (later or next((r for r in known if r["status"] in LIVE), None)
                or next((r for r in known if r["status"] == "expired" and not r["decided"]), None))

    def _follow_deadline(self, s: Suggestion) -> bool:
        """Whether the decided row ``s`` continues has to be written again: only an accepted call for papers whose deadline is
        now another day than its text was written for, not later than the day it was accepted for. ``s`` then keeps the start of the accepted window, and
        the evidence decided on stays first, with today's after it. Everything else a person decided stays as it was then:
        text that turned tainted or held since must not get into the calendar, and a window that starts "now" must not move
        on with every build."""
        if s.kind != "cfp_submit" or s.status == "held" or s.best_window is None:
            return False
        row = one(self.conn, "SELECT status, deadline, best_window_start, evidence FROM suggestions WHERE id=?", (s.id,))
        if row is None or row["status"] != "accepted":
            return False
        seen = uj(row["evidence"], [])
        # a date taken over during a hold (_follow_held) left the evidence alone: the text of that day is still to come
        written = (seen[-1].get("values") or {}).get("cfpEndDate") if seen else None
        if _d(row["deadline"]) == _d(s.deadline) == (written or _d(s.deadline)):
            return False
        first = seen[:1]
        day = (first[0].get("values") or {}).get("cfpEndDate") if first else None
        if not _covered(_d(s.deadline), {"date": day or _d(row["deadline"])}):
            return False
        s.best_window = (row["best_window_start"] or s.best_window[0], s.best_window[1])
        s.evidence = first + s.evidence
        return True

    def _cap_accepted(self) -> None:
        """No accepted suggestion keeps a deadline after the start of its event: when the event moved to an earlier day, also
        one nothing is built for, the deadline and the window end on the new start day at the latest. Only the dates, parsed
        numbers, never text. The start has to be earlier than the one decided on, so a start left over from last year
        doesn't pull in the deadline of a new call."""
        for r in rows(self.conn, """SELECT s.id, MAX(d.at) AS start, json_extract(s.evidence, '$[0].values.startDate') AS decided
                                    FROM suggestions s JOIN item_dates d ON d.item_id=json_extract(s.item_ids, '$[0]') AND d.kind='event_start'
                                    WHERE s.status='accepted' AND s.kind IN ('conference_prospecting','cfp_submit')
                                    GROUP BY s.id HAVING s.deadline>MAX(d.at)"""):
            if r["decided"] and _d(r["start"]) < r["decided"]:
                self.conn.execute("UPDATE suggestions SET deadline=?, best_window_start=MIN(best_window_start, ?), "
                                  "best_window_end=MIN(best_window_end, ?), updated_at=? WHERE id=? AND status='accepted'",
                                  (r["start"], r["start"], r["start"], self.now(), r["id"]))

    def _upsert(self, built: list[Suggestion]) -> None:
        """Store what was built. Another build or a person can write between a read and a write here: an insert gives way to
        the row another build stored first, and an update writes only while the row has the status it was read with."""
        now = self.now()
        revive = self._match_stored(built)
        for s in built:
            existing = one(self.conn, "SELECT id, status FROM suggestions WHERE fingerprint=?", (s.fingerprint,))
            if existing is None:
                cur = self.conn.execute(
                    """INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value, est_cost,
                       cost_parts, deadline, best_window_start, best_window_end, expires_at, status, held_reason, created_at, updated_at,
                       entity_keys, item_ids) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(fingerprint) DO NOTHING""",
                    (s.fingerprint, s.kind, s.profile, s.title, j(s.steps), j(s.reasons), j(s.evidence), s.confidence, s.est_value,
                     s.est_cost, j(s.cost_parts), s.deadline, s.best_window[0] if s.best_window else None,
                     s.best_window[1] if s.best_window else None, s.expires_at, s.status, s.held_reason, now, now, j(s.entity_keys), j(s.item_ids)))
                if cur.rowcount:
                    s.id = int(cur.lastrowid)
                    if s.kind == "hiring_signal_outreach":
                        self._new_company_rows[str(s.profile)] = self._new_company_rows.get(str(s.profile), 0) + 1
                else:
                    existing = one(self.conn, "SELECT id, status FROM suggestions WHERE fingerprint=?", (s.fingerprint,))
            if existing is not None:
                s.id = int(existing["id"])
                status = existing["status"]
                if status in LIVE or (status == "expired" and s.fingerprint in revive):
                    status = s.status  # held <-> new follows the evidence; human decisions stick
                    held_reason = s.held_reason
                elif self._follow_deadline(s):
                    held_reason = None
                else:
                    s.status = status
                    continue
                written = self.conn.execute(
                    """UPDATE suggestions SET title=?, steps=?, reasons=?, evidence=?, confidence=?, est_value=?, est_cost=?, cost_parts=?,
                       deadline=?, best_window_start=?, best_window_end=?, expires_at=?, status=?, held_reason=?, updated_at=?, item_ids=?
                       WHERE id=? AND status=?""",
                    (s.title, j(s.steps), j(s.reasons), j(s.evidence), s.confidence, s.est_value, s.est_cost, j(s.cost_parts), s.deadline,
                     s.best_window[0] if s.best_window else None, s.best_window[1] if s.best_window else None, s.expires_at, status,
                     held_reason, now, j(s.item_ids), s.id, existing["status"])).rowcount
                s.status = status if written else one(self.conn, "SELECT status FROM suggestions WHERE id=?", (s.id,))["status"]

    def expire(self, age_now: float | None = None) -> int:
        now = self.now()
        aged = now if age_now is None else age_now
        n = self.conn.execute("UPDATE suggestions SET status='expired', updated_at=? WHERE status IN ('new','held') AND expires_at<?",
                              (now, aged)).rowcount
        # a posting without a date was "posted today" in earlier versions, so its row holds a last day that is too late
        for kind, days in OPEN_DAYS.items():
            n += self.conn.execute(
                """UPDATE suggestions SET status='expired', updated_at=? WHERE kind=? AND status IN ('new','held')
                   AND EXISTS (SELECT 1 FROM items i JOIN json_each(suggestions.item_ids) k ON i.id=k.value WHERE i.published_at IS NULL)
                   AND NOT EXISTS (SELECT 1 FROM items i JOIN json_each(suggestions.item_ids) k ON i.id=k.value
                                   WHERE COALESCE(i.published_at, i.first_seen_at)>=?)""", (now, kind, aged - days * DAY)).rowcount
        # a company whose named jobs have left their board, or aged out beside one that has, is not hiring for them any more;
        # a new job brings it back
        gone = {int(r["id"]) for r in rows(self.conn, "SELECT id FROM items WHERE gone_at IS NOT NULL")}
        old = {int(r["id"]) for r in rows(self.conn, """SELECT id FROM items WHERE COALESCE(published_at, first_seen_at)<? AND id IN (
                   SELECT k.value FROM suggestions s JOIN json_each(s.item_ids) k
                   WHERE s.kind='hiring_signal_outreach' AND s.status IN ('new','held'))""", (aged - OPEN_DAYS["hiring_signal_outreach"] * DAY,))}
        for s in rows(self.conn, "SELECT id, item_ids FROM suggestions WHERE kind='hiring_signal_outreach' AND status IN ('new','held')"):
            ids = {int(i) for i in uj(s["item_ids"], [])}
            if ids & gone and ids - gone <= old:  # closed, or still there and too old to count: no job qualifies
                n += self.conn.execute("UPDATE suggestions SET status='expired', updated_at=? WHERE id=? AND status IN ('new','held')", (now, s["id"])).rowcount
        # outages resolve themselves
        for s in rows(self.conn, "SELECT id, item_ids FROM suggestions WHERE kind='tool_outage' AND status IN ('new','held','accepted')"):
            ids = uj(s["item_ids"], [])
            if ids and all(uj(i["attrs"]).get("resolved") for i in rows(self.conn, f"SELECT attrs FROM items WHERE id IN ({','.join('?' * len(ids))})", ids)):  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                n += self.conn.execute("UPDATE suggestions SET status='expired', updated_at=? WHERE id=? AND status IN ('new','held','accepted')",
                                       (now, s["id"])).rowcount
        return int(n)

    # -- reading ----------------------------------------------------------------------------------
    def exploration(self) -> tuple[float, str | None]:
        """``exploration_share`` and a plain line when the configured value cannot be used (see :func:`exploration_share`)."""
        return exploration_share(self.cfg)

    def list(self, *, status: tuple[str, ...] = ("new",), profile: str | None = None, kind: str | None = None, top: int = TOP,
             explore: bool = True) -> list[dict]:
        """The suggestions by ROI, best first, cut at ``top``. A list of new suggestions (the one you decide on) gives a share
        of its places, ``exploration_share`` of ``top`` rounded down, to suggestions from below the cut, marked
        ``exploring``: the same ones all day (UTC), so your decisions also see what would not rank first."""
        share = self.exploration()[0] if explore and tuple(status) == ("new",) else 0.0
        return explore_cut(ranked(self.conn, status=status, profile=profile, kind=kind), top, share, _d(self.now()))

    def exploring_ids(self, *, profile: str | None = None, kind: str | None = None) -> set[int]:
        """The ids today's ``ninshubur suggest`` list marks exploring (the default cut), for the exports and the page."""
        return {s["id"] for s in self.list(profile=profile, kind=kind) if s["exploring"]}

    def get(self, sid: int) -> dict | None:
        r = one(self.conn, "SELECT * FROM suggestions WHERE id=?", (sid,))
        return _hydrate(r) if r else None

    def plan(self, minutes: int, **kw) -> list[dict]:
        """Greedy knapsack over human minutes, by ROI density."""
        picked, used = [], 0.0
        for s in self.list(top=1000, explore=False, **kw):
            m = float(s["cost_parts"].get("human_minutes", 0))
            if used + m <= minutes:
                picked.append(s)
                used += m
        return picked


def exploration_share(cfg: Config) -> tuple[float, str | None]:
    """The share of a ranked list filled from below the cut, and a plain line when the configured value cannot be used
    (then the share is 0: the list is the plain ranking and nothing is marked exploring)."""
    from ..settings import REGISTRY, check_value
    setting = REGISTRY["exploration_share"]
    raw = cfg.get("exploration_share", default=setting.default)
    why = check_value(setting, raw)
    if why is not None:
        return 0.0, f"exploration_share {why}; nothing is marked exploring"
    return float(raw), None


def ranked(conn: sqlite3.Connection, *, status: tuple[str, ...] = ("new",), profile: str | None = None,
           kind: str | None = None) -> list[dict]:
    """Every suggestion with one of ``status``, by ROI, best first."""
    sql = f"SELECT * FROM suggestions WHERE status IN ({','.join('?' * len(status))})"  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
    params: list = list(status)
    if profile:
        sql += " AND profile=?"
        params.append(profile)
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    out = [_hydrate(r) for r in rows(conn, sql, params)]
    out.sort(key=lambda r: r["roi"], reverse=True)
    return out


def todays_list(conn: sqlite3.Connection, cfg: Config, now: float, top: int = TOP) -> list[dict]:
    """What ``ninshubur suggest`` lists today with no filter: the new suggestions, cut at ``top``, exploring marked."""
    return explore_cut(ranked(conn), top, exploration_share(cfg)[0], _d(now))


def explore_cut(best_first: list[dict], top: int, share: float, day: str) -> list[dict]:
    """``best_first`` cut at ``top``, with ``floor(top * share)`` of its last places given to suggestions from below
    the cut. Which ones is decided by a hash of the day and each suggestion's fingerprint: the same all day for the same
    suggestions; one that arrives later takes a place only by its own draw and leaves the others' draws as they were. Each row gets ``exploring`` True or
    False; the exploring ones come last, best first."""
    k = min(math.floor(max(top, 0) * share + 1e-9), max(len(best_first) - top, 0))
    head = best_first[: max(top - k, 0)]
    picks: list[dict] = []
    if k > 0:
        def draw(r: dict) -> str:
            return hashlib.sha256(f"explore:{day}:{r['fingerprint']}".encode()).hexdigest()
        chosen = {id(r) for r in sorted(best_first[top:], key=draw)[:k]}
        picks = [r for r in best_first[top:] if id(r) in chosen]
    for r in head:
        r["exploring"] = False
    for r in picks:
        r["exploring"] = True
    return head + picks


def _hydrate(r: dict) -> dict:
    out = dict(r)
    for k in ("steps", "reasons", "evidence", "cost_parts", "entity_keys", "item_ids"):
        out[k] = uj(r.get(k), [] if k != "cost_parts" else {})
    out["roi"] = (r["est_value"] - r["est_cost"]) / max(r["est_cost"], 1.0)
    return out


def _d(ts: float | None) -> str:
    if ts is None:
        return "?"
    return time.strftime("%Y-%m-%d", time.gmtime(ts))
