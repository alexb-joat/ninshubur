# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The Results view: one row per company, and a scorecard per source. Reads only.

``rows(profile)``: every company with an untainted hiring posting (``companies.companies``), each with a one-paragraph description
built from its evidence fields, why it was suggested (the suggestion's kind, reasons and evidence values), confidence, estimated
value and cost, the latest qualify answer for this profile (label, model, reason), the held reason, the status of its suggestion
and the sources behind it. Every crawled string goes through ``webstate.clean`` (contact details and links out, control
characters out, capped) and the page draws it with ``textContent``; no address found in content is sent to the page.

Each row also carries the stored items behind it (declared fields only: source, title, place, day; no link), how many
*independent* sources back it, and a two-part grade in the manner of the Admiralty code: a letter for how reliable its best
source has been with your decisions, a number for how well the company's signal is confirmed (``GRADE_METHOD``).

Independent sources: two items are copies of one post when they share a link (host and path) or the same title and opening
text; each post counts once, for the site where it was seen first, and sources on the same site count as one. The scorecards'
corroboration share uses the same rule.

``GET /api/results?profile=P&window=7|30|all`` answers both, through web.py's ``GET_ROUTES``; ``POST /api/decide`` records an
accept or dismiss from the page (preview, then ``confirm``), as ``ninshubur accept`` / ``dismiss`` would.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import money, orderkeep, orderwords
from .analyze import qualify as Q
from .companies import Resolver, evidence_items
from .companies import companies as company_list
from .config import Config, load_config
from .db import UNREADABLE_SOURCES, connect, connect_readonly, uj, unreadable_sources, unreadable_text
from .db import rows as db_rows
from .policy import Policy
from .profiles import ProfileError, load_profiles
from .stats import wilson
from .webstate import clean

DESCRIPTION_CHARS = 600
TITLES_SHOWN = 3
EXCERPT_CHARS = 240
#: Suggestion statuses as the page names them: a held suggestion is open, with its held reason beside it.
STATUS = {"new": "open", "held": "open", "accepted": "accepted", "dismissed": "dismissed", "done": "done", "expired": "expired",
          "redacted": "redacted"}


def _day(ts: Any) -> str | None:
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%d") if isinstance(ts, (int, float)) and ts > 0 else None


def _words(values: list[Any], cap: int) -> list[str]:
    out: list[str] = []
    for v in values:
        t = Q._flat(v, 80)[0]
        if t and t not in out:
            out.append(t)
    return out[:cap]


def describe(name: str, items: list[dict], held: int = 0) -> str:
    """One paragraph from a company's usable postings: how many, when, where seen, which roles and places, and the start of the
    newest posting's text. Built from declared fields only, each flattened, redacted and capped (``qualify._flat``)."""
    if not items:
        return f"{name}: no usable evidence" + (f"; its {held} posting(s) are held." if held else ".")
    attrs = [uj(it.get("attrs")) if isinstance(it.get("attrs"), str) else (it.get("attrs") or {}) for it in items]
    seen = [float(it.get("published_at") or it.get("first_seen_at") or 0) for it in items]
    first, last = _day(min(seen)), _day(max(seen))
    sources = sorted({str(it.get("source") or "") for it in items if it.get("source")})
    titles = _words([it.get("title") for it in sorted(items, key=lambda x: -float(x.get("first_seen_at") or 0))], 50)
    places = _words([a.get("location") for a in attrs], 4)
    teams = _words([a.get("department") for a in attrs], 4)
    when = f"between {first} and {last}" if first != last else f"on {first}"
    parts = [f"{name}: {len(items)} posting(s) seen {when} on {', '.join(sources) or 'unknown sources'}."]
    if titles:
        more = len(titles) - TITLES_SHOWN
        parts.append("Roles: " + "; ".join(titles[:TITLES_SHOWN]) + (f" (and {more} more)." if more > 0 else "."))
    if places:
        parts.append("Places: " + "; ".join(places) + ".")
    if teams:
        parts.append("Teams: " + "; ".join(teams) + ".")
    newest = max(items, key=lambda x: float(x.get("first_seen_at") or 0))
    excerpt = Q._flat(newest.get("text"), EXCERPT_CHARS)[0]
    if excerpt:
        parts.append(f"Newest posting: “{excerpt}”")
    if held:
        parts.append(f"{held} more posting(s) are held.")
    return clean(" ".join(parts), DESCRIPTION_CHARS)


def decisions_by_company(conn: sqlite3.Connection, profile: str) -> dict[str, str]:
    """Company key -> 'accepted' or 'dismissed': your latest decision on any of the profile's suggestions naming the company
    (``done`` counts as accepted). The latest is the one stored last, whatever the clock said. Reads only."""
    out: dict[str, str] = {}
    for r in db_rows(conn, """SELECT s.entity_keys AS keys, f.status AS status FROM feedback f JOIN suggestions s ON s.id = f.suggestion_id
                              WHERE s.profile=? ORDER BY f.id""", (profile,)):
        decision = "accepted" if r["status"] in ("accepted", "done") else "dismissed" if r["status"] == "dismissed" else None
        for key in uj(r["keys"], []):
            if isinstance(key, str) and key.startswith("company:"):
                if decision:
                    out[key] = decision
                else:
                    out.pop(key, None)
    return out


# --- independent sources ---------------------------------------------------------------------------------------
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}
_WORDS = re.compile(r"[^\w]+")
COPY_TEXT_MIN = 80  # normalised characters of title and opening text before two items can be called copies by text alone


def site_of(url: Any) -> str | None:
    """The site of a link: its host without ``www.``, cut to the last two labels (three for ``co.uk``-style names).
    A plain heuristic, no public-suffix list."""
    if not isinstance(url, str) or not url:
        return None
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if not host:
        return None
    if host.replace(".", "").isdigit() or ":" in host:
        return host
    labels = host.split(".")
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


def _copy_keys(it: dict) -> list[str]:
    keys = []
    url = it.get("url")
    if isinstance(url, str) and url:
        try:
            u = urlsplit(url)
            if u.hostname:
                keys.append("u:" + u.hostname.lower().removeprefix("www.") + u.path.rstrip("/"))
        except ValueError:
            pass
    words = _WORDS.sub(" ", f"{it.get('title') or ''} {str(it.get('text') or '')[:400]}".casefold()).strip()
    if len(words) >= COPY_TEXT_MIN:
        keys.append("t:" + hashlib.sha256(words[:300].encode("utf-8")).hexdigest()[:16])
    return keys


def origin_of(it: dict) -> str:
    return site_of(it.get("source_url")) or site_of(it.get("url")) or f"source:{it.get('source')}"


def independent(items: list[dict]) -> dict:
    """Collapse copies of one post, then count the sites the posts were first seen on.

    Returns ``{"origins": [site, ...], "posts": n, "copies": [item id, ...]}``: an item is a copy when an earlier item
    (first seen sooner, then lower id) shares one of its keys."""
    seen: dict[str, str] = {}       # copy key -> origin of the post's first sighting
    origins: list[str] = []
    copies: list[int] = []
    posts = 0
    for it in sorted(items, key=lambda x: (float(x.get("first_seen_at") or 0), int(x.get("id") or 0))):
        keys = _copy_keys(it)
        first = next((seen[k] for k in keys if k in seen), None)
        if first is not None:
            copies.append(int(it.get("id") or 0))
            for k in keys:
                seen.setdefault(k, first)
            continue
        posts += 1
        origin = origin_of(it)
        for k in keys:
            seen[k] = origin
        if origin not in origins:
            origins.append(origin)
    return {"origins": origins, "posts": posts, "copies": copies}


