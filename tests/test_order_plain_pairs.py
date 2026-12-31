# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Facts a page writes without the usual marks: a table of plain cells, a label and its value in each row. A list of many things, of people or
of ways to reach them looks much the same, so each way to read such facts has at least as many cases that must give nothing. All names are made up."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://boats.example/skiff"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "hull": {"type": "str"}, "price": {"type": "money"}, "built": {"type": "str"},
          "place": {"type": "str"}}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url", "price": "offers.price"}}}
OWN = {"name": "Skiff", "url": BASE}


def read(body: str) -> list[dict]:
    return extract.extract(f"<html><body>{body}</body></html>".encode(), BASE, "text/html", extract.sent_how(HOW, FIELDS))["mapped"]


def page(facts: str, **more) -> list[dict]:
    return read(f'<script type="application/ld+json">{json.dumps({"@type": "Product", **OWN, **more})}</script><h1>Skiff</h1>{facts}')


def table(*rows: tuple[str, ...]) -> str:
    return "<table>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows) + "</table>"


# -- a table of plain cells ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts", [
    table(("Hull", "larch"), ("Built", "1999")),
    table(("Mast", "ash"), ("Hull", "larch"), ("", ""), ("Built", "1999")),
    table(("<b>Hull</b>", "larch"), ("<b>Built</b>", "<span>1999</span>")),
    table(("Hull:", "larch"), ("Built:", "1999")),
    f'<div><h2>Details</h2>{table(("Hull", "larch"), ("Built", "1999"))}</div>',
])
def test_a_table_of_plain_cells_is_read_as_labels_and_values(facts):
    assert page(facts) == [{**OWN, "hull": "larch", "built": "1999"}]


def test_a_colon_behind_every_label_is_enough_for_one_field():
    assert page(table(("Mast:", "ash"), ("Built:", "1999"))) == [{**OWN, "built": "1999"}]


def test_a_field_the_structured_data_fills_counts_as_a_label_of_the_order():
    got = page(table(("Price", "£40"), ("Built", "1999")), offers={"price": "40", "priceCurrency": "GBP"})
    assert got == [{**OWN, "price": "40 GBP", "built": "1999"}]


def test_blocks_with_a_plain_table_each_give_a_record_each():
    got = read("".join(f'<div><h2>{n}</h2>{table(("Hull", h), ("Built", y))}</div>' for n, h, y in (("Skiff", "larch", 1999), ("Punt", "oak", 2004))))
    assert [(r["name"], r["hull"], r["built"]) for r in got] == [("Skiff", "larch", "1999"), ("Punt", "oak", "2004")]


@pytest.mark.parametrize("facts", [
    table(("Item", "Price"), ("Hull", "£400"), ("Mast", "£90")),                   # a price list with its headings
    table(("Hull", "£400"), ("Place", "£90"), ("Oar", "on request")),              # and one without
    table(("Hull", "Price"), ("larch", "£400"), ("Built", "£90")),
    table(("Hull", "Colour"), ("larch", "red"), ("oak", "blue")),                  # headings the order doesn't know
    table(("Oak bench", "£40"), ("Hull", "£90")),
    table(("Hull", "larch")),                                                      # one row alone says too little
    table(("Hull", "larch"), ("Hull", "oak"), ("Built", "1999")),                  # a label twice: a list
    table(("Hull", "larch"), ("Built", "1999"), ("Punt", "oak", "2004")),          # three columns somewhere
    table(('<a href="/hull">Hull</a>', "larch"), ("Built", "1999")),               # a menu
    table(("Place", "Oakham"), ("Built", "1999"), ("Phone", "0777 123456")),       # whom to ask
    table(("Place:", "Oakham"), ("E-mail:", "a@b.example")),
    table(("Place", "Oakham"), ("Built", "1999"), ("Call", "0777 123456")),
    table(("Place", "Oakham"), ("Built", "1999"), ("Born", "1980")),               # a person's own facts
    table(("Place:", "Oakham"), ("Occupation:", "carpenter")),
    table(("Place", "Ana Novak"), ("Built", "Tom Reed")),                          # who does what
    f'<h2>Our team</h2>{table(("Place", "Oakham"), ("Built", "1999"))}',
    f'<footer>{table(("Place", "Oakham"), ("Built", "1999"))}</footer>', f'<nav>{table(("Place", "Oakham"), ("Built", "1999"))}</nav>',
    "<table><tr><th>Hull</th><th>Place</th></tr><tr><td>Built</td><td>Oakham</td></tr><tr><td>Hull</td><td>Barton</td></tr></table>",
])
def test_a_plain_table_that_may_be_a_list_or_about_a_person_gives_nothing(facts):
    assert page(facts) == [OWN]


