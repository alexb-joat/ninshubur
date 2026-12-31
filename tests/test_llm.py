# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""LLM client: person data never reaches a remote slot, budgets stop runs, retries follow the rules, logs hold no text.
Every test runs on a mock transport; nothing here needs a model or Trioditis."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
import yaml

from ninshubur.config import ConfigError, load_config
from ninshubur.db import connect, db_path, ledger_add, ledger_sum
from ninshubur.llm import BudgetSpent, Estimate, LLMClient, LLMError, Refused, Spend, slot_from_config
from ninshubur.policy import Policy
from tests.conftest import NOW

LOCAL = "http://127.0.0.1:11434/v1"
ROUTER = "http://127.0.0.1:8787/v1"
PROMPT = "Company evidence: ACME is hiring a RevOps engineer."
HAIKU = {"price_usd_per_mtok": {"input": 1.0, "output": 5.0}}


class Clock:
    def __init__(self) -> None:
        self.t = NOW
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def write_cfg(home: Path, **llm) -> None:
    base = {"router": {"enabled": True, "base_url": ROUTER, "models": {"haiku": HAIKU}},
            "caps": {"daily_usd": 1.0, "daily_tokens": 1_000_000}}
    for k, v in llm.items():
        base[k] = {**base.get(k, {}), **v} if isinstance(v, dict) else v
    (home / "config.yaml").write_text(yaml.safe_dump({"llm": base}), encoding="utf-8")


def ok(model: str | None = "haiku", tin: int = 1000, tout: int = 200, text: str = '{"qualified": true}') -> httpx.Response:
    headers = {"X-Trioditis-Model": model} if model else {}
    return httpx.Response(200, headers=headers, json={"model": "upstream-id", "choices": [{"message": {"content": text}}],
                                                      "usage": {"prompt_tokens": tin, "completion_tokens": tout}})


class Server:
    """Answers each request from a list of responses (or callables) in order, recording what it was sent."""

    def __init__(self, *answers, models_owner: str = "library", show=None):
        self.show = show  # what /api/show answers; None: a server that has no such page
        self.shown: list[str] = []
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []
        self.models_owner = models_owner

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen", "owned_by": self.models_owner}]})
        if request.url.path.endswith("/api/show"):
            self.shown.append(json.loads(request.content)["model"])
            if isinstance(self.show, Exception):
                raise self.show
            return self.show or httpx.Response(404, text="404 page not found")
        self.requests.append(request)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return await a(request) if inspect.iscoroutinefunction(a) else (a(request) if callable(a) else a)


def make(home: Path, server: Server, clock: Clock | None = None, env: dict | None = None):
    clock = clock or Clock()
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = connect(home)
    client = LLMClient(conn, policy, cfg, home, transport=httpx.MockTransport(server), now=clock.now, sleep=clock.sleep,
                       env=env or {})
    return client, conn, clock


def run(coro):
    return asyncio.run(coro)


async def call(client, slot="router", **kw):
    try:
        return await client.chat(slot, [{"role": "user", "content": PROMPT}], model=kw.pop("model", "haiku" if slot == "router" else None), **kw)
    finally:
        await client.aclose()


# -- person data ------------------------------------------------------------------------------------
def test_person_data_never_reaches_the_router(home):
    write_cfg(home)
    server = Server(ok())
    client, conn, _ = make(home, server)
    with pytest.raises(Refused) as e:
        run(call(client, person_data=True))
    assert e.value.code == "person_data_remote_llm"
    assert server.requests == []


def test_person_data_may_go_to_the_local_model(home):
    write_cfg(home)
    server = Server(ok(model=None))
    client, conn, _ = make(home, server)
    reply = run(call(client, slot="local", person_data=True))
    assert reply.usd == 0 and len(server.requests) == 1
    assert ledger_sum(conn, "llm_tokens_local", 0) == 1200 and ledger_sum(conn, "llm_tokens", 0) == 0


def test_a_local_slot_that_answers_as_trioditis_is_refused(home):
    write_cfg(home)
    server = Server(ok(model=None), models_owner="trioditis")
    client, conn, _ = make(home, server)
    with pytest.raises(Refused) as e:
        run(call(client, slot="local", person_data=True))
    assert e.value.code == "local_is_router" and server.requests == []


@pytest.mark.parametrize("models", [{"data": None}, {"data": 7}, {"data": [None]}, [], None])
def test_a_model_list_in_an_odd_shape_does_not_end_the_run(home, models):
    write_cfg(home)

    class Odd(Server):
        async def __call__(self, request):
            return httpx.Response(200, json=models) if request.url.path.endswith("/models") else await super().__call__(request)

    client, _, _ = make(home, Odd(ok(model=None)))
    assert run(call(client, slot="local")).text == '{"qualified": true}'


