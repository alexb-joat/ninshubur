# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One JSON builder for the web page and ``ninshubur status --json``, so the two always agree.

Everything here reads. The page opens the main database read-only (``db.connect_readonly``) and so does the explorer's;
no folder is created, no file is migrated or chmodded, and nothing is written. Every number comes from the code the
command line already runs (``status_summary``, ``budgets``, ``per_source_stats``, the settings layers, the explorer's
``site_counts`` and tripwire count), never from an example.

What a reader never gets in the JSON: raw page bodies, a URL with a query string, an e-mail address, a person (people
appear only as counts), the value of a guardrail key (a user agent can carry a contact address). Free text that was
once crawled (a health reason) goes through ``redact`` and is cut short. Where a number cannot be read the section holds
``null`` and ``gaps`` says why in plain words.
"""
from __future__ import annotations

import ipaddress
import re
import sqlite3
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__, admission, control, learn, money
from .analyze.suggest import TOP, exploration_share, todays_list
from .config import Config
from .db import connect_readonly
from .erase import Forgotten, last_sweep
from .policy import Policy, host_of
from .redact import redact
from .schedule import budgets, health_label, per_source_stats, status_summary
from .settings import LEARNABLE, REGISTRY, history, read_audit, read_layers

REASON_LIMIT = 300
#: How long after its last tick the daemon still counts as running: two ticks, and never less than 90 s.
ALIVE_TICKS = 2
TIMER_WAIT_S = 600.0  # RandomizedDelaySec= of the explorer's timer (deploy/linux/install-explorer.sh), which fires OnCalendar=hourly
ALIVE_MIN_S = 90.0
LOCK_REASON = "changes what is fetched, stored, sent or admitted: edit config.yaml by hand (docs/settings.md)"


#: Characters that are not text: the C0 and C1 controls (U+009B is a terminal's control-sequence start), the Unicode line and
#: paragraph separators, and the bidirectional embedding, override and isolate marks that reorder what is drawn around them.
_NOT_TEXT = frozenset("\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def plain_char(ch: str) -> bool:
    """False for a control character, a line or paragraph separator or a bidirectional override: not part of one plain line."""
    return ch not in _NOT_TEXT and unicodedata.category(ch) != "Cc"


def clean(text: Any, limit: int = REASON_LIMIT) -> str:
    """Free text for the page: contact details and links taken out, control characters gone, cut to ``limit``."""
    s = redact(str(text) if text is not None else "").text
    s = "".join(ch if plain_char(ch) else " " for ch in s)
    return s if len(s) <= limit else s[: limit - 1] + "…"


_ADDR_CHARS = frozenset("0123456789abcdefABCDEF:.[]")


def clean_addr(text: Any, limit: int = 80) -> str:
    """A site or a cut-short URL (``host[:port]/path``, no scheme) through ``clean``, except a host that is an IP
    address: ``redact`` takes ``169.254.169.254`` for a phone number. The host is kept only when it holds nothing but
    address characters and ``ipaddress`` parses it (with a numeric port); the rest is cleaned like any crawled text."""
    s = str(text) if text is not None else ""
    host, slash, rest = s.partition("/")
    if not host or not set(host) <= _ADDR_CHARS or len(host) > 60:
        return clean(s, limit)
    try:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            u = urlsplit("//" + host)
            _ = u.port  # a port that isn't a number raises ValueError
            ipaddress.ip_address(u.hostname or "")
    except ValueError:
        return clean(s, limit)
    out = host + (clean("/" + rest, limit) if slash else "")
    return out if len(out) <= limit else out[: limit - 1] + "…"


def _mb(n: float) -> str:
    return f"{n / 1e6:,.1f} MB"


def _cap_mb(n: Any) -> str:
    return f"{float(n) / 1e6:,.0f} MB" if isinstance(n, (int, float)) else "?"


def _gap(gaps: list[str], what: str) -> None:
    gaps.append(what)


# --- the pieces -------------------------------------------------------------------------------
def _stop(home: Path) -> dict:
    note = control.read_stop(home)
    if note is None:
        return {"active": False, "by": None, "at": None, "reason": None}
    return {"active": True, "by": clean(note["by"], 40), "at": note["at"], "reason": clean(note["reason"])}


def _crawler(home: Path, cfg: Config, sources: list[dict] | None, stop: dict, now: float) -> dict:
    beat = control.read_heartbeat(home)
    tick = float(cfg.get("scheduler", "tick_s", default=30))
    if stop["active"]:
        state = "stopped"
    elif beat is None:
        state = "unknown"
    else:
        window = max(ALIVE_MIN_S, ALIVE_TICKS * (beat["tick_s"] or tick))
        state = "on" if 0 <= now - beat["at"] <= window else "off"
    due = [s["next_due_at"] for s in sources or [] if s["fetchable"] and s["next_due_at"]]
    return {"state": state, "last_tick_at": beat["at"] if beat else None, "tick_s": tick,
            "next_fetch_at": min(due) if due else None}


def _sources(conn: sqlite3.Connection, cfg: Config, now: float, stats: dict[str, dict]) -> tuple[list[dict], dict]:
    summary = status_summary(conn, now)
    out = []
    seen = set()
    for r in summary["sources"]:
        name = r["name"]
        seen.add(name)
        src = cfg.sources.get(name)
        st = stats.get(name, {})
        label = health_label(r)
        reason = clean(r["health_reason"]) if r["health_reason"] else None
        due = src.review_due_at() if src else None
        fetchable = bool(r["enabled"]) and r["health"] in ("ok", "suspect")
        # The daemon refuses a configured source with no current admission record (Scheduler.admission_refusal), so
        # the page must not call it fetchable; a paused or held source keeps its own label, which says more.
        admitted = None if src is None else admission.current(conn, src) is not None
        if admitted is False and fetchable:
            fetchable, label, reason = False, "not admitted", clean(admission.refusal(name))
        out.append({
            "name": name, "adapter": r["adapter"], "tier": r["tier"], "reputation": r["reputation"],
            "enabled": bool(r["enabled"]), "health": r["health"], "label": label, "reason": reason,
            "fetchable": fetchable, "admitted": admitted, "in_config": src is not None,
            "next_due_at": r["next_due_at"] or None, "last_run_at": r["last_run_at"] or None,
            "review_due_at": due, "bytes_today": st.get("bytes", 0), "parse_ok": st.get("parse_ok", 0),
            "parse_fail": st.get("parse_fail", 0), "taint_events": st.get("taint_events", 0),
            "hand_off_only": r["adapter"] == "explorer",
            "gone": clean(r["gone"], 400) if r["gone"] else None,  # "1 of 24 addresses gone: host/path, 404 since 3 Dec"
        })
    for name, src in cfg.sources.items():  # in config.yaml but never registered: no run has seen it yet
        if name not in seen:
            out.append({"name": name, "adapter": src.adapter, "tier": src.tier, "reputation": None, "enabled": src.enabled,
                        "health": "new", "label": "not run yet", "reason": None, "fetchable": False,
                        "admitted": admission.current(conn, src) is not None, "in_config": True,
                        "next_due_at": None, "last_run_at": None, "review_due_at": src.review_due_at(), "bytes_today": 0,
                        "parse_ok": 0, "parse_fail": 0, "taint_events": 0, "hand_off_only": False, "gone": None})
    return out, summary


def _totals(conn: sqlite3.Connection, summary: dict) -> dict:
    at, rep = last_sweep(conn)
    forgotten = Forgotten(conn).counts()
    return {"items_held": summary["items_held"], "items_tainted": summary["items_tainted"],
            "quarantine_7d": summary["quarantine_7d"], "candidates_new": summary["candidates_new"],
            "suggestions": dict(sorted(summary["suggestions"].items())),
            "retention": {"last_sweep_at": at, "removed": {k: v for k, v in rep.items() if v}},
            "forgotten": {"person": forgotten.get("person", 0), "company": forgotten.get("company", 0)}}


def _exploring(conn: sqlite3.Connection, cfg: Config, now: float) -> dict:
    """How many places of today's ``ninshubur suggest`` list come from below its cut (counts only, never titles)."""
    share, why = exploration_share(cfg)
    listed = todays_list(conn, cfg, now)
    return {"share": share, "top": TOP, "listed": len(listed), "count": sum(1 for s in listed if s["exploring"]),
            "problem": clean(why, 200) if why else None}