# -- lines straight in the body --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts", [
    "Hull: larch<br>Built: 1999",
    "Hull: larch<br><br>Built: 1999<p>Come and see.</p>",
    "<b>Hull:</b> larch<br><b>Built:</b> <i>1999</i><hr>",
    "<span>Hull:</span> larch<br><span>Built: 1999</span>",
    "<div>Hull: larch<p>A boat for two.</p>Built: 1999</div>",
    "<section>Hull: larch<br>Built: 1999</section>",
    "<img src=x>Hull: larch<h2>Details</h2>Built: 1999",
    "<b>£40</b><p>Hull: larch</p><p>Built: 1999</p>",                              # another line stops loose lines only
])
def test_lines_straight_in_the_body_are_read(facts):
    assert page(facts) == [{**OWN, "hull": "larch", "built": "1999"}]


def test_blocks_with_loose_lines_each_give_a_record_each():
    got = read("".join(f"<div><h2>{n}</h2>Hull: {h}<br>Built: {y}</div>" for n, h, y in (("Skiff", "larch", 1999), ("Punt", "oak", 2004))))
    assert [(r["name"], r["hull"], r["built"]) for r in got] == [("Skiff", "larch", "1999"), ("Punt", "oak", "2004")]


@pytest.mark.parametrize("facts", [
    "Hull: larch<br>Hull: oak", "Hull: larch<p>Hull: oak</p>",                     # two values
    "Hull: larch Built: 1999", "Hull: larch\nBuilt: 1999",                         # one line for a reader
    "Hull:<br>larch", "Hull: <del>larch</del>", "Hull: <span hidden>larch</span>", '<div hidden>Hull: larch<p>x</p></div>',
    "Hull: larch<br>" * 3,                                                         # a list's label
    "Hull: larch <a href='/punt'>like the Punt</a>",
    "<a href='/punt'>Punt</a><br>Hull: oak",                                       # another boat
    "Delivery<br>Place: Oakham", "<b>Related boats</b><br>Hull: oak", "<b>Our team</b><br>Ana Novak<br>Place: Oakham",
    "You may also like<br>Hull: oak", "<h2>Our team</h2>Place: Oakham<br>Built: 1999",
    "Seller: Ana Novak<br>Place: Oakham", "Phone: 0777 123456<br>Place: Oakham", "Ring 0777 123456<br>Place: Oakham",
    "Born: 1980<br>Place: Oakham", "Occupation: carpenter<br>Place: Oakham", "Sold by Ana Novak<br>Place: Oakham",
    "Place: Oakham<br>Phone: 0777 123456", "Town: Oakham<br>Contact: Ana Novak",     # where the person is, not the thing
    "Place: Ana Novak, a@b.example", "Place: 7 Mill Lane",
    "<nav>Hull: larch<br>Built: 1999</nav>", "<footer>Place: Oakham<br>Built: 1999</footer>", "<aside>Hull: larch<p>x</p>Built: 1999</aside>",
])
def test_loose_lines_of_something_else_or_of_a_person_give_nothing(facts):
    assert page(facts) == [OWN]


