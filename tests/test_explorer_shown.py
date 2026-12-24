# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an order reads from the labels a page shows (``ninshubur/explorer/shown.py``), on pages about things no rehearsal has."""
from __future__ import annotations

import json
import time

import pytest

from ninshubur.explorer import extract, shown

BASE = "https://boats.example/list"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "hull": {"type": "str"}, "price": {"type": "money"}, "built": {"type": "date"}}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url", "price": "offers.price"}}}


def read(body: str, *, fields=FIELDS, how=HOW, base=BASE) -> list[dict]:
    return extract.extract(f"<html><body>{body}</body></html>".encode(), base, "text/html", extract.sent_how(how, fields))["mapped"]


def ld(name: str, **more) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@type": "Product", "name": name, **more})}</script>'


OWN = ld("Skiff", url=BASE)


# -- a page about one thing ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts", [
    "<table><tr><th>Hull</th><td>larch</td></tr><tr><th>Price</th><td>£40</td></tr></table>",
    "<dl><dt>Hull</dt><dd>larch</dd><dt>Price:</dt><dd>£40</dd></dl>",
    "<dl><div><dt>Hull</dt><dd>larch</dd></div><div><dt>Price</dt><dd>£40</dd></div></dl>",
    "<ul><li><b>Hull:</b> larch</li><li>Price: £40</li></ul>",
    "<p>Hull: larch<br>Price: £40</p>",
])
def test_a_page_about_one_thing_gives_the_values_it_shows_with_a_label(facts):
    assert read(f"{OWN}<h1>Skiff</h1>{facts}") == [{"name": "Skiff", "url": BASE, "hull": "larch", "price": "£40"}]


def test_the_structured_data_is_kept_where_it_gives_a_value():
    page = f'{ld("Skiff", url=BASE, offers={"price": "35", "priceCurrency": "GBP"})}<h1>Skiff</h1><p>Price: £40</p>'
    assert read(page)[0]["price"] == "35 GBP"


@pytest.mark.parametrize("body", [
    "<p>Hull: larch</p><p>Hull: oak</p>",                                         # two values: none is picked
    "<p>Hull: larch Mast: ash</p>",                                               # where the first value ends is not said
    "<p hidden>Hull: larch</p>", '<p style="display: none">Hull: larch</p>',
    "<footer><p>Hull: larch</p></footer>", "<aside><p>Hull: larch</p></aside>",
    '<div><h3><a href="/punt">Punt</a></h3><p>Hull: larch</p></div>',             # another boat the page mentions
    "<ul><li>Hull: larch</li><li>Hull: larch</li><li>Hull: larch</li></ul>",      # a list's label
    "<p>Hull: <s>larch</s></p>", "<p>Hull: -</p>", f"<p>Hull: {'x' * 501}</p>", "<p>Hull number: 7</p>", "<p>Hull://larch</p>",
])
def test_a_label_that_does_not_surely_speak_of_the_page_s_thing_fills_nothing(body):
    assert read(f"{OWN}<h1>Skiff</h1>{body}") == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize("page", [
    f"{OWN}<h1>Boats we like</h1><p>Hull: larch</p>",                             # the page is about something else
    f'{ld("Skiff", url="https://boats.example/skiff")}<h1>Skiff</h1><p>Hull: larch</p>',
    f'{OWN}{ld("Punt")}<h1>Skiff</h1><p>Hull: larch</p>',
])
def test_the_labels_of_a_page_go_only_to_the_record_the_page_is_about(page):
    assert all("hull" not in r for r in read(page))


# -- a page that lists things ------------------------------------------------------------------------------------------------
HEAD = "<tr><th>Item</th><th>Hull</th><th>Asking price</th></tr>"


def test_a_table_with_a_row_of_headings_gives_a_record_a_row():
    got = read(f'<table>{HEAD}<tr><td><a href="/skiff">Skiff</a></td><td>larch</td><td>£40</td></tr><tr><td>Punt</td><td>—</td><td>£25</td></tr></table>')
    assert got == [{"name": "Skiff", "url": "https://boats.example/skiff", "hull": "larch", "price": "£40"}, {"name": "Punt", "url": BASE, "price": "£25"}]


def test_blocks_with_a_heading_each_give_a_record_each():
    card = "<div class=card><h3>{}</h3><ul><li>Hull: {}</li><li>Price: £{}</li></ul></div>"
    got = read(f"<h1>Boats</h1><div>{card.format('Skiff', 'larch', 40)}{card.format('Punt', 'oak', 25)}</div>")
    assert got == [{"name": "Skiff", "url": BASE, "hull": "larch", "price": "£40"}, {"name": "Punt", "url": BASE, "hull": "oak", "price": "£25"}]


@pytest.mark.parametrize("rows", [
    "<tr><td><s>Skiff</s> SOLD</td><td>larch</td><td>£40</td></tr>",              # the page takes it back
    "<tr><td>Skiff</td><td>larch</td></tr>", '<tr><td>Skiff</td><td colspan=2>larch</td></tr>',
    "<tr hidden><td>Skiff</td><td>larch</td><td>£40</td></tr>", "<tr><td></td><td>larch</td><td>£40</td></tr>",
])
def test_a_row_that_is_not_surely_a_record_gives_none(rows):
    assert read(f"<table>{HEAD}{rows}</table>") == []


