# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A long Retry-After: the host is not asked before the time it gave, across runs and processes, and nothing sleeps for it.
It was cut to one hour, kept in one process only, and ignored on robots.txt."""
from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from email.utils import formatdate
from pathlib import Path

import httpx
import pytest

from ninshubur import health
from ninshubur.adapters.base import FetchPlan
from ninshubur.explorer import cycle
from ninshubur.fetch import RETRY_AFTER_MAX_S, HostGate, HostHeld
from ninshubur.logs import read_jsonl
from ninshubur.pace import SharedPace, pace_path
from tests.conftest import DEFAULT_SOURCES, NOW, Env, needs_linux, write_config
from tests.test_explorer_network_wait import answers, cli, setup  # noqa: F401  (cli is a fixture)
from tests.test_fetch import HOST, SPEC, SRC, Clock, make, run

WEEK = 7 * 86400.0
ROOT = Path(__file__).parent.parent
OK = {"status": 200, "body": "{}", "headers": {"Content-Type": "application/json"}}
PLAN = FetchPlan(url=f"https://{HOST}/x", key="k")


def busy(status, value):
    return lambda req: httpx.Response(status, headers={"Retry-After": value, "Content-Type": "application/json"},
                                      content=b"{}")


@pytest.mark.parametrize("value", [str(int(WEEK)), formatdate(NOW + WEEK, usegmt=True)])
def test_a_week_is_honoured_without_sleeping_also_by_the_next_process(home, policy, value):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): busy(429, value)}
    f, conn, seen, clock = make(home, policy, routes)
    run(f.fetch(PLAN, SRC, SPEC))
    asked = len(seen.calls)
    clock.t += 2 * 3600
    again = run(f.fetch(PLAN, SRC, SPEC))
    assert again.error == "refused:retry_after" and len(seen.calls) == asked
    other, _, seen2, _ = make(home, policy, routes, clock=clock)  # a restart, or the explorer beside the daemon
    assert run(other.fetch(PLAN, SRC, SPEC)).error == "refused:retry_after" and not seen2.calls
    assert not [s for s in clock.sleeps if s > 600]
    clock.t = NOW + WEEK + 5
    assert run(other.fetch(PLAN, SRC, SPEC)).status == 429 and seen2.calls


@pytest.mark.parametrize("status", [429, 503])
def test_retry_after_on_robots_txt_is_honoured(home, policy, status):
    answer = {"now": busy(status, "7200")}
    routes = {(HOST, "/robots.txt"): lambda req: answer["now"](req), (HOST, "/x"): OK}
    f, conn, seen, clock = make(home, policy, routes)
    assert run(f.fetch(PLAN, SRC, SPEC)).error == "refused:retry_after"
    asked = len(seen.calls)
    clock.t += 3600  # past the ten minutes an unreadable robots.txt is kept
    assert run(f.fetch(PLAN, SRC, SPEC)).error == "refused:retry_after" and len(seen.calls) == asked
    answer["now"] = lambda req: httpx.Response(404)
    clock.t += 3601
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200


def test_an_absurd_retry_after_is_kept_thirty_days(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): busy(429, "9999999999999999999")}
    f, conn, seen, clock = make(home, policy, routes)
    run(f.fetch(PLAN, SRC, SPEC))
    assert f.gate.held(HOST) == pytest.approx(RETRY_AFTER_MAX_S, abs=5) and RETRY_AFTER_MAX_S == 30 * 86400
    clock.t += RETRY_AFTER_MAX_S + 5
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 429


def test_a_request_already_waiting_its_turn_does_not_sleep_a_week(home):
    """The host is asked to wait after this request passed the first check: the gate itself refuses, and does not sleep."""
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)

    gate = HostGate(1.0, sleep, lambda: NOW)
    gate.note_retry_after(HOST, WEEK)

    async def go():
        with pytest.raises(HostHeld):
            async with gate.slot(HOST, 0.0, None):
                pass

    asyncio.run(go())
    assert not slept


def test_a_source_waiting_a_week_for_its_host_is_not_failed_or_backed_off_and_runs_again(home):
    """The scheduler: a run that could ask nothing because of a Retry-After adds nothing to the source's failures."""
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    routes = {("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""},
              ("raw.githubusercontent.com", "*"): busy(429, str(int(WEEK)))}
    env = Env(home, routes)
    env.run_once()
    fails, asked = env.source("confs")["fail_count"], len(env.seen.calls)
    for _ in range(6):
        env.clock.advance(86400)
        report = env.run_once(force=True)[0]
        assert report.held_off == report.fetched > 0 and len(env.seen.calls) == asked
    row = env.source("confs")
    assert (row["fail_count"], row["health"]) == (fails, "ok") and row["next_due_at"] > env.clock.t
    env.clock.advance(86400 + 60)
    env.run_once(force=True)
    assert len(env.seen.calls) > asked


def test_a_week_long_hold_does_not_read_as_a_crawl_that_is_waiting(home):
    """The daemon's watchdog leaves a crawl alone while it waits out a delay; nothing sleeps for a long Retry-After."""
    write_config(home)
    env = Env(home, {})
    env.fetcher.gate.note_retry_after("a.example", WEEK)
    assert env.scheduler._progress()[1] is False
    env.fetcher.gate.note_retry_after("b.example", 120)
    assert env.scheduler._progress()[1] is True


def test_the_example_config_asks_the_operator_for_their_own_contact():
    above = (ROOT / "config.example.yaml").read_text(encoding="utf-8").split("\nuser_agent:")[0]
    assert "your own" in above and "contact" in above


def gate_on(home, clock):
    return HostGate(1.0, clock.sleep, clock.now, SharedPace(pace_path(home), clock.now))


async def turn(gate):
    async with gate.slot(HOST, 0.0, None):
        pass


def stored(home, until):
    with contextlib.closing(sqlite3.connect(pace_path(home))) as conn, conn:
        conn.execute("UPDATE holds SET until = ? WHERE host = ?", (until, HOST))


def test_a_clock_that_jumps_back_does_not_shorten_a_stored_wait(home):
    clock = Clock()
    gate_on(home, clock).note_retry_after(HOST, 1200)
    clock.t -= 86400
    with pytest.raises(HostHeld):
        run(turn(gate_on(home, clock)))
    assert not clock.sleeps


def test_a_clock_that_jumps_back_while_a_run_waits_keeps_it_from_sending(home):
    clock = Clock()

    async def jump(s):
        clock.t += s - 3600

    gate = HostGate(1.0, jump, clock.now, SharedPace(pace_path(home), clock.now))
    gate.note_retry_after(HOST, 120)
    with pytest.raises(HostHeld):
        run(turn(gate))


def test_a_clock_that_jumps_back_does_not_sleep_the_jump_out(home):
    clock = Clock()
    gate = HostGate(1.0, clock.sleep, clock.now)
    run(turn(gate))
    clock.t -= 7 * 86400
    run(turn(gate))
    assert clock.sleeps == [1.0]


@pytest.mark.parametrize("damage", ["not a database", "not a number", "locked"])
def test_a_stored_wait_that_cannot_be_read_sends_nothing(home, policy, damage, monkeypatch):
    monkeypatch.setattr("ninshubur.pace.BUSY_S", 0.05)
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): busy(429, "1200")}
    f, _, _, clock = make(home, policy, routes)
    run(f.fetch(PLAN, SRC, SPEC))
    other, _, seen, _ = make(home, policy, routes, clock=clock)
    lock = None
    if damage == "not a database":
        pace_path(home).write_bytes(b"this is no database, " * 500)
    elif damage == "not a number":
        stored(home, "soon")
    else:
        lock = sqlite3.connect(pace_path(home), isolation_level=None)
        lock.execute("BEGIN EXCLUSIVE")
    try:
        r = run(other.fetch(PLAN, SRC, SPEC))
    finally:
        if lock:
            lock.close()
    assert r.error == "refused:waits_unreadable" and not seen.calls  # no host said to wait: the file can't be read
    why = [e["reason"] for e in read_jsonl(home / "logs" / "policy.jsonl") if e.get("code") == "waits_unreadable"][-1]
    assert "can't be read" in why and "pace.db" in why


