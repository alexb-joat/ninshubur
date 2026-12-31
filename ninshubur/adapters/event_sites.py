# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Event websites (Tier 2, batch-admitted): the homepage of each conference in an admitted Tier 1
dataset and up to a few same-host pages that list speakers, sponsors, exhibitors or partners.

Why this adapter is different: its hosts are not fixed. The scheduler hands it the events from the
``items`` table (``state["events"]``) and builds the per-run host allowlist from *their* URLs; a
page can never add a host. Links found on a page are followed only through
``policy.allow_derived_link`` (same host, allowed path terms, at most ``pages_per_event`` and never
more than the policy's ``max_per_document``), and
everything extracted goes through ``event_person.v1`` / ``event_org.v1`` like any other source.
Each event keeps its own health in the source state so one hostile site cannot poison the batch.
"""
from __future__ import annotations

import re
import time
from urllib.parse import urljoin, urlsplit

from ..config import SourceConfig
from ..items import EntityRef, Item, item_uid
from ..parse.htmltree import parse_html
from ..parse.people import extract
from ..policy import check_url, host_of, same_site
from ..schemas import get_schema, project
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register

DAY = 86400.0
PATH_TERMS = ("speaker", "sponsor", "exhibitor", "partner", "lineup", "agenda")
# follow-up priority: the companies that paid first, then the people, then schedules
PRIORITY = ("sponsor", "exhibitor", "partner", "speaker", "lineup", "agenda")
_TERM_RE = re.compile("|".join(PATH_TERMS), re.I)
# a path that names a document or media file is never a page to read: following one costs bytes and flags the event
_NOT_A_PAGE = re.compile(r"\.(pdf|zip|gz|tgz|rar|7z|png|jpe?g|gif|webp|avif|svg|ico|mp3|mp4|mov|webm|docx?|xlsx?|pptx?|odt|ics|csv)$", re.I)
MAX_FAILS = 3  # a site that failed this often in a row is no longer asked
REST_S = 30 * DAY  # how long a subpage that failed ``MAX_FAILS`` times in a row is left alone
MAX_SUBPAGES = 40  # subpages whose failures are kept per event
STILL_ANSWERS_S = 30 * DAY  # how long a site read once, and not asked again since, counts as one that answers
# Refusals that say something about this program or its settings and nothing about the site: it was not asked, so it has not failed.
_OURS = frozenset(f"refused:{c}" for c in ("byte_budget", "no_turn", "circuit_open", "retry_after", "waits_unreadable", "host_denied",
                                           "review_overdue", "source_health"))
_UNSAFE = frozenset({"off_host_redirect", "content_type_mismatch", "body_too_large", "decompression_bomb", "structure_limit", "too_many_items",
                     "schema_drift", "binary_magic", "cert_error"})
PERSON_ROLES = {"speaker", "host", "panelist"}


@register
class EventSites:
    spec = AdapterSpec(
        name="event_sites", kind="people_company", hosts=frozenset(), schema="event_org.v1",
        schemas=("event_org.v1", "event_person.v1"), expected_content_type="text/html",
        base_interval_s=DAY, max_interval_s=7 * DAY, default_tier=2, legal_basis="public_business_info",
        person_data=True, dynamic_hosts=True, needs=("events",),
        questions=("Which companies paid for presence (sponsor, exhibitor, partner) at events in our markets, so we can offer "
                   "them a measurable channel before or after the event?",
                   "Which speakers at those events hold the titles our profiles target?"),
    )

    # -- planning -------------------------------------------------------------------------------
    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        p = src.params
        per_day = int(p.get("events_per_day", 20))
        include_past = float(p.get("include_past_days", 365)) * DAY
        recrawl = float(p.get("recrawl_upcoming_days", 7)) * DAY
        per_event: dict = state.setdefault("per_event", {})
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        daily = state.setdefault("daily", {"day": day, "n": 0})
        if daily.get("day") != day:
            daily.update(day=day, n=0)
        budget = max(0, per_day - int(daily.get("n", 0)))
        if budget == 0:
            return []
        ranked = []
        for ev in state.get("events", []):
            url = ev.get("url") or ""
            if check_url(url) or not ev.get("uid"):
                continue
            st = per_event.get(ev["uid"], {})
            if self.dropped(st):
                continue
            start = ev.get("start") or 0.0
            end = ev.get("end") or start
            upcoming = start >= now
            if not upcoming and now - end > include_past:
                continue
            last = float(st.get("last", 0.0))
            if last and (not upcoming or now - last < recrawl):
                continue  # held events are crawled once; upcoming ones at most every `recrawl`
            # never crawled first, then upcoming soonest, then most recently held
            rank = (0 if not last else 1, 0 if upcoming else 1, abs(start - now))
            ranked.append((rank, ev))
        ranked.sort(key=lambda r: r[0])
        plans = []
        for _, ev in ranked[:budget]:
            plans.append(FetchPlan(url=ev["url"], key=f"event_sites:{ev['uid']}:home", max_bytes=2_000_000,
                                   expected_content_type="text/html", purpose=f"event homepage: {ev.get('title', '')[:60]}"))
        return plans

    @staticmethod
    def still_answers(src: SourceConfig, state: dict, events: list[dict], now: float, *, asked: bool) -> bool:
        """Whether runs without a good answer say nothing against the source, for ``health``. Each address is another site and
        a page read well is not asked again soon, so a run can consist of the retries of one dead site. True when a site
        still answers (its last ask went well, and its event is to come or it was read in the last ``STILL_ANSWERS_S``),
        when only one site is dead and any other was read, or when nothing was asked because every event is over."""
        daily = state.get("daily") or {}
        used = int(daily.get("n", 0)) if daily.get("day") == time.strftime("%Y-%m-%d", time.gmtime(now)) else 0
        if not asked and used < int(src.params.get("events_per_day", 20)) and not any((ev.get("start") or 0.0) >= now for ev in events):
            return True
        read = dead = 0
        for ev in events:
            st = (state.get("per_event") or {}).get(ev.get("uid"))
            if not st:
                continue
            last = float(st.get("last", 0.0))
            if st.get("flagged") or not last or last < float(st.get("failed_at", 0.0)):
                dead += 1
            elif (ev.get("start") or 0.0) >= now or now - last < STILL_ANSWERS_S:
                return True
            else:
                read += 1
        return read > 0 and dead <= 1

    @staticmethod
    def given_up(state: dict, events: list[dict], now: float) -> dict | None:
        """The coming events' sites no longer asked after ``MAX_FAILS`` failures, as the streak ``health`` reads: no run can
        fail on them any more, so a run that asks nothing takes the streak from here. None without one."""
        dead = [st for ev in events if (ev.get("start") or 0.0) >= now
                and (st := (state.get("per_event") or {}).get(ev.get("uid"))) and _gave_up(st)]
        if not dead:
            return None
        last = max(dead, key=lambda st: float(st.get("failed_at", now)))
        return {"n": max(int(st["fails"]) for st in dead), "since": min(float(st.get("failed_at", now)) for st in dead),
                "last": last.get("code") or ""}

    @staticmethod
    def dropped(st: dict) -> bool:
        """Whether the event with this state is no longer asked: its homepage failed ``MAX_FAILS`` times in a row, or once
        a safety check."""
        return bool(st.get("flagged")) or _gave_up(st)

    def dropped_events(self, state: dict, events: list[dict], now: float) -> dict[str, dict]:
        """The coming events no longer asked, for ``status``: uid -> host, code, since and the event's start."""
        out = {}
        for ev in events:
            st = (state.get("per_event") or {}).get(ev.get("uid")) or {}
            if (ev.get("start") or 0.0) >= now and self.dropped(st):
                out[ev["uid"]] = {"host": host_of(ev.get("url") or ""), "code": (st.get("flagged") or [st.get("code") or ""])[0],
                                  "since": float(st.get("flagged_at") or st.get("failed_at") or now), "start": ev["start"]}
        return out

    def resting(self, state: dict, plan: FetchPlan, now: float) -> bool:
        """Whether this subpage failed ``MAX_FAILS`` times in a row (or a safety check), the last less than ``REST_S`` ago: it is not asked."""
        st = (state.get("per_event") or {}).get(self.event_uid(plan)) or {}
        rec = (st.get("subpages") or {}).get(plan.url) or {}
        return int(rec.get("n", 0)) >= MAX_FAILS and now - float(rec.get("at", 0.0)) < REST_S

    @staticmethod
    def event_uid(plan: FetchPlan) -> str:
        return plan.key.split(":")[1]

    # -- parsing ----------------------------------------------------------------------------------
    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        uid = self.event_uid(fetched.plan)
        page_url = fetched.final_url or fetched.plan.url
        page_host = host_of(page_url)
        doc = parse_html(fetched.body)
        ext = extract(doc, page_url)
        pp = project(ext.persons, get_schema("event_person.v1"), now, allowlisted_hosts=(page_host,))
        po = project(ext.orgs, get_schema("event_org.v1"), now, allowlisted_hosts=(page_host,))
        merged = pp
        merged.checked += po.checked
        merged.violations += po.violations
        merged.dropped_rows += po.dropped_rows
        merged.findings.extend(f for f in po.findings if f not in merged.findings)
        from ..detectors import Finding
        if doc.limited:
            merged.findings.append(Finding("high", "structure_limit", "parser cap hit"))
        if "too_many_items" in ext.notes and not any(f.code == "too_many_items" for f in merged.findings):
            merged.findings.append(Finding("high", "too_many_items", "card wall over the cap"))
        res = ParseResult(projection=merged)

        entities: list[EntityRef] = []
        taint_codes: list[str] = []
        worst: str | None = None
        kept_p = kept_o = 0
        noindex = _marked_noindex(doc, fetched.headers)  # no person is kept from such a page; its organisations are
        for row in pp.rows:
            if row["_severity"] == "high":
                res.dropped_rows.append((page_url, row["_taint"], row["name"]))
                continue
            if noindex:
                continue
            if row["_severity"] == "medium":
                worst = "medium"
                taint_codes.extend(row["_taint"])
            entities.append(EntityRef(type="person", name=row["name"], key=_person_key(row), title=row.get("title"),
                                      company=row.get("company"), handle=row.get("handle"), role=row.get("role", "speaker")))
            kept_p += 1
        for row in po.rows:
            if row["_severity"] == "high":
                res.dropped_rows.append((page_url, row["_taint"], row["name"]))
                continue
            if row["_severity"] == "medium":
                worst = "medium"
                taint_codes.extend(row["_taint"])
            domain = row.get("domain")
            entities.append(EntityRef(type="company", name=row["name"], key=f"company:{domain or _slug(row['name'])}",
                                      domain=domain, role=row.get("role", "sponsor")))
            kept_o += 1
        if res.dropped_rows:
            worst = "medium"  # a page that carried a hostile row is held; the clean rows stay, the hostile ones are quarantined
            taint_codes.append("dropped_rows")

        is_home = fetched.plan.key.endswith(":home")
        page_n = 0 if is_home else int(fetched.plan.key.rsplit(":", 1)[1])
        item = Item(
            uid=item_uid(src.name, f"{uid}:{page_n}"), source=src.name, kind="prospect_page",
            title=f"{fetched.plan.purpose or 'event page'} ({kept_p} people, {kept_o} organisations)",
            url=page_url, text="", published_at=None, entities=entities,
            attrs={"event_uid": uid, "page": page_n, "persons": kept_p, "orgs": kept_o, "layer": ext.person_layer,
                   "contact_data": ext.contact_data, "dropped": len(res.dropped_rows), "notes": ext.notes,
                   "roles": sorted({e.role for e in entities if e.role})},
            legal_basis=src.legal_basis, person_data=kept_p > 0, tier=2,
        )
        item.taint_codes = tuple(dict.fromkeys(taint_codes))
        item.taint_severity = worst
        item.tainted = bool(taint_codes)
        res.items.append(item)

        for host, url in ext.external_hosts:
            res.candidates.append((host, url, "linked from an event sponsor section"))

        if is_home:
            max_pages = int(src.params.get("pages_per_event", 4))
            cands: list[tuple[tuple, str, str]] = []
            seen: set[str] = set()
            for href, text, _ in doc.links():
                target = _join(page_url, href)
                if not target or target in seen or target.rstrip("/") == page_url.rstrip("/"):
                    continue
                seen.add(target)
                if check_url(target):
                    continue
                if not same_site(host_of(target), page_host):
                    if _TERM_RE.search(href) or _TERM_RE.search(text):
                        res.candidates.append((host_of(target), target, "event subpage on another host"))
                    continue
                path = urlsplit(target).path
                if _NOT_A_PAGE.search(path):
                    continue
                hay = (path + " " + (text or "")).lower()
                pri = next((i for i, t in enumerate(PRIORITY) if t in hay), None)
                if pri is None:
                    continue
                # one link per path prefix (the first two segments): the /speakers/ list, not thirty /speaker/<name> pages
                prefix = "/".join(path.strip("/").split("/")[:2])
                cands.append(((pri, path.count("/"), len(path)), prefix, target))
            cands.sort(key=lambda c: c[0])
            used_prefix: set[str] = set()
            n = 0
            for _rank, prefix, target in cands:
                if n >= max_pages or prefix in used_prefix:
                    continue
                used_prefix.add(prefix)
                n += 1
                text = next((t for h, t, _ in doc.links() if _join(page_url, h) == target), "")
                res.followups.append(FetchPlan(url=target, key=f"event_sites:{uid}:{n}", max_bytes=2_000_000,
                                               expected_content_type="text/html", purpose=f"{(text or 'page')[:40]} of {fetched.plan.purpose[16:60]}",
                                               derived_from=page_url, anchor_text=(text or "")[:80]))
        return res

    # -- per-event state (called by the scheduler) ---------------------------------------------------
    def update_state(self, state: dict, plan: FetchPlan, *, ok: bool, codes: tuple[str, ...], now: float) -> None:
        if not ok and _OURS.intersection(codes):
            return
        bad = _UNSAFE.intersection(codes)
        uid = self.event_uid(plan)
        per_event = state.setdefault("per_event", {})
        st = per_event.setdefault(uid, {"fails": 0, "pages": 0})
        if plan.key.endswith(":home"):
            daily = state.setdefault("daily", {"day": time.strftime("%Y-%m-%d", time.gmtime(now)), "n": 0})
            daily["n"] = int(daily.get("n", 0)) + 1
        else:  # a subpage that fails says nothing about the event's site: its homepage answered
            _note_subpage(st, plan.url, ok=ok, unsafe=bool(bad), now=now)
        if ok:
            st["last"] = now
            st["pages"] = int(st.get("pages", 0)) + 1
            st["fails"] = 0
        elif plan.key.endswith(":home"):
            st["fails"] = _fails(st) + 1
            st["failed_at"], st["code"] = now, str(codes[0]) if codes else ""
        if bad and plan.key.endswith(":home"):
            st["flagged"] = sorted(set(st.get("flagged", [])) | bad)
            st["flagged_at"] = now


# "noindex" or "none" as one X-Robots-Tag directive, to every robot or to Ninshubur by name ("max-image-preview: none" is
# another directive, "otherbot: noindex" speaks to another robot).
_NOINDEX = re.compile(r"(?:ninshubur\s*:\s*)?(?:noindex|none)")


def _marked_noindex(doc, headers: dict[str, str]) -> bool:
    """Whether the page asks not to be indexed, by its X-Robots-Tag header or a ``robots`` (or ``ninshubur``) meta tag."""
    if any(_NOINDEX.fullmatch(part.strip()) for part in headers.get("x-robots-tag", "").lower().split(",")):
        return True
    return any((n.attrs.get("name") or "").strip().lower() in ("robots", "ninshubur")
               and {"noindex", "none"} & set(re.split(r"[,\s]+", (n.attrs.get("content") or "").lower()))
               for n in doc.find_all("meta"))


def _fails(st: dict) -> int:
    """Failures in a row. An older version also counted our own refusals, and subpages that failed in a run in which the
    homepage answered (``last`` is ``failed_at``): those are none."""
    if st.get("code") in _OURS or (st.get("last") and st.get("last") == st.get("failed_at")):
        return 0
    return int(st.get("fails", 0))


def _gave_up(st: dict) -> bool:
    return _fails(st) >= MAX_FAILS


def _note_subpage(st: dict, url: str, *, ok: bool, unsafe: bool, now: float) -> None:
    """A subpage's own failures in a row, also one that a redirect led to a refusal; a good answer ends them. An answer that
    failed a safety check counts as ``MAX_FAILS`` at once."""
    pages = st.setdefault("subpages", {})
    if ok and not unsafe:
        pages.pop(url, None)
    else:
        n = int(pages.get(url, {}).get("n", 0)) + 1
        pages[url] = {"n": max(n, MAX_FAILS) if unsafe else n, "at": now}
        for old in sorted(pages, key=lambda u: pages[u]["at"])[:-MAX_SUBPAGES]:
            del pages[old]
    if not pages:
        del st["subpages"]


def _join(page_url: str, href: str) -> str:
    """The address a link names, without its fragment; "" for one that cannot be read (``http://[``)."""
    try:
        return urljoin(page_url, href.strip()).split("#", 1)[0]
    except ValueError:
        return ""


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "unnamed"


def _person_key(row: dict) -> str:
    if row.get("handle"):
        return "person:" + row["handle"].rsplit("/in/", 1)[-1].lower()
    return "person:" + _slug(row["name"]) + "@" + _slug(row.get("company") or "")