@pytest.mark.parametrize("head", [
    "<th>Item</th><th>Hull</th><th>Email</th>",                                   # people and how to reach them
    "<th>Name</th><th>Hull</th><th>Mobile phone</th>",
    "<th>Item</th><th>Colour</th><th>Mast</th>",                                  # nothing the order asks for
    "<td>Item</td><td>Hull</td><td>Price</td>",                                   # no headings
    "<th>Ref</th><th>Hull</th><th>Price</th>",                                    # which column is the name is not said
])
def test_a_table_that_is_not_a_list_of_what_the_order_asks_for_is_not_read(head):
    assert read(f"<table><tr>{head}</tr><tr><td>Skiff</td><td>larch</td><td>£40</td></tr></table>") == []


def test_an_order_with_recipes_on_or_without_a_name_reads_no_labels():
    page = f"<table>{HEAD}<tr><td>Skiff</td><td>larch</td><td>£40</td></tr></table>"
    assert read(page) and read(page, how={**HOW, "recipes": "on"}) != read(page)
    assert read(page, how={**HOW, "structured": {"types": ["Product"], "map": {"price": "offers.price"}}}) == []


# -- labels and dates --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("field", "label", "same"), [
    ("hull", "Hull", True), ("fee_or_stipend", "Fee / stipend", True), ("fee_or_stipend", "Fee", True), ("application_deadline", "Apply by", True),
    ("application_deadline", "Closing date", True), ("place", "Where", True), ("number_of_rooms", "Rooms", True), ("licence", "License", True),
    ("styles", "Style", True), ("price", "Current price", True),
    ("application_deadline", "Application", False), ("start_date", "Date", False), ("price", "Shipping price", False), ("place", "Place of birth", False),
    ("size", "Size guide", False), ("house_price", "House", False), ("hull", "", False), ("date_of_birth", "Date", False),
])
def test_a_label_is_a_field_s_when_it_has_its_words(field, label, same):
    assert shown.matches(field, label) is same


@pytest.mark.parametrize(("written", "read_as"), [
    (["5/1/2027", "14/1/2027"], ["2027-01-05", "2027-01-14"]), (["5/1/2027", "1/14/2027"], ["2027-05-01", "2027-01-14"]),
    (["5/1/2027"], ["5/1/2027"]), (["14/1/2027", "1/14/2027"], ["14/1/2027", "1/14/2027"]), (["31/02/2027"], ["31/02/2027"]),
    (["1 March 2027", "February 1, 2027", "3rd Sept 2026"], ["2027-03-01", "2027-02-01", "2026-09-03"]), (["Rolling", "2027-03-01"], ["Rolling", "2027-03-01"]),
])
def test_a_date_is_read_when_the_list_itself_says_which_number_is_the_day(written, read_as):
    assert shown.dates(written) == read_as


def test_only_a_date_field_has_its_dates_rewritten():
    page = f"{OWN}<h1>Skiff</h1><p>Built: 1 March 2020</p><p>Hull: 1 March 2020</p>"
    assert read(page) == [{"name": "Skiff", "url": BASE, "built": "2020-03-01", "hull": "1 March 2020"}]


def test_a_long_text_beside_a_label_never_costs_the_record():
    fields = FIELDS | {n: {"type": "str"} for n in ("mast", "sail", "keel")}
    facts = "".join(f"<p>{n}: {c * 480}</p>" for n, c in (("Mast", "a"), ("Sail", "b"), ("Keel", "c")))
    [got] = read(f"{OWN}<h1>Skiff</h1><p>Hull: larch</p>{facts}", fields=fields)
    assert got["name"] == "Skiff" and got["hull"] == "larch" and len(got) == 5   # two of the three long ones have room
    rows = "<tr><th>Item</th><th>Hull</th><th>Mast</th><th>Sail</th><th>Keel</th></tr><tr><td>Skiff</td><td>larch</td>"
    [got] = read(f"<table>{rows}<td>{'a' * 480}</td><td>{'b' * 480}</td><td>{'c' * 480}</td></tr></table>", fields=fields)
    assert got["hull"] == "larch" and len(got) == 5


@pytest.mark.parametrize("field", ["contact", "phone", "contact_email", "seller_mobile"])
def test_no_label_for_reaching_a_person_is_read_even_when_a_field_has_its_name(field):
    page = f"{OWN}<h1>Skiff</h1><p>{field.replace('_', ' ').capitalize()}: Jo Example, 0123</p>"
    assert read(page, fields=FIELDS | {field: {"type": "str"}}) == [{"name": "Skiff", "url": BASE}]


# -- limits ------------------------------------------------------------------------------------------------------------------
def test_the_limits_are_the_reader_s():
    assert (shown.MAX_ROWS, shown.MAX_VALUE) == (extract.MAX_RECORDS, extract.MAPPED_CAPS["value"])


def test_the_names_are_left_out_of_a_large_request():
    fields = FIELDS | {f"a_field_with_a_long_name_{i}": {"type": "str"} for i in range(39)}
    assert "shown" not in extract.sent_how(HOW, fields)["structured"]
    assert extract.sent_how(HOW, FIELDS)["structured"]["shown"] == ["hull", "built"]


@pytest.mark.parametrize("body", [
    "<table>" + HEAD + "<tr><td>Skiff</td><td>larch</td><td>£4</td></tr>" * 20_000 + "</table>",
    "<dl>" + "<dt>Hull</dt><dd>larch</dd>" * 40_000 + "</dl>",
    "<div><h3>Skiff</h3><p>Hull: larch</p><p>Price: £4</p></div>" * 20_000,
    "<table>" * 150 + HEAD + "</table>" * 150, "<h3>Skiff</h3>" * 60_000, "<p>" + "Hull: " * 100_000 + "</p>",
])
def test_a_huge_page_is_read_in_seconds(body):
    t = time.monotonic()
    read(body)
    read(f"{OWN}<h1>Skiff</h1>{body}")
    assert time.monotonic() - t < 8
