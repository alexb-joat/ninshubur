# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The kinds of page an order reads by their labels alone (``ninshubur/explorer/shown.py``), on invented pages about bells, kites and mills, in
English, German, Spanish and Serbian; and the pages that must give nothing."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://bells.example/bells/tenor"
STR = {"type": "str"}
BELL = {"name": STR, "url": {"type": "url"}, "metal": STR, "price": {"type": "money"}, "weight": STR, "place": STR}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}}}


def read(body: str, *, fields=BELL, how=HOW, base=BASE, head: str = "") -> list[dict]:
    page = f"<html><head>{head}</head><body>{body}</body></html>".encode()
    return extract.extract(page, base, "text/html", extract.sent_how(how, fields))["mapped"]


def order(names: str, types: str = "Product", name: str = "name", **labels) -> dict:
    """An order's fields and its ``how``, for a list of field names."""
    fields = {n: {"type": "url"} if n == "url" else STR for n in names.split()}
    structured = {"types": [types], "map": {"name": name, "url": "url"}, **({"labels": labels} if labels else {})}
    return {"fields": fields, "how": {**HOW, "structured": structured}}


def ld(kind: str, **more) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@context": "https://schema.org", "@type": kind, **more})}</script>'


# -- a page about one thing, without structured data ---------------------------------------------------------------------------
FACTS = "<ul><li>Metal: bronze</li><li>Weight: 412 kg</li><li>Price: £900</li></ul>"
TENOR = {"name": "Tenor bell", "url": BASE, "metal": "bronze", "weight": "412 kg", "price": "£900"}


@pytest.mark.parametrize("facts", [
    FACTS, "<table><tr><th>Metal</th><td>bronze</td></tr><tr><th>Weight</th><td>412 kg</td></tr><tr><th>Price</th><td>£900</td></tr></table>",
    "<h2>Details</h2><dl><dt>Metal</dt><dd>bronze</dd><dt>Weight</dt><dd>412 kg</dd><dt>Price</dt><dd>£900</dd></dl><h2>Contact</h2><p>Place: Leeds</p>",
])
def test_a_page_about_one_thing_gives_its_record(facts):
    assert read(f"<nav><a href='/'>Home</a></nav><h1>Tenor bell</h1>{facts}<a href='/bells'>All bells</a>") == [TENOR]


def test_it_does_so_in_other_languages():
    got = read("<h1>Drachen „Bora“, 2 m</h1><p>Spannweite: 2 m<br>Stoff: Nylon</p>", **order("name url spannweite stoff"))
    assert got == [{"name": "Drachen „Bora“, 2 m", "url": BASE, "spannweite": "2 m", "stoff": "Nylon"}]
    got = read("<h1>Molino de Arriba</h1><dl><dt>Río</dt><dd>Tera</dd><dt>Siglo</dt><dd>XVIII</dd></dl>", **order("name url río siglo"))
    assert got == [{"name": "Molino de Arriba", "url": BASE, "río": "Tera", "siglo": "XVIII"}]


def test_the_thing_is_kept_without_the_way_to_reach_its_seller():
    got = read(f"<h1>Tenor bell, 1902</h1>{FACTS}<p>Phone: 0777 123456</p><p>Seller: Jane Roe</p><p>Place: 14 Mill Lane</p>")
    assert got == [TENOR | {"name": "Tenor bell, 1902"}]


@pytest.mark.parametrize("page", [
    "<h1>Contact</h1><p>Place: Leeds</p><p>Price: free</p>", "<h1>Our bells</h1><p>Place: Leeds</p><p>Metal: bronze</p>",
    "<h1>Über uns</h1><p>Place: Leeds</p><p>Metal: bronze</p>", "<h1>Visit us</h1><p>Place: Leeds</p><p>Price: £4</p>",
    "<h1>Alle Glocken</h1><p>Place: Leeds</p><p>Metal: bronze</p>",
    "<h1>Lunch menu</h1><p>Soup: £4</p><p>Bread: £2</p><p>Price: £6 for both</p>",                  # one label is too few
    "<h1>Tuning fees</h1><ul><li>Small: £40</li><li>Large: £90</li></ul>",
    "<h1>Jane Roe</h1><p>Place: Leeds</p><p>Price: £20</p><p>Phone: 0777 123456</p>",                # a person's page
    "<h1>Jane Roe, ringer</h1><p>Place: Leeds</p><p>Price: £20</p><p>Write to jane@mail.example</p><p>Email: jane@mail.example</p>",
    "<h1>Jane Roe</h1><p>Occupation: ringer</p><p>Place: Leeds</p><p>Price: £20</p>",
    "<h1>Call Jane on 0777 123456</h1><p>Place: Leeds</p><p>Metal: bronze</p>",
    "<h1>14 Mill Lane, Leeds</h1><p>Place: Leeds</p><p>Price: £900</p>",
    f"<h1><s>Tenor bell</s></h1>{FACTS}", f"<h1>Tenor bell</h1><h1>Treble bell</h1>{FACTS}",
    f"<h1>Bells</h1>{FACTS}<p>Metal: iron</p>",                                                      # facts of two things
    f"<h1>Tenor bell</h1><h2>You may also like</h2>{FACTS}", f"<h1>Tenor bell</h1><footer>{FACTS}</footer>",
])
def test_a_page_that_is_not_surely_about_one_thing_gives_nothing(page):
    assert read(page) == []


@pytest.mark.parametrize("head", [
    ld("ContactPage", name="x"), ld("CollectionPage", name="x"), ld("ProfilePage", mainEntity={"@type": "Person", "name": "Tenor Bell"}),
    ld("Person", name="Tenor Bell"), ld("Article", author={"@type": "Person", "name": "Mr Tenor Bell"}),
])
def test_what_the_page_says_it_is_goes_first(head):
    assert read(f"<h1>Tenor bell</h1>{FACTS}", head=head) == []
    assert read(f"<h1>Tenor bell</h1>{FACTS}", head=ld("Article", author={"@type": "Person", "name": "Jane Roe"})) == [TENOR]
