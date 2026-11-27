"""The Results view: one row per company, and a scorecard per source. Reads only.

``rows(profile)``: every company with an untainted hiring posting (``companies.companies``), each with a one-paragraph description
built from its evidence fields, why it was suggested (the suggestion's kind, reasons and evidence values), confidence, estimated
value and cost, the latest qualify answer for this profile (label, model, reason), the held reason, the status of its suggestion
and the sources behind it. Every crawled string goes through ``webstate.clean`` (contact details and links out, control
characters out, capped) and the page draws it with ``textContent``; no address found in content is sent to the page.

``GET /api/results?profile=P`` answers both, through web.py's ``GET_ROUTES``.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .analyze import qualify as Q
from .companies import Resolver, evidence_items
from .companies import companies as company_list
from .config import Config, load_config
from .db import connect_readonly, uj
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
    for r in Q.latest(conn, profile):
        if r["subject_key"] not in best or r["id"] > best[r["subject_key"]]["id"]:
            best[r["subject_key"]] = r
    return best


def rows(profile: str, *, conn: sqlite3.Connection, cfg: Config | None = None, home: Path | None = None) -> list[dict]:
    """One row per company with an untainted hiring posting. Reads only."""
    profiles = load_profiles(home)
    resolver = Resolver.load(cfg, profiles, home)
    summaries = company_list(conn, resolver)
    usable = evidence_items(conn, resolver)
    suggested = _suggestions(conn, profile)
    answers = _answers(conn, profile)
    out = []
    for c in summaries:
        name = clean(c.name, 80)
        sugg = suggested.get(c.key, [])
        top = sugg[0] if sugg else None
        sources = set(c.sources) | (_item_sources(conn, uj(top["item_ids"], [])) if top else set())
        a = answers.get(c.key)
        out.append({
            "key": c.key, "name": name, "description": describe(name, usable.get(c.key, []), c.held),
            "postings": c.postings, "first_seen": _day(c.first_at), "last_seen": _day(c.last_at),
            "suggested": top is not None, "suggestions": len(sugg),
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
    out.sort(key=lambda r: (not r["suggested"], -(r["est_value_usd"] or 0), -r["postings"], r["name"].lower()))
    return out


# --- source scorecards -------------------------------------------------------------------------------------
WINDOW_DAYS = 30
MIN_DECISIONS = 5
NOT_ENOUGH = "not enough decisions yet"
#: The scorecard's columns in page order, each with the one line the page shows on hover or focus. docs/USAGE.md repeats
#: every sentence word for word (a test checks it), so change both together.
METHODS: dict[str, str] = {
    "tier": "The source's tier from config.yaml (1 = most trusted, 4 = least); a setting, not a count.",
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
    "corroboration": "Of the suggestions created in the window that cite the source's items, the share that also cite "
                     "an item from another source.",
}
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


def _traced(conn: sqlite3.Connection) -> dict[int, set[str]]:
    """Suggestion id → the sources of the items its ``item_ids`` name (through ``items``)."""
    out: dict[int, set[str]] = {}
    for r in db_rows(conn, """SELECT s.id AS sid, i.source AS source FROM suggestions s, json_each(s.item_ids) je
                              JOIN items i ON i.id = je.value WHERE json_valid(s.item_ids)"""):
        out.setdefault(int(r["sid"]), set()).add(r["source"])
    return out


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


def scorecards(conn: sqlite3.Connection, now: float, days: int = WINDOW_DAYS) -> dict:
    """One scorecard per source over the last ``days`` days. Reads only. Decisions count across all profiles."""
    since = now - days * 86400.0
    win = f"last {days} days"
    srcs = {r["name"]: r for r in db_rows(conn, "SELECT name, tier, reputation, health, health_reason FROM sources")}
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
    traced = _traced(conn)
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
            "reputation": _setting(round(float(s["reputation"]), 3) if s else None),
            "health": {**_setting(s["health"] if s else None),
                       "reason": clean(s["health_reason"], 160) if s and s["health_reason"] else None},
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
            "corroboration": _share(sum(1 for sid in recent if len(traced[sid]) > 1), len(recent), win),
            "most_reliable": False,
        })
    flagged, why = _most_reliable(cards)
    for c in cards:
        c["most_reliable"] = c["source"] == flagged
    return {"window": {"days": days, "from": _day(since), "to": _day(now)},
            "columns": [{"key": k, "method": m} for k, m in METHODS.items()], "flag_method": FLAG_METHOD,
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
def build(home: Path, profile: str, now: float) -> tuple[int, dict]:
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
        found = rows(profile, conn=conn, cfg=cfg, home=home)
        cards = scorecards(conn, now)
    finally:
        conn.close()
    return 200, {"profile": profile, "profiles": sorted(profiles), "rows": found, "scorecards": cards, "generated_at": now}


def results_route(site, request) -> tuple[int, dict]:
    """Company names and crawled excerpts: only for the page itself (its token, no foreign Origin), as the prompt editor reads."""
    from .tryit import _guard_get
    if (bad := _guard_get(request)) is not None:
        return bad
    query = parse_qs(urlsplit(request.path).query)
    profile = (query.get("profile") or [""])[0]
    now = site.now() if callable(getattr(site, "now", None)) else time.time()
    try:
        if not profile:
            names = sorted(load_profiles(site.home))
            if not names:
                return 404, {"error": "no profiles yet: add one to profiles.yaml", "profiles": []}
            profile = names[0]
        return build(site.home, profile[:60], now)
    except ProfileError as e:
        return 409, {"error": "profiles.yaml doesn't load: " + clean(str(e).splitlines()[0], 200)}


def _register() -> None:
    from .web import GET_ROUTES
    GET_ROUTES.setdefault("/api/results", results_route)


_register()
