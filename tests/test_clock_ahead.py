# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One run with a clock far ahead must not leave a source unread for weeks once the clock is right."""
from __future__ import annotations

import json

import pytest

from ninshubur.db import uj
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, Env, write_config
from tests.test_schedule import routes_with_hn

AHEAD_S = 60 * 86400


def booked_ahead(home) -> Env:
    write_config(home)
    env = Env(home, routes_with_hn())
    env.clock.t = NOW + AHEAD_S
    env.run_once()
    env.clock.t = NOW + 7 * 86400
    return env


def names(env) -> set:
    return {r["name"] for r in env.scheduler.due()}


def test_a_source_booked_by_a_clock_ahead_is_due_once(home):
    env = booked_ahead(home)
    assert env.source("claude-status")["fail_count"] == 0
    assert "claude-status" in names(env)
    assert "claude-status" in names(env)  # still due until it has run
    env.run_once(only="claude-status")
    assert "claude-status" not in names(env)
    assert [e["source"] for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "clock_was_ahead"].count("claude-status") == 1


def test_a_backoff_or_an_address_wait_is_not_shortened(home):
    env = booked_ahead(home)
    env.conn.execute("UPDATE sources SET fail_count=1 WHERE name='claude-status'")
    state = uj(env.source("acme-jobs")["state"])
    state["addresses"] = {"planned": 1, "streaks": {"x": {"n": 1, "at": env.clock.t, "since": env.clock.t, "status": 403}}}
    env.conn.execute("UPDATE sources SET state=? WHERE name='acme-jobs'", (json.dumps(state),))
    assert not {"claude-status", "acme-jobs"} & names(env)


def test_a_long_wait_booked_under_a_right_clock_stays(home):
    write_config(home)
    env = Env(home, routes_with_hn())
    env.run_once()
    env.conn.execute("UPDATE sources SET next_due_at=? WHERE name='claude-status'", (env.clock.t + 30 * 86400,))
    assert "claude-status" not in names(env)


@pytest.mark.parametrize("back_s", [3600, 23 * 3600])
def test_a_small_step_back_of_the_clock_makes_nothing_due(home, back_s):
    write_config(home)
    env = Env(home, routes_with_hn())
    env.run_once()
    row = env.source("claude-status")
    longest = max(row["interval_s"], row["max_interval_s"]) * (1 + env.scheduler.jitter)
    env.conn.execute("UPDATE sources SET next_due_at=? WHERE name='claude-status'", (env.clock.t + longest - 10,))
    env.clock.t -= back_s
    assert "claude-status" not in names(env)
