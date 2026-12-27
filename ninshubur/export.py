# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Exports for the operating team: a per-profile digest (Markdown, printable HTML) and flat CSV
files of suggestions or items. Everything is written with 0600 under the data directory; nothing
is sent anywhere. Audience is internal, so formulas, held reasons and tiers stay visible."""
from __future__ import annotations

import csv
import html
import io
import re
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .analyze.suggest import Suggester
from .db import rows, uj
from .logs import CannotJudge, write_keeping_notes, write_private
from .schedule import health_label, status_summary

KIND_LABELS = {
    "conference_prospecting": "Conference prospecting", "cfp_submit": "Calls for papers", "service_request_lead": "Service requests",
    "hiring_signal_outreach": "Hiring signals", "tool_outage": "Provider incidents", "outreach_window": "Outreach windows",
    "pain_content_idea": "Content ideas", "tooling_adopt": "Tooling", "tool_price_change": "Price changes",
    "tool_deprecation": "Deprecations", "local_meeting_suggestion": "Local meetings",
}
STATUS_ORDER = ("new", "accepted", "held", "done", "dismissed", "expired")


def parse_since(s: str | None, now: float) -> float | None:
    if not s:
        return None
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([hdw]?)", s.strip().lower())
    if not m:
        raise ValueError(f"--since takes a number and h, d or w, like 12h, 7d or 2w; got {s!r}")
    return now - float(m[1]) * {"h": 3600, "d": 86400, "w": 7 * 86400}[m[2] or "d"]


PROSPECT_COLUMNS = ["event", "event_date", "role", "name", "title", "company", "domain", "handle", "source_url", "fetched_at", "seen_events"]


def prospects_for_event(conn: sqlite3.Connection, event_uid: str) -> list[dict]:
    """Every person and organisation linked to an event's crawled pages, with the page it came from."""
    return rows(conn, """SELECT e.type, e.name, e.title, e.company, e.domain, e.handle, e.seen_events, ie.role, i.url AS source_url,
                                i.fetched_at, i.held AS page_held, i.tainted AS page_tainted
                         FROM items i JOIN item_entities ie ON ie.item_id=i.id JOIN entities e ON e.id=ie.entity_id
                         WHERE i.kind='prospect_page' AND json_extract(i.attrs, '$.event_uid')=? AND e.forgotten_at IS NULL
                         ORDER BY CASE ie.role WHEN 'sponsor' THEN 0 WHEN 'exhibitor' THEN 1 WHEN 'partner' THEN 2 ELSE 3 END, e.name""",
                (event_uid,))


def prospect_rows(conn: sqlite3.Connection, *, event: str | None = None, profile: str | None = None, since: float | None = None,
                  tz: ZoneInfo) -> list[dict]:
    """Flat prospect rows for CSV. ``event`` is an item id or uid; ``profile`` limits to events that have a
    prospecting suggestion for that profile."""
    where, params = [], []
    if event:
        where.append("(ev.uid=? OR CAST(ev.id AS TEXT)=?)")
        params += [event, event]
    if profile:
        where.append("ev.uid IN (SELECT substr(json_extract(s.entity_keys, '$[0]'), 7) FROM suggestions s "
                     "WHERE s.kind='conference_prospecting' AND s.profile=?)")
        params.append(profile)
    if since is not None:
        where.append("i.fetched_at >= ?")
        params.append(since)
    sql = f"""SELECT ev.title AS event, (SELECT at FROM item_dates d WHERE d.item_id=ev.id AND d.kind='event_start') AS event_date,
                     ie.role, e.name, e.title, e.company, e.domain, e.handle, i.url AS source_url, i.fetched_at, e.seen_events
              FROM items i JOIN item_entities ie ON ie.item_id=i.id JOIN entities e ON e.id=ie.entity_id
              JOIN items ev ON ev.kind='event' AND ev.uid=json_extract(i.attrs, '$.event_uid')
              WHERE i.kind='prospect_page' AND e.forgotten_at IS NULL {('AND ' + ' AND '.join(where)) if where else ''}
              ORDER BY event_date, ev.title, CASE ie.role WHEN 'sponsor' THEN 0 WHEN 'exhibitor' THEN 1 WHEN 'partner' THEN 2 ELSE 3 END, e.name"""  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
    out = []
    for r in rows(conn, sql, params):
        r = dict(r)
        r["event_date"] = _csv_day(r["event_date"], tz)
        r["fetched_at"] = _dt(r["fetched_at"], tz) if r["fetched_at"] else ""
        out.append(r)
    return out


