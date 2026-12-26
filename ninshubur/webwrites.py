# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The page's writes. Each is a POST that runs the code the command line runs, logs where the command line logs, and comes in two
steps: with ``"confirm": false`` (or no ``confirm``) it only says what would change and writes nothing; with ``"confirm": true`` it does it.

* ``/api/stop`` and ``/api/resume``: the global STOP file (``control.stop`` / ``control.resume``, the policy log).
* ``/api/source``: pause or resume one source (``sourcectl.toggle``, the same code as ``sources enable|disable``).
* ``/api/breaker``: close the explorer's breaker (``killswitch.resume``, the same code as ``explore resume``).
* ``/api/settings`` and ``/api/settings/undo``: ``settings.apply_core`` / ``undo_core``, so the audit log, the overlay file and the
  refusals are the ones ``ninshubur settings apply|undo`` has.

* ``/api/order/save``, ``apply``, ``pause``, ``resume`` and ``undo``: the order verbs (``orders.apply`` / ``orders.undo``, ``ordercli``'s
  schema check and queue), each with its backup and audit line; ``/api/order/preview`` (the live preview) and ``/api/order/try``
  (Try on a page, one page, nothing stored) write nothing.

A route returns ``(status, dict)``. A refusal is a 4xx with a plain ``error`` (or ``refusals``); nothing is written when it is one.
Writes are serialised in this process; the settings also take the lock file the command line takes.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
from typing import Any

import yaml

from . import control, forecast, money, ordercli, orders, ordertry, settings, sourcectl, webstate
from .config import ConfigError, load_config
from .db import connect, connect_readonly, one
from .explorer import linux_only
from .ingest import Ingestor
from .policy import Policy, PolicyError
from .web import POST_ROUTES, Site
from .webstate import clean, plain_char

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
    if not all(plain_char(c) for c in t):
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
        until = (f"its trust block's reviewed_at is renewed and `ninshubur sources test {name}` has passed"
                 if row["health"] == "review_overdue" else f"`ninshubur sources review {name} --clear`")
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


# --- orders -------------------------------------------------------------------------------------------------------
# The same code the ``ninshubur order`` verbs run (``orders.apply`` / ``orders.undo``, ``ordercli``'s schema check, facts and queue,
# ``ordertry.try_page``), in two steps like every write here. A write's confirming call must carry ``expect``, the SHA-256 the preview
# showed (``before``), so a file that changed in between is refused, not overwritten. Every change keeps a backup and one audit line
# (note "web: ...") and can be undone with ``/api/order/undo``. Nothing here reads or writes sources, config.yaml or policy.yaml.
ORDER_NOTE_LIMIT = 150
ORDER_URL_LIMIT = 2048


def _order_note(body: dict, verb: str) -> tuple[str, str | None]:
    text, why = _one_line(body.get("note", "") or "", ORDER_NOTE_LIMIT, "the note")
    return (f"web: {text or verb}", why)


def _existing(home, oid: Any) -> tuple[orders.Order | None, str, str | None]:
    """The order file now: (order, its SHA-256, None), (None, "", None) when there is none, or (None, "", why) when it is refused."""
    try:
        path = orders.path_for(home, oid)
    except orders.OrderError as e:
        return None, "", str(e)
    if not os.path.lexists(path):
        return None, "", None
    try:
        order, digest = orders.load_with_sha(home, oid)
    except orders.OrderError as e:
        return None, "", f"{path.name} is refused ({e}); fix the file by hand first"
    return order, digest, None


def _without_lone_parts(data: dict) -> dict:
    """The form's order without the ``parts`` of a field that shares no label any more, because the field beside it was removed on the page.
    Whether two labels are the same is decided here, as the loader does, and not in the page's script. The rest is the loader's to refuse."""
    from .explorer.parts import shared
    from .explorer.shown import words
    how = data.get("how")
    block = how.get("structured") if isinstance(how, dict) else None
    parts, labels = (block.get("parts"), block.get("labels")) if isinstance(block, dict) else (None, None)
    if not isinstance(parts, dict) or not isinstance(labels, dict):
        return data
    said = {n: dict.fromkeys(words(x) for x in ([xs] if isinstance(xs, str) else xs) if isinstance(x, str))
            for n, xs in labels.items() if isinstance(xs, str | list)}
    both = {n for names in shared(said).values() for n in names}
    kept = {n: p for n, p in parts.items() if n in both or n not in labels}
    block = {**{k: v for k, v in block.items() if k != "parts"}, **({"parts": kept} if kept else {})}
    return {**data, "how": {**how, "structured": block}}