def test_a_loose_line_before_the_heading_is_not_read():
    data = f'<script type="application/ld+json">{json.dumps({"@type": "Product", **OWN})}</script>'
    assert read(f"{data}Place: Oakham<br>Built: 1999<h1>Skiff</h1><p>A boat.</p>") == [OWN]


def test_blocks_of_people_in_loose_lines_give_no_records():
    got = read("".join(f"<div><h2>{n}</h2>Place: Oakham<br>Built: 1999<br>Phone: 0777 12345{i}</div>" for i, n in enumerate(("Ana Novak", "Tom Reed"))))
    assert got == []
    got = read("".join(f"<div><h2>{n}</h2>Place: Oakham<br>Built: 1999<br>Occupation: joiner</div>" for n in ("Ana Novak", "Tom Reed")))
    assert got == []


@pytest.mark.parametrize("head", ["<b>Punt:</b><br>", "<strong>Punt :</strong><br>", "Related products:<br>Punt<br>", "<b>Similar items:</b><br>",
                                  "You may also like:<br>"])
def test_a_colon_after_a_bold_line_or_the_name_of_a_part_still_ends_the_loose_lines(head):
    assert page(f"{head}Price: 900 €<br>Hull: oak<br>") == [OWN]


def test_a_bold_label_with_its_value_on_the_same_line_is_still_read():
    assert page("<b>Hull:</b> larch<br><b>Built: 1999</b><br>") == [{**OWN, "hull": "larch", "built": "1999"}]


HEADS = ["Treble bell:", "<b>Treble bell</b>:", "<u>Treble bell:</u>", "<i>Treble bell</i>", "<font size=5>Treble bell</font>", "More bells:",
         "Ähnliche Artikel:", "Produits similaires :", "Related products::", "Sold last year", "Ещё колокола", "Our other bell."]


OTHER = [*HEADS, "See also: Treble bell", "Next lot: Treble bell", "Related: Treble bell", "Siehe auch: Treble bell", "Voir aussi : Treble bell",
         "Следующий: Treble bell", "Our other bell is here.", "Skiff", "---", "***", "90 x 80 cm", "- oiled", "A fine old boat.", "£40",
         "Condition:", "Seen it? <a href='/punt'>Punt</a>"]


@pytest.mark.parametrize("line", OTHER)
@pytest.mark.parametrize("facts", ["Hull: larch<br>{0}<br>Price: 900 €<br>", "{0}<br>Price: 900 €<br>Hull: larch<br>",
                                   "Price: 900 €<br>Hull: larch<br>{0}<br>", "Hull: larch<br><br>{0}<br><br>Price: 900 €<br>",
                                   "Hull: larch<hr>{0}<br>Price: 900 €<br>"])
def test_one_line_that_is_no_label_and_value_leaves_every_loose_line_unread(facts, line):
    assert page(facts.format(line)) == [OWN]


def test_the_blocks_are_read_whatever_the_loose_lines_are():
    assert page("Hull: larch<br>A fine old boat.<br><p>Price: 900 €</p>") == [{**OWN, "price": "900 €"}]


@pytest.mark.parametrize("person", ["Phone: 060 1234567", "Contact: Ana Novak", "Owner: Ana Novak", "Seller: Ana Novak"])
@pytest.mark.parametrize("lines", ["Town: Lipa<br>Collect soon<br>{0}<br>", "Town: Lipa<br>{0}<br>", "{0}<br>Town: Lipa<br>",
                                   "Town: Lipa<br>Collect soon<br><h4>Details</h4>{0}<br>"])
def test_a_line_about_a_person_stops_a_block_s_record_wherever_it_stands(lines, person):
    facts = "<p>Hull: larch</p>" + lines.format(person)
    assert read("".join(f"<div><h2>{n}</h2>{facts}</div>" for n in ("Oak bench", "Pine stool"))) == []