def test_no_file_is_no_stored_wait(home):
    run(turn(gate_on(home, Clock())))


def test_a_wait_stored_absurdly_far_ahead_is_waited_30_days_and_no_longer(home):
    clock = Clock()
    gate_on(home, clock).note_retry_after(HOST, 1200)
    stored(home, 1e18)
    assert gate_on(home, clock).held(HOST) == pytest.approx(RETRY_AFTER_MAX_S)
    clock.t += RETRY_AFTER_MAX_S - 60
    assert gate_on(home, clock).held(HOST) == pytest.approx(60, abs=1)  # counted from the first reading, not from each
    clock.t += 120
    assert gate_on(home, clock).held(HOST) == 0 and HOST not in gate_on(home, clock).held_hosts()
    gate_on(home, clock).note_retry_after(HOST, 1200)  # and a new answer is kept, not lost under the absurd one
    assert gate_on(home, clock).held(HOST) == pytest.approx(1200)


def test_a_clock_back_by_months_and_then_right_again_keeps_the_wait_it_was_given(home):
    clock = Clock()
    gate_on(home, clock).note_retry_after(HOST, WEEK)
    clock.t = NOW - 90 * 86400
    assert gate_on(home, clock).held(HOST) == pytest.approx(RETRY_AFTER_MAX_S)
    clock.t = NOW + 3600
    assert gate_on(home, clock).held(HOST) == pytest.approx(WEEK - 3600)


def test_a_file_from_before_the_seen_column_is_still_read(home):
    clock = Clock()
    pace_path(home).parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(pace_path(home))) as conn, conn:
        conn.execute("CREATE TABLE holds (host TEXT PRIMARY KEY, until REAL NOT NULL)")
        conn.execute("INSERT INTO holds VALUES (?, ?)", (HOST, NOW + 1200))
    assert gate_on(home, clock).held(HOST) == pytest.approx(1200)