def _form_order(data: Any, state: str) -> tuple[orders.Order | None, str | None]:
    """The page's form as a checked order in ``state`` (the form never sets the state), or why not. Nothing is coerced here: the
    loader refuses a wrong type, an unknown key or a size over its limit with one plain line."""
    if not isinstance(data, dict):
        return None, "send the order as a mapping of its keys"
    plain = _without_lone_parts({k: v for k, v in data.items() if k != "state"})
    try:
        text = yaml.safe_dump({**plain, "state": state}, sort_keys=False, allow_unicode=True)
        return orders.parse(text, file_id=plain.get("id") if isinstance(plain.get("id"), str) else None), None
    except (orders.OrderError, yaml.YAMLError) as e:
        return None, clean(e, 400)


def _order_target(site: Site, body: dict, state: str | None = None) -> tuple[orders.Order | None, orders.Order | None, str, tuple[int, dict] | None]:
    """(the order the page means, the file's order now, its hash, a refusal). With ``order`` in the body it is the form's order; with
    only ``id`` it is the file as it stands. ``state`` None keeps the file's state (a new order is a draft)."""
    data = body.get("order")
    oid = data.get("id") if isinstance(data, dict) else body.get("id")
    cur, digest, why = _existing(site.home, oid)
    if why:
        return None, None, "", _refuse(clean(why, 300), 422)
    if isinstance(data, dict):
        if body.get("new") is True and cur is not None:
            return None, cur, digest, _refuse(f"{oid}.yaml already exists; open it from the list to change it", 409)
        order, why = _form_order(data, state or (cur.state if cur else "draft"))
        if why:
            return None, cur, digest, _refuse(why, 422)
        was, now = (cur.how.get("recipes") if cur is not None else "off"), order.how.get("recipes")
        if now != was:
            # The switch changes only with `ninshubur order edit` (Alex, 16 Dec): the Orders tab has no recipes switch and always
            # sends off, so a form that changes it would either turn a file's recipes off without a word or turn them on from a
            # request the tab never makes. Refused both ways (docs/design/recipes/SPEC.md, the switch).
            where = f"{oid}.yaml says recipes: {was}" if cur is not None else "a new order starts with recipes: off"
            return None, cur, digest, _refuse(
                f"{where} and this form would turn it {now}; change the switch with "
                f"`ninshubur order edit {oid} how.recipes={now}`, or edit other keys there", 409)
        return order, cur, digest, None
    if cur is None:
        return None, None, "", _refuse(f"there is no order {clean(oid, 60)!r}", 404)
    return (orders.with_state(cur, state) if state else cur), cur, digest, None


def _expect(body: dict) -> str | None:
    e = body.get("expect")
    return e if isinstance(e, str) else None


def _order_failed(out: orders.Outcome) -> tuple[int, dict]:
    if out.error:
        return _refuse(clean(out.error, 300), 500)
    return _refuse("; ".join(clean(r, 300) for r in out.refusals) or "nothing was written", 409)


def _first_run(site: Site) -> str | None:
    run = webstate.next_run(site.home, site.now())
    return None if run is None else _stamp(site, run["at"])[11:]


def order_preview_route(site: Site, body: dict) -> tuple[int, dict]:
    """The live preview beside the form: the schema the order would register, the forecast, the exact writes of an apply and what an
    order cannot do. Writes nothing and needs no confirm."""
    order, cur, digest, bad = _order_target(site, body)
    if bad:
        return bad
    try:
        facts = ordercli._facts(order, site.home, site.now())
    except (PolicyError, ConfigError, OSError, sqlite3.Error) as e:
        return _refuse(f"the preview could not read the explorer's data ({type(e).__name__}); nothing is written", 503)
    conn = forecast._open(site.home)
    try:
        rungs = forecast.site_rungs(conn, forecast.sites_of(order))
    finally:
        if conn is not None:
            conn.close()
    return 200, {"ok": bool(facts["schema"]["ok"]), "written": False, "hash": digest, "state": cur.state if cur else None,
                 "rungs": rungs, "chips": _site_chips(order, rungs), "first_run": _first_run(site),
                 **{k: v for k, v in facts.items() if k not in ("diff", "refusals")}}


