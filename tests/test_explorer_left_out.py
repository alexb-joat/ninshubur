# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page that lists more records than one page may give says how many were left out."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer.cli import run_line
from ninshubur.explorer.extract import MAX_RECORDS
from ninshubur.logs import read_jsonl
from tests.test_explorer_cycle_orders import Asked, go
from tests.test_explorer_ladder import HTML, Env, site

HOW = {"structured": {"types": ["Event"], "map": {"name": "name"}}}


def listing(n: int) -> dict:
    events = [{"@type": "Event", "name": f"Heron walk {i}", "startDate": "2027-03-04"} for i in range(n)]
    ld = json.dumps({"@context": "https://schema.org", "@graph": [*events, events[-1]]})  # told twice: one record
    return {"body": f"<html><head><script type='application/ld+json'>{ld}</script></head><body>Walks</body></html>",
            "headers": HTML}


@pytest.mark.parametrize("order", [None, "walks"])
def test_the_run_says_how_many_records_a_page_left_out(home, policy, order):
    e = Env(home, policy, {("shelf.example", "*"): site({"/": listing(120)})})
    e.fr.offer("https://shelf.example/", order_id=order)
    rep, got = go(e, Asked(), orders={"walks": HOW} if order else None)
    [line] = rep.lines
    assert len(got) == MAX_RECORDS and line.left_out == 70
    assert f"70 more records left out (at most {MAX_RECORDS} a page)" in run_line(line)
    [said] = [x for x in read_jsonl(home / "explorer" / "logs" / "explorer.jsonl") if x["event"] == "records_left_out"]
    assert (said["kept"], said["left_out"], said["order"]) == (MAX_RECORDS, 70, order)


def test_a_page_at_the_limit_says_nothing(home, policy):
    e = Env(home, policy, {("shelf.example", "*"): site({"/": listing(MAX_RECORDS)})})
    e.fr.offer("https://shelf.example/")
    rep, _ = go(e, Asked())
    assert rep.lines[0].left_out == 0 and "left out" not in run_line(rep.lines[0])
