# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A job that is missing from a complete reading of its board has left it (``items.gone_at``), and never from a doubtful one."""

from __future__ import annotations

import copy
import json

import pytest

from ninshubur.companies import Resolver, companies
from ninshubur.db import rows
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, Env, load_sample, write_config

BOARD = ("boards-api.greenhouse.io", "/v1/boards/acme/jobs")
DAY = 86400


@pytest.fixture
def board(home):
    """An Env whose one board answers ``answer["body"]``, read once in full: three jobs."""
    write_config(home, {"acme-jobs": dict(DEFAULT_SOURCES["acme-jobs"])})
    full = json.loads(load_sample("greenhouse/jobs.json"))
    answer = {"body": copy.deepcopy(full)}
    env = Env(home, {**SAMPLE_ROUTES, BOARD: answer})
    assert env.run_once()[0].stored == 3
    return env, answer, full


def visit(env):
    env.clock.advance(5 * DAY)
    return env.run_once()[0]


def gone(env) -> list:
    return [r["gone_at"] for r in rows(env.conn, "SELECT gone_at FROM items ORDER BY id") if r["gone_at"] is not None]


def test_a_job_off_its_board_is_marked_and_a_returning_one_is_open_again(board):
    env, answer, full = board
    assert gone(env) == []
    answer["body"] = {**full, "jobs": full["jobs"][1:]}
    r = visit(env)
    assert len(gone(env)) == 1 and gone(env)[0] > NOW + 4 * DAY
    assert r.ingests[0].gone == 1
    first = gone(env)
    answer["body"] = {**full, "jobs": full["jobs"][2:]}
    assert visit(env).ingests[0].gone == 1
    assert len(gone(env)) == 2 and first[0] in gone(env)  # the first one keeps its day
    answer["body"] = full
    visit(env)
    assert gone(env) == []


def test_a_job_with_a_blank_title_on_the_board_does_not_keep_vanished_jobs_open(board):
    env, answer, full = board
    blank = {**full["jobs"][0], "title": "<br>"}
    answer["body"] = {**full, "jobs": [blank, full["jobs"][1]]}
    assert visit(env).ingests[0].gone == 1
    assert len(gone(env)) == 1


def test_an_empty_or_damaged_board_closes_nothing(board):
    env, answer, full = board
    answer["body"] = {**full, "jobs": []}
    visit(env)
    assert gone(env) == []
    bad = copy.deepcopy(full["jobs"][1])
    bad["title"] = None  # a row without a title is dropped, so what is missing is not known
    answer["body"] = {**full, "jobs": [bad]}
    visit(env)
    assert gone(env) == []


def test_another_board_of_the_same_source_is_left_alone(board):
    env, answer, full = board
    env.conn.execute("UPDATE items SET attrs=json_set(attrs, '$.board', 'other') WHERE id=(SELECT MIN(id) FROM items)")
    answer["body"] = {**full, "jobs": full["jobs"][1:]}
    visit(env)
    assert gone(env) == []


def test_companies_count_the_closed_jobs_apart(board):
    env, answer, full = board
    answer["body"] = {**full, "jobs": full["jobs"][1:]}
    visit(env)
    c = companies(env.conn, Resolver(env.cfg))[0]
    assert (c.postings, c.closed) == (3, 1) and c.as_dict()["closed"] == 1


def test_an_ashby_job_hidden_from_the_list_is_not_called_closed(home):
    """``isListed: false`` takes a job off the public page while its link may still take applications: not known, so not closed."""
    from tests.conftest import trust
    path = ("api.ashbyhq.com", "/posting-api/job-board/acme")
    full = json.loads(load_sample("ashby/jobs.json"))
    jobs = [j for j in full["jobs"] if j.get("isListed") is not False and j.get("title") and j.get("jobUrl")][:3]
    answer = {"body": {**full, "jobs": jobs}}
    write_config(home, {"a": {"adapter": "ashby", "params": {"boards": ["acme"]}, "trust": trust(0, "ashby_jobs.v1")}})
    env = Env(home, {("api.ashbyhq.com", "/robots.txt"): {"status": 404, "body": ""}, path: answer})
    assert env.run_once()[0].stored == len(jobs) >= 2
    answer["body"] = {**full, "jobs": [{**jobs[0], "isListed": False}, *jobs[1:]]}
    visit(env)
    assert gone(env) == []
    answer["body"] = {**full, "jobs": jobs[1:]}
    visit(env)
    assert len(gone(env)) == 1