def _explorer(home: Path, policy: Policy, stop: dict, now: float, gaps: list[str]) -> dict:
    from .explorer import linux_only
    why = linux_only()
    if why:
        return {"available": False, "state": "unavailable", "reason": clean(why)}
    from .explorer import store, tripwire
    from .explorer.frontier import Limits
    from .explorer.handoff import out_dir
    from .explorer.ladder import STAGES, site_counts
    from .explorer.sandbox import Sandbox, limits_from
    d = home / "explorer"
    lim = Limits.from_policy(policy)
    note = control.read_note(d / "STOP")
    state = "stopped_all" if stop["active"] else "on"
    if note:
        state = "breaker_open" if note["by"] == "tripwire" else "stopped"
    out: dict[str, Any] = {
        "available": True, "state": state, "present": (d / store.DB_NAME).exists(),  # its database, not the folder: the crawler keeps pace.db there too
        "stop": ({"by": clean(note["by"], 40), "at": note["at"], "reason": clean(note["reason"])} if note else None),
        "sandbox": Sandbox(limits_from(lim)).unavailable(), "bytes_24h": None, "bytes_cap": lim.daily_bytes,
        "disk_bytes": None, "disk_cap": lim.disk_quota_bytes, "ladder": None, "tripwire": None, "handoff": None,
        "stages": list(STAGES),
    }
    out["sandbox"] = clean(out["sandbox"]) if out["sandbox"] else None  # None: bwrap present
    if not d.is_dir():
        return out  # never run: nothing to read, and nothing is made here
    out["disk_bytes"] = store.walk_bytes(d)
    if out["present"]:  # no database yet is "never run", not a gap: the folder can hold only pace.db, a tripwire log or STOP
        try:
            conn = connect_readonly(path=d / store.DB_NAME)
        except (FileNotFoundError, sqlite3.Error):
            _gap(gaps, "the explorer's database could not be opened, so its counts are missing")
        else:
            try:
                from .db import ledger_sum
                out["ladder"] = site_counts(conn)
                out["bytes_24h"] = ledger_sum(conn, "bytes", now - 86400)
            except sqlite3.Error:
                _gap(gaps, "the explorer's database could not be read, so its counts are missing")
            finally:
                conn.close()
    tc = tripwire.count(home, now=now, window_s=lim.tripwire_window_s)
    # The last few attempts that count: when, which site, how. Never the URL (it can carry a query string).
    attempts = [{"at": h["at"], "site": clean(h.get("site") or host_of(str(h.get("url", ""))), 80), "via": clean(h.get("via"), 20)}
                for h in tc.last or []]
    out["tripwire"] = {"count": tc.n, "limit": lim.tripwire_ssrf, "since": tc.since, "error": clean(tc.error) if tc.error else None,
                       "window_s": lim.tripwire_window_s, "attempts": attempts, "tripped": None}
    if state == "breaker_open":  # which attempts tripped it: read back from the log, as `explore status` lists them
        t = tripwire.tripped_by(home, limit=lim.tripwire_ssrf, window_s=lim.tripwire_window_s)
        out["tripwire"]["tripped"] = {
            "at": t.at, "missing": t.missing, "error": clean(t.error) if t.error else None,
            "attempts": [{"at": a["at"], "site": clean_addr(a["site"]), "via": clean(a["via"], 20), "url": clean_addr(a["url"])}
                         for a in t.attempts]}
    files = sorted(out_dir(home).glob("*.jsonl")) if out_dir(home).is_dir() else []
    newest = None
    if files:
        try:
            newest = files[-1].read_bytes().count(b"\n")
        except OSError:
            newest = None
    out["handoff"] = {"files": len(files), "lines_newest": newest}
    return out


