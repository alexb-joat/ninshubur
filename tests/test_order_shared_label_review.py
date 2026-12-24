# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the review of a label for two fields found: a test for each finding, with the reviewer's own cells. All of them are invented."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_order_shared_label import FEE, FIELDS, PATH, TIME, one, order

from ninshubur import orders, webwrites
from ninshubur.explorer import extract
from ninshubur.orders import OrderError, parse


def refusal(more: dict) -> str:
    with pytest.raises(OrderError) as e:
        order(more)
    return str(e.value)


def read_unchecked(body: str, more: dict) -> list[dict]:
    """What the page reader gives for a block the parser would refuse, as if it had reached it."""
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Event"], "map": {"name": "name", "url": "url"}, **more}}
    own = '<script type="application/ld+json">{"@type": "Event", "name": "Night walk", "url": "https://walks.example/list"}</script>'
    page = f"<html><body>{own}<h1>Night walk</h1>{body}</body></html>".encode()
    return extract.extract(page, "https://walks.example/list", "text/html", extract.sent_how(how, FIELDS))["mapped"]


# -- 1 and 2: a person -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("label", ["By", "by:", "BY"])
def test_by_can_not_be_named_alone_or_shared(label):
    assert refusal({"labels": {"hall": [label]}}) == f"how.structured.labels.hall: {label!r} has no word that tells it from another label"
    assert "has no word that tells it from another label" in refusal({"labels": {"doors": [label], "hall": [label]}, "parts": {"doors": "time"}})


@pytest.mark.parametrize("value", ["Jane Smith, 10:00", "June Carter", "April Jones", "May Chen", "August Weber", "Friday Okafor", "Jane", "£5 - Jane Smith"])
def test_the_page_reader_gives_nothing_under_by_either(value):
    for more in ({"labels": {"hall": ["By"]}}, {**TIME, "labels": {"doors": ["By"], "hall": ["By"]}}, {"labels": {"fee": ["By"], "hall": ["By"]}}):
        for body in (f"<p>By: {value}</p>", f"<table><tr><th>By</th><td>{value}</td></tr></table>"):
            assert [set(r) - {"name", "url"} for r in read_unchecked(body, more)] == [set()]


PERSONS = ["Contact", "Author", "Speaker", "Speakers", "Host", "Organiser", "Organizer", "Sold by", "Seller", "Trainer", "Instructor", "Curator", "First name"]
SAID_OF_PEOPLE = ["Led by", "Hosted by", "Organised by", "Presented by", "With", "Guide", "Coach", "Presenter", "Leader", "Referee", "Player", "Who"]


@pytest.mark.parametrize("label", PERSONS)
def test_a_label_for_a_person_is_refused_alone_and_shared(label):
    assert "names a person" in refusal({"labels": {"hall": [label]}})
    assert "names a person" in refusal({"labels": {"doors": [label], "hall": [label]}, "parts": {"doors": "time"}})


@pytest.mark.parametrize("label", [*PERSONS, *SAID_OF_PEOPLE])
def test_a_name_is_never_cut_out_of_a_shared_value(label):
    more = {"labels": {"doors": [label], "hall": [label]}, "parts": {"doors": "time"}}
    assert "how.structured.labels" in refusal(more)
    assert [set(r) - {"name", "url"} for r in read_unchecked(f"<p>{label}: Jane Smith, 10:00</p>", more)] == [set()]


def test_a_shared_label_said_of_people_is_refused_with_the_reason():
    assert refusal({"labels": {"doors": ["Led by"], "hall": ["Led by"]}, "parts": {"doors": "time"}}) == (
        "how.structured.labels: 'Led by' is named for both doors and hall; what stands there is mostly a person's name, and none is cut out of a value")


# -- 3: the two sides of a dash ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value", [
    "Monday - Friday", "April - October", "Easy - Moderate", "Loop - Easy", "Sold - Alder", "Kayak - Blue", "Ilva Ferry - Summer Service",
    "Jane Smith - John Brown",
    "Mon - Fri", "Mondays - Alder", "Alder - Sold out", "May - Brook", "Very easy - Alder", "Leicht - Mittel", "Jane Smith - Brook"])
def test_a_side_that_is_not_surely_a_place_leaves_both_empty(value):
    assert one(f"<p>Path: {value}</p>", PATH) == {}


@pytest.mark.parametrize(("value", "a", "b"), [
    ("Alder - Brook", "Alder", "Brook"), ("North Hall - Old Mill", "North Hall", "Old Mill"), ("Blue Harbour - Summer Isle", "Blue Harbour", "Summer Isle")])
def test_places_are_still_cut(value, a, b):
    assert one(f"<p>Path: {value}</p>", PATH) == {"from": a, "to": b}


