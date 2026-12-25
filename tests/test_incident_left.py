# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An incident that has left its status page is not open any more, and only a page read in full can say so."""
from __future__ import annotations

import copy
import json

import pytest

from ninshubur.analyze.suggest import Suggester
from ninshubur.db import one, rows, uj
from ninshubur.profiles import Profile
from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, load_sample, write_config

PAGE = ("status.claude.com", "/api/v2/summary.json")
OK = {"id": "c1", "name": "API", "status": "operational"}
DOWN = {"id": "c1", "name": "API", "status": "major_outage"}


@pytest.fixture
def status(home):
    """An Env whose one status page answers ``answer``, read once: one open incident, one the page calls resolved."""
    write_config(home, {"claude-status": dict(DEFAULT_SOURCES["claude-status"])})
    full = json.loads(load_sample("statuspage/summary.json"))
    answer = {"body": copy.deepcopy(full)}
    env = Env(home, {**SAMPLE_ROUTES, PAGE: answer})
    env.run_once()
    return env, answer, full


def visit(env) -> list[str]:
    """One visit an hour later; the outage suggestions that are open after it."""
    env.clock.advance(3700)
    env.run_once()
    return outages(env)


def outages(env) -> list[str]:
    profile = Profile(name="me", tools_in_use=[{"id": "anthropic/claude"}])
    Suggester(env.conn, env.policy, env.cfg, {"me": profile}, now=env.clock.now).build_all()
    return [r["title"] for r in rows(env.conn, "SELECT title FROM suggestions WHERE kind='tool_outage' AND status IN ('new','held')")]


def incident(env, title="Elevated error rates on the API") -> dict:
    r = one(env.conn, "SELECT * FROM items WHERE kind='incident' AND title=?", (title,))
    return {**r, "attrs": uj(r["attrs"])}


def test_an_incident_off_the_page_is_unlisted_and_its_suggestion_ends(status):
    env, answer, full = status
    assert len(outages(env)) == 1
    answer["body"] = {**full, "incidents": [], "components": [OK]}
    assert visit(env) == []
    it = incident(env)
    assert it["attrs"]["status"] == "unlisted" and it["gone_at"] == env.clock.now()
    assert it["attrs"]["resolved"] is not True  # the page did not say so
    assert {(r["field"], r["old"]) for r in rows(env.conn, "SELECT * FROM item_changes WHERE item_id=?", (it["id"],))} >= {
        ("status", '"investigating"')}
    told = incident(env, "Resolved earlier blip")  # the page said how this one ended
    assert told["attrs"]["status"] == "resolved" and told["gone_at"] is None
    env.clock.advance(30 * 86400)
    assert outages(env) == []


def test_an_incident_that_returns_to_the_page_is_open_again(status):
    env, answer, full = status
    answer["body"] = {**full, "incidents": [], "components": [OK]}
    visit(env)
    answer["body"] = full
    visit(env)
    it = incident(env)
    assert it["attrs"]["status"] == "investigating" and it["attrs"]["resolved"] is False and it["gone_at"] is None


@pytest.mark.parametrize("decided", [None, "accepted", "dismissed"])
def test_an_outage_missing_for_one_reading_gets_its_suggestion_back(status, decided):
    env, answer, full = status
    assert len(outages(env)) == 1
    if decided:
        sid = one(env.conn, "SELECT id FROM suggestions WHERE kind='tool_outage'")["id"]
        env.conn.execute("UPDATE suggestions SET status=? WHERE id=?", (decided, sid))
        env.conn.execute("INSERT INTO feedback(suggestion_id, at, status) VALUES (?,?,?)", (sid, env.clock.now(), decided))
    answer["body"] = {**full, "incidents": [], "components": [OK]}
    assert visit(env) == []
    answer["body"] = full
    visit(env)
    assert [r["status"] for r in rows(env.conn, "SELECT status FROM suggestions WHERE kind='tool_outage'")] == [decided or "new"]


@pytest.mark.parametrize("change", [
    {"status": 500, "body": ""},
    {"body": ""},
    {"body": "<html>Back soon</html>"},
    {"body": {}},
    {"body": {"page": {"id": "abc"}, "components": [OK]}},                     # no list of incidents at all
    {"body": {"page": {"id": "abc"}, "components": [], "incidents": []}},      # a page with nothing on it
    {"body": {"page": {"id": "abc"}, "components": [DOWN], "incidents": []}},  # it says that the API is down
    {"body": {"page": {"id": "abc"}, "components": [OK], "incidents": [{"id": "inc1", "name": "Renamed", "status": "new word"}]}},
], ids=["error", "empty", "not_json", "bare", "no_list", "no_components", "still_down", "unread_row"])
def test_a_doubtful_page_ends_nothing(status, change):
    env, answer, _ = status
    answer.update(change)
    env.clock.advance(3700)
    env.run_once()
    it = incident(env)
    assert it["attrs"]["status"] == "investigating" and it["gone_at"] is None


def test_an_empty_list_is_believed_once_the_component_is_up(status):
    env, answer, full = status
    answer["body"] = {**full, "incidents": [], "components": [DOWN]}
    assert len(visit(env)) == 1
    answer["body"] = {**full, "incidents": [], "components": [OK]}
    assert visit(env) == []