# --- the grade ---------------------------------------------------------------------------------------------------
#: Letter from the low end of a source's 95% agreement interval; F when there are too few decisions to judge.
LETTERS: tuple[tuple[str, float], ...] = (("A", 0.8), ("B", 0.6), ("C", 0.4), ("D", 0.2), ("E", 0.0))
NUMBERS = {1: "confirmed", 3: "one source", 6: "can't tell"}


def letter(agreement: dict) -> str:
    low = agreement.get("low")
    if agreement.get("n", 0) < MIN_DECISIONS or low is None:
        return "F"
    return next(lt for lt, floor in LETTERS if low >= floor)


def company_grade(sources: list[str], origins: int, letters: dict[str, str]) -> dict:
    """The best letter among the company's sources (F when none can be judged) and the number from its independent sites."""
    judged = sorted(letters.get(s, "F") for s in sources if letters.get(s, "F") != "F")
    number = 1 if origins >= 2 else 3 if origins == 1 else 6
    return {"letter": judged[0] if judged else "F", "number": number, "word": NUMBERS[number], "independent": origins}


def _suggestions(conn: sqlite3.Connection, profile: str) -> dict[str, list[dict]]:
    """The profile's company suggestions by company key, newest first."""
    out: dict[str, list[dict]] = {}
    for s in db_rows(conn, """SELECT id, kind, title, reasons, evidence, confidence, est_value, est_cost, status, held_reason,
                                     entity_keys, item_ids, created_at, updated_at FROM suggestions WHERE profile=?
                              ORDER BY updated_at DESC, id DESC""", (profile,)):
        for key in uj(s["entity_keys"], []):
            if isinstance(key, str) and key.startswith("company:"):
                out.setdefault(key, []).append(s)
    return out


def _why(s: dict) -> dict:
    evidence = []
    for e in uj(s["evidence"], [])[:6]:
        if not isinstance(e, dict):
            continue
        values = e.get("values") if isinstance(e.get("values"), dict) else {}
        evidence.append({"source": clean(e.get("source"), 60), "tier": e.get("tier") if type(e.get("tier")) is int else None,
                         "values": {clean(k, 30): clean(v, 160) for k, v in values.items() if isinstance(v, (str, int, float))}})
    return {"kind": s["kind"], "title": clean(s["title"], 200), "reasons": [clean(r, 300) for r in uj(s["reasons"], [])[:4]],
            "evidence": evidence}


def _item_sources(conn: sqlite3.Connection, ids: list[int]) -> set[str]:
    ids = [i for i in ids if type(i) is int][:500]
    if not ids:
        return set()
    marks = ",".join("?" * len(ids))
    return {r["source"] for r in db_rows(conn, f"SELECT DISTINCT source FROM items WHERE id IN ({marks})", ids)}  # noqa: S608 - '?' marks only


def _answers(conn: sqlite3.Connection, profile: str) -> dict[str, dict]:
    """The newest qualify answer per company for this profile, whatever the model."""
    best: dict[str, dict] = {}
    for r in sorted(Q.latest(conn, profile), key=lambda r: r["id"]):
        if Q.replaces(r, best.get(r["subject_key"])):
            best[r["subject_key"]] = r
    return best


ITEMS_SHOWN = 12


def _stored_items(items: list[dict], tiers: dict[str, Any], copies: set[int]) -> list[dict]:
    """The items behind a row as stored, newest first: declared fields only, each cleaned and capped; no link."""
    out = []
    for it in sorted(items, key=lambda x: -float(x.get("published_at") or x.get("first_seen_at") or 0))[:ITEMS_SHOWN]:
        attrs = uj(it.get("attrs")) if isinstance(it.get("attrs"), str) else (it.get("attrs") or {})
        out.append({"id": int(it["id"]), "source": clean(it.get("source"), 60), "tier": tiers.get(it.get("source")),
                    "title": clean(Q._flat(it.get("title"), 160)[0], 160),
                    "place": clean(Q._flat(attrs.get("location"), 80)[0], 80) if isinstance(attrs, dict) else "",
                    "day": _day(it.get("published_at") or it.get("first_seen_at")), "copy": int(it["id"]) in copies})
    return out


def rows(profile: str, *, conn: sqlite3.Connection, cfg: Config | None = None, home: Path | None = None,
         letters: dict[str, str] | None = None) -> list[dict]:
    """One row per company with an untainted hiring posting. Reads only. With ``letters`` (each source's letter, by its
    name as stored), each row is graded from its sources' names as stored, not as cleaned for the page."""
    profiles = load_profiles(home)
    resolver = Resolver.load(cfg, profiles, home)
    summaries = company_list(conn, resolver)
    usable = evidence_items(conn, resolver)
    suggested = _suggestions(conn, profile)
    answers = _answers(conn, profile)
    fetched = {int(r[0]): r[1] for r in conn.execute("SELECT id, source_url FROM items WHERE kind='hiring' AND tainted=0 AND held=0")}
    tiers = {r[0]: r[1] for r in conn.execute(f"SELECT name, tier FROM sources WHERE name NOT IN ({UNREADABLE_SOURCES})")}  # noqa: S608
    out = []
    for c in summaries:
        name = clean(c.name, 80)
        sugg = suggested.get(c.key, [])
        top = sugg[0] if sugg else None
        sources = set(c.sources) | (_item_sources(conn, uj(top["item_ids"], [])) if top else set())
        a = answers.get(c.key)
        mine = [{**it, "source_url": fetched.get(int(it["id"]))} for it in usable.get(c.key, [])]
        ind = independent(mine)
        out.append({
            "key": c.key, "name": name, "description": describe(name, usable.get(c.key, []), c.held),
            "postings": c.postings, "first_seen": _day(c.first_at), "last_seen": _day(c.last_at), "last_seen_at": c.last_at,
            "suggested": top is not None, "suggestions": len(sugg),
            "suggestion_id": int(top["id"]) if top else None, "suggested_at": float(top["created_at"]) if top else None,
            "items": _stored_items(mine, tiers, set(ind["copies"])), "items_total": len(mine),
            "independent": len(ind["origins"]), "posts": ind["posts"], "copies": len(ind["copies"]),
            "evidence_sources": sorted({clean(it.get("source"), 60) for it in mine}),
            "why": _why(top) if top else None,
            "confidence": round(float(top["confidence"]), 3) if top else None,
            "est_value_usd": round(float(top["est_value"]), 2) if top else None,
            "est_cost_usd": round(float(top["est_cost"]), 2) if top else None,
            "qualify": None if a is None else {"label": a["label"], "status": a["status"], "model": clean(a["model"], 60),
                                               "reason": clean(a["reason"], 300) if a["reason"] else None,
                                               "error": clean(a["error"], 80) if a["error"] else None, "at": _day(a["created_at"])},
            "held_reason": clean(top["held_reason"], 200) if top and top["held_reason"] else None,
            "status": STATUS.get(top["status"], clean(top["status"], 20)) if top else "not suggested",
            "sources": sorted(clean(s, 60) for s in sources),
        })
        if letters is not None:
            out[-1]["grade"] = company_grade(sorted({str(it.get("source")) for it in mine}), len(ind["origins"]), letters)
    out.sort(key=lambda r: (not r["suggested"], -(r["est_value_usd"] or 0), -r["postings"], r["name"].lower()))
    return out


