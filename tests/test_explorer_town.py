# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The town of the shop, shelter or other place a page is of, for a field for a town that is still empty (``extract._town``). Invented pages."""
from __future__ import annotations

import json
import time

import pytest

from ninshubur.explorer import extract

BASE = "https://boats.example/skiff"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "hull": {"type": "str"}, "town": {"type": "str"}}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}}}
ADDRESS = {"@type": "PostalAddress", "streetAddress": "12 Elm Street", "addressLocality": "York", "postalCode": "YO1 7HH"}
SHOP = {"@type": "Store", "name": "Oar & Co", "address": ADDRESS}
SKIFF = {"@type": "Product", "name": "Skiff", "url": BASE}


def read(*blobs, body="<h1>Skiff</h1>", fields=FIELDS, how=HOW, base=BASE) -> list[dict]:
    lds = "".join(f'<script type="application/ld+json">{json.dumps(b)}</script>' for b in blobs)
    return extract.extract(f"<html><body>{lds}{body}</body></html>".encode(), base, "text/html", extract.sent_how(how, fields))["mapped"]


def town(*blobs, **kw) -> str | None:
    [rec] = read(SKIFF, *blobs, **kw)
    assert "Elm" not in json.dumps(rec) and "YO1" not in json.dumps(rec)   # never the street
    return rec.get("town")


@pytest.mark.parametrize("kind", ["Store", "LocalBusiness", "AnimalShelter", "https://schema.org/BikeStore", ["Organization", "LocalBusiness"], "Library"])
def test_the_town_of_the_one_business_on_the_page_fills_an_empty_field(kind):
    assert town({**SHOP, "@type": kind}) == "York"


@pytest.mark.parametrize("field", ["town", "city", "place", "location"])
def test_only_fields_for_a_town_take_it(field):
    fields = {**{k: v for k, v in FIELDS.items() if k != "town"}, field: {"type": "str"}, "region": {"type": "str"}, "birth_place": {"type": "str"}}
    assert read(SKIFF, SHOP, fields=fields) == [{"name": "Skiff", "url": BASE, field: "York"}]


@pytest.mark.parametrize("blobs", [
    [{"@graph": [{"@id": "#shop", **SHOP, "address": {"@id": "#where"}}, {"@id": "#where", **ADDRESS}]}],          # told through a pointer
    [SHOP, SHOP],                                                                                                  # told twice
    [SHOP, {"@type": "Product", "name": "Skiff", "url": BASE, "offers": {"@type": "Offer", "seller": {"@type": "Organization", "name": "Oar & Co"}}}],
    [{"@graph": [{"@id": "#shop", **SHOP}, {"@type": "Offer", "seller": {"@id": "#shop"}, "availableAtOrFrom": {"@id": BASE + "#shop"}}]}],
    [SHOP, {"@type": "Organization", "name": "Boat Guild", "address": {"addressLocality": "york"}}],               # the same town once more
    [{**SHOP, "employee": {"@type": "Person", "name": "Jane Roe", "address": {"addressLocality": "Leeds"}}}],      # a person's town is not looked at
])
def test_one_business_told_in_other_ways(blobs):
    assert town(*blobs) == "York"


@pytest.mark.parametrize("blobs", [
    [{**SHOP, "@type": "Organization"}], [{**SHOP, "@type": "Person"}], [{**SHOP, "@type": ["Store", "Person"]}], [{**SHOP, "@type": "Place"}],
    [{**SHOP, "@type": "RealEstateAgent"}], [{**SHOP, "@type": "TravelAgency"}],                                   # what they offer is elsewhere
    [{"@type": "Person", "name": "Jane Roe", "worksFor": SHOP}],
    [{"@graph": [{"@id": "#a", **SHOP}, {"@id": "#a", "@type": "Person", "name": "Jane Roe"}]}],                   # the shop's id is a person's
    [{**SHOP, "address": "12 Elm Street, York"}], [{**SHOP, "address": [ADDRESS, {**ADDRESS, "addressLocality": "Leeds"}]}],
    [{**SHOP, "address": {**ADDRESS, "addressLocality": ["York", "Leeds"]}}], [{**SHOP, "address": {"streetAddress": "12 Elm Street"}}],
    [{**SHOP, "address": {"addressLocality": "12 Elm Street, York"}}], [{**SHOP, "address": {"addressLocality": "York YO1 7HH"}}],
    [{**SHOP, "address": {"addressLocality": "jane@mail.example"}}], [{**SHOP, "address": {"addressLocality": "N/A"}}],
    [{**SHOP, "address": {"addressLocality": "York" * 30}}],
    [SHOP, {**SHOP, "name": "Second Shop"}],                                                                       # two shops in one town
    [SHOP, {"@type": "Organization", "name": "Boat Guild", "address": {"addressLocality": "Leeds"}}],              # two towns
    [{**SHOP, "department": {**SHOP, "name": "Workshop", "address": {"addressLocality": "Leeds"}}}],
    [SHOP, {"@type": "Offer", "seller": {"@type": "Person", "name": "Jane Roe"}}],                                 # a market: the shop is not the seller
    [SHOP, {"@type": "Offer", "seller": "Jane Roe"}], [SHOP, {"@type": "Offer", "seller": {"@type": "Organization", "name": "Punt Ltd"}}],
    [{**SHOP, "@id": BASE}, {"@type": "Offer", "seller": {"@type": "Organization"}}],
    [SHOP, {"@type": "Offer", "seller": {"@id": "#other"}}], [SHOP, {"@type": "Offer", "offeredBy": [{"name": "Oar & Co"}, {"name": "Punt Ltd"}]}],
    [SHOP, {"@type": "Offer", "availableAtOrFrom": {"@type": "Place", "name": "North quay"}}],                     # it stands somewhere else
    [SHOP, {"@type": "Event", "name": "Open day", "location": {"@type": "Place", "address": "Town Hall, Leeds"}}],
    [SHOP, {"@type": "SaleEvent", "name": "Open day"}], [SHOP, {"@type": "JobPosting", "title": "Boat builder"}],
])
def test_when_in_doubt_the_field_stays_empty(blobs):
    assert town(*blobs) is None