def test_config_refuses_a_local_address_equal_to_the_router(home):
    write_cfg(home, local={"base_url": ROUTER})
    with pytest.raises(ConfigError, match="router"):
        load_config(home, policy=Policy.load(home))


def test_config_refuses_a_router_without_priced_models(home):
    write_cfg(home, router={"models": {}})
    with pytest.raises(ConfigError, match="price"):
        load_config(home, policy=Policy.load(home))


def test_auto_and_unpriced_models_are_refused(home):
    write_cfg(home)
    cfg = load_config(home, policy=Policy.load(home))
    with pytest.raises(LLMError, match="explicit"):
        slot_from_config(cfg, "router", "auto")
    with pytest.raises(LLMError) as e:
        slot_from_config(cfg, "router", "sonnet")
    assert e.value.code == "no_price"


@pytest.mark.parametrize("llm, key", [
    ({"caps": {"daily_usd": float("nan")}}, "daily_usd"), ({"caps": {"daily_usd": float("inf")}}, "daily_usd"),
    ({"caps": {"daily_usd": -1}}, "daily_usd"), ({"caps": {"daily_usd": "lots"}}, "daily_usd"),
    ({"caps": {"daily_tokens": float("nan")}}, "daily_tokens"), ({"caps": {"daily_tokens": None}}, "daily_tokens"),
    ({"router": {"models": {"haiku": {"price_usd_per_mtok": {"input": float("nan"), "output": 5}}}}}, "price_usd_per_mtok"),
    ({"router": {"models": {"haiku": {"price_usd_per_mtok": {"input": 1, "output": float("inf")}}}}}, "price_usd_per_mtok"),
])
def test_config_refuses_a_cap_or_a_price_that_is_no_plain_number(home, llm, key):
    """Nothing is larger than NaN, so a cap of NaN is no cap at all."""
    write_cfg(home, **llm)
    with pytest.raises(ConfigError, match=key):
        load_config(home, policy=Policy.load(home))


@pytest.mark.parametrize("params, tokens", [({"max_tokens": 4000}, 4000), ({"max_completion_tokens": 4000}, 4000), ({"max_tokens": 50}, 50)])
def test_the_reply_length_a_model_is_given_in_params_counts_in_the_estimate(home, params, tokens):
    write_cfg(home, router={"models": {"haiku": {**HAIKU, "params": params}}})
    client, conn, _ = make(home, Server(answer()))
    run(call(client, max_tokens=300 if tokens > 300 else 50))
    assert booked(conn) == [(pytest.approx(estimate(tokens)), 1)]


@pytest.mark.parametrize("value", [None, 0, -5, "many", float("nan"), True])
def test_a_reply_length_that_sets_no_limit_is_refused_for_a_paid_model(home, value):
    write_cfg(home, router={"models": {"haiku": {**HAIKU, "params": {"max_tokens": value}}}})
    server = Server(ok())
    client, _, _ = make(home, server)
    with pytest.raises(LLMError, match="max_tokens") as e:
        run(call(client))
    assert e.value.fatal and server.requests == []


# -- budget -----------------------------------------------------------------------------------------
def test_spent_budget_stops_before_the_request(home):
    write_cfg(home)
    server = Server(ok())
    client, conn, clock = make(home, server)
    ledger_add(conn, "llm_usd", 0.999, "earlier", ts=clock.now() - 60)
    with pytest.raises(BudgetSpent):
        run(call(client))
    assert server.requests == []


def test_router_budget_429_stops_without_retrying(home):
    write_cfg(home)
    server = Server(httpx.Response(429, json={"error": {"message": "cloud budget exceeded: daily_usd; no local model"}}))
    client, conn, clock = make(home, server)
    with pytest.raises(BudgetSpent):
        run(call(client))
    assert len(server.requests) == 1 and clock.sleeps == []


def test_cost_goes_into_the_ledger(home):
    write_cfg(home)
    client, conn, _ = make(home, Server(ok(tin=1_000_000, tout=100_000)))
    reply = run(call(client, max_tokens=100))
    assert reply.usd == pytest.approx(1.0 + 0.5)
    assert ledger_sum(conn, "llm_usd", 0) == pytest.approx(1.5)
    assert ledger_sum(conn, "llm_tokens", 0) == 1_100_000


# -- retries ----------------------------------------------------------------------------------------
def test_retry_after_is_honoured(home):
    write_cfg(home)
    server = Server(httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"message": "slow down"}}), ok())
    client, conn, clock = make(home, server)
    reply = run(call(client))
    assert clock.sleeps == [7.0] and reply.attempts == 2