def _proposals(home: Path, conn: sqlite3.Connection | None, gaps: list[str]) -> dict:
    """What your recorded decisions suggest for each base value and minutes key (``learn.propose``; the same as
    ``ninshubur settings propose --json``). The ``why`` lines are counts written by learn.py, never crawled text."""
    out: dict = {"available": False, "problem": None, "decisions": None, "step": learn.STEP, "min_decisions": learn.MIN_DECISIONS,
                 "uncovered": {}, "keys": {}}
    if conn is None:
        out["problem"] = "the main database could not be opened, so your decisions cannot be read"
        return out
    try:
        decisions = learn.decisions_from(conn)
    except sqlite3.Error as e:
        out["problem"] = f"your decisions could not be read ({type(e).__name__}), so nothing is proposed"
        _gap(gaps, out["problem"])
        return out
    proposals = learn.propose(read_layers(home), decisions, read_audit(home))
    out.update(available=True, decisions=len(decisions), uncovered={clean(k, 60): n for k, n in learn.uncovered(decisions).items()})
    out["keys"] = {p.key: {"status": p.status, "proposed": p.proposed, "why": clean(p.why, 400), "preview": p.preview,
                           "since": p.since, "counts": p.counts} for p in proposals}
    return out


def _settings(home: Path) -> dict:
    layers = read_layers(home)
    learnable = [{"key": s.key, "value": layers.effective[s.key], "source": layers.source[s.key], "kind": s.kind,
                  "min": s.minimum, "max": s.maximum, "default": s.default, "meaning": s.meaning}
                 for s in sorted(LEARNABLE, key=lambda s: s.key)]
    guard = [{"key": k, "source": layers.source[k]} for k in sorted(layers.effective) if k not in REGISTRY]
    acts, undone = history(read_audit(home))
    applies = [r for r in acts if r["event"] == "apply"]
    undo = applies[-1]["id"] if applies and applies[-1]["id"] not in undone else None
    log = []
    for r in acts[-5:]:
        keys = r.get("keys") if isinstance(r.get("keys"), list) else []
        log.append({"id": r["id"], "event": r["event"], "ts": clean(r.get("ts", ""), 40), "note": clean(r.get("note") or "", 200),
                    "undone_by": undone.get(r["id"]),
                    "keys": [{"key": clean(e.get("key"), 80), "old": e.get("old"), "new": e.get("new")}
                             for e in keys if isinstance(e, dict) and e.get("key") in REGISTRY]})
    return {"learnable": learnable, "guardrails": guard, "lock_reason": LOCK_REASON,
            "overlay_problems": [clean(p, 200) for p in layers.overlay.problems], "undo_id": undo, "log": log}


