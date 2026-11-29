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
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__, control, learn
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
ALIVE_MIN_S = 90.0
LOCK_REASON = "changes what is fetched, stored, sent or admitted: edit config.yaml by hand (docs/settings.md)"


def clean(text: Any, limit: int = REASON_LIMIT) -> str:
    """Free text for the page: contact details and links taken out, control characters gone, cut to ``limit``."""
    s = redact(str(text) if text is not None else "").text
    s = "".join(ch if ch >= " " and ch != "\x7f" else " " for ch in s)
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
        due = src.review_due_at() if src else None
        out.append({
            "name": name, "adapter": r["adapter"], "tier": r["tier"], "reputation": r["reputation"],
            "enabled": bool(r["enabled"]), "health": r["health"], "label": label,
            "reason": clean(r["health_reason"]) if r["health_reason"] else None,
            "fetchable": bool(r["enabled"]) and r["health"] in ("ok", "suspect"), "in_config": src is not None,
            "next_due_at": r["next_due_at"] or None, "last_run_at": r["last_run_at"] or None,
            "review_due_at": due, "bytes_today": st.get("bytes", 0), "parse_ok": st.get("parse_ok", 0),
            "parse_fail": st.get("parse_fail", 0), "taint_events": st.get("taint_events", 0),
            "hand_off_only": r["adapter"] == "explorer",
        })
    for name, src in cfg.sources.items():  # in config.yaml but never registered: no run has seen it yet
        if name not in seen:
            out.append({"name": name, "adapter": src.adapter, "tier": src.tier, "reputation": None, "enabled": src.enabled,
                        "health": "new", "label": "not run yet", "reason": None, "fetchable": False, "in_config": True,
                        "next_due_at": None, "last_run_at": None, "review_due_at": src.review_due_at(), "bytes_today": 0,
                        "parse_ok": 0, "parse_fail": 0, "taint_events": 0, "hand_off_only": False})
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
    paused = sum(1 for s in rows_ if not s["fetchable"] and not s["hand_off_only"])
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
        ("S1", "Admitted sources", {"state": f"{ok} ok · {paused} paused" if have_db else "cannot be read",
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