_FORMULA_START = "=+-@\uff1d\uff0b\uff0d\uff20"  # and the full-width forms OWASP names
_PLAIN_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")


def _cell(value):
    """One CSV cell, safe to open in a spreadsheet (OWASP "CSV Injection"). Crawled text is untrusted, and Excel,
    LibreOffice and Sheets run a cell that starts with = + - @ as a formula. Rule: None becomes ""; numbers (int,
    float, bool) pass through unchanged so numeric columns stay numeric; any other value is turned into text first; a string gets a leading apostrophe when
    it starts with a tab or carriage return, or when its first character after any leading whitespace (spaces,
    newlines, tabs) is one of = + - @ or their full-width forms. The text is prefixed, never stripped or changed. A string that is only a
    plain decimal number ("-5", "+3.50", "-1.00") is left alone: it is a number, not a formula, and the formatted
    money columns can be negative. Everything else is returned unchanged."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    if not isinstance(value, str):
        value = str(value)  # a list or mapping from crawled attributes is written as text, so it is checked as text
    first = value.lstrip()[:1]
    if (value[:1] in ("\t", "\r") or (first and first in _FORMULA_START)) and not _PLAIN_NUMBER.fullmatch(value):
        return "'" + value
    return value


def _writer(buf: io.StringIO, header: list[str] | tuple[str, ...]):
    """A csv writer for rows of crawled text. Every data cell is quoted, so a ';' or a tab inside a value cannot
    start a new cell (and a formula) in a program that splits on them. The header is our own text and stays bare."""
    buf.write(",".join(header) + "\n")
    return csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_ALL)


def render_csv_table(header: list[str] | tuple[str, ...], rows_: list[list]) -> str:
    """Any table of crawled values as CSV with the same guard as every export here: every data cell quoted and through ``_cell``
    (a leading ``= + - @``, tab or carriage return gets an apostrophe), the header bare, so it must be our own text or names the
    caller has checked (an order's field names are lower-case identifiers). A list value is written as its items joined by `` | ``."""
    buf = io.StringIO()
    w = _writer(buf, header)
    for r in rows_:
        w.writerow([_cell(" | ".join(map(str, v)) if isinstance(v, list) else v) for v in r])
    return "﻿" + buf.getvalue()


def render_csv_prospects(rows_: list[dict]) -> str:
    buf = io.StringIO()
    w = _writer(buf, PROSPECT_COLUMNS)
    for r in rows_:
        w.writerow([_cell(r.get(c)) for c in PROSPECT_COLUMNS])
    return "\ufeff" + buf.getvalue()


def gather(conn: sqlite3.Connection, suggester: Suggester, *, profile: str | None, statuses: tuple[str, ...],
           since: float | None, now: float, tz: ZoneInfo) -> dict:
    """One data-gathering pass shared by every renderer."""
    sugg = suggester.list(status=statuses, profile=profile, top=10_000)
    exploring = suggester.exploring_ids(profile=profile)   # the ones today's `ninshubur suggest` list puts in from below its cut
    for s in sugg:
        s["exploring"] = s["id"] in exploring
    if since is not None:
        sugg = [s for s in sugg if s["updated_at"] >= since]
    prospects: dict[int, list[dict]] = {}
    for s in sugg:
        if s["kind"] == "conference_prospecting" and s["entity_keys"]:
            prospects[s["id"]] = prospects_for_event(conn, s["entity_keys"][0][6:])[:25]
    by_kind: dict[str, list[dict]] = {}
    for s in sugg:
        by_kind.setdefault(s["kind"], []).append(s)
    summary = status_summary(conn, now)
    cands = rows(conn, "SELECT host, count, found_in_source, reason FROM candidates WHERE status='new' ORDER BY count DESC LIMIT 10")
    live = [s for s in sugg if s["status"] in ("new", "accepted")]
    return {
        "profile": profile or "all profiles", "generated_at": now, "tz": tz.key, "since": since,
        "statuses": statuses, "suggestions": sugg, "by_kind": by_kind, "sources": summary["sources"],
        "candidates": cands, "counts": {k: len(v) for k, v in by_kind.items()},
        "total_value": sum(s["est_value"] for s in live), "total_minutes": sum(float(s["cost_parts"].get("human_minutes", 0)) for s in live),
        "held": [s for s in sugg if s["status"] == "held"],
        "prospects": prospects,
    }


def calendar_day(ts: float | None) -> str:
    """A deadline, or another day of a suggestion (window, expiry): the UTC day, as the calendar (``sinks/ics.py``) and the suggestion's own text
    name it, so all of them say the same in every time zone."""
    return "-" if not ts else datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def stored_day(ts: float | None, tz: ZoneInfo) -> str:
    """The day of any other stored time. A date without a time is stored as midnight UTC: it is that day everywhere, not the
    evening before west of UTC. Anything else is a moment, shown on the day it falls in ``tz``."""
    return "-" if not ts else datetime.fromtimestamp(ts, UTC if ts % 86400 == 0 else tz).strftime("%Y-%m-%d")


def _dt(ts: float | None, tz: ZoneInfo) -> str:
    return "-" if not ts else datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M")


def _csv_day(ts: float | None, tz: ZoneInfo) -> str:
    """A missing date is an empty cell: a "-" is where a formula starts (``_cell``), and no filter or import takes it for empty."""
    return stored_day(ts, tz) if ts else ""


def _csv_due(ts: float | None) -> str:
    """The same for a day of a suggestion (deadline, window, expiry)."""
    return calendar_day(ts) if ts else ""


def badges(s: dict) -> list[str]:
    tier = max((e.get("tier", 3) for e in s["evidence"]), default=3)  # the weakest evidence sets the badge
    b = [f"T{tier}"]
    if tier >= 2:
        b.append("unverified")
    if s["status"] == "held":
        b.append(f"held: {s.get('held_reason')}")
    if s.get("exploring"):
        b.append("exploring")
    return b


# --- Markdown ---------------------------------------------------------------------------------
_MD_MARKS = re.compile(r"[\\`*\[\]<|]|&(?=#?\w+;)")


def _md(value: object) -> str:
    """Crawled text as text in Markdown: a title can't make an image, a link, a tag, a table cell or a line of its own.
    ``_`` stays bare (a word like source_suspect shows as it is), and so does an address, which a viewer may link."""
    return _MD_MARKS.sub(lambda m: "\\" + m.group(), " ".join(str("" if value is None else value).split()))


def _md_link(url: object) -> str:
    """A page's address as a link when it is https, else as text."""
    url = str(url or "")
    if not url.startswith("https://"):
        return _md(url)
    to = re.sub(r"[\s()<>\\\[\]`|*]", lambda m: quote(m.group(), safe=""), url)
    return f"[{_md(url)}]({to})"


def render_md(d: dict) -> str:
    tz = ZoneInfo(d["tz"])
    out = [f"# Ninshubur digest: {d['profile']}", "",
           f"Generated {_dt(d['generated_at'], tz)} ({d['tz']}). Statuses: {', '.join(d['statuses'])}."
           + (f" Updated since {stored_day(d['since'], tz)}." if d["since"] else ""), "",
           f"**{len(d['suggestions'])} suggestions**, " + ", ".join(f"{n} {KIND_LABELS.get(k, k)}" for k, n in sorted(d["counts"].items()))
           + f". Live expected value {d['total_value']:.0f} USD for {d['total_minutes']:.0f} minutes of human time.", ""]
    for kind, items in sorted(d["by_kind"].items(), key=lambda kv: -sum(s["est_value"] for s in kv[1])):
        out.append(f"## {KIND_LABELS.get(kind, kind)}")
        out.append("")
        for s in items:
            out.append(f"### #{s['id']} {_md(s['title'])}")
            out.append(f"*{s['status']}* · {' · '.join(_md(b) for b in badges(s))} · value **{s['est_value']:.0f} USD** · cost {s['est_cost']:.0f} USD"
                       f" · ROI {s['roi']:.1f} · confidence {s['confidence']:.2f}")
            win = f" (best {calendar_day(s['best_window_start'])} to {calendar_day(s['best_window_end'])})" if s.get("best_window_start") else ""
            out.append(f"Due {calendar_day(s.get('deadline'))}{win}; expires {calendar_day(s['expires_at'])}.")
            out.append("")
            for r in s["reasons"]:
                out.append(f"- {_md(r)}")
            out.append("")
            out.append("Steps:")
            for i, st in enumerate(s["steps"], 1):
                out.append(f"{i}. {_md(st)}")
            out.append("")
            out.append("Evidence:")
            for e in s["evidence"]:
                vals = ", ".join(f"{k}={v}" for k, v in e.get("values", {}).items())
                out.append(f"- {_md_link(e.get('url'))} ({_md(e.get('source'))}, T{e.get('tier')}, fetched {_dt(e.get('fetched_at'), tz)}) {_md(vals)}")
            out.append("")
            pr = d.get("prospects", {}).get(s["id"])
            if pr:
                out.append("Prospects (unverified; top 25):")
                out.append("")
                out.append("| Role | Name | Title | Company | Domain | Handle | Page |")
                out.append("|---|---|---|---|---|---|---|")
                for r in pr:
                    out.append("| " + " | ".join(_md(r.get(c)) for c in ("role", "name", "title", "company", "domain", "handle", "source_url")) + " |")
                out.append("")
    if d["held"]:
        out.append("## Held (not actionable until the source is reviewed or corroborated)")
        out.append("")
        for s in d["held"]:
            out.append(f"- #{s['id']} [{s['kind']}] {_md(s['title'])}: {_md(s.get('held_reason'))}")
        out.append("")
    out.append("## Sources")
    out.append("")
    out.append("| Source | Adapter | Tier | Reputation | Health | Next run | Review due |")
    out.append("|---|---|---|---|---|---|---|")
    for src in d["sources"]:
        due = (src["reviewed_at"] or 0) + (src["review_every_days"] or 0) * 86400
        out.append(f"| {src['name']} | {src['adapter']} | {src['tier']} | {src['reputation']:.2f} | {health_label(src)} | "
                   f"{_dt(src['next_due_at'], tz)} | {stored_day(due, tz)} |")
    out.append("")
    if d["candidates"]:
        out.append("## Candidate hosts seen in content (never fetched; admit with `sources add`)")
        out.append("")
        for c in d["candidates"]:
            out.append(f"- {_md(c['host'])} (x{c['count']}, via {_md(c['found_in_source'])}: {_md(c['reason'])})")
        out.append("")
    return "\n".join(out)


# --- HTML (printable) ---------------------------------------------------------------------------
_CSS = """
body{font:14px/1.45 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#111;background:#fff;max-width:900px;margin:24px auto;padding:0 16px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px;border-bottom:1px solid #999;padding-bottom:4px}
h3{font-size:15px;margin:18px 0 2px}.meta{color:#444;font-size:12px}
.badge{display:inline-block;border:1px solid #777;border-radius:3px;padding:0 5px;font-size:11px;margin-right:4px}
.held{color:#7a3b00}ul,ol{margin:4px 0 8px 20px}table{border-collapse:collapse;font-size:12px}td,th{border:1px solid #bbb;padding:3px 6px;text-align:left}
a{color:#0645ad;word-break:break-all}.entry{break-inside:avoid;page-break-inside:avoid}
@media print{body{margin:0;max-width:none}h2{break-before:page;page-break-before:always}
h2:first-of-type{break-before:auto;page-break-before:auto}a{color:#000;text-decoration:none}}
"""


def render_html(d: dict) -> str:
    tz = ZoneInfo(d["tz"])
    e = html.escape
    out = ["<!doctype html>", "<html lang=\"en\"><head><meta charset=\"utf-8\">",
           f"<title>Ninshubur digest: {e(d['profile'])}</title><style>{_CSS}</style></head><body>",
           f"<h1>Ninshubur digest: {e(d['profile'])}</h1>",
           f"<p class=\"meta\">Generated {_dt(d['generated_at'], tz)} ({e(d['tz'])}). Statuses: {e(', '.join(d['statuses']))}."
           + (f" Updated since {stored_day(d['since'], tz)}." if d["since"] else "") + "</p>",
           f"<p><b>{len(d['suggestions'])} suggestions</b>, " + e(", ".join(f"{n} {KIND_LABELS.get(k, k)}" for k, n in sorted(d["counts"].items())))
           + f". Live expected value {d['total_value']:.0f} USD for {d['total_minutes']:.0f} minutes of human time.</p>"]
    for kind, items in sorted(d["by_kind"].items(), key=lambda kv: -sum(s["est_value"] for s in kv[1])):
        out.append(f"<h2>{e(KIND_LABELS.get(kind, kind))}</h2>")
        for s in items:
            out.append("<div class=\"entry\">")
            out.append(f"<h3>#{s['id']} {e(s['title'])}</h3>")
            bd = "".join(f"<span class=\"badge{' held' if b.startswith('held') else ''}\">{e(b)}</span>" for b in badges(s))
            out.append(f"<p class=\"meta\"><i>{e(s['status'])}</i> {bd} value <b>{s['est_value']:.0f} USD</b> · cost {s['est_cost']:.0f} USD"
                       f" · ROI {s['roi']:.1f} · confidence {s['confidence']:.2f}</p>")
            win = f" (best {calendar_day(s['best_window_start'])} to {calendar_day(s['best_window_end'])})" if s.get("best_window_start") else ""
            out.append(f"<p>Due {calendar_day(s.get('deadline'))}{win}; expires {calendar_day(s['expires_at'])}.</p>")
            out.append("<ul>" + "".join(f"<li>{e(r)}</li>" for r in s["reasons"]) + "</ul>")
            out.append("<p>Steps:</p><ol>" + "".join(f"<li>{e(st)}</li>" for st in s["steps"]) + "</ol>")
            out.append("<p>Evidence:</p><ul>")
            for ev in s["evidence"]:
                vals = ", ".join(f"{k}={v}" for k, v in ev.get("values", {}).items())
                url = str(ev.get("url") or "")
                href = e(url) if url.startswith("https://") else ""
                link = f"<a href=\"{href}\">{e(url)}</a>" if href else e(url)
                out.append(f"<li>{link} ({e(str(ev.get('source')))}, T{ev.get('tier')}, fetched {_dt(ev.get('fetched_at'), tz)}) {e(vals)}</li>")
            out.append("</ul>")
            pr = d.get("prospects", {}).get(s["id"])
            if pr:
                out.append("<p>Prospects (unverified; top 25):</p><table><tr><th>Role</th><th>Name</th><th>Title</th>"
                           "<th>Company</th><th>Domain</th><th>Handle</th><th>Page</th></tr>")
                for r in pr:
                    hd = r.get("handle") or ""
                    out.append(f"<tr><td>{e(r['role'])}</td><td>{e(r['name'])}</td><td>{e(r.get('title') or '')}</td><td>{e(r.get('company') or '')}</td>"
                               f"<td>{e(r.get('domain') or '')}</td><td>{e(hd)}</td><td>{e(r['source_url'])}</td></tr>")
                out.append("</table>")
            out.append("</div>")
    if d["held"]:
        out.append("<h2>Held</h2><p class=\"meta\">Not actionable until the source is reviewed or the claim is corroborated.</p><ul>")
        out += [f"<li>#{s['id']} [{e(s['kind'])}] {e(s['title'])}: {e(str(s.get('held_reason')))}</li>" for s in d["held"]]
        out.append("</ul>")
    out.append("<h2>Sources</h2><table><tr><th>Source</th><th>Adapter</th><th>Tier</th><th>Reputation</th>"
               "<th>Health</th><th>Next run</th><th>Review due</th></tr>")
    for src in d["sources"]:
        due = (src["reviewed_at"] or 0) + (src["review_every_days"] or 0) * 86400
        out.append(f"<tr><td>{e(src['name'])}</td><td>{e(src['adapter'])}</td><td>{src['tier']}</td><td>{src['reputation']:.2f}</td>"
                   f"<td>{e(health_label(src))}</td><td>{_dt(src['next_due_at'], tz)}</td><td>{stored_day(due, tz)}</td></tr>")
    out.append("</table>")
    if d["candidates"]:
        out.append("<h2>Candidate hosts (never fetched)</h2><ul>")
        out += [f"<li>{e(c['host'])} (x{c['count']}, via {e(c['found_in_source'])}: {e(str(c['reason']))})</li>" for c in d["candidates"]]
        out.append("</ul>")
    out.append("</body></html>")
    return "\n".join(out)


# --- CSV ---------------------------------------------------------------------------------------
SUGGESTION_COLUMNS = ["id", "kind", "profile", "status", "held_reason", "title", "value_usd", "cost_usd", "roi", "confidence",
                      "deadline", "window_start", "window_end", "expires", "source", "tier", "evidence_url", "fetched_at", "steps", "reasons",
                      "exploring"]
ITEM_COLUMNS = ["source", "kind", "title", "url", "published_at", "city", "country", "company", "dates", "tainted", "held", "gone_at"]


def render_csv_suggestions(d: dict) -> str:
    tz = ZoneInfo(d["tz"])
    buf = io.StringIO()
    w = _writer(buf, SUGGESTION_COLUMNS)
    for s in d["suggestions"]:
        ev = s["evidence"][0] if s["evidence"] else {}
        w.writerow([_cell(v) for v in (
            s["id"], s["kind"], s.get("profile") or "", s["status"], s.get("held_reason") or "", s["title"],
            f"{s['est_value']:.2f}", f"{s['est_cost']:.2f}", f"{s['roi']:.2f}", f"{s['confidence']:.2f}",
            _csv_due(s.get("deadline")), _csv_due(s.get("best_window_start")), _csv_due(s.get("best_window_end")),
            _csv_due(s["expires_at"]), ev.get("source", ""), ev.get("tier", ""), ev.get("url", ""),
            _dt(ev.get("fetched_at"), tz) if ev.get("fetched_at") else "",
            " | ".join(s["steps"]), " | ".join(s["reasons"]), "yes" if s.get("exploring") else "")])
    return "﻿" + buf.getvalue()


def render_csv_items(conn: sqlite3.Connection, *, since: float | None, tz: ZoneInfo) -> str:
    sql = ("SELECT i.source, i.kind, i.title, i.url, i.published_at, i.attrs, i.tainted, i.held, i.gone_at, "
           "GROUP_CONCAT(d.kind || '=' || d.at) AS dates FROM items i LEFT JOIN item_dates d ON d.item_id=i.id")
    params: list = []
    if since is not None:
        sql += " WHERE i.last_seen_at >= ?"
        params.append(since)
    sql += " GROUP BY i.id ORDER BY i.source, i.kind, i.published_at DESC"
    buf = io.StringIO()
    w = _writer(buf, ITEM_COLUMNS)
    for r in rows(conn, sql, params):
        a = uj(r["attrs"])
        dated = [p.split("=") for p in (r["dates"] or "").split(",") if "=" in p]
        # a deadline is the day the suggestion and the calendar give; an event with a time is on the day it is in the user's zone
        dates = "; ".join(f"{k} {calendar_day(float(at)) if k.endswith('_deadline') else stored_day(float(at), tz)}" for k, at in dated)
        w.writerow([_cell(v) for v in (
            r["source"], r["kind"], r["title"], r["url"] or "", _csv_day(r["published_at"], tz), a.get("city", ""), a.get("country", ""),
            a.get("company", ""), dates, r["tainted"], r["held"], _csv_day(r["gone_at"], tz))])
    return "﻿" + buf.getvalue()


# --- entry point -------------------------------------------------------------------------------
def default_name(what: str, fmt: str, profile: str | None, now: float) -> str:
    week = time.strftime("%G-W%V", time.gmtime(now))
    tag = f"-{profile}" if profile else ""
    return f"{what}-{week}{tag}.{fmt}"


def export(conn: sqlite3.Connection, suggester: Suggester, home: Path, *, what: str, fmt: str, profile: str | None,
           statuses: tuple[str, ...], since: float | None, now: float, tz: ZoneInfo, out: Path | None = None,
           event: str | None = None, kept: list[Path] | None = None) -> Path:
    """Write one export and give its path. ``out`` is replaced as it stands; under the usual name a file someone changed is kept
    beside the new one, and its new path is added to ``kept``."""
    if what == "items":
        if fmt != "csv":
            raise ValueError("items export is csv only")
        text = render_csv_items(conn, since=since, tz=tz)
    elif what == "prospects":
        if fmt != "csv":
            raise ValueError("prospects export is csv only")
        text = render_csv_prospects(prospect_rows(conn, event=event, profile=profile, since=since, tz=tz))
    else:
        d = gather(conn, suggester, profile=profile, statuses=statuses, since=since, now=now, tz=tz)
        if fmt == "md":
            text = render_md(d)
        elif fmt == "html":
            text = render_html(d)
        elif fmt == "csv":
            text = render_csv_suggestions(d)
        else:
            raise ValueError(f"unknown format {fmt}")
    if out:
        write_private(out, text)
        return out
    return write_keeping_notes(home, default_name(what, fmt, profile, now), text, kept)


def weekly_digests(conn: sqlite3.Connection, suggester: Suggester, home: Path, profiles: list[str], now: float, tz: ZoneInfo,
                   kept: list[Path] | None = None) -> list[Path]:
    """Called by the daemon: one Markdown digest per profile when the ISO week changes."""
    week = time.strftime("%G-W%V", time.gmtime(now))
    last = conn.execute("SELECT value FROM meta WHERE key='last_digest_week'").fetchone()
    if last and last[0] == week:
        return []
    written = []
    for p in profiles or [None]:
        try:
            written.append(export(conn, suggester, home, what="digest", fmt="md", profile=p, statuses=("new", "accepted", "held"),
                                  since=None, now=now, tz=tz, kept=kept))
        except CannotJudge as e:   # this week's digest is there already: the others still get theirs
            print(f"weekly digest not written: {e.strerror}", file=sys.stderr)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_digest_week', ?)", (week,))
    return written