# --- source scorecards -------------------------------------------------------------------------------------
WINDOW_DAYS = 30
MIN_DECISIONS = 5
NOT_ENOUGH = "not enough decisions yet"
#: The scorecard's columns in page order, each with the one line the page shows on hover or focus. docs/USAGE.md repeats
#: every sentence word for word (a test checks it), so change both together.
METHODS: dict[str, str] = {
    "tier": "The source's tier from config.yaml (0 = authoritative, most trusted, to 3 = user-generated, least); a setting, not a count.",
    "reputation": "The source's reputation now, 0 to 1: it rises a little with each clean document and falls with taint, "
                  "schema drift and integrity events.",
    "health": "The source's health now (ok, suspect, broken, quarantined, disabled) and the reason the crawler last gave for it.",
    "fetch_success": "Fetches that answered 2xx or 304, divided by all fetches of the source in the window, "
                     "refused and failed ones included.",
    "parse_success": "Documents that parsed clean, divided by all documents parsed, since the source was added "
                     "(a running count with no per-day record).",
    "taint_events": "Taint events recorded for the source in the window (one per flagged document, dropped item or "
                    "new medium-taint batch).",
    "quarantines": "Rows the source added to the quarantine table in the window.",
    "freshness": "When a fetch of the source last brought changed content, at any time; n is the changed fetches in "
                 "the window.",
    "yield": "Items first seen in the window, then suggestions created in the window that cite one of them, then the "
             "ones of those accepted.",
    "agreement": "Of the suggestions citing the source's items that you decided in the window, the share you accepted "
                 "(accepted or done, divided by accepted, done and dismissed; your latest decision counts).",
    "corroboration": "Of the suggestions created in the window that cite the source's items, the share backed by two or "
                     "more independent sources: different sites, with copies of one post counted once.",
}
#: The grade column, between reputation and health on the page; its thresholds are a proposal for Alex to judge.
GRADE_METHOD = ("Grade, after the Admiralty code. Letter: the low end of the source's 95% agreement interval, A from 80%, "
                "B from 60%, C from 40%, D from 20%, E below; F under 5 decisions, can't judge yet; n is the decisions, in "
                "the window. A company takes the best letter among its sources. Number: 1 confirmed by two or more "
                "independent sources, 3 one source only, 6 can't tell (no usable item); 5 (contradicted) is not given, "
                "because nothing records one source contradicting another.")
METHODS = {**{k: METHODS[k] for k in ("tier", "reputation")}, "grade": GRADE_METHOD,
           **{k: v for k, v in METHODS.items() if k not in ("tier", "reputation")}}
FLAG_METHOD = ("Most reliable: shown only when one source's 95% intervals on fetch success and on agreement both lie "
               f"wholly above the runner-up's (the next source by agreement, among sources with {MIN_DECISIONS} or more "
               "decisions).")


def _share(k: int, n: int, window: str) -> dict:
    """A share with its count, total, window and 95% Wilson interval; no value when there is nothing to divide."""
    if n <= 0:
        return {"value": None, "k": 0, "n": 0, "window": window, "low": None, "high": None}
    lo, hi = wilson(k, n)
    return {"value": round(k / n, 4), "k": k, "n": n, "window": window, "low": round(lo, 4), "high": round(hi, 4)}


def _count(value: int, window: str) -> dict:
    return {"value": value, "n": value, "window": window}


def _setting(value: Any) -> dict:
    return {"value": value, "n": None, "window": "now"}


def _traced(conn: sqlite3.Connection) -> tuple[dict[int, set[str]], dict[int, int]]:
    """Suggestion id → the sources of the items its ``item_ids`` name (through ``items``), and suggestion id → how many
    independent sites those items come from (``independent``)."""
    out: dict[int, set[str]] = {}
    items: dict[int, list[dict]] = {}
    for r in db_rows(conn, """SELECT s.id AS sid, i.id AS id, i.source AS source, i.url AS url, i.source_url AS source_url,
                                     i.title AS title, i.text AS text, i.first_seen_at AS first_seen_at
                              FROM suggestions s, json_each(s.item_ids) je JOIN items i ON i.id = je.value
                              WHERE json_valid(s.item_ids)"""):
        out.setdefault(int(r["sid"]), set()).add(r["source"])
        items.setdefault(int(r["sid"]), []).append(r)
    return out, {sid: len(independent(its)["origins"]) for sid, its in items.items()}


def _decisions(conn: sqlite3.Connection, since: float, until: float) -> dict[int, str]:
    """Suggestion id → 'accepted' or 'dismissed', from the latest feedback row in the window (``done`` counts as accepted)."""
    out: dict[int, str] = {}
    for r in db_rows(conn, """SELECT f.suggestion_id AS sid, f.status AS status FROM feedback f
                              JOIN (SELECT suggestion_id, MAX(rowid) AS last FROM feedback WHERE at>=? AND at<=?
                                    GROUP BY suggestion_id) x ON x.last = f.rowid""", (since, until)):
        if r["status"] in ("accepted", "done"):
            out[int(r["sid"])] = "accepted"
        elif r["status"] == "dismissed":
            out[int(r["sid"])] = "dismissed"
    return out


def _by_source(conn: sqlite3.Connection, sql: str, params: tuple) -> dict[str, int]:
    return {r[0]: int(r[1]) for r in conn.execute(sql, params)}


def _apart(a: dict, b: dict) -> bool:
    """True when ``a``'s interval lies wholly above ``b``'s."""
    return a["low"] is not None and b["high"] is not None and a["low"] > b["high"]