# -- 4: the text beside a time -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("value", "time", "place"), [
    ("East Pier, last boat 17:40", "", ""), ("East Pier, arrive 07:00", "", ""), ("East Pier, check-in 06:45", "", ""),
    ("East Pier, returns 17:40", "", ""), ("Gallery Morrow, Tue-Sun 10:00", "10:00", ""), ("Mondays 18:30, Atelier Nord", "18:30", ""),
    ("Campo Azzurro, ore 20:45", "20:45", "Campo Azzurro"), ("15:00, away", "15:00", ""), ("Mill Lane, 15:00 Alder v Brook", "15:00", ""),
    ("Brook Rovers 2:1, 15:00", "15:00", ""), ("Gallery Morrow, 18:00 (members)", "18:00", ""), ("Shed, last entry 16:00", "", ""),
    ("East Pier, Last boat, 17:40", "", ""), ("Arrive 07:00, East Pier", "", ""), ("Returns 17:40", "", ""),
    ("Village hall, 09:40", "09:40", "Village hall"), ("Barn opens 09:40", "", ""), ("House of the Fen, 09:40", "09:40", "House of the Fen"),
])
def test_only_words_that_can_be_a_place_stand_beside_a_time(value, time, place):
    want = {k: v for k, v in (("doors", time), ("hall", place)) if v}
    assert one(f"<p>Starts: {value}</p>", TIME) == want
    assert one(f"<table><tr><th>Starts</th><td>{value}</td></tr></table>", TIME) == want


def test_a_field_for_days_takes_days_only():
    more = {"labels": {"doors": ["Starts"], "hall": ["Starts"]}, "parts": {"doors": "time"}}
    assert one("<p>Starts: Mondays 18:30, Atelier Nord</p>", more) == {"doors": "18:30"}


@pytest.mark.parametrize(("value", "fee", "place"), [
    ("£5, taught by Jane Smith", "£5", ""), ("£12, per person", "£12", ""), ("£5, concessions", "£5", ""), ("£5, Members only", "£5", ""),
    ("€90 - Sold", "€90", ""), ("£5, Adults", "£5", ""), ("£5, Great Barn", "£5", "Great Barn"), ("Village hall (£5)", "£5", "Village hall"),
])
def test_only_words_that_can_be_a_place_stand_beside_an_amount(value, fee, place):
    assert one(f"<p>Entry: {value}</p>", FEE) == {k: v for k, v in (("fee", fee), ("hall", place)) if v}


@pytest.mark.parametrize("value", ["Adults - Children", "Morning - Evening", "Outward - Inward", "Bronze - Silver"])
def test_two_words_that_are_no_places_are_no_way(value):
    assert one(f"<p>Path: {value}</p>", PATH) == {}


# -- 5: the page's form ------------------------------------------------------------------------------------------------------------
@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize(("one_way", "other_way"), [
    ("Starts", "start:"), ("Starts", "STARTS"), ("When & where", "When and where"), ("Price", "Cost"), ("To", "to:")])
def test_the_form_keeps_the_parts_for_every_spelling_the_parser_takes(one_way, other_way):
    o = order({"labels": {"doors": [one_way], "hall": [other_way], "from": ["Path"], "to": ["Path"]}, "parts": {"doors": "time", **PATH["parts"]}})
    js = (Path(orders.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    run = f"""const split = (s) => String(s).split(',').map((x) => x.trim()).filter(Boolean), lines = (s) => String(s).split('\\n').filter(Boolean),
  num = Number;
{js[js.index("  function formFrom(o)"):js.index("  const dirty = ")]}
const f = formFrom({json.dumps(o.to_data())}); const same = toBody(f);
f.fields = f.fields.filter((r) => r.name !== 'hall'); console.log(JSON.stringify([same, toBody(f)]));"""
    same, less = json.loads(subprocess.run(["node", "-e", run], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert webwrites._form_order(same, "draft") == (o, None)
    saved, why = webwrites._form_order(less, "draft")
    assert why is None and saved.how["structured"]["parts"] == PATH["parts"] and saved.how["structured"]["labels"]["doors"] == [one_way]


def test_the_form_still_hears_of_a_part_that_is_wrong():
    body = order(TIME).to_data()
    body["how"]["structured"]["parts"] = {"doors": "clock"}
    assert webwrites._form_order(body, "draft")[1] == "how.structured.parts.doors must be one of time, before, after, got 'clock'"
    body["how"]["structured"]["parts"] = ["doors"]
    assert webwrites._form_order(body, "draft")[1] == "how.structured.parts must be a mapping, got list"


# -- 6: the refusal ----------------------------------------------------------------------------------------------------------------
def test_a_part_that_is_not_needed_is_named_in_the_refusal():
    assert refusal({**FEE, "parts": {"hall": "time"}}) == (
        "how.structured.parts: hall shares 'Entry' with fee, a money, and gets the text beside it by itself; take hall out of parts")
    assert parse(orders.render(order(FEE))).how["structured"]["labels"] == FEE["labels"]
