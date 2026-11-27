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
        return 200, {"profile": profile, "profiles": sorted(profiles), "rows": [], "generated_at": now,
                     "note": "no database yet: run the crawler first"}
    try:
        found = rows(profile, conn=conn, cfg=cfg, home=home)
    finally:
        conn.close()
    return 200, {"profile": profile, "profiles": sorted(profiles), "rows": found, "generated_at": now}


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