def scorecards(conn: sqlite3.Connection, now: float, days: int | None = WINDOW_DAYS) -> dict:
    """One scorecard per source over the last ``days`` days (``None``: all time). Reads only. Decisions count across all
    profiles."""
    since = now - days * 86400.0 if days else 0.0
    win = f"last {days} days" if days else "all time"
    srcs = {r["name"]: r for r in db_rows(conn, "SELECT name, tier, reputation, health, health_reason FROM sources")}
    for name, column in unreadable_sources(conn).items():  # still listed, with why, and with nothing from its row
        srcs[name] = {"tier": None, "reputation": None, "health": "unreadable", "health_reason": unreadable_text(name, column)}
    names = set(srcs) | {r[0] for r in conn.execute("SELECT DISTINCT source FROM fetches WHERE ts>=? AND ts<=?", (since, now))}
    fetches = _by_source(conn, "SELECT source, COUNT(*) FROM fetches WHERE ts>=? AND ts<=? GROUP BY source", (since, now))
    good = _by_source(conn, """SELECT source, COUNT(*) FROM fetches WHERE ts>=? AND ts<=?
                               AND ((status>=200 AND status<300) OR status=304) GROUP BY source""", (since, now))
    changed = _by_source(conn, "SELECT source, COUNT(*) FROM fetches WHERE ts>=? AND ts<=? AND changed=1 GROUP BY source",
                         (since, now))
    last_changed = {r[0]: r[1] for r in conn.execute("SELECT source, MAX(ts) FROM fetches WHERE changed=1 AND ts<=? GROUP BY source",
                                                     (now,))}
    taints = _by_source(conn, "SELECT source, COUNT(*) FROM taint_events WHERE ts>=? AND ts<=? GROUP BY source", (since, now))
    quarantined = _by_source(conn, "SELECT source, COUNT(*) FROM quarantine WHERE ts>=? AND ts<=? GROUP BY source", (since, now))
    items = _by_source(conn, "SELECT source, COUNT(*) FROM items WHERE first_seen_at>=? AND first_seen_at<=? GROUP BY source",
                       (since, now))
    parse = {r["source"]: (int(r["parse_ok"]), int(r["parse_fail"]))
             for r in db_rows(conn, "SELECT source, parse_ok, parse_fail FROM source_stats")}
    traced, sites = _traced(conn)
    created = {int(r[0]) for r in conn.execute("SELECT id FROM suggestions WHERE created_at>=? AND created_at<=?", (since, now))}
    decided = _decisions(conn, since, now)

    cards = []
    for name in sorted(names):
        s = srcs.get(name)
        mine = {sid for sid, found in traced.items() if name in found}
        recent = mine & created
        acc = sum(1 for sid in mine if decided.get(sid) == "accepted")
        dis = sum(1 for sid in mine if decided.get(sid) == "dismissed")
        agreement = _share(acc, acc + dis, win)
        if acc + dis < MIN_DECISIONS:
            agreement.update(value=None, low=None, high=None, note=NOT_ENOUGH)
        ok, fail = parse.get(name, (0, 0))
        last = last_changed.get(name)
        cards.append({
            "source": name,
            "in_config": s is not None,
            "tier": _setting(s["tier"] if s else None),
            "reputation": _setting(round(float(s["reputation"]), 3) if s and s["reputation"] is not None else None),
            "health": {**_setting(s["health"] if s else None),
                       "reason": clean(s["health_reason"], 300) if s and s["health_reason"] else None},
            "fetch_success": _share(good.get(name, 0), fetches.get(name, 0), win),
            "parse_success": _share(ok, ok + fail, "since the source was added"),
            "taint_events": _count(taints.get(name, 0), win),
            "quarantines": _count(quarantined.get(name, 0), win),
            "freshness": {"value": _day(last), "at": last, "age_days": round((now - last) / 86400.0, 1) if last else None,
                          "n": changed.get(name, 0), "window": win},
            "yield": {"value": {"items": items.get(name, 0), "suggestions": len(recent),
                                "accepted": sum(1 for sid in recent if decided.get(sid) == "accepted")},
                      "n": items.get(name, 0), "window": win},
            "agreement": agreement,
            "corroboration": _share(sum(1 for sid in recent if sites.get(sid, 0) > 1), len(recent), win),
            "most_reliable": False,
        })
        cards[-1]["grade"] = {"value": letter(agreement), "n": acc + dis, "window": win}
    flagged, why = _most_reliable(cards)
    for c in cards:
        c["most_reliable"] = c["source"] == flagged
    return {"window": {"days": days, "from": _day(since), "to": _day(now)},
            "columns": [{"key": k, "method": m} for k, m in METHODS.items()], "flag_method": FLAG_METHOD,
            "letters": [{"letter": lt, "from": floor} for lt, floor in LETTERS],
            "min_decisions": MIN_DECISIONS, "most_reliable": flagged, "most_reliable_why": why, "sources": cards}


def _most_reliable(cards: list[dict]) -> tuple[str | None, str]:
    ranked = sorted((c for c in cards if c["agreement"]["n"] >= MIN_DECISIONS and c["fetch_success"]["n"] > 0),
                    key=lambda c: (-c["agreement"]["k"] / c["agreement"]["n"], -(c["fetch_success"]["value"] or 0), c["source"]))
    if len(ranked) < 2:
        return None, f"fewer than two sources with {MIN_DECISIONS} or more decisions and a fetch in the window: nothing to compare"
    top, runner = ranked[0], ranked[1]
    if _apart(top["fetch_success"], runner["fetch_success"]) and _apart(top["agreement"], runner["agreement"]):
        return top["source"], f"{top['source']}'s intervals on fetch success and agreement both lie above {runner['source']}'s"
    return None, f"{top['source']}'s intervals overlap {runner['source']}'s: no source stands out yet"


# --- the route ---------------------------------------------------------------------------------------------
WINDOWS = {"7": 7, "30": 30, "all": None}


def build(home: Path, profile: str, now: float, days: int | None = WINDOW_DAYS) -> tuple[int, dict]:
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy, quiet_overlay=True)
    profiles = load_profiles(home)
    if profile not in profiles:
        return 404, {"error": f"unknown profile {clean(profile, 60)!r}", "profiles": sorted(profiles)}
    try:
        conn = connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        return 200, {"profile": profile, "profiles": sorted(profiles), "rows": [], "scorecards": None, "generated_at": now,
                     "note": "no database yet: run the crawler first"}
    try:
        cards = scorecards(conn, now, days)
        found = rows(profile, conn=conn, cfg=cfg, home=home, letters={c["source"]: c["grade"]["value"] for c in cards["sources"]})
    finally:
        conn.close()
    q = profiles[profile].qualify
    return 200, {"profile": profile, "profiles": sorted(profiles), "rows": found, "scorecards": cards, "generated_at": now,
                 "grade_method": GRADE_METHOD, "window": "all" if days is None else str(days), "labels": list(q.labels) if q else []}


def results_route(site, request) -> tuple[int, dict]:
    """Company names and crawled excerpts: only for the page itself (its token, no foreign Origin), as the prompt editor reads."""
    from .tryit import _guard_get
    if (bad := _guard_get(request)) is not None:
        return bad
    query = parse_qs(urlsplit(request.path).query)
    profile = (query.get("profile") or [""])[0]
    window = (query.get("window") or ["30"])[0]
    if window not in WINDOWS:
        return 422, {"error": "window is 7, 30 or all"}
    now = site.now() if callable(getattr(site, "now", None)) else time.time()
    try:
        if not profile:
            names = sorted(load_profiles(site.home))
            if not names:
                return 404, {"error": "no profiles yet: add one to profiles.yaml", "profiles": []}
            profile = names[0]
        return build(site.home, profile[:60], now, WINDOWS[window])
    except ProfileError as e:
        return 409, {"error": "profiles.yaml doesn't load: " + clean(str(e).splitlines()[0], 200)}


# --- deciding from the page ------------------------------------------------------------------------------------
DECISIONS = {"accept": "accepted", "dismiss": "dismissed"}


def _refusal(status: str, decision: str, held_reason: str | None) -> str | None:
    """The same refusals as ``feedback.Feedback``, said before anything is written."""
    if decision == "accept" and status == "held":
        return f"it is held ({clean(held_reason, 160) or 'no reason given'}); review the source first"
    if decision == "accept" and status in ("expired", "redacted"):
        return f"it is {status}"
    if decision == "dismiss" and status in ("done", "redacted"):
        return f"it is {status}"
    return None