DAMAGE = b"this is no database, " * 500


def overwrite(home, column, value, host=HOST):
    with contextlib.closing(sqlite3.connect(pace_path(home))) as conn, conn:
        conn.execute(f"UPDATE holds SET {column} = ? WHERE host = ?", (value, host))  # noqa: S608  (the column is named in this file)


@pytest.mark.parametrize("seen", ["soon", b"\x00", float("-inf")])
def test_a_damaged_seen_time_holds_30_days_from_now_and_not_for_good(home, seen):
    clock = Clock()
    pace = SharedPace(pace_path(home), clock.now)
    pace.hold(HOST, clock.t + 90 * 86400)
    overwrite(home, "seen", seen)
    now = clock.t
    assert pace.held_until(HOST) == now + 30 * 86400
    clock.t += 400 * 86400
    assert pace.held_until(HOST) <= clock.t


def test_a_seen_time_of_minus_infinity_does_not_drop_the_wait_when_another_host_is_held(home):
    clock = Clock()
    pace = SharedPace(pace_path(home), clock.now)
    pace.hold(HOST, clock.t + 90 * 86400)
    overwrite(home, "seen", float("-inf"))
    pace.hold("other.example", clock.t + 60)
    assert pace.held_until(HOST) == clock.t + 30 * 86400


@needs_linux
def test_one_unreadable_wait_is_not_said_to_stop_every_site(cli, home, monkeypatch):  # noqa: F811
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    cli("explore", "offer", "https://ex.org/a")
    clock = Clock()
    pace = SharedPace(pace_path(home), clock.now)
    pace.hold("a.example", clock.t + 7200)
    pace.hold("b.example", clock.t + 7200)
    overwrite(home, "until", "later", host="a.example")
    assert pace.held_until("a.example") is None
    assert (pace.held_until("b.example"), pace.held_until("c.example")) == (clock.t + 7200, 0.0)
    status, out = cli("explore", "status")
    assert status == 0, out
    assert "No site is asked" not in out
    assert "A site whose stored wait can't be read is not asked until" in out


def damaged(home):
    pace_path(home).parent.mkdir(parents=True, exist_ok=True)
    pace_path(home).write_bytes(DAMAGE)


def test_the_refusal_says_what_to_do_and_what_is_lost(home, policy):
    damaged(home)
    f, _, _, _ = make(home, policy, {})
    run(f.fetch(PLAN, SRC, SPEC))
    why = read_jsonl(home / "logs" / "policy.jsonl")[-1]["reason"]
    assert str(pace_path(home)) in why and "rename it" in why and "forgotten" in why
    assert pace_path(home).read_bytes() == DAMAGE  # never deleted or replaced by Ninshubur


def test_health_reports_stored_waits_that_cannot_be_read(home):
    assert "waits_unreadable" not in [r.code for r in health.check(home, NOW).why]
    gate_on(home, Clock()).note_retry_after(HOST, 1200)
    assert "waits_unreadable" not in [r.code for r in health.check(home, NOW).why]
    damaged(home)
    h = health.check(home, NOW)
    why = [r for r in h.why if r.code == "waits_unreadable"]
    assert h.state != "ok" and why and "explorer/pace.db" in why[0].text and "rename it" in why[0].text
    assert str(home) not in why[0].text  # /healthz shows this line
    assert pace_path(home).read_bytes() == DAMAGE


@needs_linux
@pytest.mark.parametrize("broken", [True, False])
def test_explore_run_ends_with_an_error_when_no_wait_can_be_read(cli, home, monkeypatch, broken):  # noqa: F811
    cli("explore", "offer", "https://ex.org/a")
    if broken:
        damaged(home)
    code = "waits_unreadable" if broken else "ok"
    setup(monkeypatch, answers(True), cycle.CycleReport(lines=[cycle.Line(url="https://ex.org/a", code=code)]))
    status, out = cli("explore", "run")
    assert status == (1 if broken else 0), out
    assert ("rename it" in out and str(pace_path(home)) in out) is broken


@needs_linux
@pytest.mark.parametrize("broken", [True, False])
def test_explore_status_says_when_the_stored_waits_cannot_be_read(cli, home, monkeypatch, broken):  # noqa: F811
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    cli("explore", "offer", "https://ex.org/a")
    if broken:
        damaged(home)
    status, out = cli("explore", "status")
    assert status == 0, out
    assert ("can't be read" in out and "is not asked until" in out and "rename it" in out) is broken


def test_unreadable_waits_are_no_failure_of_a_source(home):
    write_config(home)
    env = Env(home, {})
    damaged(home)
    report = env.run_once(force=True)[0]
    assert report.held_off == report.fetched > 0 and not env.seen.calls
    row = env.source("confs")
    assert (row["fail_count"], row["health"]) == (0, "ok")