def _stops(sources: list[dict] | None, totals: dict | None, budget: dict | None, explorer: dict | None, settings: dict) -> list[dict]:
    """The line map's stops, each with the number printed under it in each lens. ``None`` is "cannot be read here"."""
    def n(x: Any) -> str:
        return "—" if x is None else f"{x:,}"

    rows_ = sources or []
    unfetched = [s for s in rows_ if not s["fetchable"] and not s["hand_off_only"]]
    paused = sum(1 for s in unfetched if not s["enabled"])
    held = [s["label"] for s in unfetched if s["enabled"]]  # switched on, and not fetched for the reason in the list
    held_text = f" · {len(held)} {held[0] if len(set(held)) == 1 else 'not fetched'}" if held else ""
    ok = sum(1 for s in rows_ if s["fetchable"])
    parsed = sum(s["parse_ok"] for s in rows_)
    failed = sum(s["parse_fail"] for s in rows_)
    tainted_src = sum(1 for s in rows_ if s["taint_events"])
    fetching = sum(1 for s in rows_ if s["bytes_today"])
    sug = (totals or {}).get("suggestions", {})
    b = (budget or {}).get("bytes")
    lad = (explorer or {}).get("ladder") or {}
    have_db = sources is not None
    learn_n = len(settings["learnable"])
    changed = sum(1 for s in settings["learnable"] if s["source"] == "overlay")
    no_ladder = ("Linux only" if explorer and not explorer.get("available") else
                 "not run yet" if explorer and not explorer.get("present") else "cannot be read")
    ex_bytes = (explorer or {}).get("bytes_24h")
    ex_cap = (explorer or {}).get("bytes_cap")
    dash = "—"
    s_line = [
        ("S1", "Admitted sources", {"state": f"{ok} ok · {paused} paused" + held_text
                                               if have_db else "cannot be read",
                                      "bytes": f"{fetching} fetched today" if have_db else dash,
                                      "taint": f"{tainted_src} with taint events" if have_db else dash,
                                      "settings": "set in config.yaml"}),
        ("S2", "Fetch", {"state": f"{_mb(b['used'])} of {_cap_mb(b['cap'])} today" if b else "cannot be read",
                         "bytes": f"{_mb(b['used'])} today" if b else dash, "taint": dash,
                         "settings": f"daily cap {_cap_mb(b['cap'])}" if b else dash}),
        ("S3", "Declared fields only", {"state": f"parsed {n(parsed)} · failed {n(failed)}" if have_db else "cannot be read",
                                        "bytes": dash, "taint": f"failed {n(failed)}" if have_db else dash, "settings": dash}),
        ("S4", "Taint check", {"state": f"tainted {n((totals or {}).get('items_tainted'))} · held {n((totals or {}).get('items_held'))}",
                               "bytes": dash, "taint": f"quarantine 7 d {n((totals or {}).get('quarantine_7d'))}", "settings": dash}),
        ("S5", "Rules", {"state": f"{n(sug.get('new', 0))} new · {n(sug.get('held', 0))} held" if totals else "cannot be read",
                         "bytes": dash, "taint": f"held {n(sug.get('held', 0))}" if totals else dash,
                         "settings": f"{learn_n} keys · {changed} changed"}),
        ("S6", "Out", {"state": "calendar · exports", "bytes": dash, "taint": dash, "settings": dash}),
    ]
    e_line = [
        ("E1", "Candidates", {"state": n(lad.get("candidate")) if lad else no_ladder, "bytes": dash, "taint": dash, "settings": dash}),
        ("E2", "Probed", {"state": n(lad.get("probed")) if lad else no_ladder,
                          "bytes": f"{_mb(ex_bytes)} of {_cap_mb(ex_cap)} in 24 h" if ex_bytes is not None else dash,
                          "taint": dash, "settings": dash}),
        ("E3", "Trial", {"state": f"{n(lad.get('trial'))} sites" if lad else no_ladder, "bytes": dash,
                         "taint": f"stopped sites {n(lad.get('stopped'))}" if lad else dash, "settings": dash}),
        ("E4", "Admitted", {"state": n(lad.get("admitted")) if lad else no_ladder, "bytes": dash, "taint": dash, "settings": dash}),
    ]
    return [{"code": c, "name": nm, "line": "S" if c[0] == "S" else "E", "lens": lens} for c, nm, lens in (*s_line, *e_line)]


# --- the whole state --------------------------------------------------------------------------
def build_state(home: Path, policy: Policy, cfg: Config, conn: sqlite3.Connection | None, now: float, *, tz: str = "UTC") -> dict:
    """Everything the page and ``status --json`` show. ``conn`` is the main database (None when it can't be opened)."""
    gaps: list[str] = []
    stop = _stop(home)
    sources = totals = budget = None
    summary: dict | None = None
    stats: dict[str, dict] = {}
    if conn is None:
        _gap(gaps, "the main database could not be opened, so sources, budgets and counts are missing")
    else:
        try:
            stats = {r["source"]: r for r in per_source_stats(conn, now)}
            sources, summary = _sources(conn, cfg, now, stats)
            totals = _totals(conn, summary)
            totals["exploring"] = _exploring(conn, cfg, now)
            budget = budgets(conn, cfg, now)
        except sqlite3.Error as e:
            sources = totals = budget = None
            _gap(gaps, f"the main database could not be read ({type(e).__name__}), so sources, budgets and counts are missing")
    explorer = _explorer(home, policy, stop, now, gaps)
    settings = _settings(home)
    settings["proposals"] = _proposals(home, conn if totals is not None else None, gaps)
    for x in settings["learnable"]:
        x["proposal"] = settings["proposals"]["keys"].get(x["key"])
    crawler = _crawler(home, cfg, sources, stop, now)
    if crawler["state"] == "unknown":
        _gap(gaps, "no daemon heartbeat has been written yet (the daemon writes one at each tick once it runs this version), "
                   "so whether the crawler runs is not known")
    return {
        "name": "ninshubur", "version": __version__, "generated_at": now, "timezone": tz,
        "stop": stop, "crawler": crawler,
        "sources": sources, "totals": totals, "budgets": budget,
        "explorer": explorer, "settings": settings,
        "stops": _stops(sources, totals, budget, explorer, settings),
        "warnings": [clean(w, 200) for w in cfg.warnings],
        "gaps": gaps,
    }