def decide_route(site, body: dict) -> tuple[int, dict]:
    """Accept or dismiss one suggestion. First call: what it would do and which scorecards it feeds; with ``confirm`` and
    ``expect`` (the status the preview saw) it is recorded through ``feedback.Feedback``, as the CLI records it."""
    from .feedback import Feedback, FeedbackError
    from .resultfeed import FeedSink, zone
    from .sinks.ics import IcsSink
    from .webwrites import _confirmed, _ok, _refuse
    sid, decision = body.get("suggestion"), body.get("decision")
    if type(sid) is not int or sid <= 0:
        return _refuse("say which suggestion (its number)", 422)
    if decision not in DECISIONS:
        return _refuse("decision is accept or dismiss", 422)
    try:
        conn = connect_readonly(site.home)
    except (FileNotFoundError, sqlite3.Error):
        return _refuse("there is no database yet", 409)
    try:
        found = db_rows(conn, "SELECT id, title, status, held_reason, item_ids FROM suggestions WHERE id=?", (sid,))
        if not found:
            return _refuse(f"there is no suggestion #{sid}", 404)
        sg = found[0]
        sources = sorted(_item_sources(conn, uj(sg["item_ids"], [])))
    finally:
        conn.close()
    why = _refusal(sg["status"], decision, sg["held_reason"])
    if why:
        return _refuse(f"#{sid} can't be {DECISIONS[decision]}: {why}", 409)
    verb = "Accept" if decision == "accept" else "Dismiss"
    feeds = (f"It counts toward the agreement and yield of {', '.join(clean(x, 60) for x in sources)} on the scorecards."
             if sources else "None of its items can be traced to a source, so no scorecard changes.")
    if not _confirmed(body):
        return 200, {"written": False, "title": f"{verb} #{sid}?", "status": sg["status"], "sources": sources, "lines": [
            clean(sg["title"], 200), feeds,
            "It is recorded as `ninshubur " + decision + f" {sid}` would record it; you can decide the other way later."]}
    if body.get("expect") != sg["status"]:
        return _refuse("the suggestion changed since the preview; look again", 409)
    policy = Policy.load(site.home)
    cfg = load_config(site.home, policy=policy, quiet_overlay=True)
    conn = connect(site.home)
    try:
        sinks = [IcsSink(conn, site.home, str(cfg.get("sinks", "ics", "path", default="feeds/timings.ics")), now=site.now),
                 FeedSink(conn, site.home, zone(cfg), site.now)]
        fb = Feedback(conn, sinks, now=site.now)
        feed = None
        try:
            if decision == "accept":
                fb.accept(sid)
            else:
                fb.dismiss(sid)
        except FeedbackError as e:
            return _refuse(clean(str(e), 200), 409)
        except OSError:  # accept recorded the decision, then the calendar file failed: written again, or named, below
            pass
        conn.commit()
        try:
            for sink in sinks:
                sink.write_all()
        except OSError as e:
            feed = e
    finally:
        conn.close()
    lines = [f"{clean(sg['title'], 200)}: {DECISIONS[decision]}.", feeds]
    if feed is not None:
        lines.append(f"The decision is saved, but the calendar file {sinks[0].path.name} could not be written "
                     f"({clean(feed.strerror or type(feed).__name__, 100)}). Put that right; the next decision writes the whole file again.")
    return _ok(f"#{sid} {DECISIONS[decision]}", lines,
               written=True, id=sid, status=DECISIONS[decision])


# --- an order's records: one generic table ----------------------------------------------------------------------------------
# The table of ``ninshubur order results ID`` (and, later, the Orders tab and the Results tab's order picker): one column per
# field the order declares, then ``source`` (the site the record was read on), ``stage`` (its rung on the explorer's ladder when it
# was handed off), ``grade`` (letter and number as for a company, ``GRADE_METHOD``: the letter is the explorer source's, the number
# counts the independent sites that gave the same record) and ``found_at`` (when it was first stored, UTC). Records a taint detector
# flagged are not listed; their number is. Reads only.
ORDER_FIXED = ("source", "stage", "grade", "found_at")
ORDER_CELL_CHARS = 40


def _found(ts: Any) -> str | None:
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%d %H:%M") if isinstance(ts, (int, float)) and ts > 0 else None