def test_retry_after_over_a_minute_stops_the_run(home):
    write_cfg(home)
    server = Server(httpx.Response(429, headers={"Retry-After": "600"}))
    client, conn, clock = make(home, server)
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert e.value.fatal and clock.sleeps == []


def test_server_errors_back_off_then_give_up_after_four_tries(home):
    write_cfg(home)
    server = Server(httpx.Response(502))
    client, conn, clock = make(home, server)
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert len(server.requests) == 4 and clock.sleeps == [1, 2, 4] and not e.value.fatal


def test_dropped_connection_is_retried(home):
    write_cfg(home)
    server = Server(httpx.ConnectError("reset"), ok())
    client, conn, clock = make(home, server)
    assert run(call(client)).attempts == 2


@pytest.mark.parametrize("status", [404, 422, 401, 302])
def test_client_errors_and_redirects_stop_at_once(home, status):
    write_cfg(home)
    server = Server(httpx.Response(status, headers={"Location": "https://elsewhere.example/"} if status == 302 else {}))
    client, conn, clock = make(home, server)
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert e.value.fatal and len(server.requests) == 1


def test_a_different_model_from_the_router_is_rejected_but_its_cost_counts(home):
    """This test used to want $0 in the ledger. Rejecting the answer is right; the router's provider bills it all the
    same, and with $0 booked a run could buy one wrong answer per company and never meet its cap. The other model has no
    price here, so the cost is at least the estimate, and marked as one."""
    write_cfg(home)
    client, conn, _ = make(home, Server(ok(model="sonnet")))
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert e.value.code == "model_mismatch" and booked(conn) == [(pytest.approx(estimate()), 1)]


def test_a_different_model_with_a_price_of_its_own_costs_that_price(home):
    write_cfg(home, router={"models": {"haiku": HAIKU, "sonnet": {"price_usd_per_mtok": {"input": 3.0, "output": 15.0}}}})
    client, conn, _ = make(home, Server(ok(model="sonnet", tin=1000, tout=200)))
    with pytest.raises(LLMError):
        run(call(client))
    assert booked(conn) == [(pytest.approx(0.003 + 0.003), 0)]


# -- what a call may have cost counts ---------------------------------------------------------------
def booked(conn, kind: str = "llm_usd") -> list[tuple[float, int]]:
    """The ledger rows of one kind: the amount, and whether it is marked as an estimate (0 where the mark does not exist)."""
    return [(r["amount"], dict(r).get("estimated", 0)) for r in conn.execute("SELECT * FROM budget_ledger WHERE kind=? ORDER BY id", (kind,))]


def estimate(max_tokens: int = 2000) -> float:
    return len(PROMPT) / 4 * 1.0 / 1e6 + max_tokens * 5.0 / 1e6


def answer(usage="absent", **over) -> httpx.Response:
    data = {"model": "upstream-id", "choices": [{"message": {"content": "{}"}}], **over}
    if usage != "absent":
        data["usage"] = usage
    return httpx.Response(200, content=json.dumps(data).encode())


