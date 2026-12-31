# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""OpenAI-compatible chat client for the analysers.

Two slots, and the difference matters for person data:

* ``local``: a model on this machine. The only slot that counts as local, so the only one that may see person data.
  On first use the client asks its ``/models`` list and refuses the slot if the answer comes from a router
  (``owned_by: trioditis``): a router on 127.0.0.1 may still forward to a cloud model. While ``/models`` gets no
  answer, nothing is sent. Each model name is checked too, because Ollama answers for its cloud models on this machine
  and sends the text to its own servers: a name it reads as a cloud model (tag ``cloud`` or ending ``-cloud``) is
  refused, and so is a model whose ``/api/show`` names a ``remote_host`` or ``remote_model`` (a cloud model copied to
  another name). A server with no ``/api/show`` (404, 405, 501) is taken at its word; any other unclear answer sends
  nothing. A server that passes text on and says so in neither way can't be recognised.
* ``router``: an OpenAI-compatible gateway such as Trioditis. Always counts as remote, even on 127.0.0.1.
  (The older ``cloud`` slot is remote too.)

Every call goes: ``policy.allow_llm`` -> one concurrency limit per slot -> for each try: daily caps (spend so far
plus this try's estimate), the estimate into the budget ledger, POST ``/chat/completions`` without redirects or
proxy variables, the real cost in place of the estimate -> one line in ``logs/llm.jsonl``. The log never holds
prompt or completion text.

A cap is a promise, so a try that may have cost money counts, whether or not its answer was of use. Where the real
cost is not known (no usable token counts, a timeout, a server error, a stopped program) the estimate stays in the
ledger, marked ``estimated``. A try that never left this machine or was refused (3xx, 4xx, 503) costs nothing.

``embed`` goes to the ``local`` slot only, whatever the text holds: POST ``/embeddings`` with
``llm.local.embed_model``, the same router check, retries and log, and its tokens into ``llm_tokens_local``.

Retries: a 429 with ``Retry-After`` up to 60 s waits and tries again; a 429 that says the budget is spent stops.
Server errors and dropped connections back off (1, 2, 4 s) for 4 tries in all. 400/401/402/403/404/422 and redirects stop.
"""
from __future__ import annotations

import asyncio
import dataclasses
import email.utils
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .config import amount, same_address
from .db import ledger_add, ledger_estimated, ledger_sum, write_lock
from .logs import JsonlLog

MAX_TRIES = 4
MAX_RETRY_AFTER_S = 60.0
BYTES_PER_TOKEN = 4  # rough: UTF-8 bytes, so that Cyrillic or Chinese is not taken for as few tokens as English
REMOTE_SLOTS = ("router", "cloud")
SLOTS = ("local",) + REMOTE_SLOTS
FATAL_STATUSES = {400, 401, 402, 403, 404, 413, 415, 422}
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError, httpx.UnsupportedProtocol)
UNBILLED_5XX = {501, 503, 529}  # the server says it did not do the work; any other 5xx may hide work a provider bills
MAX_COUNT = 10**9  # tokens in one call; a larger count is no count


class LLMError(Exception):
    """A call that did not produce a reply. ``fatal`` means the whole run should stop, not just this item."""

    def __init__(self, code: str, message: str, *, fatal: bool = False, status: int | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.fatal, self.status = code, message, fatal, status


class Refused(LLMError):
    def __init__(self, code: str, message: str, *, fatal: bool = False):
        super().__init__(code, message, fatal=fatal)


class BudgetSpent(LLMError):
    def __init__(self, message: str):
        super().__init__("budget_spent", message, fatal=True)


def cloud_name(model: str) -> bool:
    """Whether Ollama reads this name as one of its cloud models: a tag ``cloud``, or one that ends ``-cloud``."""
    _, colon, tag = model.strip().rpartition(":")
    tag = tag.strip().lower()
    return bool(colon) and "/" not in tag and (tag == "cloud" or tag.endswith("-cloud"))


@dataclass
class Slot:
    name: str
    base_url: str
    model: str
    local: bool
    api_key_env: str | None = None
    timeout_s: float = 60.0
    concurrency: int = 1
    price_in: float = 0.0   # USD per million input tokens
    price_out: float = 0.0  # USD per million output tokens
    params: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Estimate:
    """What one try may cost, from four bytes of text per token and the longest reply allowed."""
    usd: float
    tokens_in: int
    tokens_out: int


@dataclass
class Spend:
    """What calls cost, lost tries included. ``parent`` gets the same amounts (a subject's spend is part of its run's)."""
    usd: float = 0.0
    usd_estimated: float = 0.0  # the part of usd that is this program's estimate, because the real cost is not known
    tokens_in: int = 0          # as the server reported them; tokens that were only estimated are not in here
    tokens_out: int = 0
    held: float = 0.0           # estimates of tries that are out now
    sent: int = 0               # tries that went out
    on_out: Callable[[], None] | None = None  # called when a try is about to go out, its estimate already held
    cap: float | None = None    # no try starts that could take usd past this
    parent: Spend | None = None

    def add(self, usd: float, tokens_in: int = 0, tokens_out: int = 0, *, estimated: bool = False, held: float = 0.0) -> None:
        s: Spend | None = self
        while s is not None:
            s.usd += usd
            s.usd_estimated += usd if estimated else 0.0
            s.tokens_in += tokens_in
            s.tokens_out += tokens_out
            s.held += held
            s = s.parent

    def went_out(self) -> None:
        s: Spend | None = self
        while s is not None:
            s.sent += 1
            if s.on_out:
                s.on_out()
            s = s.parent

    def check(self, estimate: float) -> None:
        s: Spend | None = self
        while s is not None:
            if s.cap is not None and s.usd + s.held + estimate > s.cap + 1e-9:  # 1e-9: sums of floats, not money
                raise LLMError("max_usd", f"spent up to ${s.usd + s.held:.4f} + this call up to ${estimate:.4f} > cap ${s.cap:.4f}",
                               fatal=True)
            s = s.parent


@dataclass
class Reply:
    text: str
    model: str            # what the server says answered (router header first, then the JSON body)
    input_tokens: int     # as reported; 0 when the server gave no usable count
    output_tokens: int
    usd: float            # the whole call, lost tries included
    latency_ms: int
    attempts: int
    usd_estimated: float = 0.0  # the part of usd that is an estimate


def _price(spec: Any) -> tuple[float, float]:
    spec = spec if isinstance(spec, dict) else {}
    price_in, price_out = (amount(spec.get(k, 0) or 0) for k in ("input", "output"))
    if price_in is None or price_out is None:
        raise LLMError("no_price", "price_usd_per_mtok needs input and output as plain numbers of 0 or more", fatal=True)
    return price_in, price_out


def slot_from_config(cfg, name: str, model: str | None = None) -> Slot:
    """Build a slot from ``llm.<name>``. ``model`` picks an entry from ``llm.router.models`` (or overrides the slot model)."""
    if name not in SLOTS:
        raise LLMError("unknown_slot", f"no LLM slot {name!r}; use one of {', '.join(SLOTS)}", fatal=True)
    raw = cfg.get("llm", name, default={}) or {}
    if name != "local" and not raw.get("enabled"):
        raise LLMError("slot_disabled", f"llm.{name}.enabled is false", fatal=True)
    chosen = model or raw.get("model") or ""
    models = raw.get("models") or {}
    if not chosen:
        raise LLMError("no_model", f"llm.{name}: no model given", fatal=True)
    if chosen == "auto" or chosen.startswith("route/"):
        raise LLMError("implicit_model", "name an explicit model; 'auto' and routes hide which model answered", fatal=True)
    if name == "local":
        price_in = price_out = 0.0
        params = dict(raw.get("params") or {})
    elif chosen in models:
        price_in, price_out = _price((models[chosen] or {}).get("price_usd_per_mtok"))
        params = dict((models[chosen] or {}).get("params") or {})
    elif raw.get("price_usd_per_mtok") and chosen == raw.get("model"):
        price_in, price_out = _price(raw.get("price_usd_per_mtok"))
        params = dict(raw.get("params") or {})
    else:
        # No price means no budget check, so a remote model without one is refused rather than run blind.
        raise LLMError("no_price", f"llm.{name}: model {chosen!r} has no price_usd_per_mtok", fatal=True)
    return Slot(name=name, base_url=str(raw.get("base_url", "")).rstrip("/"), model=chosen, local=(name == "local"),
                api_key_env=raw.get("api_key_env"), timeout_s=float(raw.get("timeout_s", 60) or 60),
                concurrency=max(1, int(raw.get("concurrency", 1 if name == "local" else 4) or 1)),
                price_in=price_in, price_out=price_out, params=params)


def reply_limit(slot: Slot, max_tokens: int) -> int:
    """The longest reply a call allows, in tokens: the model's ``params`` go over what the caller asked for. A paid model
    whose params set no real limit is refused, because no estimate would hold."""
    limits = [slot.params[k] for k in ("max_tokens", "max_completion_tokens") if k in slot.params]
    if "max_tokens" not in slot.params:
        limits.append(max_tokens)
    elif len(limits) == 2 and limits[0] is None:  # an empty max_tokens leaves the limit to the other one
        limits = limits[1:]
    good = [n for n in limits if isinstance(n, int) and not isinstance(n, bool) and n >= 1]
    if len(good) < len(limits) and not slot.local:
        raise LLMError("bad_params", f"llm.{slot.name}: params.max_tokens or max_completion_tokens of model {slot.model!r} "
                       "sets no limit: give a whole number of 1 or more", fatal=True)
    return max(good, default=max_tokens)


def text_bytes(messages: list[dict]) -> int:
    return sum(len(str(m.get("content", "")).encode("utf-8", "replace")) for m in messages)


def estimate_usd(slot: Slot, messages: list[dict], max_tokens: int) -> float:
    max_tokens = reply_limit(slot, max_tokens)
    return (text_bytes(messages) / BYTES_PER_TOKEN) * slot.price_in / 1e6 + max_tokens * slot.price_out / 1e6


def _count(value: Any) -> int | None:
    """A token count as a server reported it, or None for anything that can't be one."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        n = float(value)
    except (ValueError, OverflowError):
        return None
    return int(n) if 0 <= n <= MAX_COUNT else None  # false for NaN too


def _retry_after(value: str | None, now: float) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return None
    return max(0.0, when - now)


def _other_model(slot: Slot, resp: httpx.Response) -> str | None:
    """The model a Trioditis router says it used, when that is not the one we asked for."""
    used = resp.headers.get("X-Trioditis-Model")
    return used if used is not None and used != slot.model else None


def _has_text(data: Any) -> bool:
    try:
        return bool(data["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError):
        return False


def _cost(call: Spend) -> dict:
    """The money fields of a log line, only where there is something to say."""
    return ({"usd": round(call.usd, 6)} if call.usd else {}) | (
        {"usd_estimated": round(call.usd_estimated, 6)} if call.usd_estimated else {})


def _without_key(text: str, key: str | None) -> str:
    """A server's text without the API key it was sent: some repeat it in what they answer."""
    return text.replace(key, "[key]") if key else text


def _error_message(resp: httpx.Response, key: str | None) -> str:
    """The server's own words, for the terminal: without the key, and without line breaks or terminal codes."""
    try:
        err = resp.json().get("error")
        msg = err.get("message") if isinstance(err, dict) else err
    except (ValueError, AttributeError):
        return ""
    text = _without_key(str(msg or ""), key)[:200]  # the key first: a cut could leave half of it
    return "".join(c if c.isprintable() else " " for c in text)


class _Hold:
    """One try's estimate, in the ledger from before the request goes out until its real cost takes its place. A program
    that is killed in between leaves the estimate, which is the right record: the call may have cost that much. It
    leaves the daily caps after 24 hours like any other row."""

    def __init__(self, conn, est: Estimate, call: Spend, ref: str, ts: float, ended: Callable[[], None]):
        self.conn, self.est, self.call, self.ended = conn, est, call, ended
        self.usd_row = ledger_add(conn, "llm_usd", est.usd, ref, ts, estimated=True)
        self.tokens_row = ledger_add(conn, "llm_tokens", est.tokens_in + est.tokens_out, ref, ts, estimated=True)
        call.add(0.0, held=est.usd)

    def keep(self) -> None:
        """The real cost will never be known: the estimate counts."""
        self.call.add(self.est.usd, estimated=True, held=-self.est.usd)
        self.end()

    def release(self) -> None:
        """The try cost nothing."""
        try:
            self.conn.execute("DELETE FROM budget_ledger WHERE id IN (?,?)", (self.usd_row, self.tokens_row))
            self.call.add(0.0, held=-self.est.usd)
        finally:
            self.end()

    def end(self) -> None:
        """Tell the calls that wait for room, once, however the try ended: one that is never told would wait for ever."""
        ended, self.ended = self.ended, lambda: None
        ended()

    def settle(self, usd: float, tokens: int, *, usd_estimated: bool, tokens_estimated: bool) -> None:
        sql = "UPDATE budget_ledger SET amount=?, estimated=? WHERE id=?"
        self.conn.execute(sql, (usd, int(usd_estimated), self.usd_row))
        self.conn.execute(sql, (tokens, int(tokens_estimated), self.tokens_row))
        self.call.add(usd, estimated=usd_estimated, held=-self.est.usd)


class LLMClient:
    def __init__(self, conn, policy, cfg, home: Path, *, transport: httpx.AsyncBaseTransport | None = None,
                 now: Callable[[], float] = time.time, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                 env: dict | None = None):
        import os
        self.conn, self.policy, self.cfg = conn, policy, cfg
        self.now, self.sleep = now, sleep
        self.home = Path(home)
        self.env = env if env is not None else os.environ
        self.log = JsonlLog(Path(home) / "logs" / "llm.jsonl")
        self._client = httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False, verify=True,
                                         headers={"User-Agent": cfg.user_agent})
        self._limits: dict[str, asyncio.Semaphore] = {}
        self._out = 0                     # tries of this client that are out now, with their estimates set aside
        self._freed = asyncio.Event()     # set, and replaced, when one of them ends
        self._local_checked: bool | None = None
        self._local_models: set[str] = set()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> LLMClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    # -- guards -----------------------------------------------------------------------------------
    def spent_today(self) -> tuple[float, float]:
        since = self.now() - 86400
        return ledger_sum(self.conn, "llm_usd", since), ledger_sum(self.conn, "llm_tokens", since)

    def _check_caps(self, estimate: float, est_tokens: int) -> None:
        usd, tokens = self.spent_today()
        guess = ledger_estimated(self.conn, "llm_usd", self.now() - 86400)
        why = (f" (${guess:.4f} of that is an estimate, for calls that are out or whose real cost is not known; "
               "each counts for 24 hours)") if guess else ""
        cap_usd = float(self.cfg.get("llm", "caps", "daily_usd", default=0) or 0)
        cap_tokens = float(self.cfg.get("llm", "caps", "daily_tokens", default=0) or 0)
        if usd + estimate > cap_usd:
            raise BudgetSpent(f"daily LLM budget: spent ${usd:.4f}{why} + this call up to ${estimate:.4f} > cap ${cap_usd:.2f}")
        if cap_tokens and tokens + est_tokens > cap_tokens:
            raise BudgetSpent(f"daily LLM tokens: {tokens:.0f} + up to {est_tokens} > cap {cap_tokens:.0f}")

    def _hold(self, slot: Slot, est: Estimate | None, call: Spend, ref: str | None) -> _Hold | None:
        """Check every cap for one more try and book its estimate. None for a local model: it costs time, not money, and
        its tokens are recorded separately (llm_tokens_local)."""
        if est is None:
            return None
        call.check(est.usd)
        with write_lock(self.conn):  # check and booking in one step, or another program could spend the same room in between
            self._check_caps(est.usd, est.tokens_in + est.tokens_out)
            hold = _Hold(self.conn, est, call, ref or f"llm:{slot.name}:{slot.model}", self.now(), self._ended)
        self._out += 1
        return hold

    def _ended(self) -> None:
        self._out -= 1
        self._freed.set()
        self._freed = asyncio.Event()

    async def _room(self, slot: Slot, est: Estimate | None, call: Spend, ref: str | None) -> _Hold | None:
        """``_hold``, waiting while this client's own tries are out: most give back nearly all they set aside. Refused only
        when the try doesn't fit with none of them out."""
        while True:
            try:
                return self._hold(slot, est, call, ref)
            except LLMError:
                if not self._out:
                    raise
            await self._freed.wait()

    async def verify_local(self, model: Any) -> None:
        """Refuse a 'local' endpoint that would send the text on: a router (checked once per client), or a ``model`` that
        runs on another computer (checked once per name). Only an answer counts: while
        ``/models`` gets none (no connection, a timeout, 429 or a server error) nothing is sent, because a router that is
        still starting can't be told from a local model and would take the texts a moment later. The same holds for one that
        refuses the list (401, 403)."""
        remote = Refused("local_is_remote", f"llm.local's model {model!r} runs on another computer (an Ollama cloud model), "
                         "so it is not local; nothing was sent", fatal=True)
        if not isinstance(model, str) or cloud_name(model):
            raise remote
        if model in self._local_models:
            return
        slot = slot_from_config(self.cfg, "local")
        router_url = str(self.cfg.get("llm", "router", "base_url", default="") or "").rstrip("/")
        if router_url and same_address(router_url, slot.base_url):
            raise Refused("local_is_router", "llm.local.base_url is the router's address")
        key = self._key(slot)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if not self._local_checked:
            await self._refuse_a_router(slot, headers)
        resp = await self._ask_local(slot, "POST", f"{slot.base_url.removesuffix('/v1')}/api/show",
                                     headers, {"model": model}, "/api/show")
        if resp.status_code not in (404, 405, 501):  # those: no such page, or no such model, which Ollama then won't run
            try:
                shown = resp.json() if resp.status_code == 200 else None
            except ValueError:
                shown = None
            if not isinstance(shown, dict):
                self._log(slot, None, None, status=resp.status_code, error="local_unclear")
                raise LLMError("local_unclear", f"llm.local's /api/show gave no clear answer (HTTP {resp.status_code}), so "
                               "the model is not known to run here; nothing was sent", fatal=True)
            if shown.get("remote_host") or shown.get("remote_model"):
                raise remote
        self._local_models.add(model)

    async def _ask_local(self, slot: Slot, method: str, url: str, headers: dict, body: dict | None,
                         what: str) -> httpx.Response:
        """One question to the local server about itself, asked again while it gets no answer."""
        for attempt in range(1, MAX_TRIES + 1):
            try:
                resp = await self._client.request(method, url, headers=headers, json=body, timeout=10.0)
            except httpx.TransportError as e:
                code = "timeout" if isinstance(e, httpx.TimeoutException) else "transport"
            except httpx.HTTPError:
                code = "transport"
            else:
                if resp.status_code != 429 and (resp.status_code < 500 or resp.status_code == 501):  # 501: it has no such page
                    return resp
                code = f"http_{resp.status_code}"
            await self._backoff(attempt)
        self._log(slot, None, None, attempts=MAX_TRIES, error=code)
        raise LLMError(code, f"llm.local's {what} got no answer, so it is not known to be "
                       f"{'no router' if what == '/models' else 'a model on this machine'}; nothing was sent")

    async def _refuse_a_router(self, slot: Slot, headers: dict) -> None:
        resp = await self._ask_local(slot, "GET", f"{slot.base_url}/models", headers, None, "/models")
        if resp.status_code in (401, 403):
            self._log(slot, None, None, status=resp.status_code, error=f"http_{resp.status_code}")
            raise LLMError(f"http_{resp.status_code}", "llm.local's /models refused the request, so it is not known to be no "
                           "router; nothing was sent (a server with a key needs llm.local.api_key_env)", fatal=True)
        try:
            owners = {str(m.get("owned_by", "")).lower() for m in resp.json().get("data", [])} if resp.status_code == 200 else set()
        except (ValueError, AttributeError, TypeError):
            owners = set()  # it answered, only not with a list
        if "trioditis" in owners:
            raise Refused("local_is_router", "llm.local answers as a Trioditis router; person data must not go there")
        self._local_checked = True

    # -- the call ---------------------------------------------------------------------------------
    async def chat(self, slot_name: str, messages: list[dict], *, model: str | None = None, person_data: bool = False,
                   max_tokens: int = 2000, response_format: dict | None = None, session_id: str | None = None,
                   ref: str | None = None, spend: Spend | None = None) -> Reply:
        """One reply. What the call costs goes into ``spend`` too, also when it raises."""
        slot = slot_from_config(self.cfg, slot_name, model)
        refusal = self.policy.allow_llm(person_data=person_data, local=slot.local)
        if refusal:
            self._log(slot, ref, session_id, error=f"refused:{refusal.code}")
            raise Refused(refusal.code, refusal.reason)
        if slot.local:
            await self.verify_local(slot.params.get("model", slot.model))
        est = None if slot.local else Estimate(
            estimate_usd(slot, messages, max_tokens),
            text_bytes(messages) // BYTES_PER_TOKEN, reply_limit(slot, max_tokens))

        body: dict[str, Any] = {"model": slot.model, "messages": messages, "max_tokens": max_tokens, **slot.params}
        if response_format:
            body["response_format"] = response_format
        headers = {"Content-Type": "application/json"}
        key = self._key(slot)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if session_id:
            headers["X-Session-Id"] = session_id

        limit = self._limits.setdefault(slot.name, asyncio.Semaphore(slot.concurrency))
        async with limit:
            return await self._send(slot, body, headers, ref, session_id, est=est, spend=spend)

    def _key(self, slot: Slot) -> str | None:
        return (self.env.get(slot.api_key_env) or None) if slot.api_key_env else None

    def without_key(self, slot: Slot, text: str) -> str:
        """Words out of an answer, to show or store. ``Reply.text`` is as the server sent it, because a key replaced there
        could change the answer's own field names. A key under 8 characters is a stand-in like "none": an ordinary word."""
        key = self._key(slot)
        return _without_key(text, key) if key and len(key) >= 8 else text

    async def embed(self, texts: list[str], *, ref: str | None = None) -> list[list[float]]:
        """One vector per text, in the texts' order, from ``llm.local.embed_model``. Local only, so any text may go."""
        local = slot_from_config(self.cfg, "local")
        model = str(self.cfg.get("llm", "local", "embed_model", default="") or "")
        if not model:
            raise LLMError("no_model", "llm.local.embed_model is empty", fatal=True)
        slot = dataclasses.replace(local, model=model)
        refusal = self.policy.allow_llm(person_data=True, local=True)
        if refusal:
            self._log(slot, ref, None, error=f"refused:{refusal.code}")
            raise Refused(refusal.code, refusal.reason)
        await self.verify_local(model)
        limit = self._limits.setdefault(slot.name, asyncio.Semaphore(slot.concurrency))
        async with limit:
            return await self._send(slot, {"model": model, "input": list(texts)}, {"Content-Type": "application/json"}, ref,
                                    None, path="/embeddings", accept=lambda *a: self._accept_embed(len(texts), *a))

    async def _send(self, slot: Slot, body: dict, headers: dict, ref: str | None, session_id: str | None, *,
                    path: str = "/chat/completions", accept: Callable[..., Any] | None = None, est: Estimate | None = None,
                    spend: Spend | None = None) -> Any:
        url = f"{slot.base_url}{path}"
        started = self.now()
        last: LLMError | None = None
        call = Spend(parent=spend)
        for attempt in range(1, MAX_TRIES + 1):
            asked = self.now()
            try:
                hold = await self._room(slot, est, call, ref)
                started += self.now() - asked  # the wait for other calls says nothing about how fast the model answers
            except LLMError as e:
                if last is None:
                    self._log(slot, ref, session_id, attempts=attempt - 1, error=e.code, **_cost(call))
                    raise
                # The cap has no room for a retry. Why one is needed is the news, so that is what the error names.
                self._log(slot, ref, session_id, attempts=attempt - 1, error=last.code, stopped_by=e.code, **_cost(call))
                raise LLMError(last.code, f"the last try failed with {last.code} ({last.message}), and there is no room for another: "
                               f"{e.message}", fatal=True, status=last.status) from e
            try:
                call.went_out()
                resp = await self._client.post(url, json=body, headers=headers, timeout=slot.timeout_s)
            except httpx.TransportError as e:
                last = LLMError("timeout" if isinstance(e, httpx.TimeoutException) else "transport", type(e).__name__)
                if hold:
                    hold.release() if isinstance(e, NOT_SENT) else hold.keep()
                await self._backoff(attempt)
                continue
            except httpx.DecodingError as e:  # an answer came and can't be unpacked: another try would pay again
                if hold:
                    hold.keep()
                self._log(slot, ref, session_id, attempts=attempt, error="bad_response", **_cost(call))
                raise LLMError("bad_response", f"the answer could not be unpacked ({type(e).__name__})") from e
            except BaseException as e:  # Ctrl-C and the like: the request is out, so it may cost money
                if hold:
                    hold.keep()
                self._log(slot, ref, session_id, attempts=attempt, error=f"interrupted:{type(e).__name__}", **_cost(call))
                raise
            status = resp.status_code
            if status == 200:
                if accept is not None:
                    return accept(slot, resp, started, attempt, ref, session_id)
                try:  # before anything can reject the answer: it is paid for either way
                    self._settle(slot, resp, hold, call, ref)
                finally:
                    if hold:
                        hold.end()
                return self._accept(slot, resp, started, attempt, ref, session_id, call)
            if hold:
                hold.release() if 300 <= status < 500 or status in UNBILLED_5XX else hold.keep()
            msg = _error_message(resp, self._key(slot))
            if status == 429:
                if "budget" in msg.lower():
                    self._log(slot, ref, session_id, status=status, attempts=attempt, error="budget_spent", **_cost(call))
                    raise BudgetSpent(f"router says: {msg}")
                wait = _retry_after(resp.headers.get("Retry-After"), self.now())
                if wait is not None and wait > MAX_RETRY_AFTER_S:
                    self._log(slot, ref, session_id, status=status, attempts=attempt, error="rate_limited_long", **_cost(call))
                    raise LLMError("rate_limited", f"Retry-After {wait:.0f}s is over {MAX_RETRY_AFTER_S:.0f}s", fatal=True, status=status)
                last = LLMError("rate_limited", msg or "429", status=status)
                if attempt < MAX_TRIES:
                    await self.sleep(wait if wait is not None else 2 ** (attempt - 1))
                continue
            if 300 <= status < 400 or status in FATAL_STATUSES:
                self._log(slot, ref, session_id, status=status, attempts=attempt, error=f"http_{status}", **_cost(call))
                raise LLMError(f"http_{status}", msg or "request refused", fatal=True, status=status)
            last = LLMError(f"http_{status}", msg or "server error", status=status)
            await self._backoff(attempt)
        self._log(slot, ref, session_id, attempts=MAX_TRIES, error=last.code if last else "failed", **_cost(call))
        raise last or LLMError("failed", "no reply")

    async def _backoff(self, attempt: int) -> None:
        if attempt < MAX_TRIES:
            await self.sleep(2 ** (attempt - 1))

    def _settle(self, slot: Slot, resp: httpx.Response, hold: _Hold | None, call: Spend, ref: str | None) -> None:
        """Book what an answer cost, whatever it says. A count that is missing or can't be right gives way to the estimate."""
        try:
            data = resp.json()
        except ValueError:
            data = None
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        tin, tout = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
        if hold is None:
            ledger_add(self.conn, "llm_tokens_local", (tin or 0) + (tout or 0), ref or f"llm:{slot.name}:{slot.model}")
            call.add(0.0, tin or 0, tout or 0)
            return
        tin = tin or None  # every call has a prompt, so 0 is no count
        if tout == 0 and (tin is None or _has_text(data)):
            tout = None
        counted = tin is not None and tout is not None
        n_in = tin if tin is not None else hold.est.tokens_in
        n_out = tout if tout is not None else hold.est.tokens_out
        other = _other_model(slot, resp)
        priced: Slot | None = slot
        if other is not None:
            try:
                priced = slot_from_config(self.cfg, slot.name, other)
            except LLMError:
                priced = None  # a model without a price here: at least what the one we asked for would have cost
        rate = priced or slot
        usd = n_in * rate.price_in / 1e6 + n_out * rate.price_out / 1e6
        if priced is None or (tin is None and tout is None):
            usd = max(usd, hold.est.usd)
        hold.settle(usd, n_in + n_out, usd_estimated=priced is None or not counted, tokens_estimated=not counted)
        if other is None:  # another model's tokens are not this one's
            call.add(0.0, tin or 0, tout or 0)

    def _accept(self, slot: Slot, resp: httpx.Response, started: float, attempt: int, ref: str | None,
                session_id: str | None, call: Spend) -> Reply:
        try:
            data = resp.json()
            text = data["choices"][0]["message"]["content"] or ""
            if not isinstance(text, str):  # a list of parts, which this client never asks for
                raise TypeError("content is not text")
        except (ValueError, KeyError, IndexError, TypeError) as e:
            self._log(slot, ref, session_id, status=200, attempts=attempt, error="bad_response", **_cost(call))
            raise LLMError("bad_response", f"not an OpenAI chat completion ({type(e).__name__})") from e
        key = self._key(slot)
        header_model = _other_model(slot, resp)
        if header_model is not None:
            header_model = _without_key(header_model, key)
            # The router answered with a different model than we asked for (fallback): the result would be
            # attributed to the wrong model in the evaluation, so it is rejected.
            self._log(slot, ref, session_id, status=200, attempts=attempt, error="model_mismatch", model_reported=header_model,
                      **_cost(call))
            raise LLMError("model_mismatch", f"asked for {slot.model}, router used {header_model}")
        latency = int((self.now() - started) * 1000)
        reported = _without_key(resp.headers.get("X-Trioditis-Model") or str(data.get("model") or slot.model), key)
        self._log(slot, ref, session_id, status=200, attempts=attempt, latency_ms=latency, model_reported=reported,
                  **{"tokens_in": call.tokens_in, "tokens_out": call.tokens_out, "usd": 0.0, **_cost(call)})
        return Reply(text=text, model=reported, input_tokens=call.tokens_in, output_tokens=call.tokens_out, usd=call.usd,
                     latency_ms=latency, attempts=attempt, usd_estimated=call.usd_estimated)

    def _accept_embed(self, n: int, slot: Slot, resp: httpx.Response, started: float, attempt: int, ref: str | None,
                      session_id: str | None) -> list[list[float]]:
        try:
            data = resp.json()
            got = sorted(data["data"], key=lambda d: int(d["index"]))
            vecs = [[float(x) for x in d["embedding"]] for d in got]
            usage = data.get("usage")
            tin = (_count(usage.get("prompt_tokens")) if isinstance(usage, dict) else None) or 0
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as e:
            self._log(slot, ref, session_id, status=200, attempts=attempt, error="bad_response")
            raise LLMError("bad_response", f"not an OpenAI embeddings reply ({type(e).__name__})") from e
        if len(vecs) != n or [int(d["index"]) for d in got] != list(range(n)):
            self._log(slot, ref, session_id, status=200, attempts=attempt, error="bad_response")
            raise LLMError("bad_response", f"asked for {n} vectors, got {len(vecs)}")
        ledger_add(self.conn, "llm_tokens_local", tin, ref or f"embed:{slot.model}")
        self._log(slot, ref, session_id, status=200, attempts=attempt, tokens_in=tin, texts=n,
                  latency_ms=int((self.now() - started) * 1000))
        return vecs

    def _log(self, slot: Slot, ref: str | None, session_id: str | None, **fields: Any) -> None:
        # Never the prompt, never the completion: only what is needed to audit cost and failures.
        self.log.write({"slot": slot.name, "model": slot.model, "local": slot.local, "ref": ref, "session": session_id, **fields})