def _moment(value: Any, zone: Any = 0) -> Any:
    """A stored ``date`` or ``datetime`` field (seconds since 1970, UTC) as text: the day, with the time and its zone when it is not
    midnight. ``zone`` is the offset in seconds the page wrote the time in, and the text is the page's own time (``2027-06-10 00:30
    +02:00``); None, the page names no zone, and none is shown; anything else, such as a row stored before zones were kept, is UTC.
    Anything that is not such a number is given back as it is. Counted from 1970 by hand, as ``fromtimestamp`` takes no earlier time
    on Windows."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    try:
        offset = zone if type(zone) is int and abs(zone) < 86400 else 0
        at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=value + offset)
    except (OverflowError, ValueError):
        return value
    day = at.date().isoformat()
    if (at.hour, at.minute, at.second) == (0, 0, 0):
        return day
    ahead = abs(offset) // 60
    name = "" if zone is None else f" {'-' if offset < 0 else '+'}{ahead // 60:02}:{ahead % 60:02}" if offset else " UTC"
    return f"{day} {at.hour:02}:{at.minute:02}{name}"


def _order_records(conn: sqlite3.Connection, order) -> tuple[list[tuple[Any, dict, dict, str]], int]:
    """The order's stored records, newest first: (the item, its attrs, its fields as ``order_table`` shows them, its required values as one
    text) of each, and how many a detector flagged, which are not among them."""
    found = db_rows(conn, """SELECT id, attrs, first_seen_at, last_seen_at, tainted FROM items
                             WHERE source='explorer' AND kind='discovery' AND json_extract(attrs, '$.order')=?
                             ORDER BY first_seen_at DESC, id DESC""", (order.id,))
    names = list(order.fields)
    dated = {n for n, s in order.fields.items() if s.get("type") in ("date", "datetime")}
    req = [n for n, s in order.fields.items() if s.get("required")] or names

    def key(values: dict) -> str:  # the same record seen again is the same required values, as stored (the hand-off's own idea of one record)
        return repr([values.get(n) for n in req])

    mine, left_out = [], 0
    for it in found:
        if it["tainted"]:
            left_out += 1
            continue
        a = uj(it["attrs"]) if isinstance(it["attrs"], str) else (it["attrs"] or {})
        values = a.get("fields") if isinstance(a, dict) and isinstance(a.get("fields"), dict) else {}
        zones = a.get("zones") if isinstance(a, dict) and isinstance(a.get("zones"), dict) else {}
        fields = {n: _moment(values.get(n), zones.get(n, 0)) if n in dated else values.get(n) for n in names}
        mine.append((it, a, fields, key(values)))
    return _one_row_a_thing(conn, order, mine), left_out


def _own_page(value: Any) -> str:
    """A link in the one spelling a record's id gives it (``handoff._same_link``); "" for one that is no page of a single thing: none,
    a place inside a page (``#oak``, not a route such as ``#/e/1``), or a site's front page."""
    from .explorer.handoff import _same_link
    try:
        u = _same_link(value) if isinstance(value, str) and value else ""
        at = urlsplit(u)
        if "#" in value and not at.fragment:
            return ""
        return u if at.path != "/" or at.query or at.fragment else ""
    except (TypeError, ValueError):
        return ""


_INDEX_FILE = re.compile(r"/(?:index\.(?:html?|php)|default\.aspx?)$", re.I)    # what a server gives for the folder's own address


def _address(value: Any) -> str:
    """``_own_page`` without what sites spell in two ways for one page: ``www.``, a slash at the end, the name of an index file. Only good for
    comparing two records that have the same name too: a server may give two pages for two such addresses, which is rare."""
    if not (u := _own_page(value)):
        return ""
    at = urlsplit(u)
    path = _INDEX_FILE.sub("/", at.path).rstrip("/")
    route = f"#{at.fragment}" if at.fragment else ""
    return f"{at.netloc.removeprefix('www.')}{path}?{at.query}{route}" if path or at.query or route else ""


# One sign in the shapes a site's list and its page may write it in.
_SIGNS = str.maketrans({**dict.fromkeys("‘’ʼ′", "'"), **dict.fromkeys("“”″", '"'), **dict.fromkeys("‐‑–—−", "-")})
# What a list may add to a thing's name and still mean that thing: whether it can be had, set apart by a dash, a colon, a comma or brackets.
_STATUS = (r"(?:sold(?: out)?|reserved|available|unavailable|in stock|out of stock|sale pending|under offer|closed|filled|expired|cancell?ed|"
           r"postponed|fully booked|verkauft|reserviert|ausgebucht|abgesagt|vendu|réservé|vendido|reservado|venduto|prenotato|verkocht|gereserveerd|"
           r"prodano|prodato|rezervisano|sprzedane|продано|зарезервировано)")
_STATUS_BEFORE = re.compile(rf"(?:\[{_STATUS}\]|\({_STATUS}\)|{_STATUS}\s*[-–—:|!])\s*")
_STATUS_AFTER = re.compile(rf"\s*(?:\[{_STATUS}\]|\({_STATUS}\)|(?:[,:|]|\s[-–—])\s*{_STATUS})$")


def _bare_name(name: Any) -> str:
    """A thing's name without the case, the spacing, a closing stop, the shape of quotes and dashes, and a status before or after it; ""
    for what is no text."""
    said = " ".join(name.translate(_SIGNS).split()).casefold().rstrip(".!") if isinstance(name, str) else ""
    while (cut := _STATUS_AFTER.sub("", _STATUS_BEFORE.sub("", said, count=1) if _STATUS_BEFORE.match(said) else said)) != said:
        said = cut
    return said


def _same_day(a: Any, b: Any) -> bool:
    """Whether two starts, as ``_moment`` writes them, may be one: the same, or the same day when one of them has no time."""
    return a == b or isinstance(a, str) and isinstance(b, str) and a[:10] == b[:10] and 10 in (len(a), len(b))


def _compared(value: Any, kind: str) -> str:
    """A required value without what one value is written in two ways by: a text's case, spacing and signs (``_bare_name``), a link's
    spelling (``_address``), the time of day in a ``date``."""
    if not isinstance(value, str):
        return repr(value)
    if kind == "url":
        return _address(value) or value
    return value[:10] if kind == "date" else _bare_name(value)


def _records_of_one_thing(conn: sqlite3.Connection, order, mine: list[tuple]) -> list[list[int]]:
    """The records that are one thing under two names or two spellings of its link, as places in ``mine``, each group with the record to keep
    first: the one read on the thing's own page, else the one read last. All of this is needed: one site; one address (``_address``) in
    the field the order reads from ``url``; one name (``_bare_name``), and nothing of another name at that address, as a list's row may only
    link to another thing's page (``Clapper for Tenor bell``); the same in every other required field (``_compared``); no two that start on
    different days; and no page that gave two of them, as that page then shows two things. A record that gives no start joins those of one
    day, and none when there are two."""
    from .explorer.handoff import NAME_PATHS
    paths = (order.how.get("structured") or {}).get("map") or {}
    links = [n for n, path in paths.items() if path == "url" and order.fields.get(n, {}).get("type") == "url"]
    named = [n for n, path in paths.items() if path in NAME_PATHS]
    starts = [n for n, path in paths.items() if path.split(".")[-1] == "startDate" and order.fields.get(n, {}).get("type") in ("date", "datetime")]
    if len(links) != 1 or not named:
        return []
    apart = [f for f in order.required if f not in (links[0], *named, *starts)]    # what the order says makes a record another one
    there: dict[tuple, list[int]] = {}
    for n, (_, a, fields, _) in enumerate(mine):
        if to := _address(fields.get(links[0])):
            there.setdefault((a.get("site"), to), []).append(n)
    groups = []
    for those in there.values():
        names = {tuple(_bare_name(mine[n][2].get(f)) for f in named) for n in those}
        if len(those) < 2 or len(names) > 1 or not all(names.pop()):
            continue
        alike: dict[tuple, list[int]] = {}
        for n in those:
            alike.setdefault(tuple(_compared(mine[n][2].get(f), order.fields[f].get("type")) for f in apart), []).append(n)
        for same in alike.values():
            days: list[list[int]] = []
            undated = []

            def when(n: int) -> list:
                return [mine[n][2].get(f) for f in starts]
            for n in sorted(same, key=lambda n: -len(str(when(n)))):    # those with a time first: a day without one may be any of its times
                fits = [d for d in days if all(_same_day(x, y) for m in d for x, y in zip(when(n), when(m), strict=True))]
                if not any(when(n)):
                    undated.append(n)
                elif len(fits) == 1:
                    fits[0].append(n)
                else:
                    days.append([n])
            groups += [days[0] + undated] if len(days) == 1 else [*days, undated]
    if not (groups := [g for g in groups if len(g) > 1]):
        return []
    read_on: dict[int, set] = {}    # the pages a record was read on before its latest one
    for i, old in conn.execute("""SELECT c.item_id, c.old FROM item_changes c JOIN items i ON i.id = c.item_id
                                  WHERE c.field='page' AND i.source='explorer' AND i.kind='discovery'"""):
        read_on.setdefault(i, set()).add(uj(old, None))

    def keep_first(n: int) -> tuple:
        it, a, fields, _ = mine[n]
        return _address(a.get("page")) != _address(fields.get(links[0])), -it["last_seen_at"], -it["id"]
    out = []
    for g in groups:
        pages: dict[str, set] = {}    # by the required values: two records with the same ones differ by the start in their id, never by a page
        for n in g:
            pages.setdefault(mine[n][3], set()).update({mine[n][1].get("page"), *read_on.get(mine[n][0]["id"], ())})
        if len(set().union(*pages.values())) == sum(map(len, pages.values())):
            out.append(sorted(g, key=keep_first))
    return out


def _one_row_a_thing(conn: sqlite3.Connection, order, mine: list[tuple]) -> list[tuple]:
    """The records with each group of ``_records_of_one_thing`` joined into its first: that one's values stay, and only the fields it left
    empty are filled from the others, as the hand-off does for two pages that name a thing alike (``handoff._keep_from_other_pages``): of a
    date and the words kept for it, only what the first gave. ``read_on`` in the attrs names the page of each value so filled. Nothing stored
    changes."""
    pairs = {n: w for n in order.fields if (w := order.words_beside(n))}
    beside = {**pairs, **{w: n for n, w in pairs.items()}}
    joined = set()
    for m, *others in _records_of_one_thing(conn, order, mine):
        for n in others:
            it, a, fields, same = mine[m]
            _, la, more, _ = mine[n]
            there = la.get("read_on") or {}
            new = {f: v for f, v in more.items() if v is not None and fields.get(f) is None and fields.get(beside.get(f, "")) is None}
            read_on = {**(a.get("read_on") or {}), **{f: there.get(f, la.get("page")) for f in new}}
            mine[m] = (it, {**a, "read_on": read_on, "joined": [*a.get("joined", []), mine[n][0]["id"]]}, {**fields, **new}, same)
            joined.add(n)
    return [r for n, r in enumerate(mine) if n not in joined]


def order_rows_by_site(conn: sqlite3.Connection, order, now: float | None = None) -> dict[str, dict[str, int]]:
    """Site -> how many of the order's stored records are ``rows`` of its table, left out ``by_words`` of the order, or ``flagged``; for an
    order with conditions (``keep``) also how many those leave out, ``by_keep``."""
    out: dict[str, dict[str, int]] = {}
    none = {"rows": 0, "by_words": 0, "flagged": 0, **({"by_keep": 0} if order.keep else {})}

    def add(site: Any, key: str, n: int = 1) -> None:
        out.setdefault(str(site or ""), dict(none))[key] += n
    mine = [{"fields": fields, "site": a.get("site")} for _, a, fields, _ in _order_records(conn, order)[0]]
    kept, said = orderwords.split(order.leave_out, mine)
    kept, failed = _judged(order, kept, now)
    for key, those in (("rows", kept), ("by_words", said["rows"]), ("by_keep", failed.get("rows", []))):
        for r in those:
            add(r["site"], key)
    for r in db_rows(conn, """SELECT json_extract(attrs, '$.site') AS site, COUNT(*) AS n FROM items WHERE source='explorer' AND kind='discovery'
                              AND json_extract(attrs, '$.order')=? AND tainted GROUP BY 1""", (order.id,)):
        add(r["site"], "flagged", r["n"])
    return out


def _judged(order, rows_: list[dict], now: float | None) -> tuple[list[dict], dict]:
    """The rows that pass the order's conditions at ``now``, and what those leave out (``orderkeep.split``); all of them and {} without any."""
    if not order.keep:
        return rows_, {}
    return orderkeep.split(order.keep, rows_, order.fields, orderkeep.Today.at(time.time() if now is None else now))


def order_keep(conn: sqlite3.Connection, order, now: float) -> tuple[int, dict]:
    """(how many rows the order has stored, what its conditions leave out of the table: ``orderkeep.split``, of the rows its words leave in)."""
    mine = [{"fields": fields} for _, _, fields, _ in _order_records(conn, order)[0]]
    return len(mine), _judged(order, orderwords.split(order.leave_out, mine)[0], now)[1]


def order_words(conn: sqlite3.Connection, order) -> tuple[int, dict]:
    """(how many rows the order's table would have without its ``leave_out``, what those words leave out: ``orderwords.split``)."""
    mine, _ = _order_records(conn, order)
    return len(mine), orderwords.split(order.leave_out, [{"fields": fields} for _, _, fields, _ in mine])[1]


def order_table(conn: sqlite3.Connection, order, now: float) -> dict:
    """``{"order", "columns", "rows", "left_out"}``: ``columns`` are the order's field names, each row has ``fields`` (name -> text,
    list of texts or None; a date as ``_moment`` writes it), the ``ORDER_FIXED`` keys and the item's ``id``, and ``read_on`` (name -> page)
    when a value was read on another page than the record's; ``left_out`` counts the
    tainted records not listed. Newest first. ``order`` is an ``orders.Order``. With words in its ``leave_out`` there is
    ``left_out_by_words`` too (``orderwords.split``): the rows those words keep out of ``rows``, and how many each word does. With conditions
    (``keep``) there is ``left_out_by_keep`` (``orderkeep.split``), for the rows the words left in, and each row says why it is ``unclear``."""
    names = list(order.fields)
    mine, left_out = _order_records(conn, order)

    sites: dict[str, set[str]] = {}
    for _, a, _, same in mine:
        sites.setdefault(same, set()).add(str(a.get("site") or ""))
    letters = {c["source"]: c["grade"]["value"] for c in scorecards(conn, now)["sources"]}
    out = []
    for it, a, fields, same in mine:
        g = company_grade(["explorer"], len(sites[same]), letters)
        out.append({"id": int(it["id"]), "fields": fields, "source": str(a.get("site") or ""), "stage": str(a.get("stage") or ""),
                    "grade": f"{g['letter']}{g['number']}", "found_at": _found(it["first_seen_at"]),
                    **({"read_on": a["read_on"]} if a.get("read_on") else {}), **({"joined": a["joined"]} if a.get("joined") else {})})
    table = {"order": order.id, "columns": names, "money": money_columns(order), "rows": out, "left_out": left_out}
    if left_out and (flagged := _flagged_sites(conn, order.id)):
        table["left_out_sites"] = flagged
    if order.leave_out:
        table["rows"], table["left_out_by_words"] = orderwords.split(order.leave_out, out)
    if order.keep:
        table["rows"], table["left_out_by_keep"] = _judged(order, table["rows"], now)
    return table


def _flagged_sites(conn: sqlite3.Connection, order_id: str) -> dict[str, int]:
    """Site -> how many of the order's stored records a detector flagged. A flag is for the whole page a record was read on, or for
    the record's own text, so ordinary records can be among them."""
    found = db_rows(conn, """SELECT json_extract(attrs, '$.site') AS site, COUNT(*) AS n FROM items
                             WHERE source='explorer' AND kind='discovery' AND json_extract(attrs, '$.order')=? AND tainted
                             GROUP BY 1 ORDER BY 1""", (order_id,))
    return {str(r["site"]): int(r["n"]) for r in found if r["site"]}


_STOP_CODES = re.compile(r"taint: high-severity content \(([a-z0-9_, ]+)")
_LOST_PAGE = re.compile(r"taint_high lost=(\d+) codes=([a-z0-9_,]*)")    # ``explorer/cycle.py`` TAINT_LOST


def stopped_sites(home: Path, order_id: str) -> list[dict]:
    """The sites of this order's pages where a high-severity detector finding kept a page out: the sites the explorer stopped for it,
    and those it was reopened from and whose page has not been read again. Each has the detectors' codes, how many records of the
    order the pages held (None for a page read before that was counted) and a line that says so. The records are never stored, so
    without this the site's rows are just absent. ``[]`` with no explorer database."""
    from . import forecast
    conn = forecast._open(home)
    try:
        stopped = forecast._rows(conn, """SELECT site, status_reason FROM explorer_sites WHERE status='stopped' AND status_reason LIKE 'taint:%'
                                          AND site IN (SELECT site FROM explorer_frontier WHERE order_id=?)""", (order_id,))
        pages = forecast._rows(conn, "SELECT site, outcome FROM explorer_frontier WHERE order_id=? AND outcome LIKE '%taint_high lost=%'", (order_id,))
    finally:
        if conn is not None:
            conn.close()
    found: dict[str, dict] = {}

    def at(site: Any) -> dict:
        site = re.sub(r"[^\w.:-]", "?", str(site))
        return found.setdefault(site, {"site": site, "codes": [], "records": None, "pages": 0, "stopped": False})
    for site, reason in stopped:
        s, m = at(site), _STOP_CODES.match(str(reason))
        s["stopped"] = True
        s["codes"] += [c for c in m[1].split(", ") if c] if m else []
    for site, outcome in pages:
        if m := _LOST_PAGE.search(str(outcome)):
            s = at(site)
            s["pages"] += 1
            s["records"] = (s["records"] or 0) + int(m[1])
            s["codes"] += [c for c in m[2].split(",") if c]
    out = []
    for site in sorted(found):
        s = found[site]
        s["codes"] = list(dict.fromkeys(s["codes"]))
        why, n = ", ".join(s["codes"]) or "high-severity content", s["records"]
        count = "" if n is None else f"{n} record{'' if n == 1 else 's'}"
        if not s.pop("stopped"):
            line = (f"{site}: a detector found {why} on {s['pages']} page{'' if s['pages'] == 1 else 's'}, so {count} "
                    f"{'was' if n == 1 else 'were'} not kept")
        elif n is None:
            line = (f"{site} was stopped: a detector found {why} on one of its pages, so that page gave no records "
                    "(how many it had is not kept) and the site is not read again")
        else:
            line = f"{site} was stopped: a detector found {why} on one of its pages, so {count} there {'was' if n == 1 else 'were'} " \
                   "not kept and the site is not read again"
        out.append({"site": site, "codes": s["codes"], "records": n, "line": line})
    return out


def with_stopped(home: Path, table: dict) -> dict:
    """``table`` with ``stopped_sites``, when there are any, and ``records_lost``: the records the detectors keep out of it, flagged
    ones and those of pages that were never kept, when there is any."""
    if stopped := stopped_sites(home, table["order"]):
        table["stopped_sites"] = stopped
    if lost := table.get("left_out", 0) + sum(s["records"] or 0 for s in stopped):
        table["records_lost"] = lost
    return table


def flagged_line(table: dict) -> str:
    """"" or how many records a detector's flag keeps out of the table, and of which sites."""
    if not table.get("left_out"):
        return ""
    by = ", ".join(f"{s}: {n}" for s, n in table.get("left_out_sites", {}).items())
    return f"{table['left_out']} left out because a detector flagged them" + (f" or the page they were read on ({by})" if by else "")


def detector_lines(table: dict) -> list[str]:
    """What the detectors keep out of ``table``, as lines for where the table itself has no place for them."""
    lines = [*([flagged] if (flagged := flagged_line(table)) else []), *(s["line"] for s in table.get("stopped_sites", []))]
    if flagged and any(s["records"] for s in table.get("stopped_sites", [])):
        lines.append(f"{table['records_lost']} records in all are not in the table because of detectors")
    return lines


LEFT_BY = "left out by"    # a column no field of an order can be called (it has spaces)


def fixed_columns(table: dict) -> tuple[str, ...]:
    """The columns after the order's own fields."""
    return table.get("fixed") or ((*ORDER_FIXED, orderkeep.UNCLEAR) if "left_out_by_keep" in table else ORDER_FIXED)


LEFT_OUT = (("left_out_by_words", orderwords.named), ("left_out_by_keep", orderkeep.named))


def left_out_table(table: dict) -> dict:
    """The rows the order's words and conditions left out, as a table of their own: its last column says which did it."""
    gone = [{**r, LEFT_BY: ", ".join(map(said, r["by"]))} for key, said in LEFT_OUT for r in table.get(key, {}).get("rows", [])]
    return {**{k: v for k, v in table.items() if k not in (*dict(LEFT_OUT), "left_out_sites", "stopped_sites", "records_lost")},
            "left_out": 0, "rows": gone, "fixed": (*ORDER_FIXED, LEFT_BY)}


def money_columns(order) -> list[str]:
    """The names of an order's ``money`` fields, for the table: the CSV gives each two columns."""
    return [n for n, s in order.fields.items() if s.get("type") == "money"]


def order_csv(table: dict) -> str:
    """The table as CSV through ``export``'s formula guard. A field called like one of the fixed columns is headed ``field_<name>``. A
    ``money`` field has two columns, side by side: its own name holds the amount, a plain number a spreadsheet can sum, and
    ``<name>_currency`` the currency (with ``_`` after it while a field of the order has that name)."""
    from .export import render_csv_table
    fixed = fixed_columns(table)
    taken = {*table["columns"], *ORDER_FIXED, *fixed}
    head: list[str] = []
    for n in table["columns"]:
        head.append(f"field_{n}" if n in ORDER_FIXED or n in fixed else n)
        if n in table["money"]:
            beside = f"{n}_currency"
            while beside in taken:
                beside += "_"
            taken.add(beside)
            head.append(beside)

    def cells(fields: dict) -> list:
        out = []
        for n in table["columns"]:
            v = fields.get(n)
            whole = not money.problem(v)
            if n in table["money"]:   # a value from before the field was money is a bare one: no currency is made up for it
                out += [v["amount"], v["currency"]] if whole else [v, None]
            else:
                out.append(money.text(v) if whole else v)
        return out
    return render_csv_table(head + list(fixed), [cells(r["fields"]) + [r[k] for k in fixed] for r in table["rows"]])


def order_lines(table: dict) -> list[str]:
    """The table as plain lines for a terminal: a cell is cut to ``ORDER_CELL_CHARS``, a list shown with `` | `` between items."""
    def cell(v: Any) -> str:
        s = "-" if v is None else " | ".join(map(str, v)) if isinstance(v, list) else money.text(v)
        s = " ".join(s.split())
        return s if len(s) <= ORDER_CELL_CHARS else s[:ORDER_CELL_CHARS - 1] + "…"
    fixed = fixed_columns(table)
    head = [*table["columns"], *fixed]
    body = [[cell(r["fields"].get(n)) for n in table["columns"]] + [r[k] or "-" if k == orderkeep.UNCLEAR else cell(r[k]) for k in fixed]
            for r in table["rows"]]
    width = [max([len(h), *(len(r[i]) for r in body)]) for i, h in enumerate(head)]
    out = ["  ".join(h.ljust(w) for h, w in zip(head, width, strict=True)).rstrip()]
    out += ["  ".join(c.ljust(w) for c, w in zip(r, width, strict=True)).rstrip() for r in body]
    n = len(body)
    said = detector_lines(table)
    first = f"; {said.pop(0)}" if table["left_out"] else ""
    out.append(f"{n} record{'s' if n != 1 else ''} of order {table['order']}{first}")
    out += said
    return out + left_out_lines(table)


def left_out_lines(table: dict) -> list[str]:
    """How many rows the order's words left out, by which word, how many its conditions did, by which one, and the command that lists them."""
    said = [table[key] for key, _ in LEFT_OUT if key in table]
    return [x["line"] + (f"; `ninshubur order results {table['order']} --left-out` lists them" if x["rows"] else "") for x in said]


def cmd_order_results(args, app) -> int:
    """``ninshubur order results ID [--left-out] [--csv|--json]``: the order's records, from a read-only open of the database, or with
    ``--left-out`` only the rows the order's words and conditions keep out of the table."""
    import json as _json
    import sys

    from .orders import OrderError, load
    try:
        order = load(app.home, args.id)
    except OrderError as e:
        print(f"order results: {e}", file=sys.stderr)
        return 2
    try:
        conn = connect_readonly(app.home)
    except (FileNotFoundError, sqlite3.Error):
        table = {"order": order.id, "columns": list(order.fields), "money": money_columns(order), "rows": [], "left_out": 0}
    else:
        try:
            table = order_table(conn, order, app.now())
        finally:
            conn.close()
    table = with_stopped(app.home, table)
    if args.left_out:
        if not order.leave_out and not order.keep:
            print(f"order results: order {order.id} has no leave_out words, so they leave no row out", file=sys.stderr)
            return 2
        ask = (("left_out_by_words", "words", order.leave_out), ("left_out_by_keep", "conditions", order.keep))
        said = [(key, words) for key, words, there in ask if there]
        line = "\n".join(table.get(key, {}).get("line", f"0 rows left out by the order's {words}") for key, words in said)   # no database yet: no row
        table = left_out_table(table)
    if args.json:
        print(_json.dumps({k: v for k, v in table.items() if k != "fixed"}, ensure_ascii=True))
    elif args.csv:
        if reconfigure := getattr(sys.stdout, "reconfigure", None):   # a redirect on Windows is cp1252, which has no byte-order mark
            reconfigure(encoding="utf-8")
        sys.stdout.write(order_csv(table))
        for line in detector_lines(table):   # beside the file, which has no place for them
            print(line, file=sys.stderr)
        for said in left_out_lines(table):   # beside the file, which has no place for it
            print(said, file=sys.stderr)
    elif args.left_out:
        print("\n".join([*order_lines(table)[:-1], line]))
    else:
        from . import orderfill
        print("\n".join([*order_lines(table), *orderfill.lines(orderfill.fill_of(app.home, order, table))]))
    return 0


def _register() -> None:
    from .web import GET_ROUTES, JS, POST_ROUTES, STATIC
    from .webwrites import WRITE_LOCK

    def locked(site, body: dict) -> tuple[int, dict]:
        with WRITE_LOCK:
            return decide_route(site, body)

    GET_ROUTES.setdefault("/api/results", results_route)
    POST_ROUTES.setdefault("/api/decide", locked)
    # The Results page and the helpers both new pages share join web.py's fixed static files (read when a Site starts).
    STATIC.setdefault("/static/results.js", ("results.js", JS))
    STATIC.setdefault("/static/panels.js", ("panels.js", JS))
    STATIC.setdefault("/static/panels.css", ("panels.css", "text/css; charset=utf-8"))


_register()
