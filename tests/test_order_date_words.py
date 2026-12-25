# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page that says "Rolling" where an order asks for a date: the date stays empty, and a ``str`` field named like it with ``_text`` after
it keeps the page's words. The pages are invented."""
from __future__ import annotations

import json

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer import extract, handoff
from ninshubur.explorer.reach.orders import one_page_records, read_fields
from ninshubur.orders import parse
from ninshubur.ordertry import _field_reads

SITE, PAGE, LIST = "grants.example", "https://grants.example/a", "https://grants.example/list"
DATE, TEXT = {"type": "date"}, {"type": "str"}


def order(*, mapping=None, labels=None, **fields) -> orders.Order:
    fields = {"name": {"type": "str", "required": True}, **{n: dict(f) for n, f in (fields or {"deadline": DATE, "deadline_text": TEXT}).items()}}
    how = {"types": ["Event"], "map": mapping or {"name": "name"}, **({"labels": labels} if labels else {})}
    return parse(yaml.safe_dump({
        "id": "grants-words", "title": "Grants", "question": "Which grants are open?", "state": "running", "fields": fields,
        "where": {"sites": [SITE], "search": [], "sources": []},
        "how": {"structured": how, "recipes": "off", "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))


def read(text, o=None) -> dict:
    return read_fields(o or order(), {"name": "x", "deadline": text})[0]


@pytest.mark.parametrize("text", [
    "Rolling", "Ongoing", "Open all year", "OPEN ALL YEAR ROUND", "Rolling deadline", "Open until filled", "Until further notice", "TBC",
    "To be announced", "15 January", "15 May", "Spring 2027", "05/01/2027", "1st of each month", "Rolling (closes December 2027)", "No deadline",
    "Laufend", "Toute l'année", "Todo el año"])
def test_the_page_s_words_are_kept_beside_an_empty_date(text):
    assert read(text) == {"name": "x", "deadline_text": text}


def test_the_date_is_still_reported_as_left_out():
    assert read_fields(order(), {"name": "x", "deadline": "Rolling"})[1]["deadline"].startswith("not a full date")


def test_a_real_date_is_read_as_before_and_leaves_the_words_empty():
    assert read("4 May 2027") == {"name": "x", "deadline": "2027-05-04"}


@pytest.mark.parametrize("text", [
    "Ask Jane Roe", "Rolling, ask Jane Roe", "Jane Roe", "jane@grants.example", "Open: 0161 496 0000", "0161 496 0000", "12 Mill Lane",
    "@grants", "Rolling https://grants.example/x", "Open to artists in Leeds", "12", "12.30", "of the", "", "Open " * 20])
def test_a_text_with_any_other_word_stays_empty(text):
    assert read(text) == {"name": "x"}


def test_several_values_give_no_words():
    assert read(["Rolling", "Ongoing"]) == {"name": "x"}


@pytest.mark.parametrize("o", [
    order(deadline=DATE), order(deadline=DATE, deadline_text={"type": "list_str"}), order(deadline=DATE, notes=TEXT),
    order(deadline=DATE, deadline_text={"type": "str", "max": 3}), order(deadline={"type": "int"}, deadline_text=TEXT),
    order(deadline={"type": "datetime"}, deadline_text=TEXT),
    order(mapping={"name": "name", "deadline_text": "description"}), order(labels={"deadline_text": ["Closing"]})])
def test_an_order_that_did_not_ask_is_read_as_before(o):
    assert read("Rolling", o) == {"name": "x"}


def test_a_text_the_page_gave_for_the_field_itself_is_not_replaced():
    assert read_fields(order(), {"name": "x", "deadline": "Rolling", "deadline_text": "Two rounds"})[0]["deadline_text"] == "Two rounds"


def test_a_required_date_that_is_a_word_is_still_missing():
    assert "deadline" not in read("Rolling", order(deadline={**DATE, "required": True}, deadline_text=TEXT))


def test_a_record_told_twice_on_a_page_keeps_the_date_and_not_the_words():
    o = order()
    day, word = {"name": "x", "deadline": "2027-05-04"}, {"name": "x", "deadline_text": "Rolling"}
    assert one_page_records(o, [day, word], SITE) == one_page_records(o, [word, day], SITE) == [day]
    assert one_page_records(o, [word, {"name": "x", "deadline_text": "Ongoing"}], SITE) == [word]   # words alone never keep two apart


def test_from_the_page_to_the_fields():
    o = order()
    body = b"<table><tr><th>Name</th><th>Deadline</th></tr>" + b"".join(
        f"<tr><td>{n}</td><td>{d}</td></tr>".encode() for n, d in (("Alder", "Rolling"), ("Birch", "4 May 2027"), ("Cedar", "Ask Jane Roe"))) + b"</table>"
    recs = extract.extract(b"<html><body>" + body + b"</body></html>", LIST, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    assert [read_fields(o, r)[0] for r in recs] == [
        {"name": "Alder", "deadline_text": "Rolling"}, {"name": "Birch", "deadline": "2027-05-04"}, {"name": "Cedar"}]


def test_the_field_for_the_words_never_costs_an_order_its_rows():
    """A list is read when it has half of the order's fields: the field for the words does not count, as few pages have such a label."""
    body = "<table><tr><th>Name</th><th>Deadline</th></tr><tr><td>Alder</td><td>Rolling</td></tr></table>"
    cards = "<div><h2>Alder</h2><p>Deadline: Rolling</p></div><div><h2>Birch</h2><p>Deadline: Ongoing</p></div>"
    without = order(deadline=DATE, amount=TEXT)
    for page, n in ((body, 1), (cards, 2)):
        for o in (without, order(deadline=DATE, amount=TEXT, deadline_text=TEXT)):
            got = extract.extract(f"<html><body>{page}</body></html>".encode(), LIST, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
            assert [r["name"] for r in got] == ["Alder", "Birch"][:n]


def test_try_on_a_page_shows_the_words():
    got = {f.name: f.value for f in _field_reads(order(), {"name": "x", "deadline": "Rolling"}).fields}
    assert got["deadline_text"] == "Rolling"


def test_a_date_and_words_from_two_pages_never_stand_together(monkeypatch):
    o, stored = order(), {}
    monkeypatch.setattr(handoff, "one", lambda *_: stored.get("row"))

    def held(page, **fields) -> dict:
        item = handoff._order_item({"id": "r1", "page": page, "site": SITE, "stage": "trial"}, o, {"name": "x", **fields}, ())
        handoff._keep_from_other_pages(None, item, o)
        stored["row"] = {"attrs": json.dumps(item.attrs), "tainted": 0}
        return {k: v for k, v in item.attrs["fields"].items() if k != "name"}
    assert held(PAGE, deadline=1.8e9) == {"deadline": 1.8e9}
    assert held(LIST) == {"deadline": 1.8e9}
    assert held(LIST, deadline_text="Rolling") == {"deadline_text": "Rolling"}
    assert held(PAGE) == {"deadline_text": "Rolling"}
    assert held(PAGE, deadline=1.9e9) == {"deadline": 1.9e9}