# --- the Orders tab (reads only) ----------------------------------------------------------------------------------
# The list, one order, its trace, its losses and its records, from the code the command line runs (``ordercli``, ``forecast``,
# ``results.order_table``, ``score``'s intervals). An order's title, question and sites are what its person typed; a record's values
# and a page's host are crawled, so they pass through ``clean`` here and are drawn as text on the page. No URL of a page is sent.
ORDER_LOSS_DAYS = 7
FIELD_TYPES = ("str", "int", "float", "money", "bool", "date", "datetime", "url", "host", "enum", "list_str")  # the types of schemas._TYPES, in menu order
TRACE_STEPS = 50
TABLE_ROWS = 200
# The two bundled orders (SPEC D4): made in code, shown read-only so every topic lives in one list. ``kinds`` are the stored item kinds
# their adapters write; nothing here reads or writes them except to count.
BUNDLED = (("hiring", "Hiring", "job posts → companies (hiring builders)", ("hiring", "job")),
           ("events", "Events", "conferences → sponsors and speakers", ("events", "event")))
# SPEC section 1's order, on invented ``.example`` hosts: what "Start from an example" fills in (nothing is written until it is saved).
EXAMPLE_ORDER: dict[str, Any] = {
    "id": "courses-ml", "title": "Free machine-learning courses",
    "question": "Which free online machine-learning courses start in the next three months?",
    "fields": {"name": {"type": "str", "required": True}, "provider": {"type": "str"}, "starts": {"type": "date"},
               "price": {"type": "float"}, "language": {"type": "str"}, "url": {"type": "url", "required": True}},
    "where": {"sites": ["learn.alder.example", "courses.birchwood.example"], "search": ["free machine learning course"], "sources": []},
    "how": {"structured": {"types": ["Course"], "map": {"name": "name", "provider": "provider.name", "starts": "hasCourseInstance.startDate",
                                                        "price": "offers.price", "language": "inLanguage", "url": "url"}},
            "recipes": "off", "person_fields": "off"},
    "much": {"pages_per_day": 40, "budget_share": 0.2, "stop": {"records": 200, "days": 30}, "look_again": "7d"},
}


def _explorer_ro(home: Path):
    from . import forecast
    return forecast._open(home)


def _rows_of(conn, sql: str, params: tuple = ()) -> list[tuple]:
    from . import forecast
    return forecast._rows(conn, sql, params)