def _site_chips(order: orders.Order, rungs: dict[str, str]) -> list[dict]:
    """Each site the order names, as typed, with its rung on the trial ladder: ``candidate`` is a site the explorer has not seen."""
    from .explorer import psl
    from .policy import host_of
    out = []
    for typed in order.where["sites"]:
        host = host_of(typed if "://" in typed else f"https://{typed}/")
        reg = psl.registrable(host) if host else ""
        out.append({"typed": typed, "site": reg, "rung": rungs.get(reg, "candidate")})
    return out


def order_save_route(site: Site, body: dict) -> tuple[int, dict]:
    """Write the form as the order's file, keeping its state (a new order is a draft). Queues nothing: only Apply does."""
    order, cur, _digest, bad = _order_target(site, body)
    if bad:
        return bad
    note, why = _order_note(body, "save")
    if why:
        return _refuse(why, 422)
    shown = orders.preview(order, home=site.home, expect=_expect(body))
    if shown.refusals:
        return _refuse("; ".join(clean(r, 300) for r in shown.refusals), 409 if "changed since" in " ".join(shown.refusals) else 422, refusals=shown.refusals)
    if shown.nothing:
        return _ok("Nothing to change", [f"{shown.path.name} already holds exactly this."], written=False, nothing=True)
    name = shown.path.name
    lines = [f"Writes {orders.ORDERS_DIR}/{name} " + (f"(the file now is kept in {orders.BACKUPS}/ as its backup)" if cur else "(a new file)")
             + f", state {order.state}.",
             "Queues nothing and starts nothing: Apply does that." if order.state != "running"
             else "The order keeps running with the new values; a site added here is queued when you press Apply.",
             f"Adds one audit line to {orders.AUDIT}; Undo puts the old file back."]
    if not _confirmed(body):
        return _ok(f"Save “{clean(order.title, 80)}”?", lines, written=False, before=shown.before, diff=shown.diff)
    expect = _expect(body)
    if expect is None:
        return _refuse("preview first: the write needs the hash the preview showed", 422)
    out = orders.apply(order, home=site.home, expect=expect, now=site.now(), note=note)
    if out.refusals or out.error:
        return _order_failed(out)
    return _ok(f"Saved “{clean(order.title, 80)}”", [*lines[:1], f"Change #{out.record['id']} is logged; Undo puts the old file back."], written=True,
               change=out.record["id"], id=order.id, state=order.state, hash=out.after)


def _site_lines(facts: dict, rungs: dict[str, str]) -> str:
    by: dict[str, list[int]] = {}
    for u in facts["urls"]:
        k = by.setdefault(u["site"], [0, 0])
        k[0 if u["queued"] else 1] += 1

    def rung(s: str) -> str:
        r = rungs.get(s, "candidate")
        return "new, starts in trial" if r == "candidate" else r
    parts = [f"{s} ({rung(s)}, {q}" + (f"; {n} not queued" if n else "") + ")" for s, (q, n) in sorted(by.items())]
    return ", ".join(parts)


def _queues_nothing(facts: dict) -> str:
    """Why an apply would queue no URL: the order names no site, or each one it names is known already or refused."""
    if not facts["urls"]:
        return ("queues no URL (the order names no site; its search terms are asked by the explorer's reach step)" if facts["search"]
                else "queues no URL (the order names no site and no search term)")
    codes = [u["code"] or "?" for u in facts["urls"]]
    known, others = codes.count("already_known"), sorted({c for c in codes if c != "already_known"})
    parts = [f"{known} {'is' if known == 1 else 'are'} already known"] if known else []
    if others:
        n = len(codes) - known
        parts.append(f"{n} {'is' if n == 1 else 'are'} refused ({', '.join(others)})")
    return "queues no new URL: " + ", ".join(parts)