@pytest.mark.parametrize("body", [
    "<h1>Skiff</h1><p>Location: 12 Elm Street, Leeds</p>",                          # a value left out for its street
    "<h1>Skiff</h1><p>Town: Leeds</p><p>Town: Hull</p>",                            # two values
    "<h1>Skiff</h1><h2>Delivery</h2><p>Location: Leeds</p>",                        # below where labels are read
    "<h1>Skiff</h1><div><span>Where</span> <span>Leeds</span></div>", "<h1>Skiff</h1><h3>Location</h3><p>Leeds</p>", "<h1>Skiff</h1><p>Place: -</p>",
    "<h1>Skiff</h1><p>Seller: Jane Roe</p>", "<h1>Skiff</h1><p>Hull: oak</p><h2>Sold by</h2><p>Jane Roe</p>",       # a market
    '<h1>Skiff</h1><p itemprop="seller">Jane Roe</p>', '<h1>Skiff</h1><p itemprop="addressLocality">Leeds</p>',
])
def test_a_page_that_says_where_the_thing_is_does_not_get_the_shops_town(body):
    assert town(SHOP, body=body) is None


def test_a_value_the_page_gives_comes_first():
    assert town(SHOP, body="<h1>Skiff</h1><p>Town: Leeds</p>") == "Leeds"
    assert town(SHOP, body="<h1>Skiff</h1><p>Berth: Leeds</p>", how={**HOW, "structured": {**HOW["structured"], "labels": {"town": ["Berth"]}}}) == "Leeds"
    assert town(SHOP, body="<h1>Skiff</h1><p>Berth: 12 Elm Street</p>",
                how={**HOW, "structured": {**HOW["structured"], "labels": {"town": ["Berth"]}}}) is None


def test_only_the_record_the_page_is_about_takes_it():
    assert "town" not in read({**SKIFF, "url": "https://boats.example/other"}, SHOP)[0]
    assert all("town" not in r for r in read(SKIFF, {**SKIFF, "name": "Punt", "url": "https://boats.example/punt"}, SHOP))


TABLE = ("<table><tr><th>Name</th><th>Hull</th></tr><tr><td><a href='/skiff'>Skiff</a></td><td>oak</td></tr>"
         "<tr><td><a href='https://punts.example/p'>Punt</a></td><td>ash</td></tr></table>")


def test_the_rows_of_a_shops_own_list_take_its_town():
    assert [r.get("town") for r in read(SHOP, body=TABLE)] == ["York", None]   # the second is on another site
    with_town = TABLE.replace("<th>Hull</th>", "<th>Hull</th><th>Town</th>").replace("<td>oak</td>", "<td>oak</td><td></td>").replace(
        "<td>ash</td>", "<td>ash</td><td>Leeds</td>")
    assert [r.get("town") for r in read(SHOP, body=with_town)] == [None, "Leeds"]   # the list says it: an empty cell is empty


def test_a_field_mapped_to_a_person_stays_empty():
    how = {**HOW, "structured": {"types": ["Product"], "map": {"name": "name", "url": "url", "place": "seller.name"}}}
    fields = {"name": {"type": "str"}, "url": {"type": "url"}, "place": {"type": "str"}}
    assert read({**SKIFF, "seller": {"@type": "Person", "name": "Jane Roe"}}, SHOP, how=how, fields=fields) == [{"name": "Skiff", "url": BASE}]


def test_a_huge_or_odd_block_costs_no_time_and_no_page():
    start = time.perf_counter()
    assert town([SHOP, *({"@type": "Thing", "name": f"t{i}"} for i in range(30_000))]) is None   # what is past the budget may be a second shop
    for odd in ([[[SHOP]]], {"@type": 5, "address": 5}, {**SHOP, "name": {"a": 1}}, {**SHOP, "@id": 7}, {**SHOP, "address": {"addressLocality": 5}}):
        town(odd)
    many = "<h1>Skiff</h1>" + "".join(f"<div><span><span><b>Fact {i}</b></span>: {i}</span></div>" for i in range(20_000))
    assert town(SHOP, body=many) is None
    assert time.perf_counter() - start < 10
