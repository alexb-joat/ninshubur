"""The page's writes. Each is a POST that runs the code the command line runs, logs where the command line logs, and comes in two
steps: with ``"confirm": false`` (or no ``confirm``) it only says what would change and writes nothing; with ``"confirm": true`` it does it.

* ``/api/stop`` and ``/api/resume``: the global STOP file (``control.stop`` / ``control.resume``, the policy log).
* ``/api/source``: pause or resume one source (``sourcectl.toggle``, the same code as ``sources enable|disable``).
* ``/api/breaker``: close the explorer's breaker (``killswitch.resume``, the same code as ``explore resume``).
* ``/api/settings`` and ``/api/settings/undo``: ``settings.apply_core`` / ``undo_core``, so the audit log, the overlay file and the
  refusals are the ones ``ninshubur settings apply|undo`` has.

A route returns ``(status, dict)``. A refusal is a 4xx with a plain ``error`` (or ``refusals``); nothing is written when it is one.
Writes are serialised in this process; the settings also take the lock file the command line takes.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Any

from . import control, settings, sourcectl
from .config import ConfigError, load_config
from .db import connect, connect_readonly, one
from .explorer import linux_only
from .ingest import Ingestor
from .policy import Policy, PolicyError
from .web import POST_ROUTES, Site
from .webstate import clean

WRITE_LOCK = threading.Lock()
BY = "the web page"
MAX_CHANGES = 60


def _ok(title: str, lines: list[str], *, written: bool, **extra: Any) -> tuple[int, dict]:
    return 200, {"written": written, "title": title, "lines": lines, **extra}


def _refuse(error: str, status: int = 409, **extra: Any) -> tuple[int, dict]:
    return status, {"written": False, "error": error, **extra}


def _confirmed(body: dict) -> bool:
    return body.get("confirm") is True


def _one_line(text: Any, limit: int, what: str) -> tuple[str, str | None]:
    """A plain one-line text from the page: (text, None), or ("", why not)."""
    if not isinstance(text, str):
        return "", f"{what} must be text"
    t = text.strip()
    if len(t) > limit:
        return "", f"{what} is {len(t)} characters; the limit is {limit}"
    if any(ord(c) < 32 or ord(c) == 127 for c in t):
        return "", f"{what} holds a control character or a line break; keep it to one plain line"
    return t, None


def _when(site: Site, ts: Any) -> str:
    return "" if not isinstance(ts, (int, float)) else f" at {_stamp(site, ts)}"


def _stamp(site: Site, ts: float) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(str(_config(site).get("timezone", default="UTC")))
    except Exception:  # noqa: BLE001 - an odd zone name must not stop a write's preview
        tz = ZoneInfo("UTC")
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M")


def _config(site: Site):
    return load_config(site.home, policy=Policy.load(site.home), quiet_overlay=True)


# --- stop and resume all fetching ---------------------------------------------------------------
def stop_route(site: Site, body: dict) -> tuple[int, dict]:
    reason, why = _one_line(body.get("reason") or "stopped from the page", control.NOTE_LIMIT, "the reason")
    if why:
        return _refuse(why, 422)
    now = control.read_stop(site.home)
    if now:
        return _ok("Fetching is already stopped", [f"Stopped by {now['by']}{_when(site, now['at'])}: {clean(now['reason'])}", "The first note is kept."],
                   written=False, nothing=True)
    if not _confirmed(body):
        return _ok("Stop all fetching?", [
            "Writes a STOP file in the data folder. The crawler, `ninshubur run`, `lookup` and the explorer refuse every request while it exists.",
            f"Reason kept in the file and the policy log: {reason or 'stopped from the page'}",
            "It works with or without systemd. Resume fetching from this page or with `ninshubur resume`."], written=False)
    note = control.stop(site.home, reason or "stopped from the page", by=BY, now=site.now())
    return _ok("All fetching is stopped", [f"Stopped by {note['by']}: {clean(note['reason'])}", "Logged in logs/policy.jsonl."], written=True)


def resume_route(site: Site, body: dict) -> tuple[int, dict]:
    now = control.read_stop(site.home)
    if now is None:
        return _ok("Fetching isn't stopped", ["There is no STOP file; nothing to do."], written=False, nothing=True)
    was = f"Stopped by {now['by']}{_when(site, now['at'])}: {clean(now['reason'])}"
    if not _confirmed(body):
        return _ok("Resume fetching?", [was, "Removes the STOP file. The crawler, runs, lookups and the explorer may make requests again, within their "
                                        "usual limits (the explorer's own breaker stays as it is)."], written=False)
    control.resume(site.home, by=BY, now=site.now())
    return _ok("Fetching is resumed", [was, "Logged in logs/policy.jsonl."], written=True)


# --- one source ---------------------------------------------------------------------------------
def source_route(site: Site, body: dict) -> tuple[int, dict]:
    name, action = body.get("name"), body.get("action")
    if action not in ("pause", "resume") or not isinstance(name, str):
        return _refuse("say which source and whether to pause or resume it", 422)
    try:
        cfg = _config(site)
    except (PolicyError, ConfigError) as e:
        return _refuse(f"the config cannot be read: {clean(e, 200)}", 503)
    src = cfg.sources.get(name)
    if src is None:
        return _refuse(f"unknown source {clean(name, 60)!r}", 404)
    enable = action == "resume"
    row = None
    try:
        conn = connect_readonly(site.home)
    except (FileNotFoundError, sqlite3.Error):  # no database yet: the source has not run, so there is no row
        conn = None
    if conn is not None:
        try:
            row = one(conn, "SELECT enabled, health, health_reason FROM sources WHERE name=?", (name,))
        finally:
            conn.close()
    enabled_now = bool(row["enabled"]) if row else src.enabled
    if enabled_now == enable:
        return _ok(f"{name} is already {'running' if enable else 'paused'}", ["Nothing to change."], written=False, nothing=True)
    verb = "Resume" if enable else "Pause"
    first = f"Lets the crawler fetch from {name} again." if enable else f"Stops the crawler fetching from {name} until you resume it."
    lines = [first,
             f"Writes `enabled: {'true' if enable else 'false'}` for {name} in config.yaml and logs a line in logs/policy.jsonl."]
    if enable and row and row["health"] not in ("ok", "suspect", "disabled"):
        until = "its trust block's reviewed_at is renewed" if row["health"] == "review_overdue" else f"`ninshubur sources review {name} --clear`"
        lines.append(f"A quarantine stays: {name} is still {row['health']} ({clean(row['health_reason'] or '-', 120)}), so it fetches nothing until {until}.")
    elif not enable:
        lines.append("Its health and any quarantine stay on record.")
    if not _confirmed(body):
        return _ok(f"{verb} {name}?", lines, written=False)
    conn = connect(site.home)
    try:
        message = sourcectl.toggle(cfg.path, Ingestor(conn, Policy.load(site.home), cfg, site.home, now=site.now), name, enable)
        conn.commit()
    except sourcectl.SourceError as e:
        return _refuse(str(e), 404)
    finally:
        conn.close()
    return _ok(f"{name} {'resumed' if enable else 'paused'}", [clean(message, 300)], written=True)


# --- the explorer's breaker ---------------------------------------------------------------------
def breaker_route(site: Site, body: dict) -> tuple[int, dict]:
    if (why := linux_only()):
        return _refuse(clean(why, 200), 409)
    from .explorer import killswitch
    note = killswitch.read_stop(site.home)
    if note is None:
        return _ok("The breaker is closed", ["The explorer isn't stopped; nothing to do."], written=False, nothing=True)
    was = f"Stopped by {note['by']}{_when(site, note['at'])}: {clean(note['reason'])}"
    lines = [was, "Closing the breaker removes the explorer's STOP file, so it may make requests again the next time it runs. It still obeys the "
                  "global stop and its own limits."]
    if note["by"] == "tripwire":
        lines.append("It tripped by itself. The count starts again from zero once it is closed; `ninshubur explore status` shows the rest.")
    if not _confirmed(body):
        return _ok("Close the breaker?", lines, written=False)
    killswitch.resume(site.home, now=site.now())
    return _ok("The breaker is closed", [f"It was stopped by {note['by']}: {clean(note['reason'])}", "Logged in the explorer's log."], written=True)


# --- settings -----------------------------------------------------------------------------------
def _specs(body: dict) -> tuple[list[str], str | None]:
    changes = body.get("changes")
    if not isinstance(changes, dict) or not changes or len(changes) > MAX_CHANGES:
        return [], "say which settings to change"
    specs = []
    for k, v in changes.items():
        if not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, (str, int, float)):
            return [], "each setting needs a key and a number"
        specs.append(f"{k}={v}")
    return specs, None


def _rows(changes: list[settings.Change]) -> list[dict]:
    return [{"key": c.key, "old": c.old, "old_source": c.old_source, "new": c.new, "unchanged": c.unchanged} for c in changes]


def _fmt_rows(changes: list[settings.Change]) -> list[str]:
    fmt = settings._fmt
    return [f"{c.key}: stays {fmt(c.old)}" if c.unchanged else f"{c.key}: now {fmt(c.old)} ({c.old_source}) → would be {fmt(c.new)}" for c in changes]


def settings_route(site: Site, body: dict) -> tuple[int, dict]:
    specs, why = _specs(body)
    if why:
        return _refuse(why, 422)
    note, why = _one_line(body.get("note", ""), settings.MAX_NOTE, "the note")
    if why:
        return _refuse(why, 422)
    expect = body.get("expect") if isinstance(body.get("expect"), dict) else {}
    try:
        with settings.exclusive(site.home):
            preview = settings.apply_core(site.home, specs, note, write=False, now=site.now())
            if preview.refusals:
                return _refuse("; ".join(clean(r, 300) for r in preview.refusals), 422, refusals=[clean(r, 300) for r in preview.refusals])
            stale = [c.key for c in preview.changes if c.key in expect and expect[c.key] != c.old]
            if stale:
                return _refuse(f"{', '.join(stale)} changed since you previewed it; preview again", 409, stale=stale)
            if preview.nothing:
                return _ok("Nothing to change", ["Every value is already the one asked for."], written=False, nothing=True, changes=_rows(preview.changes))
            if not _confirmed(body):
                return _ok("Apply these changes?", [*_fmt_rows(preview.changes), "Nothing is written yet.", "Every apply can be undone."],
                           written=False, changes=_rows(preview.changes))
            out = settings.apply_core(site.home, specs, note, write=True, now=site.now())
    except settings.Busy as busy:
        return _refuse(f"another settings command is running (it holds {busy}); nothing was written. Try again in a moment")
    if out.error:
        return _refuse(clean(out.error, 300), 500)
    rid = out.record["id"]
    return _ok(f"Applied as #{rid}", [*_fmt_rows(out.changes), "It takes effect at the next process start (the next ninshubur command, or when the "
                                      f"daemon restarts). Undo it here, or with `ninshubur settings undo {rid}`."],
               written=True, id=rid, changes=_rows(out.changes))


def undo_route(site: Site, body: dict) -> tuple[int, dict]:
    ident = body.get("id")
    if ident is not None and (type(ident) is not int):
        return _refuse("the apply to undo is a whole number", 422)
    try:
        with settings.exclusive(site.home):
            preview = settings.undo_core(site.home, ident, write=False, now=site.now())
            if preview.refusals:
                return _refuse("; ".join(clean(r, 300) for r in preview.refusals), 409, refusals=[clean(r, 300) for r in preview.refusals])
            lines = [f"{e['key']}: now {settings._fmt(e['old'])} → would be {settings._fmt(e['new'])}" for e in preview.entries]
            if not _confirmed(body):
                return _ok(f"Undo apply #{preview.target}?", [*lines, "Nothing is written yet."], written=False, id=preview.target)
            out = settings.undo_core(site.home, ident, write=True, now=site.now())
    except settings.Busy as busy:
        return _refuse(f"another settings command is running (it holds {busy}); nothing was written. Try again in a moment")
    if out.refusals:
        return _refuse("; ".join(clean(r, 300) for r in out.refusals), 409)
    if out.error:
        return _refuse(clean(out.error, 300), 500)
    return _ok(f"Undid apply #{out.target} as #{out.record['id']}", [*lines, "It takes effect at the next process start."], written=True, id=out.record["id"])


def _locked(route):
    def run(site: Site, body: dict) -> tuple[int, dict]:
        with WRITE_LOCK:
            return route(site, body)
    return run


POST_ROUTES.update({"/api/stop": _locked(stop_route), "/api/resume": _locked(resume_route), "/api/source": _locked(source_route),
                    "/api/breaker": _locked(breaker_route), "/api/settings": _locked(settings_route), "/api/settings/undo": _locked(undo_route)})

# Page routes kept in their own modules register themselves when imported: the Crawler screen (/api/look, /api/live),
# the prompt editor and Try it, the Results view.
from . import results, tryit, webscreen  # noqa: E402,F401
