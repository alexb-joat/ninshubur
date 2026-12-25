# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""How full each field of an order's rows is, why the empty cells are empty and what to change (ninshubur/orderfill.py), and why a record
the explorer found is not a row. The web is the invented one of ``samples/any_topic``."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from ninshubur import orderfill
from ninshubur.__main__ import main
from ninshubur.schemas import unregister_order
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_order_any_topic import LOOM_ROWS, LOOMS, YARD, machine, run_to_rows  # noqa: F401 — the fixture


def fill_of(m, oid: str) -> tuple[dict[str, dict], dict]:
    fill = m.get(f"/api/order?id={oid}")["fill"]
    return {f["name"]: f for f in fill["fields"]}, fill


@needs_bwrap
def test_each_field_says_how_full_it_is_and_why_not(machine, request, capsys):  # noqa: F811 — the fixture
    m = machine
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    run_to_rows(m, LOOMS, LOOM_ROWS)
    by, fill = fill_of(m, LOOMS["id"])
    assert fill["of"] == 20 and {n: f["filled"] for n, f in by.items()} == {
        n: sum(row[i] is not None for row in LOOM_ROWS) for i, n in enumerate(LOOMS["fields"])}
    # "£1,400.00", "1.250,00 €" and "620 EUR" were on the pages; the Tarn counterbalance has no price
    [price] = by["price"]["left_out"]
    assert price["why"].startswith("not a plain float") and (price["records"], price["do"]) == (3, "make it a str to keep the text as the page writes it")
    assert by["price"]["others"] == "nothing at offers.price on the page" and by["price"]["path"] == "offers.price"
    assert by["name"]["left_out"] == [] and by["name"]["others"] == ""
    assert [(r["why"], r["records"]) for r in fill["refused"]] == [("no usable url, which the order requires", 1)]
    capsys.readouterr()
    assert main(["order", "results", LOOMS["id"]]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^  price +16 of 20  left out of 3 records", out, re.M)
    assert (f"left out of 3 records: {price['why']} (make it a str to keep the text as the page writes it); "
            "the others: nothing at offers.price on the page") in out
    assert "1 record is not in the table: no usable url, which the order requires" in out
    assert main(["order", "results", LOOMS["id"], "--csv"]) == 0
    assert "left out" not in capsys.readouterr().out      # the exports are the rows alone


@needs_bwrap
def test_a_field_whose_path_no_page_gives_says_so(machine, request):  # noqa: F811 — the fixture
    m = machine
    body = {**LOOMS, "where": {**LOOMS["where"], "sites": [YARD]},
            "how": {**LOOMS["how"], "structured": {"types": ["Product"], "map": {**{k: v for k, v in LOOMS["how"]["structured"]["map"].items() if k != "notes"},
                                                                                   "width_cm": "size.width"}}}}
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    m.start(body)
    m.hour()
    by, fill = fill_of(m, LOOMS["id"])
    assert fill["of"] == 10 and by["width_cm"]["filled"] == 0
    assert by["width_cm"]["others"] == "no page read so far has a value at size.width: try one of its pages and check the path"
    assert by["notes"]["others"] == "no \u201cread from\u201d path is set for it, and its name was not beside a value on the page"


def test_an_order_without_rows_has_no_fill_to_show(machine, request):  # noqa: F811 — the fixture
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    machine.start(LOOMS)
    assert machine.get(f"/api/order?id={LOOMS['id']}")["fill"] == {"of": 0, "fields": [], "refused": []}


def order_with(**fields):
    paths = {n: n for n in fields}
    return SimpleNamespace(id="o", fields=fields, how={"structured": {"types": ["Thing"], "map": paths}})


@pytest.mark.parametrize(("spec", "why", "do"), [
    ({"type": "int"}, "not a plain int", "make it a str to keep the text as the page writes it"),
    ({"type": "date"}, "not a full date (a day, a month by name or in ISO order, a year)", "make it a str to keep the text as the page writes it"),
    ({"type": "enum", "values": ["a"]}, "not one of this field's values", "add the page's word to its values, or make it a str"),
    ({"type": "str"}, "longer than this field takes (200 characters)", "raise its longest text (500 at most)"),
    ({"type": "str", "max": 500}, "longer than this field takes (500 characters)", ""),
    ({"type": "list_str"}, "more than this field takes (10 items of 100 characters)", "raise its most items (20 at most) or its longest text (200 at most)"),
    ({"type": "str"}, "the page gives several values and this field holds one", "make it a list_str to keep them all"),
    ({"type": "url"}, "the page gives several values and this field holds one", "read the address from another path"),
    ({"type": "url"}, "not an address the URL rules take", ""),
    ({"type": "str"}, "a reason this version does not know", ""),
])
def test_what_to_change_follows_the_reason(spec, why, do):
    assert orderfill.what_to_do(spec, why) == do


def test_the_reasons_are_those_the_explorer_gives():
    """``what_to_do`` knows the explorer's words: a reason it writes that is not known here would lose its advice without a word."""
    from ninshubur.explorer.reach.orders import _why_not
    for spec, value in (({"type": "float"}, "x"), ({"type": "bool"}, "x"), ({"type": "datetime"}, "x"), ({"type": "enum", "values": ["a"]}, "x"),
                        ({"type": "str"}, "x" * 300), ({"type": "list_str"}, ["x"] * 30), ({"type": "str"}, ["a", "b"]), ({"type": "int"}, ["a"])):
        assert orderfill.what_to_do(spec, _why_not(spec, value)), spec


def test_only_the_last_read_of_a_page_counts_and_only_the_orders_own(home, monkeypatch):
    log = home / "explorer" / "logs"
    log.mkdir(parents=True)
    lines = [{"event": "order_page", "url": "https://a.example/1", "order": "o", "refused": {}, "left_out": {"p: not a plain int": 9}, "at": 10.0},
             {"event": "order_page", "url": "https://a.example/1", "order": "o", "refused": {}, "left_out": {"p: not a plain int": 1}, "at": 20.0},
             {"event": "order_page", "url": "https://a.example/2", "order": "o", "refused": {}, "left_out": {"p: not a plain int": 5}, "at": 20.0},
             {"event": "order_page", "url": "https://a.example/3", "order": "other", "refused": {}, "left_out": {"p: not a plain int": 7}, "at": 20.0}]
    (log / "explorer.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    # page 2 was read again at 40 and had nothing to say, so its line from 20 no longer holds
    monkeypatch.setattr(orderfill, "_read_at", lambda home, oid: {"https://a.example/1": 20.0, "https://a.example/2": 40.0})
    got = orderfill.fill(home, order_with(p={"type": "int"}), [{"fields": {"p": None}}, {"fields": {"p": 3}}])
    assert [(f["filled"], [(x["why"], x["records"]) for x in f["left_out"]]) for f in got["fields"]] == [(1, [("not a plain int", 1)])]
