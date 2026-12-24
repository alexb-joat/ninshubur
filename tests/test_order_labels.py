# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An order's own labels (``how.structured.labels``): the person names the label a site uses for a field, and it is read as written.
The pages are invented."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer import extract, shown
from ninshubur.orders import OrderError, parse

BASE = "https://boats.example/list"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "hull": {"type": "str"}, "charge": {"type": "str"}, "spot": {"type": "str"}}
MAP = {"name": "name", "url": "url"}


def how_with(labels: dict | None, **more) -> dict:
    block = {"types": ["Product"], "map": {**MAP, **more}}
    return {"recipes": "off", "person_fields": "off", "structured": {**block, "labels": labels} if labels else block}


def read(body: str, labels: dict | None, *, fields=FIELDS, how=None) -> list[dict]:
    return extract.extract(f"<html><body>{body}</body></html>".encode(), BASE, "text/html",
                           extract.sent_how(how or how_with(labels), fields))["mapped"]


def one(facts: str, labels: dict | None, **kw) -> dict:
    """The record of a page about one boat."""
    own = f'<script type="application/ld+json">{json.dumps({"@type": "Product", "name": "Skiff", "url": BASE})}</script>'
    [rec] = read(f"{own}<h1>Skiff</h1>{facts}", labels, **kw)
    return {k: v for k, v in rec.items() if k not in ("name", "url")}


