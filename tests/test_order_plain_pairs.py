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