def order_apply_route(site: Site, body: dict) -> tuple[int, dict]:
    """Start the order: write its file as running, check its schema, queue its sites through the frontier's own door (the gate and the
    ladder decide, as for any URL). The same steps as ``ninshubur order apply --yes``. On an order that runs already the file stays as it
    is and its sites are offered again, so one added since is queued."""
    now = site.now()
    order, cur, _digest, bad = _order_target(site, body)
    if bad:
        return bad
    if (cur and cur.state == "stopped") or order.state == "stopped":
        return _refuse(f"{order.id} was stopped by a stop code and waits for Alex; it is not started again from here", 409)
    note, why = _order_note(body, "apply")
    if why:
        return _refuse(why, 422)
    schema = ordercli._schema_check(order)
    if not schema["ok"]:
        return _refuse(f"the order's schema is refused: {clean(schema['error'], 300)}", 422)
    running = orders.with_state(order, "running")
    shown = orders.preview(running, home=site.home, expect=_expect(body))
    if shown.refusals:
        return _refuse("; ".join(clean(r, 300) for r in shown.refusals), 409 if "changed since" in " ".join(shown.refusals) else 422, refusals=shown.refusals)
    try:
        facts = ordercli._facts(order, site.home, now)
    except (PolicyError, ConfigError, OSError, sqlite3.Error) as e:
        return _refuse(f"the exact writes could not be read ({type(e).__name__}); nothing is written", 503)
    conn = forecast._open(site.home)
    try:
        rungs = forecast.site_rungs(conn, forecast.sites_of(order))
    finally:
        if conn is not None:
            conn.close()
    c = facts["counts"]
    first = _first_run(site)
    lines = [(f"changes no file: {orders.ORDERS_DIR}/{shown.path.name} already holds this, state running" if shown.nothing else
              f"writes {orders.ORDERS_DIR}/{shown.path.name}" + (" (backup kept)" if cur else " (a new file)") + ", state running"),
             f"registers schema {schema['id']}, {len(schema['fields'])} fields",
             (f"queues {c['urls']} URLs on {c['sites']} sites: {_site_lines(facts, rungs)}" if c["urls"]
              else _queues_nothing(facts)),
             "adds no audit line, and keeps no note: the file does not change" if shown.nothing
             else f"adds one audit line: this page, the time and the note ({note})"]
    extra = {"before": shown.before, "writes": lines, "forecast_lines": facts["forecast_lines"], "first_run": first, "cannot": facts["cannot"],
             "counts": c, "diff": shown.diff}
    if not _confirmed(body):
        return _ok(f"Apply “{clean(order.title, 80)}”?", lines, written=False, **extra)
    expect = _expect(body)
    if expect is None:
        return _refuse("preview first: the write needs the hash the preview showed", 422)
    out = orders.apply(running, home=site.home, expect=expect, now=now, note=note)
    if out.refusals or out.error:
        return _order_failed(out)
    change = out.record["id"] if out.record else None    # None: the order runs already and its file holds this; its sites are offered again
    result: dict[str, Any] = {"change": change, "id": order.id, "state": "running", "first_run": first, "hash": out.after}
    try:
        q = ordercli._queue(running, site.home, now)
    except (PolicyError, OSError, sqlite3.Error) as e:
        warn = (f"{order.id} is running and its file is written, but its sites could not be queued ({type(e).__name__}); "
                "Apply again tries again")
        return _ok(f"Applied “{clean(order.title, 80)}”, sites not queued", [warn], written=True, warning=warn, **result)
    tally: dict[str, int] = {}
    for o in q.not_queued:
        tally[o.code or "?"] = tally.get(o.code or "?", 0) + 1
    left = ", ".join(f"{k} {v}" for k, v in sorted(tally.items()))
    done = [f"{order.id} is running (change #{change})." if change is not None else f"{order.id} was running already; its file did not change.",
            f"Queued {len(q.queued)} URLs on {len(q.sites)} sites" + (f"; not queued: {left}" if tally else "") + ".",
            f"The first run is the explorer's next timer run{f', due about {first}' if first else ''}."]
    return _ok(f"Applied “{clean(order.title, 80)}”", done, written=True, queued={"urls": len(q.queued), "sites": len(q.sites), "not_queued": tally}, **result)