def order(labels, *, fields=None, recipes="off", mapping=None) -> orders.Order:
    return parse(yaml.safe_dump({
        "id": "boats", "title": "Boats", "question": "Which boats are there?", "fields": fields or FIELDS,
        "where": {"sites": ["boats.example"], "search": [], "sources": []},
        "how": {"structured": {"types": ["Product"], "map": mapping or MAP, "labels": labels}, "recipes": recipes, "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False, allow_unicode=True))


def refusal(labels, **kw) -> str:
    with pytest.raises(OrderError) as e:
        order(labels, **kw)
    return str(e.value)


# -- what is read ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts", [
    "<table><tr><th>Money</th><td>£40</td></tr></table>", "<dl><dt>Money</dt><dd>£40</dd></dl>", "<p>MONEY: £40</p>",
])
def test_a_label_the_order_names_fills_its_field(facts):
    assert one(facts, None) == {}
    assert one(facts, {"charge": ["Money"]}) == {"charge": "£40"}


def test_a_label_may_be_a_question_and_is_matched_as_a_whole():
    fields = FIELDS | {"cats": {"type": "str"}}
    assert one("<dl><dt>OK with cats?</dt><dd>Yes</dd></dl>", {"cats": ["OK with cats?"]}, fields=fields) == {"cats": "Yes"}
    assert one("<dl><dt>OK with cats and dogs?</dt><dd>Yes</dd></dl>", {"cats": ["OK with cats?"]}, fields=fields) == {}
    assert one("<p>Money back: 30 days</p>", {"charge": ["Money"]}) == {}


def test_two_different_values_for_one_field_give_an_empty_cell():
    labels = {"charge": ["Money", "To pay"]}
    assert one("<p>Money: £40</p><p>To pay: £50</p>", labels) == {}
    assert one("<p>Money: £40</p><p>Charge: £50</p>", labels) == {}
    assert one("<p>Money: £40</p><p>To pay: £40</p>", labels) == {"charge": "£40"}
    table = "<table><tr><th>Name</th><th>Hull</th><th>Money</th><th>To pay</th></tr>" + "<tr><td>Skiff</td><td>oak</td><td>£40</td><td>£50</td></tr></table>"
    assert all("charge" not in r for r in read(table, labels, fields={k: v for k, v in FIELDS.items() if k != "spot"}))


def test_the_structured_data_still_comes_first():
    own = f'<script type="application/ld+json">{json.dumps({"@type": "Product", "name": "Skiff", "url": BASE, "award": "£35"})}</script>'
    [rec] = read(f"{own}<h1>Skiff</h1><p>Money: £40</p>", None, how=how_with({"charge": ["Money"]}, charge="award"))
    assert rec["charge"] == "£35"


ROWS = "<tr><td><a href='/skiff'>Skiff</a></td><td>larch</td><td>£40</td></tr><tr><td><a href='/punt'>Punt</a></td><td>oak</td><td>£50</td></tr>"
SMALL = {k: v for k, v in FIELDS.items() if k != "spot"}


def test_the_column_that_holds_the_names_can_be_named():
    table = f"<table><tr><th>Description</th><th>Hull</th><th>Money</th></tr>{ROWS}</table>"
    assert read(table, {"charge": ["Money"]}, fields=SMALL) == []
    assert read(table, {"charge": ["Money"], "name": ["Description"]}, fields=SMALL) == [
        {"name": "Skiff", "url": "https://boats.example/skiff", "hull": "larch", "charge": "£40"},
        {"name": "Punt", "url": "https://boats.example/punt", "hull": "oak", "charge": "£50"}]


@pytest.mark.parametrize("head", [
    "<th>Family</th><th>First name</th><th>Money</th>", "<th>Family</th><th>Given name</th><th>Money</th>",   # people
    "<th>Family</th><th>Name</th><th>Money</th>",                                                             # two columns of names
    "<th>Family</th><th>Phone</th><th>Money</th>",
])
def test_a_named_column_of_names_does_not_open_a_table_of_people(head):
    assert read(f"<table><tr>{head}</tr>{ROWS}</table>", {"charge": ["Money"], "name": ["Family"]},
                fields={k: FIELDS[k] for k in ("name", "url", "charge")}) == []


def test_blocks_with_a_heading_each_use_the_named_labels():
    cards = "".join(f"<div><h3>{n}</h3><p>Hull: oak</p><p>Money: {m}</p></div>" for n, m in (("Skiff", "£40"), ("Punt", "£50")))
    assert [r.get("charge") for r in read(cards, {"charge": ["Money"]}, fields=SMALL)] == ["£40", "£50"]


# -- nothing about a person ----------------------------------------------------------------------------------------------------
PERSONS = ["Seller", "Sellers", "Owner's name", "Phone", "Contact", "Contact us", "E-mail", "Email address", "WhatsApp", "Posted by", "Sold by", "Author",
           "Artist", "Street", "Address", "Postcode", "Verkäufer", "Telefon", "Продавец", "First name", "Full name", "Surname", "Family name",
           "Director", "Photographer", "Handler"]


@pytest.mark.parametrize("label", PERSONS)
def test_a_label_for_a_person_or_how_to_reach_one_is_refused(label):
    assert refusal({"charge": ["Money", label]}) == (
        f"how.structured.labels.charge: {label!r} names a person, an address or a way to reach someone, and an order reads none of these; leave it out")
    # and the reader does not take it either, should a block get past the order's check
    assert one(f"<p>{label}: Jane Roe</p>", {"charge": [label]}) == {}
    assert read(f"<table><tr><th>{label}</th><th>Hull</th><th>Money</th></tr>{ROWS}</table>", {"name": [label], "charge": ["Money"]}, fields=SMALL) == []


@pytest.mark.parametrize("field", ["seller", "phone", "contact_email", "sold_by", "author", "street"])
def test_a_field_for_a_person_gets_no_labels(field):
    fields = FIELDS | {field: {"type": "str"}}
    assert refusal({field: ["From"]}, fields=fields) == (
        f"how.structured.labels: the field {field!r} is for a person, an address or a way to reach someone, and an order reads none of these")
    assert one("<p>From: Jane Roe</p>", {field: ["From"]}, fields=fields) == {}


@pytest.mark.parametrize("value", ["jane@mail.example", "0777 123456", "12 Elm Street, York", "Knez Mihailova 12", "YO1 7HH"])
def test_a_value_that_reaches_a_person_or_gives_a_street_stays_empty(value):
    assert one(f"<p>Location: {value}</p>", {"spot": ["Location"]}) == {}


def test_a_place_s_label_brings_the_checks_for_a_place_in_every_layout():
    labels = {"spot": ["Location"], "charge": ["Money"]}
    fields = {k: FIELDS[k] for k in ("name", "url", "spot", "charge")}
    table = "<table><tr><th>Name</th><th>Location</th><th>Money</th></tr><tr><td>Skiff</td><td>Knez Mihailova 12</td><td>£4</td></tr></table>"
    cards = "".join(f"<div><h3>{n}</h3><p>Location: Knez Mihailova 12</p><p>Money: £4</p></div>" for n in ("Skiff", "Punt"))
    for page in (table, cards):
        found = read(page, labels, fields=fields)
        assert found and all("spot" not in r and r["charge"] == "£4" for r in found)


# -- the order's file ----------------------------------------------------------------------------------------------------------
def test_an_order_keeps_its_labels_and_one_without_is_as_it_was():
    o = order({"charge": ["Money ", "To pay"], "name": ["Vessel"]})
    assert o.how["structured"]["labels"] == {"charge": ["Money", "To pay"], "name": ["Vessel"]}
    assert parse(orders.render(o)) == o
    for none in (None, {}):
        plain = order(none)
        assert plain.how["structured"] == {"types": ["Product"], "map": MAP}
        assert json.dumps(extract.sent_how(plain.how, plain.fields)) == (
            '{"structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}, "shown": ["hull", "charge", "spot"]}, '
            '"recipes": "off", "person_fields": "off"}')


def test_labels_can_be_edited_from_the_command_line():
    o = orders.edited(order(None), ['how.structured.labels.charge=["Money"]'])
    assert o.how["structured"]["labels"] == {"charge": ["Money"]}
    assert "labels" not in orders.edited(o, ["how.structured.labels="]).how["structured"]


@pytest.mark.parametrize(("labels", "says"), [
    (["Money"], "how.structured.labels must be a mapping, got list"),
    ({"cost": ["Money"]}, "how.structured.labels: 'cost' is not a declared field (fields: name, url, hull, charge, spot)"),
    ({"charge": "Money"}, "how.structured.labels.charge must list 1 to 5 labels as the page writes them, such as [Money]"),
    ({"charge": []}, "how.structured.labels.charge must list 1 to 5 labels as the page writes them, such as [Money]"),
    ({"charge": ["a"] * 6}, "how.structured.labels.charge must list 1 to 5 labels as the page writes them, such as [Money]"),
    ({"charge": [True]}, "how.structured.labels.charge: True must be text of 1 to 40 characters on one line; put quotes around it"),
    ({"charge": ["x" * 41]},
     f"how.structured.labels.charge: {'x' * 41!r} must be text of 1 to 40 characters on one line; put quotes around it"),
    ({"charge": ["Mon\ney"]}, "how.structured.labels.charge: 'Mon\\ney' must be text of 1 to 40 characters on one line; put quotes around it"),
    ({"charge": ["To the?"]}, "how.structured.labels.charge: 'To the?' has no word that tells it from another label"),
    ({"charge": ["Money"], "hull": ["money:"]},
     "how.structured.labels: 'money:' is named for both charge and hull; a label can fill two fields only when one is a text and the other an int, "
     "a float or a money, or when how.structured.parts says which text takes the time, or what stands before and after the dash: "
     "{charge: time} or {charge: before, hull: after}"),
    ({"url": ["Page"]}, "how.structured.labels: 'url' is a link, and links are not read from a label"),
])
def test_a_block_that_cannot_work_is_refused_with_the_reason(labels, says):
    assert refusal(labels) == says


def test_labels_and_recipes_do_not_go_together():
    assert refusal({"charge": ["Money"]}, recipes="on") == (
        "how.structured.labels is not read with how.recipes: on; leave one of them out")


def test_a_block_too_large_to_be_sent_is_refused_and_not_dropped():
    fields = FIELDS | {f"field_{i}": {"type": "str", "max": 40} for i in range(12)}
    labels = {f"field_{i}": [f"A label with quite a few words, {i}{k}" for k in "abc"] for i in range(12)}
    text = refusal(labels, fields=fields)
    m = re.fullmatch(r"how\.structured with its labels takes ([\d,]+) characters, ([\d,]+) over the 1,200 the page reader is sent \(a letter outside "
                     r"ASCII counts as 6\); name fewer or shorter labels, or map fewer fields", text)
    assert m and int(m[1].replace(",", "")) - 1200 == int(m[2].replace(",", ""))


def test_the_largest_block_that_is_taken_is_sent_whole():
    labels = {"charge": ["m" * 40], "hull": ["h" * 40], "spot": ["Где находится"]}
    o = order(labels)
    sent = extract.sent_how(o.how, o.fields)["structured"]
    assert sent["labels"] == labels and sent["shown"] == ["hull", "charge", "spot"]


def test_the_limits_are_the_reader_s():
    assert orders.LABEL_MAX == shown.MAX_LABEL


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_order_page_keeps_the_labels_it_does_not_show():
    """The form of an order's page writes the order anew: what it has no box for must come through, and follow a renamed field."""
    js = (Path(orders.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    parts = [js[js.index("  function formFrom(o)"):js.index("  const dirty = ")]]
    o = order({"charge": ["Money"], "hull": ["Built of"]}).to_data()
    run = f"""const split = (s) => String(s).split(',').map((x) => x.trim()).filter(Boolean), lines = (s) => String(s).split('\\n').filter(Boolean),
  num = Number;
{parts[0]}
const o = {json.dumps(o)}; const f = formFrom(o); const same = toBody(f).how.structured;
f.fields = f.fields.filter((r) => r.name !== 'hull'); const less = toBody(f).how.structured;
console.log(JSON.stringify([same, less, 'labels' in toBody(formFrom({{...o, how: {{structured: {{types: ['Product'], map: {{}}}}}}}})).how.structured]));"""
    out = subprocess.run(["node", "-e", run], capture_output=True, text=True, timeout=30, check=True)
    same, less, none = json.loads(out.stdout)
    assert same == o["how"]["structured"] and less["labels"] == {"charge": ["Money"]} and none is False
