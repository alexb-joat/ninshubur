# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Last hunt, job boards: a row that can't be read is said, does not stop its board closing jobs, and closes nothing by itself."""
from __future__ import annotations

import copy
import json

import pytest

from ninshubur.adapters.base import Fetched, get_adapter
from ninshubur.config import SourceConfig
from tests.conftest import load_sample
from tests.test_closed_jobs import board, gone, visit  # noqa: F401 - ``board`` is a fixture

NOW = 1_798_000_000.0


def rows_of(full, *numbers):
    return {**full, "jobs": [copy.deepcopy(full["jobs"][n]) for n in numbers]}


def test_an_unreadable_row_is_said_stays_open_and_the_board_still_closes_jobs(board):  # noqa: F811
    env, answer, full = board
    answer["body"] = rows_of(full, 0, 2, 0)
    answer["body"]["jobs"][1]["absolute_url"] = "http://careers.acme.example/3"
    answer["body"]["jobs"][2]["id"] = 999
    r = visit(env)
    assert r.ingests[0].gone == 1 and len(gone(env)) == 1  # job 2, not the unreadable job 3
    assert "1 job left out" in r.note and "acme" in r.note


@pytest.mark.parametrize("damage", ["no id", "most rows"])
def test_a_board_that_sends_rubbish_closes_nothing(board, damage):  # noqa: F811
    env, answer, full = board
    answer["body"] = rows_of(full, 0, 1, 2)
    bad = answer["body"]["jobs"]
    if damage == "no id":
        del bad[2]["id"]
    else:
        bad[1]["absolute_url"] = bad[2]["absolute_url"] = "http://careers.acme.example/x"
    r = visit(env)
    assert gone(env) == [] and "no job was marked as closed" in r.note


def read_rows(adapter: str, change):
    """The sample board of ``adapter`` (its readable rows only), with ``change`` made to the raw rows, parsed."""
    a = get_adapter(adapter)
    src = SourceConfig(name="jobs", adapter=adapter, params={"boards": ["acme"]})
    plan = a.plan(src, {}, NOW)[0]
    data = json.loads(load_sample({"greenhouse": "greenhouse/jobs.json", "ashby": "ashby/jobs.json", "lever": "lever/postings.json"}[adapter]))

    def parse():
        return a.parse(src, Fetched(plan=plan, status=200, body=json.dumps(data).encode()), NOW)

    rows = data if isinstance(data, list) else data["jobs"]
    listed = {i.attrs["job_id"] for i in parse().items}
    rows[:] = [r for r in rows if isinstance(r, dict) and r.get("id") in listed]
    assert len(rows) >= 3
    before = parse()
    change(rows)
    return before, parse()


@pytest.mark.parametrize("adapter,bad", [("greenhouse", "job-3"), ("greenhouse", 0), ("greenhouse", "0"), ("ashby", "job-3"),
                                         ("ashby", 7), ("lever", "job-3"), ("lever", 0)])
def test_an_id_the_adapter_would_not_store_under_closes_nothing(adapter, bad):
    _, after = read_rows(adapter, lambda rows: rows[0].update(id=bad))
    assert after.whole_board is None and "no job was marked as closed" in after.left_out


@pytest.mark.parametrize("adapter,title,as_text", [("greenhouse", "title", True), ("greenhouse", "title", False),
                                                   ("ashby", "title", False), ("lever", "text", False)])
def test_a_left_out_row_with_a_usable_id_keeps_its_job_open(adapter, title, as_text):
    def change(rows):
        del rows[0][title]
        if as_text:
            rows[0]["id"] = str(rows[0]["id"])

    before, after = read_rows(adapter, change)
    assert after.whole_board == "acme"
    assert {i.uid for i in before.items} <= {i.uid for i in after.items} | after.unlisted