def _move_route(site: Site, body: dict, *, to: str, verb: str, allowed: tuple[str, ...]) -> tuple[int, dict]:
    order, cur, _digest, bad = _order_target(site, {"id": body.get("id")})
    if bad:
        return bad
    if cur.state in ("draft", "stopped") and verb == "resume":
        return _refuse(f"{cur.id} is a draft: Apply starts it" if cur.state == "draft" else f"{cur.id} was stopped by a stop code and waits for Alex", 409)
    if cur.state not in allowed:
        return _refuse(f"{cur.id} is {cur.state}; {verb} works on a {' or '.join(allowed)} order", 409)
    new = orders.with_state(cur, to)
    shown = orders.preview(new, home=site.home, expect=_expect(body))
    if shown.refusals:
        return _refuse("; ".join(clean(r, 300) for r in shown.refusals), 409, refusals=shown.refusals)
    lines = [f"Writes state {to} in {orders.ORDERS_DIR}/{shown.path.name} (the file now is kept as its backup).",
             ("Its queued URLs stay queued and the explorer skips them until you resume." if to == "paused"
              else "The explorer reads its URLs again" + ("; a finished order counts its stop rule from now." if cur.state == "done" else ".")),
             f"Adds one audit line to {orders.AUDIT}; Undo puts the old file back."]
    if not _confirmed(body):
        return _ok(f"{verb.capitalize()} “{clean(cur.title, 80)}”?", lines, written=False, before=shown.before, diff=shown.diff)
    expect = _expect(body)
    if expect is None:
        return _refuse("preview first: the write needs the hash the preview showed", 422)
    note, why = _order_note(body, verb)
    if why:
        return _refuse(why, 422)
    out = orders.apply(new, home=site.home, expect=expect, now=site.now(), note=note)
    if out.refusals or out.error:
        return _order_failed(out)
    return _ok(f"{cur.title if len(cur.title) < 60 else cur.id} is {to}", [f"Change #{out.record['id']} is logged; Undo puts the old file back."],
               written=True, change=out.record["id"], id=cur.id, state=to)


def order_pause_route(site: Site, body: dict) -> tuple[int, dict]:
    return _move_route(site, body, to="paused", verb="pause", allowed=("running",))


def order_resume_route(site: Site, body: dict) -> tuple[int, dict]:
    return _move_route(site, body, to="running", verb="resume", allowed=("paused", "done"))


def order_undo_route(site: Site, body: dict) -> tuple[int, dict]:
    """Put back the file an order change replaced (the latest not undone, or ``change``). Refused if the file changed since.
    The write needs ``change``, the number the preview showed, so that it never undoes another one."""
    ident = body.get("change")
    if ident is not None and type(ident) is not int:
        return _refuse("the change to undo is a whole number", 422)
    if ident is None and _confirmed(body):
        return _refuse("preview first: the undo needs the number of the change the preview showed", 422)
    now = site.now()
    pre = orders.undo(ident, home=site.home, write=False, now=now)
    if pre.refusals or pre.error:
        return _order_failed(pre)
    lines = [f"Puts back the file change #{pre.target} replaced" + (f" ({pre.path.name})." if pre.path else "."),
             "URLs the explorer already queued stay queued; it reads them only while the order is running.",
             f"Adds one audit line to {orders.AUDIT}."]
    if not _confirmed(body):
        return _ok(f"Undo change #{pre.target}?", lines, written=False, change=pre.target, diff=pre.diff)
    out = orders.undo(pre.target, home=site.home, write=True, now=now)
    if out.refusals or out.error:
        return _order_failed(out)
    return _ok(f"Undid change #{out.target}", [f"The file is as it was before change #{out.target} (change #{out.record['id']})."], written=True,
               change=out.record["id"], undoes=out.target, state=out.record.get("state"), id=out.record.get("order"), before=out.before, hash=out.after)