@pytest.mark.parametrize("usage", [
    "absent", None, {}, [], "n/a", {"prompt_tokens": 0, "completion_tokens": 0}, {"prompt_tokens": -1000, "completion_tokens": -200},
    {"prompt_tokens": "n/a", "completion_tokens": "n/a"}, {"prompt_tokens": float("nan"), "completion_tokens": float("inf")},
    {"prompt_tokens": [1], "completion_tokens": True}, {"prompt_tokens": 10**400, "completion_tokens": 10**30},
])
def test_an_answer_without_usable_token_counts_is_booked_at_the_estimate_and_marked(home, usage):
    write_cfg(home)
    client, conn, _ = make(home, Server(answer(usage)))
    reply = run(call(client))
    assert booked(conn) == [(pytest.approx(estimate()), 1)]
    assert booked(conn, "llm_tokens") == [(len(PROMPT) // 4 + 2000, 1)]
    assert reply.usd == reply.usd_estimated == pytest.approx(estimate()) and (reply.input_tokens, reply.output_tokens) == (0, 0)
    rec = json.loads((home / "logs" / "llm.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert rec["usd_estimated"] == pytest.approx(estimate(), abs=1e-6)


def test_real_token_counts_are_booked_as_a_fact_and_a_missing_one_is_filled_in(home):
    write_cfg(home)
    client, conn, _ = make(home, Server(answer({"prompt_tokens": "1000", "completion_tokens": 200.0})))
    assert run(call(client)).usd_estimated == 0
    assert booked(conn) == [(pytest.approx(0.002), 0)] and booked(conn, "llm_tokens") == [(1200, 0)]
    conn.execute("DELETE FROM budget_ledger")
    client, conn, _ = make(home, Server(answer({"prompt_tokens": 1000})))
    assert run(call(client)).input_tokens == 1000
    assert booked(conn) == [(pytest.approx(0.001 + 0.01), 1)]


def test_an_empty_answer_may_report_no_output_tokens(home):
    write_cfg(home)
    client, conn, _ = make(home, Server(answer({"prompt_tokens": 1000, "completion_tokens": 0}, choices=[{"message": {"content": ""}}])))
    run(call(client))
    assert booked(conn) == [(pytest.approx(0.001), 0)]


def test_an_answer_that_is_thrown_away_is_booked_with_its_own_counts(home):
    write_cfg(home)
    client, conn, _ = make(home, Server(answer({"prompt_tokens": 1000, "completion_tokens": 200}, choices=[])))
    with pytest.raises(LLMError, match="bad_response"):
        run(call(client))
    assert booked(conn) == [(pytest.approx(0.002), 0)]


@pytest.mark.parametrize("failure, tries_that_count", [
    (httpx.ReadTimeout("late"), 4), (httpx.RemoteProtocolError("cut off"), 4), (httpx.Response(504), 4),
    (httpx.ConnectError("refused"), 0), (httpx.ConnectTimeout("nobody"), 0), (httpx.Response(503), 0), (httpx.Response(429), 0),
    (httpx.Response(401), 0),
])
def test_each_try_that_may_have_cost_money_counts_and_no_other(home, failure, tries_that_count):
    write_cfg(home)
    client, conn, _ = make(home, Server(failure))
    with pytest.raises(LLMError):
        run(call(client))
    assert booked(conn) == [(pytest.approx(estimate()), 1)] * tries_that_count


def test_retries_stop_at_the_daily_cap(home):
    write_cfg(home, caps={"daily_usd": 0.025})
    server = Server(httpx.ReadTimeout("late"))
    client, conn, _ = make(home, server)
    with pytest.raises(LLMError) as e:  # named after the server's fault, which is why the money went
        run(call(client))
    assert e.value.code == "timeout" and e.value.fatal and "no room" in e.value.message
    assert len(server.requests) == 2 and ledger_sum(conn, "llm_usd", 0) <= 0.025


@pytest.mark.parametrize("caps", [{"daily_usd": 0.0025}, {"daily_tokens": 1300}])
def test_calls_side_by_side_share_the_daily_caps(home, caps):
    """One call may cost $0.0020 or 1,200 tokens, and does: there is room for one, also when four ask at the same moment."""
    write_cfg(home, caps=caps, router={"concurrency": 4})

    async def slow(request):
        await asyncio.sleep(0.02)
        return ok(tin=1000, tout=200)

    server = Server(slow)
    client, conn, _ = make(home, server)

    async def four():
        try:
            return await asyncio.gather(*(client.chat("router", [{"role": "user", "content": "x" * 4000}], model="haiku", max_tokens=200)
                                          for _ in range(4)), return_exceptions=True)
        finally:
            await client.aclose()

    got = run(four())
    assert len(server.requests) == 1 and sorted(type(r).__name__ for r in got) == ["BudgetSpent"] * 3 + ["Reply"]


async def slow_and_cheap(request):
    await asyncio.sleep(0.01)
    return ok(tin=100, tout=20)


@pytest.mark.parametrize("caps, run_cap", [({"daily_usd": 0.025}, None), ({"daily_tokens": 3000}, None), ({}, 0.025)])
def test_a_call_waits_for_the_room_its_siblings_give_back(home, caps, run_cap):
    """Each call sets $0.0100 or 2,000 tokens aside and really costs a fraction. Two fit side by side, or one: the others
    wait for them. Being refused for a sibling's estimate ended runs at one per cent of the day's budget."""
    write_cfg(home, caps=caps, router={"concurrency": 4})
    client, conn, _ = make(home, Server(slow_and_cheap))
    spend = Spend(cap=run_cap)

    async def eight():
        try:
            return await asyncio.wait_for(asyncio.gather(*(
                client.chat("router", [{"role": "user", "content": "x"}], model="haiku", spend=spend) for _ in range(8))), 5)
        finally:
            await client.aclose()

    assert len(run(eight())) == 8 and spend.usd == pytest.approx(8 * 0.0002)


def test_a_waiting_call_is_refused_when_no_room_comes_back(home):
    """Nobody waits for ever: the first call's answer never says what it cost, so its estimate stays."""
    write_cfg(home, caps={"daily_usd": 0.015})
    client, conn, _ = make(home, Server(answer()))

    async def two():
        try:
            return await asyncio.wait_for(asyncio.gather(*(
                client.chat("router", [{"role": "user", "content": "x"}], model="haiku") for _ in range(2)), return_exceptions=True), 5)
        finally:
            await client.aclose()

    first, second = run(two())
    assert first.usd_estimated and isinstance(second, BudgetSpent)
    assert "of that is an estimate" in second.message and "24 hours" in second.message


def test_two_programs_with_calls_side_by_side_never_pass_one_daily_cap(home):
    write_cfg(home, caps={"daily_usd": 0.025}, router={"concurrency": 4})
    worst = []

    async def watched(request):
        worst.append(ledger_sum(conn, "llm_usd", 0))
        await asyncio.sleep(0.01)
        return ok(tin=1000, tout=1000)

    (a, conn, _), (b, _, _) = make(home, Server(watched)), make(home, Server(watched))

    async def both():
        try:
            return await asyncio.wait_for(asyncio.gather(*(
                c.chat("router", [{"role": "user", "content": "x"}], model="haiku") for _ in range(6) for c in (a, b)),
                return_exceptions=True), 5)
        finally:
            await a.aclose()
            await b.aclose()

    got = run(both())
    assert {type(r).__name__ for r in got} == {"Reply", "BudgetSpent"}
    assert max(worst) <= 0.025 and ledger_sum(conn, "llm_usd", 0) <= 0.025


@pytest.mark.parametrize("text, tokens", [("abcd" * 100, 100), ("я" * 400, 200), ("公" * 400, 300)])
def test_the_estimate_counts_bytes_so_text_that_is_not_latin_is_not_booked_far_too_low(home, text, tokens):
    write_cfg(home)
    client, conn, _ = make(home, Server(answer()))

    async def go():
        try:
            await client.chat("router", [{"role": "user", "content": text}], model="haiku", max_tokens=10)
        finally:
            await client.aclose()

    run(go())
    assert booked(conn, "llm_tokens") == [(tokens + 10, 1)] and booked(conn) == [(pytest.approx(tokens / 1e6 + 10 * 5 / 1e6), 1)]


def test_an_empty_max_tokens_beside_a_real_limit_is_accepted(home):
    """The way to keep our own number out of a request to a model that takes only max_completion_tokens."""
    write_cfg(home, router={"models": {"haiku": {**HAIKU, "params": {"max_tokens": None, "max_completion_tokens": 4000}}}})
    server = Server(answer())
    client, conn, _ = make(home, server)
    run(call(client, max_tokens=300))
    assert booked(conn) == [(pytest.approx(estimate(4000)), 1)] and json.loads(server.requests[0].content)["max_tokens"] is None


@pytest.mark.parametrize("failure, cause", [(httpx.Response(502), "http_502"), (httpx.ReadTimeout("late"), "timeout")])
def test_a_retry_the_cap_has_no_room_for_names_the_failure_before_it(home, failure, cause):
    write_cfg(home, caps={"daily_usd": 0.015})
    client, _, _ = make(home, Server(failure))
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert e.value.code == cause and e.value.fatal and "no room" in e.value.message
    rec = json.loads((home / "logs" / "llm.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert (rec["error"], rec["stopped_by"], rec["attempts"]) == (cause, "budget_spent", 1)


def test_a_reply_that_cannot_be_unpacked_is_a_bad_response_and_counts(home):
    write_cfg(home)

    def broken(request):
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip"))

    client, conn, _ = make(home, Server(broken))
    with pytest.raises(LLMError, match="bad_response") as e:
        run(call(client))
    assert not e.value.fatal and booked(conn) == [(pytest.approx(estimate()), 1)]


def test_two_programs_share_the_daily_caps(home):
    """The check and the booking are one step in the database, so no other program can spend the same room in between."""
    write_cfg(home, caps={"daily_usd": 0.0025})
    a, conn, _ = make(home, Server(ok()))
    b, _, _ = make(home, Server(ok()))
    est = Estimate(0.002, 1000, 200)
    inside = {}

    def other_program() -> float:
        if not inside:
            inside["conn"] = sqlite3.connect(db_path(home), timeout=0.05, isolation_level=None)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                inside["conn"].execute("INSERT INTO budget_ledger(ts, kind, amount) VALUES (?, 'llm_usd', 0.002)", (NOW,))
            inside["conn"].close()
        return NOW

    a.now = other_program
    a._hold(slot_from_config(a.cfg, "router", "haiku"), est, Spend(), None)
    assert inside
    with pytest.raises(BudgetSpent):
        b._hold(slot_from_config(b.cfg, "router", "haiku"), est, Spend(), None)
    assert not conn.in_transaction and not b.conn.in_transaction


def test_a_cancelled_call_stays_in_the_ledger_as_an_estimate_for_a_day(home):
    write_cfg(home)

    async def hang(request):
        await asyncio.sleep(60)

    client, conn, clock = make(home, Server(hang))

    async def go():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(call(client), 0.05)

    run(go())
    assert booked(conn) == [(pytest.approx(estimate()), 1)]
    assert client.spent_today()[0] == pytest.approx(estimate())
    clock.t += 86401
    assert client.spent_today()[0] == 0


# -- request shape, log and concurrency -----------------------------------------------------------
def test_request_carries_session_key_and_model_params(home):
    write_cfg(home, router={"models": {"haiku": {**HAIKU, "params": {"temperature": 0}}}})
    server = Server(ok())
    client, conn, _ = make(home, server, env={"NINSHUBUR_ROUTER_KEY": "k-123"})
    run(call(client, session_id="ninshubur/run-1"))
    req = server.requests[0]
    body = json.loads(req.content)
    assert req.headers["X-Session-Id"] == "ninshubur/run-1" and req.headers["Authorization"] == "Bearer k-123"
    assert body["model"] == "haiku" and body["temperature"] == 0 and body["max_tokens"] == 2000


def test_log_holds_no_prompt_or_completion_text(home):
    write_cfg(home)
    client, conn, _ = make(home, Server(ok(text="SECRET-COMPLETION")))
    run(call(client, ref="company:acme"))
    log = (home / "logs" / "llm.jsonl").read_text(encoding="utf-8")
    assert "ACME is hiring" not in log and "SECRET-COMPLETION" not in log
    rec = json.loads(log.splitlines()[-1])
    assert rec["ref"] == "company:acme" and rec["tokens_in"] == 1000 and rec["model_reported"] == "haiku"


def test_router_concurrency_limit_holds(home):
    write_cfg(home, router={"concurrency": 2})
    in_flight = {"now": 0, "max": 0}

    async def slow(request):
        in_flight["now"] += 1
        in_flight["max"] = max(in_flight["max"], in_flight["now"])
        await asyncio.sleep(0.01)
        in_flight["now"] -= 1
        return ok()

    client, conn, _ = make(home, Server(slow))

    async def many():
        try:
            await asyncio.gather(*(client.chat("router", [{"role": "user", "content": "x"}], model="haiku", max_tokens=10)
                                   for _ in range(6)))
        finally:
            await client.aclose()

    run(many())
    assert in_flight["max"] == 2


# -- embeddings -------------------------------------------------------------------------------------
def embed_ok(n: int, tin: int = 12) -> httpx.Response:
    # Out of order on purpose: the client must put each vector back at its input's place.
    return httpx.Response(200, json={"model": "nomic-embed-text", "usage": {"prompt_tokens": tin, "total_tokens": tin},
                                     "data": [{"index": i, "embedding": [float(i), 1.0]} for i in reversed(range(n))]})


def test_embed_goes_to_the_local_slot_with_the_embed_model_and_counts_local_tokens(home):
    write_cfg(home)
    server = Server(embed_ok(2))
    client, conn, _ = make(home, server)

    async def go():
        try:
            return await client.embed(["first text", "second text"])
        finally:
            await client.aclose()

    assert run(go()) == [[0.0, 1.0], [1.0, 1.0]]
    [req] = server.requests
    assert str(req.url) == f"{LOCAL}/embeddings"
    assert json.loads(req.content) == {"model": "nomic-embed-text", "input": ["first text", "second text"]}
    assert ledger_sum(conn, "llm_tokens_local", 0) == 12 and ledger_sum(conn, "llm_usd", 0) == 0
    log = (home / "logs" / "llm.jsonl").read_text(encoding="utf-8")
    assert "first text" not in log and '"model":"nomic-embed-text"' in log


def test_embed_refuses_a_local_slot_that_answers_as_trioditis(home):
    write_cfg(home)
    server = Server(embed_ok(1), models_owner="trioditis")
    client, _, _ = make(home, server)
    with pytest.raises(Refused) as e:
        run(client.embed(["text"]))
    assert e.value.code == "local_is_router" and server.requests == []


def test_embed_rejects_a_reply_with_the_wrong_number_of_vectors(home):
    write_cfg(home)
    client, _, _ = make(home, Server(embed_ok(1)))
    with pytest.raises(LLMError) as e:
        run(client.embed(["one", "two"]))
    assert e.value.code == "bad_response"


def test_the_time_of_an_answer_leaves_out_the_wait_for_other_calls(home):
    """The cap has room for one call at a time, and each takes half a second. The median of these times is shown per model."""
    write_cfg(home, caps={"daily_usd": 0.015}, router={"concurrency": 4})
    clock = Clock()

    async def half_a_second(request):
        await asyncio.sleep(0)
        clock.t += 0.5
        return ok(tin=100, tout=20)

    client, _, _ = make(home, Server(half_a_second), clock)

    async def four():
        try:
            return await asyncio.gather(*(client.chat("router", [{"role": "user", "content": "x"}], model="haiku") for _ in range(4)))
        finally:
            await client.aclose()

    assert [r.latency_ms for r in run(four())] == pytest.approx([500] * 4, abs=2)


KEY = "sk-invented-0123456789"


@pytest.mark.parametrize("status", [401, 429, 500])
@pytest.mark.parametrize("before", ["", "x" * 180])  # the cut at 200 characters must not leave half a key either
def test_a_server_that_repeats_the_key_does_not_get_it_shown(home, status, before):
    write_cfg(home)
    server = Server(httpx.Response(status, json={"error": {"message": f"{before}bad key {KEY}\x1b[31m\nnext"}}))
    client, _, _ = make(home, server, env={"NINSHUBUR_ROUTER_KEY": KEY})
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert server.requests[0].headers["Authorization"] == f"Bearer {KEY}"
    assert "sk-inv" not in e.value.message and e.value.message.isprintable()
    assert before or "bad key [key]" in e.value.message
    assert KEY not in (home / "logs" / "llm.jsonl").read_text()


@pytest.mark.parametrize("where", ["header", "body"])
def test_a_key_as_the_model_name_reaches_neither_the_log_nor_the_reply(home, where):
    write_cfg(home)
    body = {"model": KEY if where == "body" else "haiku", "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"message": {"content": "fine"}}]}
    server = Server(httpx.Response(200, json=body, headers={"X-Trioditis-Model": KEY} if where == "header" else {}))
    client, _, _ = make(home, server, env={"NINSHUBUR_ROUTER_KEY": KEY})
    try:
        seen = repr(run(call(client)))
    except LLMError as e:
        seen = e.message
    assert KEY not in seen + (home / "logs" / "llm.jsonl").read_text() and "[key]" in seen


@pytest.mark.parametrize("local", ["http://localhost:8787/v1", "http://[::1]:8787/v1", "http://LOCALHOST:8787/v1/"])
def test_the_router_under_another_name_of_this_machine_is_not_local(home, local):
    write_cfg(home, local={"base_url": local})
    with pytest.raises(ConfigError, match="router's address"):
        load_config(home, policy=Policy.load(home))


@pytest.mark.parametrize("answer, code", [(httpx.Response(503), "http_503"), (httpx.Response(429), "http_429"),
                                          (httpx.ConnectError("refused"), "transport")])
def test_nothing_is_sent_while_the_local_server_has_not_said_what_it_is(home, answer, code):
    """A router that is still starting can't list its models yet; a moment later it would take the texts."""
    write_cfg(home)

    class Starting(Server):
        owner: str | None = None

        async def __call__(self, request):
            if request.url.path.endswith("/models") and self.owner is None:
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return await super().__call__(request)

    server = Starting(embed_ok(1))
    client, _, _ = make(home, server)
    with pytest.raises(LLMError) as e:
        run(client.embed(["invented person data"]))
    assert e.value.code == code and server.requests == []
    server.owner = server.models_owner = "trioditis"  # it is up now: asked again, not remembered as fine
    with pytest.raises(Refused):
        run(client.embed(["invented person data"]))
    assert server.requests == []


@pytest.mark.parametrize("usage", ["n/a", [1], {"prompt_tokens": 1e400}, {"prompt_tokens": "1000.0"}])
def test_an_odd_token_count_does_not_lose_an_embedding_reply(home, usage):
    write_cfg(home)
    body = json.dumps({"usage": usage, "data": [{"index": 0, "embedding": [1.0, 0.0]}]})
    client, _, _ = make(home, Server(httpx.Response(200, content=body, headers={"Content-Type": "application/json"})))
    assert run(client.embed(["one"])) == [[1.0, 0.0]]


def test_an_account_without_credit_stops_at_once(home):
    write_cfg(home)
    server = Server(httpx.Response(402, json={"error": {"message": "insufficient credit"}}))
    client, _, _ = make(home, server)
    with pytest.raises(LLMError) as e:
        run(call(client))
    assert e.value.fatal and e.value.code == "http_402" and len(server.requests) == 1


@pytest.mark.parametrize("status", [401, 403])
def test_a_local_address_that_wants_another_key_gets_nothing(home, status):
    """A router whose list needs a key can't be told from a local model, and its calls would be booked as free."""
    write_cfg(home)

    class Locked(Server):
        async def __call__(self, request):
            return httpx.Response(status) if request.url.path.endswith("/models") else await super().__call__(request)

    server = Locked(ok(model=None))
    client, _, _ = make(home, server)
    with pytest.raises(LLMError) as e:
        run(call(client, slot="local", person_data=True))
    assert (e.value.code, e.value.fatal, server.requests) == (f"http_{status}", True, [])


def test_the_local_key_goes_with_the_model_list_and_501_means_there_is_none(home):
    write_cfg(home, local={"api_key_env": "LOCAL_KEY"})
    asked = []

    class NoList(Server):
        async def __call__(self, request):
            if request.url.path.endswith("/models"):
                asked.append(request.headers.get("Authorization"))
                return httpx.Response(501)
            return await super().__call__(request)

    client, _, _ = make(home, NoList(ok(model=None)), env={"LOCAL_KEY": "sk-invented"})
    assert run(call(client, slot="local")).text == '{"qualified": true}' and asked == ["Bearer sk-invented"]


# -- a local address that passes text on --------------------------------------------------------------
# Ollama answers for its cloud models on 127.0.0.1 and sends the text to its own servers.
STUB = {"remote_host": "https://models.invalid:443", "remote_model": "invented:70b", "details": {}}


@pytest.mark.parametrize("model", ["invented:70b-cloud", "invented:cloud", "invented:70b-CLOUD", " invented:Cloud ",
                                   "maker.invalid/invented:8b-cloud"])
def test_a_model_named_as_a_cloud_model_is_not_local(home, model):
    write_cfg(home, local={"model": model})
    server = Server(ok())
    client, _, _ = make(home, server)
    with pytest.raises(Refused) as e:
        run(call(client, "local"))
    assert e.value.code == "local_is_remote" and e.value.fatal and server.requests == [] and server.shown == []


@pytest.mark.parametrize("llm", [{"embed_model": "invented-embed:cloud"}, {"params": {"model": "invented:cloud"}},
                                 {"params": {"model": 7}}])
def test_the_name_that_is_sent_is_the_name_that_is_checked(home, llm):
    write_cfg(home, local=llm)
    server = Server(ok())
    client, _, _ = make(home, server)

    async def go():
        try:
            if "embed_model" in llm:
                return await client.embed(["text"])
            return await client.chat("local", [{"role": "user", "content": PROMPT}])
        finally:
            await client.aclose()

    with pytest.raises(Refused) as e:
        run(go())
    assert e.value.code == "local_is_remote" and server.requests == []


@pytest.mark.parametrize("show", [STUB, {"remote_host": STUB["remote_host"]}, {"remote_model": "invented:70b"}])
def test_a_cloud_model_under_another_name_is_not_local(home, show):
    """``ollama cp`` gives a cloud model any name; only the server knows what it is."""
    write_cfg(home, local={"model": "helper"})
    server = Server(ok(), show=httpx.Response(200, json=show))
    client, _, _ = make(home, server)
    with pytest.raises(Refused) as e:
        run(call(client, "local"))
    assert e.value.code == "local_is_remote" and server.requests == [] and server.shown == ["helper"]


@pytest.mark.parametrize("show", [httpx.Response(503), httpx.Response(429), httpx.Response(401), httpx.Response(403),
                                  httpx.Response(400), httpx.Response(302, headers={"Location": "/elsewhere"}),
                                  httpx.Response(200, text="<html>"), httpx.Response(200, json=[]),
                                  httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
def test_an_unclear_answer_about_a_model_sends_nothing(home, show):
    write_cfg(home)
    server = Server(ok(), show=show)
    client, _, _ = make(home, server)
    with pytest.raises(LLMError):
        run(call(client, "local"))
    assert server.requests == []


@pytest.mark.parametrize("show", [httpx.Response(404, json={"error": "model 'qwen2.5:7b' not found"}), httpx.Response(405),
                                  httpx.Response(501), httpx.Response(200, json={"error": "Unexpected endpoint or method."}),
                                  httpx.Response(200, json={"details": {}, "remote_host": "", "remote_model": ""})])
def test_a_model_on_this_machine_and_a_server_that_is_not_ollama_still_answer(home, show):
    write_cfg(home, local={"model": "cloud-tools:7b"})  # "cloud" in a name says nothing
    server = Server(ok(model=None), show=show)
    client, _, _ = make(home, server)
    run(call(client, "local", person_data=True))
    assert len(server.requests) == 1


@pytest.mark.parametrize("base, asked", [(LOCAL, "http://127.0.0.1:11434/api/show"),
                                         ("http://127.0.0.1:8080/ollama/v1/", "http://127.0.0.1:8080/ollama/api/show")])
def test_the_model_is_asked_about_once_at_the_servers_own_address(home, base, asked):
    write_cfg(home, local={"base_url": base})
    seen: list[str] = []

    class Watched(Server):
        async def __call__(self, request):
            if request.url.path.endswith("/api/show"):
                seen.append(str(request.url))
            return await super().__call__(request)

    client, _, _ = make(home, Watched(ok(model=None)))

    async def go():
        try:
            for _ in range(2):
                await client.chat("local", [{"role": "user", "content": PROMPT}])
        finally:
            await client.aclose()

    run(go())
    assert seen == [asked]
