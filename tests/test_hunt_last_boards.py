# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Last hunt, job boards: a row that can't be read is said, does not stop its board closing jobs, and closes nothing by itself."""
from __future__ import annotations

import copy

import pytest

from tests.test_closed_jobs import board, gone, visit  # noqa: F401 - ``board`` is a fixture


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