def next_run(home: Path, now: float) -> dict | None:
    """When the explorer's timer is due next: the full hour after its last run began, and once that is more than the timer's
    random wait ago, the next full hour (an estimate: it does not run while the machine sleeps, and may start up to
    ``TIMER_WAIT_S`` late). None when no explorer beat is kept, and while a STOP file stops the explorer or all fetching."""
    from . import heartbeat
    from .explorer import killswitch
    if control.read_stop(home) is not None or killswitch.read_stop(home) is not None:
        return None
    try:
        beats = [b for b in heartbeat.read(home, now - 2 * 86400, now) if b["who"] == "explorer"]
    except OSError:
        return None
    if not beats:
        return None
    last = float(beats[-1]["at"])
    began = beats[-1].get("began")
    hour, zone = heartbeat.EXPLORER_PERIOD_S, time.localtime(now).tm_gmtoff  # the timer's hours are the machine's own

    def after(t: float) -> float:
        return ((t + zone) // hour + 1) * hour - zone
    at = after(float(began) if type(began) in (int, float) else last)
    return {"at": max(at, now) if now <= at + TIMER_WAIT_S else after(now), "last": last, "period_s": heartbeat.EXPLORER_PERIOD_S}


_BUSY = re.compile(r"busy (http_\d+) try \d+ after \d+")


def _said(outcome: str | None) -> tuple[str, bool]:
    """A frontier row's outcome as the page names it, and whether the page waits to be asked again: the note a busy answer leaves
    (``explorer/frontier.py``) holds the try and the second, which would make every busy page a cause of its own."""
    said = str(outcome or "unknown").partition(" | taint_high ")[0].partition(" | busy ")[0]  # a loss carried past a failed read
    if said.startswith("taint_high "):  # its count and codes are for ``results.stopped_sites``
        return "taint_high", False
    busy = _BUSY.fullmatch(said)
    return (busy[1], True) if busy else (said, False)


def order_losses(home: Path, order_id: str, now: float, days: int = ORDER_LOSS_DAYS) -> dict:
    """The causes the explorer's pages for this order did not give records, by the frontier row's outcome: each with its pages, its
    share of the pages read in the window and (from ``score.MIN_N`` pages) its 95% Wilson interval."""
    from . import score
    conn = _explorer_ro(home)
    try:
        rows_ = _rows_of(conn, "SELECT outcome, COUNT(*) FROM explorer_frontier WHERE order_id=? AND fetched_at>=? GROUP BY outcome",
                         (order_id, now - days * 86400))
    finally:
        if conn is not None:
            conn.close()
    n = sum(k for _, k in rows_)
    causes, pages = [], {}
    for outcome, k in rows_:
        code = _said(outcome)[0]
        pages[code] = pages.get(code, 0) + k
    for code, k in sorted(pages.items(), key=lambda r: (-r[1], r[0])):
        if code == "ok":
            continue
        iv = score._interval(k, n)
        causes.append({"cause": clean(code, 60), "pages": k, "share": iv["share"], "lo": iv["lo"], "hi": iv["hi"],
                       "class": score._class_of(code)[0]})
    return {"days": days, "pages": n, "min_n": score.MIN_N, "causes": causes}


def _lost(table: dict | None) -> dict:
    """What the detectors keep out of the order's table, over all its pages (not the window of the causes): the table's own count
    and lines, so the panel and the command line can't disagree."""
    from . import results
    return {"records": (table or {}).get("records_lost", 0), "lines": results.detector_lines(table or {})}


def _page_whys(home: Path, order_id: str) -> dict[str, tuple[float, list[str]]]:
    """Page URL -> when a read of it last had a record refused or a field left out, and why, as plain lines (``orderfill.page_events``).
    Their words are the code's and the order's own field names."""
    from . import orderfill
    out: dict[str, tuple[float, list[str]]] = {}
    for url, e in orderfill.page_events(home, order_id).items():
        lines = []
        for key in ("refused", "left_out"):
            for why, n in e[key].items():
                records = f"{n} record" + ("" if n == 1 else "s")
                name, _, rest = why.partition(": ")
                lines.append(clean(f"{records} refused: {why}" if key == "refused" else f"{name} left out of {records}: {rest}", 200))
        out[url] = e["at"], lines
    return out


def order_fill(home: Path, order, now: float) -> dict:
    """How full each field of the order's rows is and why not (``orderfill.fill``), over every row, not only those the page shows."""
    from . import orderfill
    got = orderfill.fill_of(home, order, order_table_raw(home, order, now))
    for f in got["fields"]:
        f["left_out"] = [{**x, "why": clean(x["why"], 200)} for x in f["left_out"]]
    got["refused"] = [{**x, "why": clean(x["why"], 200)} for x in got["refused"]]
    return got


def order_trace(home: Path, order_id: str, now: float) -> dict:
    """The order's last ``TRACE_STEPS`` pages, newest first: when, which host, how far the page got (queued, fetched, read, handed off)
    and, for a page that gave nothing, the cause. ``why`` says for a page that was read which records were refused and which fields were
    left out (``_page_whys``). A page's URL is not sent, only its host."""
    from . import orders
    conn = _explorer_ro(home)
    try:
        rows_ = _rows_of(conn, """SELECT url, host, status, added_at, fetched_at, outcome FROM explorer_frontier WHERE order_id=?
                                  ORDER BY COALESCE(fetched_at, added_at) DESC LIMIT ?""", (order_id, TRACE_STEPS))
        last_read = _rows_of(conn, "SELECT MAX(fetched_at) FROM explorer_frontier WHERE order_id=?", (order_id,))
    finally:
        if conn is not None:
            conn.close()
    lines: dict[str, list[dict]] = {}
    for r in orders.record_lines(home, order_id):
        if isinstance(r.get("page"), str):
            lines.setdefault(r["page"], []).append(r)
    order = next((o for o in orders.load_all(home)[0] if o.id == order_id), None)
    per_page = {page: orders.different(got, order) for page, got in lines.items()}   # a page read again counts its records once
    whys = _page_whys(home, order_id)
    out = []
    for url, host, status, added, fetched, outcome in rows_:
        if fetched is None and status == "dropped":   # never read, and it won't be: not "waiting"
            step, result, loss, at = "dropped", "", clean(_said(outcome)[0], 60), added
        elif fetched is None:
            step, result, loss, at = "queued", "waiting for the explorer", None, added
        elif outcome == "ok":
            n = per_page.get(url, 0)
            step, result, loss, at = "read", "no record from this page", None, fetched
            if n:
                step, result = "handed off", f"{n} record" + ("" if n == 1 else "s")
        else:
            code, waits = _said(outcome or status)
            step, result, loss, at = "fetched", "", clean(code, 60), fetched
            if waits and status == "queued":
                step, result, loss = "queued", f"busy ({code.replace('_', ' ')}), asked again on a later day", None
        why_at, why = whys.get(url[:300], (0.0, []))
        # a line from before this read (less a second, as the log rounds its times) is about an earlier one, which this read replaced
        out.append({"at": at, "host": clean(host, 80), "step": step, "result": result, "loss": loss,
                    "why": why if step in ("read", "handed off") and why_at >= fetched - 1 else []})
    return {"steps": out, "last_read_at": last_read[0][0] if last_read and last_read[0][0] else None, "shown": TRACE_STEPS}


def _order_progress(order, home: Path, now: float) -> dict | None:
    """How far a running order is along its stop rule: different records since its current stretch began, and the day of the stretch."""
    from . import orders
    stop = order.much.get("stop")
    since = orders.running_since(home, order)
    if not stop or since is None:
        return None
    out: dict[str, Any] = {"since": since}
    if "records" in stop:
        out["records"] = orders.records_since(home, order, since)
        out["records_of"] = stop["records"]
    if "days" in stop:
        out["day"] = int((now - since) // 86400) + 1
        out["days_of"] = stop["days"]
    return out


def _order_row(order, home: Path, now: float) -> dict:
    from . import ordercli
    r = ordercli._row(order, home, now)
    r["question"] = order.question
    r["sites"] = len(order.where["sites"])
    r["progress"] = _order_progress(order, home, now)
    loss = order_losses(home, order.id, now)
    top = loss["causes"][0] if loss["causes"] else None
    r["top_loss"] = ({"cause": top["cause"], "pages": top["pages"], "n": loss["pages"]}
                     if top and loss["pages"] >= loss["min_n"] and top["share"] is not None and top["share"] >= 0.5 else None)
    return r


def _bundled(home: Path, now: float) -> list[dict]:
    try:
        conn = connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        conn = None
    out = []
    day = now - now % 86400
    for oid, title, what, kinds in BUNDLED:
        total = today = 0
        last = None
        if conn is not None:
            marks = ",".join("?" * len(kinds))
            try:
                row = conn.execute(f"SELECT COUNT(*), MAX(first_seen_at), SUM(first_seen_at>=?) FROM items WHERE kind IN ({marks})", (day, *kinds)).fetchone()  # noqa: S608 — '?' list only
                total, last, today = int(row[0] or 0), row[1], int(row[2] or 0)
            except sqlite3.Error:
                pass
        out.append({"id": oid, "title": title, "what": what, "records": total, "records_today": today, "last_record": last})
    if conn is not None:
        conn.close()
    return out


def orders_list(home: Path, now: float) -> dict:
    """``GET /api/orders``: every order with its state and numbers, the files that were refused, the two bundled orders, the explorer's
    pages and bytes today, and when its timer is due next."""
    from . import forecast, orders
    good, bad = orders.load_all(home)
    rows_ = [_order_row(o, home, now) for o in sorted(good, key=lambda o: o.id)]
    counts: dict[str, int] = {}
    for r in rows_:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    conn = _explorer_ro(home)
    pages = bytes_ = None
    try:
        count = "SELECT COUNT(*){} FROM explorer_frontier WHERE fetched_at>=?"
        got = (_rows_of(conn, count.format(" + COALESCE(SUM(earlier_today), 0)"), (now - now % 86400,))   # a page read twice counts twice
               or _rows_of(conn, count.format(""), (now - now % 86400,)))   # a database from before the column
        pages = int(got[0][0]) if got else None
        if conn is not None:
            from .db import ledger_sum
            bytes_ = int(ledger_sum(conn, "bytes", now - 86400))
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            conn.close()
    try:
        from .explorer.frontier import Limits
        cap = Limits.from_policy(Policy.load(home)).daily_bytes
    except Exception:  # noqa: BLE001 — a policy this build cannot read: the page shows no byte cap
        cap = None
    return {"generated_at": now, "orders": rows_, "counts": counts, "refused": {k: clean(v, 300) for k, v in bad.items()},
            "bundled": _bundled(home, now), "example": EXAMPLE_ORDER, "next_run": next_run(home, now), "types": list(FIELD_TYPES),
            "min_pages": forecast.MIN_PAGES,
            "explorer": {"pages_today": pages, "pages_cap": orders.MAX_PAGES_PER_DAY, "bytes_24h": bytes_, "bytes_cap": cap}}


def _audit_rows(home: Path, order_id: str, last: int = 8) -> list[dict]:
    from . import orders
    rows_ = [r for r in orders.read_audit(home) if r.get("order") == order_id]
    return [{"id": r.get("id"), "ts": r.get("ts"), "event": r.get("event"), "state": r.get("state"),
             "note": clean(r.get("note"), 200) if r.get("note") else None, "undoes": r.get("undoes")} for r in rows_[-last:]]


def order_table_raw(home: Path, order, now: float) -> dict:
    """The order's records exactly as ``results.order_table`` makes them, which is what ``ninshubur order results`` prints (no
    database yet: no rows). The CSV and JSON downloads are this table."""
    from . import results
    try:
        conn = connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        return results.with_stopped(home, {"order": order.id, "columns": list(order.fields), "money": results.money_columns(order),
                                           "rows": [], "left_out": 0})
    try:
        return results.with_stopped(home, results.order_table(conn, order, now))
    finally:
        conn.close()


_ONE_LINK = re.compile(r"https?://\S+")


def _link_text(v: str) -> str:
    """A crawled link as text for a table cell: host and path, no query, no scheme. ``clean`` would show it as ``[link]``.
    A LinkedIn profile stays ``[link]``: ``clean`` knows its address without the scheme too."""
    try:
        sp = urlsplit(v)
    except ValueError:   # a text field's own words, never checked as an address
        return clean(v, 80)
    return clean((sp.hostname or "") + sp.path, 80) if sp.scheme in ("http", "https") and sp.hostname else clean(v, 80)


def order_table_for(home: Path, order, now: float, limit: int | None = TABLE_ROWS) -> dict:
    """The table for the page: at most ``limit`` rows (``total`` says how many there are). Cells are crawled text, so each goes through
    ``clean`` (a ``url`` field shows as host and path, and so does a text that is one link and nothing else, such as a licence's address,
    which ``clean`` would show as ``[link]``); the page draws them as text. The rows the order's
    words and conditions left out go the same way, at most ``TABLE_ROWS`` of each."""
    table = order_table_raw(home, order, now)
    total = len(table["rows"])
    rows_ = table["rows"] if limit is None else table["rows"][:limit]
    kinds = {n: s["type"] for n, s in order.fields.items()}

    def cell(name: str, v: Any) -> Any:
        if v is None or isinstance(v, (bool, int, float)):
            return v
        if isinstance(v, dict):   # a money value: the amount and its currency in one cell
            v = money.text(v)


        def one(x: Any) -> Any:
            return _link_text(x) if kinds.get(name) == "url" or isinstance(x, str) and _ONE_LINK.fullmatch(x) else clean(x, 200)
        return [one(x) for x in v] if isinstance(v, list) else one(v)
    gone = {key: table[key]["rows"][:TABLE_ROWS] for key in ("left_out_by_words", "left_out_by_keep") if key in table}
    for r in [*rows_, *(r for some in gone.values() for r in some)]:
        r["fields"] = {k: cell(k, v) for k, v in r["fields"].items()}
        r["source"], r["stage"] = clean(r["source"], 80), clean(r["stage"], 40)
        r.pop("read_on", None)   # addresses as crawled, for the files and the check sheet: the page does not show them
    out = {**table, "rows": rows_, "total": total}
    for key, some in gone.items():
        out[key] = {**table[key], "rows": some, "total": len(table[key]["rows"])}
    return out


def order_detail(home: Path, order_id: str, now: float) -> tuple[int, dict]:
    """``GET /api/order?id=``: one order as its file holds it, with its numbers, trace, losses, records and the last audit lines."""
    from . import forecast, orders
    try:
        order, digest = orders.load_with_sha(home, order_id)
    except orders.OrderError as e:
        return 404, {"error": clean(e, 300)}
    fc = forecast.forecast(order, home, now, others=orders.load_running(home))   # as ``order preview`` counts them
    table = order_table_for(home, order, now)
    return 200, {"generated_at": now, "order": order.to_data(), "hash": digest, "row": _order_row(order, home, now),
                 "forecast": fc.as_json(), "forecast_lines": forecast.lines(fc), "trace": order_trace(home, order.id, now),
                 "losses": {**order_losses(home, order.id, now), "lost": _lost(table)}, "table": table,
                 "fill": order_fill(home, order, now), "audit": _audit_rows(home, order.id),
                 "next_run": next_run(home, now), "required": order.required}


# The routes. Each answers only the page itself (its token, no foreign Origin: ``tryit._guard_get``) and only reads.
RESULTS_ROWS = 500


def _now_of(site) -> float:
    import time
    return site.now() if callable(getattr(site, "now", None)) else time.time()


def _order_arg(request, key: str = "id") -> str:
    from urllib.parse import parse_qs
    return (parse_qs(urlsplit(request.path).query).get(key) or [""])[0]


def orders_route(site, request) -> tuple[int, dict]:
    """``GET /api/orders``."""
    from .tryit import _guard_get
    if (bad := _guard_get(request)) is not None:
        return bad
    if _order_arg(request, "brief") == "1":     # the Results page's order picker: ids, titles and states, none of the numbers
        from . import orders
        good, _bad = orders.load_all(site.home)
        return 200, {"orders": [{"id": o.id, "title": o.title, "state": o.state} for o in sorted(good, key=lambda o: o.id)]}
    return 200, orders_list(site.home, _now_of(site))


def order_route(site, request) -> tuple[int, dict]:
    """``GET /api/order?id=ID``."""
    from .tryit import _guard_get
    if (bad := _guard_get(request)) is not None:
        return bad
    return order_detail(site.home, _order_arg(request), _now_of(site))


def order_results_route(site, request) -> tuple[int, dict]:
    """``GET /api/order/results?id=ID[&format=csv|json]``: the records table for the Results page's order picker and the order's own
    page. ``format=csv`` and ``format=json`` answer the text of the file ``ninshubur order results`` prints (the CSV through the
    export's formula guard); the page saves it as a download. Nothing is stored."""
    from . import orders, results
    from .tryit import _guard_get
    if (bad := _guard_get(request)) is not None:
        return bad
    fmt = _order_arg(request, "format")
    if fmt not in ("", "csv", "json"):
        return 422, {"error": "format is csv or json"}
    try:
        order = orders.load(site.home, _order_arg(request))
    except orders.OrderError as e:
        return 404, {"error": clean(e, 300)}
    now = _now_of(site)
    if fmt == "csv":
        return 200, {"filename": f"{order.id}.csv", "text": results.order_csv(order_table_raw(site.home, order, now))}
    if fmt == "json":
        import json
        return 200, {"filename": f"{order.id}.json", "text": json.dumps(order_table_raw(site.home, order, now), ensure_ascii=True)}
    return 200, {"generated_at": now, "order": {"id": order.id, "title": order.title, "state": order.state},
                 "types": {n: s["type"] for n, s in order.fields.items()}, "table": order_table_for(site.home, order, now, RESULTS_ROWS)}


def register_orders() -> None:
    """Add the Orders tab's read routes and script to the page (called by web.py once its registries exist)."""
    from .web import GET_ROUTES, JS, STATIC
    GET_ROUTES.setdefault("/api/orders", orders_route)
    GET_ROUTES.setdefault("/api/order", order_route)
    GET_ROUTES.setdefault("/api/order/results", order_results_route)
    STATIC.setdefault("/static/orders.js", ("orders.js", JS))
