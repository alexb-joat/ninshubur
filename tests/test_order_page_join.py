# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Ways of reading a page that were built apart, together on one page: a page about one single thing (``shown.one_thing``) for an order whose
name is a title, with loose lines and plain tables, and with a price in whole euros."""
from __future__ import annotations

import pytest

from ninshubur.explorer import extract

BASE = "https://yard.example/things/7"
STR, MUST = {"type": "str"}, {"type": "str", "required": True}


def read(body: str, prop: str = "name", **more) -> list[dict]:
    fields = {"name": MUST, "url": {"type": "url", "required": True}, "metal": MUST, "weight": STR, **more}
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": prop, "url": "url"}}}
    return extract.extract(f"<html lang=de><body>{body}</body></html>".encode(), BASE, "text/html", extract.sent_how(how, fields))["mapped"]


WANT = {"name": "Tenor bell", "url": BASE, "metal": "bronze", "weight": "412 kg"}
FACTS = "<ul><li>Metal: bronze</li><li>Weight: 412 kg</li></ul>"


@pytest.mark.parametrize("prop", ["name", "title", "headline", "legalName"])
def test_a_page_about_one_thing_gives_its_record_whatever_property_names_it(prop):
    assert read(f"<h1>Tenor bell</h1>{FACTS}", prop) == [WANT]


def test_a_page_about_one_thing_gives_its_price_in_whole_euros():
    body = f"<h1>Tenor bell</h1>{FACTS}<p>Price: 7.350 €</p><h2>Also</h2><p>Bell rope 12,50 €</p>"
    assert read(body, price={"type": "money"}) == [{**WANT, "price": "7350 €"}]
    assert read(body.replace("12,50 €", "on request"), price={"type": "money"}) == [{**WANT, "price": "7.350 €"}]


LOOSE = "Metal: bronze<br>Weight: 412 kg<br>"
TABLE = "<table><tr><td>Metal</td><td>bronze</td></tr><tr><td>Weight</td><td>412 kg</td></tr></table>"


@pytest.mark.parametrize("facts", [
    LOOSE, f"<div>{LOOSE}<p>Seen from the yard.</p></div>", TABLE, "<b>Metal:</b> bronze<br><b>Weight:</b> 412 kg<p>Hung in the tower.</p>"])
def test_a_page_about_one_thing_reads_loose_lines_and_plain_tables(facts):
    assert read(f"<h1>Tenor bell</h1>{facts}") == [WANT]


@pytest.mark.parametrize("line", [
    "Owner: Anna Kowalski<br>", "Keeper: Tom Reed<br>", "<b>Seller:</b> Anna Kowalski<br>", "by Anna Kowalski<br>", "Ask Anna for a visit<br>",
    "Phone: +44 1632 960123<br>", "Name: Anna Kowalski<br>", "Born: 1950<br>", "Metal: iron<br>",
    "<table><tr><td>Metal</td><td>iron</td></tr><tr><td>Weight</td><td>90 kg</td></tr></table>",
    "<table><tr><td>Owner</td><td>Anna Kowalski</td></tr><tr><td>Metal</td><td>bronze</td></tr></table>",
])
@pytest.mark.parametrize("facts", [FACTS, LOOSE])
def test_a_loose_line_about_a_person_or_with_a_second_value_stops_the_record(facts, line):
    assert read(f"<h1>Tenor bell</h1>{facts}<p>Hung in the tower.</p>{line}") == []


@pytest.mark.parametrize("facts", [FACTS, LOOSE])
def test_the_same_page_with_a_harmless_loose_line_gives_its_record(facts):
    # a plain loose line leaves every loose line unread (all or nothing), so facts that stand in loose lines are gone with it
    assert read(f"<h1>Tenor bell</h1>{facts}<p>Hung in the tower.</p>Seen from the yard.<br>") == ([] if facts == LOOSE else [WANT])
