# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""**Try it**: ask an edited, unsaved ``qualify:`` block about a few sample companies with the local model, before anything is saved;
and the page's routes for the prompt editor.

A try takes up to ``SAMPLE`` companies of the profile that have usable evidence. By default they are companies you already
decided (accepted or dismissed, about half of each when both exist), so each answer can be set against your decision; when fewer
than ``SAMPLE`` are decided the rest are other companies, and ``"samples": "any"`` draws from all of them. Every draw uses a
fixed seed (the profile's name unless one is given) so the same companies come back each time and two wordings can be compared.
Each is asked through the qualifier's own path (``analyze.qualify``: the same evidence lines, prompt, reply check and one retry)
on the ``llm.local`` slot. When the edit differs from the saved block, the saved block's answer comes beside it on the same
line: the stored answer when ``qualifications`` holds one for the same model, question and evidence, else it is asked too.
``"only": KEY`` asks the edit again about one company (the page's "run this row again").
It writes nothing to the database: the companies are read over a read-only connection, no ``llm_runs`` or ``qualifications``
row is made, and the model client keeps its token count in a throwaway in-memory ledger. The one text-free line per call in
``logs/llm.jsonl`` stays, as for every call. Remote slots (``router``, ``cloud``) are refused here. When the local server
answers but doesn't list the configured model, one line names the model and the config key, and nothing is pulled.

Bounds: at most ``SAMPLE`` companies; per company and question at most two calls of ``MAX_REPLY_TOKENS`` reply tokens under
the slot's own timeout (so at most four calls when the saved question is asked too); one try at a time, and ``TIMEOUT_S`` for
the whole try.

Routes (every POST keeps web.py's Host, Origin and token checks, and comes as preview, then ``"confirm": true``):

* ``GET /api/qualify?profile=P``: the profile names and P's block as written now (token needed: it is your own prompt text).
* ``POST /api/qualify/preview``: the diff and the checked block; writes nothing. Here and in ``/api/qualify`` the page sends the
  block its edit started from as ``saved``: 409, with the block the file holds, when that is another one by now.
* ``POST /api/qualify``: the same preview, then with ``confirm`` and ``expect`` (the file hash the preview showed) the write
  (``profilewrites.apply``).
* ``POST /api/qualify/undo``: what undo would put back, then with ``confirm`` and ``id`` (the change the preview showed) the undo.
* ``POST /api/tryit``: which companies and model a try would use; with ``confirm`` a one-time ticket, good for
  ``TICKET_S`` seconds, for ``GET /api/tryit/stream?ticket=T`` (token needed), which streams one JSON line per company
  (``application/x-ndjson``). Web.py's POST answers are single JSON documents, hence the ticket.
"""
from __future__ import annotations

import asyncio
import dataclasses
import random
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from . import profilewrites
from .analyze import qualify as Q
from .companies import Resolver, evidence_items
from .companies import companies as company_list
from .config import Config, ConfigError, load_config
from .db import SCHEMA, connect_readonly
from .db import rows as db_rows
from .llm import REMOTE_SLOTS, LLMClient, LLMError, Slot, slot_from_config
from .policy import Policy, PolicyError
from .profiles import Profile, ProfileError, Qualify, load_profiles
from .results import decisions_by_company
from .web import GET_ROUTES, JS, POST_ROUTES, STATIC, Site, json_bytes
from .webstate import clean
from .webwrites import WRITE_LOCK, _confirmed, _ok, _refuse

SAMPLE = 5
TIMEOUT_S = 120.0
TICKET_S = 60.0
NDJSON = "application/x-ndjson; charset=utf-8"
SAMPLES = ("decided", "any")
#: The model client's transport. None: the network; tests put a mock here.
TRANSPORT: httpx.AsyncBaseTransport | None = None


class TryError(Exception):
    """A try that cannot start; the message says why and what to do. ``status`` is the page's answer code."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


# --- what a try asks ---------------------------------------------------------------------------------
@dataclass
class Prepared:
    profile: Profile              # the profile with the unsaved block in place of its own
    slot: Slot
    subjects: list[Q.Subject]     # the sample, in the order asked
    total: int                    # companies with usable evidence, sampled or not
    saved: Qualify | None = None  # the block as saved now: answered beside the edit when ``compare``
    decided: dict[str, str] = field(default_factory=dict)       # company key -> 'accepted' | 'dismissed', your latest decision
    stored: dict[str, dict] = field(default_factory=dict)       # the saved block's stored answers, by company key
    compare: bool = False         # the edit differs from the saved block, so both are answered
    samples: str = "decided"


def local_slot(cfg: Config, slot_name: str | None = None) -> Slot:
    if slot_name not in (None, "", "local"):
        if slot_name in REMOTE_SLOTS:
            raise TryError(f"Try it runs on the local model only; the {slot_name} slot is remote, so it is refused here "
                           "(`ninshubur qualify --slot ...` runs a remote model under a cap)", 403)
        raise TryError(f"no LLM slot {str(slot_name)[:20]!r}; Try it uses llm.local", 422)
    try:
        return slot_from_config(cfg, "local")
    except LLMError as e:
        raise TryError(f"llm.local cannot be used: {e.message} (set llm.local.model and base_url in config.yaml)") from None


def sample(subjects: list[Q.Subject], seed: str | int, n: int = SAMPLE) -> list[Q.Subject]:
    """Up to ``n`` subjects drawn with ``seed``: the same seed and evidence give the same companies."""
    ordered = sorted(subjects, key=lambda s: s.key)
    return random.Random(str(seed)).sample(ordered, max(0, min(n, len(ordered))))  # noqa: S311 - a sample to show, not a secret


def pick_decided(subjects: list[Q.Subject], decided: dict[str, str], seed: str | int, n: int = SAMPLE) -> list[Q.Subject]:
    """Up to ``n`` companies you decided, about half accepted and half dismissed when both exist (the accepted get the odd one),
    then other companies to fill the rest. Accepted first, then dismissed, then undecided, each part seeded."""
    acc = [s for s in subjects if decided.get(s.key) == "accepted"]
    dis = [s for s in subjects if decided.get(s.key) == "dismissed"]
    rest = [s for s in subjects if s.key not in decided]
    a = sample(acc, seed, min(len(acc), max(n - len(dis), (n + 1) // 2)))
    d = sample(dis, seed, n - len(a))
    return a + d + sample(rest, seed, n - len(a) - len(d))


def _stored(conn: sqlite3.Connection, profile: str, model: str, q: Qualify, subjects: list[Q.Subject]) -> dict[str, dict]:
    """The saved block's newest stored answer per company, when it was given by the same model about the same evidence."""
    want = {s.key: s.evidence_hash for s in subjects}
    out: dict[str, dict] = {}
    for r in db_rows(conn, """SELECT subject_key, evidence_hash, label, reason, input_tokens, output_tokens, latency_ms FROM qualifications
                              WHERE profile=? AND model=? AND prompt_hash=? AND status='ok' ORDER BY id""",
                     (profile, model, Q.prompt_hash(q))):
        if want.get(r["subject_key"]) == r["evidence_hash"]:
            out[r["subject_key"]] = r
    return out


def prepare(home: Path, cfg: Config, conn: sqlite3.Connection | None, profile_name: str, block: Any, *,
            slot_name: str | None = None, seed: str | int | None = None, samples: str = "decided", only: str | None = None,
            compare: bool = True) -> Prepared:
    """Check the block and pick the companies. Reads only. Raises TryError or ProfileError."""
    slot = local_slot(cfg, slot_name)
    if samples not in SAMPLES:
        raise TryError(f"samples is one of {', '.join(SAMPLES)}", 422)
    profiles = load_profiles(home)
    if profile_name not in profiles:
        raise TryError(f"unknown profile {str(profile_name)[:60]!r}; known: {', '.join(profiles) or 'none'}", 404)
    q = profilewrites.validate(profile_name, block)
    saved = profiles[profile_name].qualify
    profile = dataclasses.replace(profiles[profile_name], qualify=q)
    if conn is None:
        raise TryError("there is no database yet, so no company has evidence; run the crawler first")
    resolver = Resolver.load(cfg, profiles, home)
    names = {c.key: c.name for c in company_list(conn, resolver)}
    subjects = Q.build_subjects(evidence_items(conn, resolver), names, profile)
    if not subjects:
        raise TryError(f"no company has usable evidence for profile {profile_name} yet; run the crawler first")
    decided = decisions_by_company(conn, profile_name)
    seed_ = profile_name if seed is None else seed
    if only is not None:
        chosen = [s for s in subjects if s.key == only]
        if not chosen:
            raise TryError("that company has no usable evidence now, so it can't be asked again", 404)
    elif samples == "decided":
        chosen = pick_decided(subjects, decided, seed_)
    else:
        chosen = sample(subjects, seed_)
    both = compare and only is None and saved is not None and saved != q
    return Prepared(profile=profile, slot=slot, subjects=chosen, total=len(subjects), saved=saved,
                    decided={s.key: decided[s.key] for s in chosen if s.key in decided},
                    stored=_stored(conn, profile_name, slot.model, saved, chosen) if both and saved else {},
                    compare=both, samples=samples)


# --- running it ----------------------------------------------------------------------------------------
def _scratch_ledger() -> sqlite3.Connection:
    """An in-memory database with only the budget ledger, for the model client's token count: nothing reaches the real one."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    for stmt in SCHEMA:
        if "budget_ledger" in stmt:
            conn.execute(stmt)
    return conn


def _installed(model: str, ids: set[str]) -> bool:
    return model in ids or (":" not in model and f"{model}:latest" in ids)


def missing_line(slot: Slot) -> dict:
    return {"kind": "error", "code": "model_missing", "model": slot.model, "config_key": "llm.local.model",
            "message": f"the local model {slot.model} is not installed on the server at llm.local.base_url. The config names it as "
                       f"`llm.local.model: {slot.model}` in config.yaml; install it yourself (for Ollama: `ollama pull {slot.model}`) "
                       "or name one that is installed. Nothing is pulled automatically."}


async def _check_model(client: httpx.AsyncClient, slot: Slot) -> dict | None:
    """An error line when the local server is down or doesn't list the model, else None."""
    try:
        resp = await client.get(f"{slot.base_url}/models", timeout=10.0)
    except httpx.HTTPError:
        return {"kind": "error", "code": "local_unreachable", "model": slot.model,
                "message": "the local model server (llm.local.base_url) does not answer; start it (for Ollama: `ollama serve`) and try again"}
    if resp.status_code != 200:
        return None  # a server without a model list: the call itself says whether the model is there
    try:
        ids = {str(m.get("id", "")) for m in resp.json().get("data", []) if isinstance(m, dict)}
    except (ValueError, AttributeError, TypeError):
        return None
    return None if not ids or _installed(slot.model, ids) else missing_line(slot)


def agrees(label: str | None, positive: str, decision: str | None) -> bool | None:
    """Whether an answer matches your decision: the first label for a company you accepted, any other label for one you
    dismissed. None when there is no decision or no answer."""
    if decision not in ("accepted", "dismissed") or label is None:
        return None
    return (label == positive) == (decision == "accepted")


def _saved_answer(r: dict, source: str) -> dict:
    return {"label": r["label"], "reason": clean(r["reason"], 300) if r["reason"] else None, "from": source,
            "status": r.get("status", "ok"), "error": r.get("error"), "tokens_in": r["input_tokens"],
            "tokens_out": r["output_tokens"], "ms": r["latency_ms"]}


def result_line(r: dict, prep: Prepared, saved: dict | None = None) -> dict:
    s: Q.Subject = r["subject"]
    q = prep.profile.qualify
    decision = prep.decided.get(s.key)
    positive = q.positive if q else None
    line = {"kind": "result", "company": s.name, "key": s.key, "status": r["status"], "label": r["label"], "reason": r["reason"],
            "error": r["error"], "cited": list(r["cited"]), "lines": len(s.lines), "model": prep.slot.model,
            "tokens_in": r["input_tokens"], "tokens_out": r["output_tokens"], "ms": r["latency_ms"], "attempts": r["attempts"],
            "decided": decision, "positive": positive, "saved": saved, "compared": prep.compare,
            "agrees": agrees(r["label"], positive, decision) if positive else None}
    if saved is not None and prep.saved is not None:
        saved["positive"] = prep.saved.positive
        saved["agrees"] = agrees(saved["label"], prep.saved.positive, decision)
        line["changed"] = saved["label"] != r["label"]
    return line


async def run(home: Path, policy: Policy, cfg: Config, prep: Prepared, emit: Callable[[dict], None], *,
              now: Callable[[], float] = time.time, transport: httpx.AsyncBaseTransport | None = None) -> int:
    """Ask each sampled company and ``emit`` one line for it as it comes. Returns how many were asked. Never writes the database."""
    q = prep.profile.qualify
    if q is None:
        raise TryError("the block has no question")
    ledger = _scratch_ledger()
    asked = 0
    try:
        async with LLMClient(ledger, policy, cfg, home, transport=transport, now=now) as client:
            async with httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False) as probe:
                problem = await _check_model(probe, prep.slot)
            if problem:
                emit(problem)
                return 0
            for s in prep.subjects:
                try:
                    saved = None
                    if prep.compare and prep.saved is not None:
                        stored = prep.stored.get(s.key)
                        saved = (_saved_answer(stored, "stored") if stored is not None
                                 else _saved_answer(await Q._ask(client, prep.slot, prep.saved, s, 0, now), "asked"))
                    r = await Q._ask(client, prep.slot, q, s, 0, now)
                except LLMError as e:
                    if e.status == 404:
                        emit(missing_line(prep.slot))
                    else:
                        emit({"kind": "error", "code": e.code, "model": prep.slot.model, "message": f"the model call stopped: {e.message[:200]}"})
                    return asked
                asked += 1
                emit(result_line(r, prep, saved))
    finally:
        ledger.close()
    return asked


# --- one try at a time, by ticket ------------------------------------------------------------------------
_TICKETS: dict[str, tuple[float, Prepared]] = {}
_TICKETS_LOCK = threading.Lock()
_RUNNING = threading.Lock()


def _issue(prep: Prepared, now: float) -> str:
    with _TICKETS_LOCK:
        for t in [t for t, (exp, _) in _TICKETS.items() if exp < now]:
            del _TICKETS[t]
        _TICKETS.clear()  # one pending try at a time: a new confirm replaces an unused ticket
        ticket = secrets.token_urlsafe(18)
        _TICKETS[ticket] = (now + TICKET_S, prep)
        return ticket


def _redeem(ticket: str, now: float) -> Prepared | None:
    with _TICKETS_LOCK:
        got = _TICKETS.pop(ticket, None)
    if got is None or got[0] < now:
        return None
    return got[1]


# --- routes ----------------------------------------------------------------------------------------------
def _config(site: Site) -> tuple[Policy, Config]:
    policy = Policy.load(site.home)
    return policy, load_config(site.home, policy=policy, quiet_overlay=True)


def _ro(site: Site) -> sqlite3.Connection | None:
    try:
        return connect_readonly(site.home)
    except (FileNotFoundError, sqlite3.Error):
        return None


def _profile_name(body: dict) -> tuple[str, str | None]:
    name = body.get("profile")
    if not isinstance(name, str) or not name or len(name) > 60:
        return "", "say which profile"
    return name, None


def _foreign_origin(request) -> bool:
    """A GET that names an origin must name this page's (a same-origin fetch may send none)."""
    origin = request.headers.get("Origin")
    site_ = request.headers.get("Sec-Fetch-Site")
    return (origin is not None and origin not in request.server.allowed_origins) or (site_ not in (None, "same-origin", "none"))


def _guard_get(request) -> tuple[int, dict] | None:
    if _foreign_origin(request):
        return 403, {"error": "this must come from the page itself"}
    if not request.has_token():
        return 403, {"error": "missing or wrong token: reload the page"}
    return None


def qualify_get(site: Site, request) -> tuple[int, dict]:
    if (bad := _guard_get(request)) is not None:
        return bad
    name = (parse_qs(urlsplit(request.path).query).get("profile") or [""])[0]
    try:
        profiles = load_profiles(site.home)
    except ProfileError as e:
        return 503, {"error": f"profiles.yaml cannot be read: {str(e).splitlines()[0][:200]}"}
    out: dict[str, Any] = {"profiles": sorted(profiles), "labels_default": list(profilewrites.DEFAULT_LABELS),
                           "keys": list(profilewrites.QUALIFY_KEYS)}
    if name:
        if name not in profiles:
            return 404, {"error": f"unknown profile {name[:60]!r}"}
        block, digest = profilewrites.current(name, home=site.home)
        out.update(profile=name, block=block, hash=digest)
    return 200, out


def _write_answer(out: profilewrites.Outcome, title: str, **extra: Any) -> dict:
    return {"title": title, "diff": out.diff, "block": out.block, "before": out.before, "after": out.after,
            "file": out.path.name if out.path else None, **extra}


def _saved_elsewhere(site: Site, name: str, body: dict) -> tuple[int, dict] | None:
    """The page sends the block its edit started from as ``saved``. When the file holds another one by now, the edit was made
    against a question nobody sees any more: refuse, and send the block the file holds."""
    if "saved" not in body:
        return None
    try:
        block, _ = profilewrites.current(name, home=site.home)
    except ProfileError:
        return None  # the preview says what is wrong with the file
    if block == body["saved"]:
        return None
    return _refuse(f"the saved question of {name} changed after you started this edit; nothing was written. "
                   "Compare your edit with it on the page, or discard the edit", 409, saved=block)


def qualify_preview_route(site: Site, body: dict) -> tuple[int, dict]:
    name, why = _profile_name(body)
    if why:
        return _refuse(why, 422)
    if (stale := _saved_elsewhere(site, name, body)) is not None:
        return stale
    out = profilewrites.preview(name, body.get("block"), home=site.home)
    if out.refusals:
        return _refuse("; ".join(r[:300] for r in out.refusals), 422, refusals=[r[:300] for r in out.refusals])
    if out.nothing:
        return 200, {"written": False, "nothing": True, "lines": ["The saved question already reads exactly like this; the file is left as it is."],
                     **_write_answer(out, "Nothing to change")}
    lines = [f"Rewrites only the qualify: block of {name} in {out.path.name if out.path else 'profiles.yaml'}; every other line stays.",
             "Nothing is written yet. Every change can be undone."]
    return 200, {"written": False, "lines": lines, **_write_answer(out, f"Change the question of {name}?")}


def qualify_route(site: Site, body: dict) -> tuple[int, dict]:
    if not _confirmed(body):
        return qualify_preview_route(site, body)
    name, why = _profile_name(body)
    if why:
        return _refuse(why, 422)
    expect = body.get("expect")
    if not isinstance(expect, str) or len(expect) != 64:
        return _refuse("preview first: the write needs the file hash the preview showed", 422)
    try:
        with profilewrites.exclusive(site.home):
            if (stale := _saved_elsewhere(site, name, body)) is not None:
                return stale
            out = profilewrites.apply(name, body.get("block"), home=site.home, expect=expect, now=site.now())
    except profilewrites.Busy as busy:
        return _refuse(f"another change to profiles.yaml is being written (it holds {busy}); nothing was written. "
                       "Try again in a moment")
    if out.refusals:
        moved = any("changed since" in r or "changed while" in r for r in out.refusals)
        return _refuse("; ".join(r[:300] for r in out.refusals), 409 if moved else 422, refusals=[r[:300] for r in out.refusals])
    if out.error:
        return _refuse(out.error[:300], 500)
    if out.nothing:
        return _ok("Nothing to change", ["The saved question already reads exactly like this; the file is left as it is."], written=False, nothing=True)
    rid = out.record["id"] if out.record else None
    return 200, {"written": True, "id": rid, "lines": [
        f"Saved as change #{rid}, logged in {profilewrites.AUDIT} (hashes only, no prompt text).",
        "A running daemon picks it up on its next tick; `ninshubur qualify` uses it from now on. Undo it here."],
        **_write_answer(out, f"Saved the question of {name}")}


def qualify_undo_route(site: Site, body: dict) -> tuple[int, dict]:
    ident = body.get("id")
    if (ident is not None or _confirmed(body)) and type(ident) is not int:
        return _refuse("preview first: the undo needs the number of the change the preview showed", 422)
    try:
        with profilewrites.exclusive(site.home):
            out = profilewrites.undo(home=site.home, write=_confirmed(body), now=site.now(), expect=ident)
    except profilewrites.Busy as busy:
        return _refuse(f"another change to profiles.yaml is being written (it holds {busy}); nothing was written. "
                       "Try again in a moment")
    if out.refusals:
        return _refuse("; ".join(r[:300] for r in out.refusals), 409, refusals=[r[:300] for r in out.refusals])
    if out.error:
        return _refuse(out.error[:300], 500)
    what = f"change #{out.target}" + (f", the question of {out.profile}" if out.profile else "")
    if not _confirmed(body):
        return 200, {"written": False, "id": out.target, "profile": out.profile, "lines": ["Puts back the file exactly as it was before that change.",
                                                                   "Nothing is written yet."],
                     **_write_answer(out, f"Undo {what}?")}
    return 200, {"written": True, "id": out.record["id"] if out.record else None, "profile": out.profile,
                 "lines": [f"Change #{out.target} is undone; the file is back byte for byte.", f"Logged in {profilewrites.AUDIT}."],
                 **_write_answer(out, f"Undid {what}")}


def tryit_route(site: Site, body: dict) -> tuple[int, dict]:
    name, why = _profile_name(body)
    if why:
        return _refuse(why, 422)
    seed = body.get("seed")
    if seed is not None and (type(seed) is not int or not 0 <= seed < 2**31):
        return _refuse("the seed is a whole number", 422)
    samples = body.get("samples", "decided")
    only = body.get("only")
    if only is not None and (not isinstance(only, str) or not only or len(only) > 200):
        return _refuse("only names one company key", 422)
    if _RUNNING.locked():
        return _refuse("a Try it is already running; wait for it to finish", 409)
    try:
        policy, cfg = _config(site)
    except (PolicyError, ConfigError) as e:
        return _refuse(f"the config cannot be read: {str(e)[:200]}", 503)
    conn = _ro(site)
    try:
        prep = prepare(site.home, cfg, conn, name, body.get("block"), slot_name=body.get("slot"), seed=seed,
                       samples=samples if isinstance(samples, str) else "", only=only, compare=body.get("compare", True) is not False)
    except TryError as e:
        return _refuse(str(e), e.status)
    except ProfileError as e:
        return _refuse(str(e)[:300], 422)
    finally:
        if conn is not None:
            conn.close()
    companies = [s.name for s in prep.subjects]
    acc = sum(1 for v in prep.decided.values() if v == "accepted")
    dis = sum(1 for v in prep.decided.values() if v == "dismissed")
    info = {"companies": companies, "model": prep.slot.model, "slot": prep.slot.name, "of": prep.total,
            "subjects": [{"key": s.key, "company": s.name, "decided": prep.decided.get(s.key)} for s in prep.subjects],
            "compare": prep.compare, "samples": prep.samples, "stored": len(prep.stored),
            "positive": prep.profile.qualify.positive if prep.profile.qualify else None,
            "saved_positive": prep.saved.positive if prep.saved else None}
    if not _confirmed(body):
        n = len(companies)
        which = (f"{acc + dis} you decided ({acc} accepted, {dis} dismissed)" + (f" and {n - acc - dis} others" if n > acc + dis else "")
                 if prep.samples == "decided" and only is None else f"{n} of the {prep.total} companies with evidence")
        asks = ("Asks the saved question too, beside the edit, except where its answer for the same evidence is already "
                f"stored ({len(prep.stored)} of {n}). " if prep.compare else "")
        return _ok(f"Try this question on {n} compan{'y' if n == 1 else 'ies'}?", [
            f"Model {prep.slot.model} on this machine (llm.local); {which}, the same ones each time.",
            f"{asks}At most two calls per company and question; the whole try stops after {TIMEOUT_S:.0f} s.",
            "Nothing is saved: no answer goes into the database, and profiles.yaml is untouched. Each call adds its usual "
            "text-free line to logs/llm.jsonl."], written=False, **info)
    ticket = _issue(prep, site.now())
    return _ok("Trying it", ["Answers stream in one company at a time."], written=False, ticket=ticket,
               stream=f"/api/tryit/stream?ticket={ticket}", **info)


def tryit_stream(site: Site, request) -> tuple[int, dict] | None:
    if (bad := _guard_get(request)) is not None:
        return bad
    ticket = (parse_qs(urlsplit(request.path).query).get("ticket") or [""])[0]
    prep = _redeem(ticket, site.now()) if ticket else None
    if prep is None:
        return 404, {"error": "this try has expired or was used; press Try it again"}
    if not _RUNNING.acquire(blocking=False):
        return 409, {"error": "a Try it is already running; wait for it to finish"}
    try:
        policy, cfg = _config(site)
        if not request.begin_stream(NDJSON):
            return None

        def emit(line: dict) -> None:
            request.wfile.write(json_bytes(line) + b"\n")
            request.wfile.flush()

        async def go() -> None:
            try:
                await asyncio.wait_for(run(site.home, policy, cfg, prep, emit, now=site.now, transport=TRANSPORT), TIMEOUT_S)
            except TimeoutError:
                emit({"kind": "error", "code": "timeout", "message": f"the try took longer than {TIMEOUT_S:.0f} s and was stopped"})
            except TryError as e:
                emit({"kind": "error", "code": "refused", "message": str(e)[:300]})

        try:
            asyncio.run(go())
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page went away; the try stops with it
        return None
    finally:
        _RUNNING.release()


def _locked(route):
    def go(site: Site, body: dict) -> tuple[int, dict]:
        with WRITE_LOCK:
            return route(site, body)
    return go


POST_ROUTES.update({"/api/qualify/preview": qualify_preview_route, "/api/qualify": _locked(qualify_route),
                    "/api/qualify/undo": _locked(qualify_undo_route), "/api/tryit": tryit_route})
GET_ROUTES.update({"/api/qualify": qualify_get, "/api/tryit/stream": tryit_stream})
# The Prompts page: its script joins web.py's fixed static files (read when a Site starts, after this module is imported).
STATIC.setdefault("/static/prompts.js", ("prompts.js", JS))

__all__ = ["SAMPLE", "TIMEOUT_S", "Prepared", "TryError", "prepare", "run", "sample"]