def _try_view(res: dict, order: orders.Order) -> dict:
    """A try's answer for the page: the page's address as its host only, and every crawled text through ``clean`` (a link as host and path)."""
    from .explorer import extract
    from .policy import host_of
    kinds = {n: s["type"] for n, s in order.fields.items()}

    def text(v: Any, kind: str | None = None) -> Any:
        if v is None or isinstance(v, (bool, int, float)):
            return v
        if isinstance(v, dict):
            v = money.text(v)
        one = webstate._link_text if kind == "url" else (lambda x: clean(x, 200))
        return [one(x) for x in v] if isinstance(v, list) else one(v)
    out = {k: v for k, v in res.items() if k not in ("url", "final_url", "records")}
    out["host"] = clean(host_of(res.get("final_url") or res.get("url") or "") or "", 80)
    out["reason"] = clean(res.get("reason", ""), 300)
    out["notes"] = [clean(n, 300) for n in res.get("notes", [])]
    out["gates"] = [{"name": clean(g["name"], 40), "verdict": g["verdict"], "detail": clean(g["detail"], 200)} for g in res.get("gates", [])]
    out["records"] = [{"handed_off": r["handed_off"],
                       "fields": [{**f, "value": text(f["value"], kinds.get(f["name"])), "problem": clean(f.get("problem", ""), 120)} for f in r["fields"]]}
                      for r in res.get("records", [])]

    def shown(p: dict) -> dict:   # a path that ends in a property for links gives links, in a list too
        link = p["path"].split(".")[-1] in extract._URL_PROPS
        return {**p, "values": [webstate._link_text(v) if link else clean(v, 120) for v in p["values"]]}
    out["paths"] = {clean(t, 40): [shown(p) for p in found] for t, found in res.get("paths", {}).items()}
    return out


def order_try_route(site: Site, body: dict) -> tuple[int, dict]:
    """Try on a page (SPEC D2): one page of one host, read in memory through the explorer's fetcher with its robots.txt and detectors,
    stored nowhere, counted in the byte budget. It fetches only with ``confirm: true``; without it the answer says what would happen."""
    order, _cur, _digest, bad = _order_target(site, body)
    if bad:
        return bad
    url = body.get("url")
    if not isinstance(url, str) or not url.strip() or len(url) > ORDER_URL_LIMIT or any(ord(c) < 32 for c in url):
        return _refuse("give one page address (https://…) of at most 2,048 characters", 422)
    if not _confirmed(body):
        return _ok("Try this page?", ["Fetches this one page through the explorer's fetcher: robots.txt, the address checks and every detector apply.",
                                      "One try per host every 10 minutes; the bytes count in today's budget; nothing from the page is stored."],
                   written=False)
    try:
        # ``order_try_kwargs``: tests give the fetcher a mock transport, resolver and sandbox here; a running page never sets it
        res = asyncio.run(ordertry.try_page(site.home, Policy.load(site.home), _config(site), order, url.strip(), now=site.now,
                                            **getattr(site, "order_try_kwargs", {})))
    except (PolicyError, ConfigError) as e:
        return _refuse(f"the policy or config cannot be read: {clean(e, 200)}", 503)
    return 200, {"written": False, "tried": True, **_try_view(res.as_json(), order)}


def _locked(route):
    def run(site: Site, body: dict) -> tuple[int, dict]:
        with WRITE_LOCK:
            return route(site, body)
    return run


POST_ROUTES.update({"/api/stop": _locked(stop_route), "/api/resume": _locked(resume_route), "/api/source": _locked(source_route),
                    "/api/breaker": _locked(breaker_route), "/api/settings": _locked(settings_route), "/api/settings/undo": _locked(undo_route),
                    "/api/order/save": _locked(order_save_route), "/api/order/apply": _locked(order_apply_route),
                    "/api/order/pause": _locked(order_pause_route), "/api/order/resume": _locked(order_resume_route),
                    "/api/order/undo": _locked(order_undo_route), "/api/order/preview": order_preview_route, "/api/order/try": order_try_route})

# Page routes kept in their own modules register themselves when imported: the Crawler screen (/api/look, /api/live),
# the prompt editor and Try it, the Results view.
from . import results, tryit, webscreen  # noqa: E402,F401
