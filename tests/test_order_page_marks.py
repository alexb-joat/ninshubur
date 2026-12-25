# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A whole number in groups of three with its unit (``3.418 m``) has two readings; the page's other numbers or its language can leave one.
The pages are invented."""
from __future__ import annotations

import pytest

from ninshubur import orders
from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields

BASE = "https://peaks.example/list"


def read(cell, lang="", around="", field="height_m", kind="float", ld=False):
    """What an order's number field holds for one row of a page with ``around`` in its text, or for markup beside that text."""
    path = {"map": {"name": "name", "url": "url", field: "height"}} if ld else {"map": {"name": "name", "url": "url"}, "labels": {field: ["Size"]}}
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Mountain"], **path}}
    o = orders.parse(__import__("yaml").safe_dump({
        "id": "peaks", "title": "Peaks", "question": "How high?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url"}, field: {"type": kind}},
        "where": {"sites": ["peaks.example"]}, "how": how, "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    script = f'<script type="application/ld+json">{{"@type": "Mountain", "name": "Horn", "url": "{BASE}", "height": "{cell}"}}</script>' if ld else ""
    table = "" if ld else f'<table><tr><th>Name</th><th>Size</th></tr><tr><td><a href="/1">Horn</a></td><td>{cell}</td></tr></table>'
    page = f'<html{f" lang={lang}" if lang else ""}><head>{script}</head><body><h1>Horn</h1>{table}<p>{around}</p></body></html>'
    [rec] = extract.extract(page.encode(), BASE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    return read_fields(o, rec)[0].get(field)


@pytest.mark.parametrize("lang", ["de", "de-AT", "it", "nl", "da", "pt-BR", "tr", "es-ES"])
def test_a_language_with_a_decimal_comma_needs_a_number_of_the_page(lang):
    """A shop's length of 3.418 m stands on German pages too, so the language alone does not say it."""
    assert read("3.418 m", lang) is None
    assert read("3.418 m", lang, "12,5 km") == 3418.0
    assert read("3.418 m", lang, "12,5 km", kind="int") == 3418


@pytest.mark.parametrize("lang,around,want", [
    ("de", "", None), ("fr", "", None), ("pl", "", None), ("", "12,5 km", None), ("", "Bilet 4,50 zł", None), ("en", "12,5 km", None),
    ("en-ZA", "", None), ("en", "£4,50", None), ("en", "£19,300", 3418), ("en", "", 3418), ("en-GB", "12.5 km", 3418), ("", "", 3418), ("ja", "", 3418)])
def test_a_comma_in_a_whole_number_field_where_decimals_have_one(lang, around, want):
    assert read("3,418 m", lang, around, kind="int") == want
    assert read("3,418", lang, around, kind="int") == want                  # also without its unit
    assert read("3,418", lang, around) is read("-3,418", lang, around) is None   # and a float field never guesses


def test_another_number_of_the_page_settles_it():
    assert read("3.418 m", around="Der Weg ist 12,5 km lang.") == 3418.0
    assert read("3,418 m", "en", "The path is 12.5 km long.") == 3418.0
    assert read("3,418 m", "en-GB", "Tickets £4.50") == 3418.0


@pytest.mark.parametrize("cell,lang,around", [
    # nothing says it, or a language with two customs
    ("3.418 m", "", ""), ("3.418 m", "en", ""), ("3,418 m", "en", ""), ("3.418 m", "es", ""), ("3.418 m", "de-CH", ""), ("3.418 m", "es-MX", ""),
    # a shop writes one and a quarter kilos that way, whatever stands beside it
    ("1.250 kg", "de", ""), ("1.250 l", "it", ""), ("1.250 kg", "de", "Anhänger 7,5 t"), ("1.500 l", "de", "Flasche 0,5 l"), ("1,250 kg", "en", "12.5 km"),
    # a price says nothing about a length
    ("3.418 m", "de", "Eintritt 4,50 €"),
    # the page writes decimals with the same mark, or both ways
    ("3.418 m", "de", "Gewicht 0.250 kg"), ("3.418 m", "de", "Der Weg ist 12.5 km lang."), ("3.418 m", "en", "Weight 12,5 kg and 12.5 kg"),
    ("3.418 m", "de", "ab 4.50 €"), ("3,418 m", "de", ""), ("3,418 m", "de", "12.5 km"), ("3.418 m", "en", "12,5 km"), ("3,418 m", "en", "12,5 km and 4.5 km"),
    ("3,418 m", "", "12.5 km"),
    # a list, not a decimal
    ("3.418 m", "", "rooms 4,5 and pages 12,14"),
    # more than one number, or none that is grouped
    ("3.418 – 3.420 m", "de", ""), ("3.4181 m2", "de", "")])
def test_without_one_clear_custom_it_stays_empty(cell, lang, around):
    assert read(cell, lang, around, field="weight_kg" if "kg" in cell else "volume_l" if "l" in cell else "height_m") is None


def test_a_number_only_the_markup_writes_is_not_settled_by_the_page():
    """Markup writes decimals with a point in every language."""
    assert read("3.418 m", "de", "Weg 12,5 km", ld=True) is None
    assert read("3.418 m", "de", "Höhe: 3.418 m, Weg 12,5 km", ld=True) == 3418.0


def test_every_other_number_is_read_as_before():
    assert read("12,5 m", "de") == 12.5
    assert read("3418", "de") == 3418.0
    assert read("0.418 m", "de") == 0.418
    assert read("3.418", "de") == 3.418   # alone it is the plain form the strict reading takes


def test_a_large_order_is_sent_without_the_names_of_its_numbers():
    how = {"structured": {"types": ["Thing"], "map": {"name": "name"}}}
    few = {"name": {"type": "str"}, "size": {"type": "float"}}
    assert extract.sent_how(how, few)["structured"]["numbers"] == ["size"]
    fields = {"name": {"type": "str"}, **{f"a_long_name_for_a_field_{i:02}": {"type": "int"} for i in range(34)}}
    sent = extract.sent_how(how, fields)["structured"]
    assert "numbers" not in sent and len(sent["shown"]) == 34
