# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``7.350 €`` in a ``money`` field: a thousands point only where another euro price of the page shows it (``values.euros_ungrouped``), as
``1.649 €`` may be a litre of petrol. A wrong price is worse than an empty one, so most tests here must give nothing. The pages are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields

BASE = "https://boats.example/list"


def read(cell, around="", lang="de", field="price", ld=None, kind="money", recipes="off"):
    """What an order's field holds for one row of a page with ``around`` in its text; with ``ld``, for that price in the page's markup."""
    path = {"map": {"name": "name", "url": "url", field: "offers.price"}} if ld else {"map": {"name": "name", "url": "url"}, "labels": {field: ["Cost"]}}
    o = orders.parse(yaml.safe_dump({
        "id": "boats", "title": "Boats", "question": "What does it cost?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url"}, field: {"type": kind}}, "where": {"sites": ["boats.example"]},
        "how": {"recipes": recipes, "person_fields": "off", "structured": {"types": ["Product"], **path}},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    offer = f'"offers": {{"@type": "Offer", "price": "{ld}", "priceCurrency": "EUR"}}'
    script = f'<script type="application/ld+json">{{"@type": "Product", "name": "Tern", "url": "{BASE}", {offer}}}</script>' if ld else ""
    table = f"<p>{cell}</p>" if ld else f'<table><tr><th>Name</th><th>Cost</th></tr><tr><td><a href="/1">Tern</a></td><td>{cell}</td></tr></table>'
    page = f'<html{f" lang={lang}" if lang else ""}><head>{script}</head><body><h1>Tern</h1>{table}<p>{around}</p></body></html>'
    [rec] = extract.extract(page.encode(), BASE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    return read_fields(o, rec)[0].get(field)


def eur(amount):
    return {"amount": amount, "currency": "EUR"}


@pytest.mark.parametrize("cell,want", [
    ("7.350 €", "7350"), ("€ 7.350", "7350"), ("€7.350", "7350"), ("12.500 EUR", "12500"), ("EUR 245.000", "245000"), ("7.350 € VB", "7350"),
    ("7.350 Euro", "7350"), ("4.250&nbsp;€", "4250")])
def test_a_euro_price_with_a_decimal_comma_settles_the_point(cell, want):
    assert read(cell, "Versand 12,50 €") == eur(want)


@pytest.mark.parametrize("lang,around", [
    ("de", "Winterlager 1.250,00 €"), ("it", "Trasporto: € 45,00"), ("es", "Envío 9,95 EUR"), ("", "Versand 12,50 €"), ("nl", "Boot 2: € 1.250.000"),
    ("de", "Diesel, 7,5 l/100 km. Zulassung 49,90 €")])
def test_other_evidence_on_the_page(lang, around):
    assert read("7.350 €", around, lang) == eur("7350")


def test_a_price_in_the_markup_that_the_page_shows_the_same_way():
    assert read("7.350 EUR", "Versand 12,50 €", ld="7.350") == eur("7350")


@pytest.mark.parametrize("ld,cell", [("7.350", "17.350 EUR"), ("7.350", "7.350 EUR/t"), ("1.649", "Super, 1,65 €")])
def test_a_price_only_the_markup_has_stays_empty(ld, cell):
    """Markup writes decimals with a point in every language."""
    assert read(cell, "Versand 12,50 €", ld=ld) is None


@pytest.mark.parametrize("lang,around", [
    ("de", ""), ("it", ""), ("", ""),                                       # nothing says it: the language alone does not
    ("de", "7,5 km"), ("de", "Eintritt 12,50 $"), ("de", "Eintritt 12,50"),   # a number that is no euro price
    ("de", "Boot 2: 8.900 €"),                                             # another price with the same doubt
    ("de", "Versand 12,50 €, Kaffee 2.50 €"), ("de", "Versand 12,50 €, 7.5 km"),   # both ways on one page
    ("de", "Versand 12,50 €, Super 1,649 €"), ("de", "Versand 12,50 €, €12,500"),   # three decimals, or the other mark for thousands
    ("en", "Delivery 12,50 €"), ("en-IE", "Delivery €12.50"),
    ("de", "Versand 12,50 €, 3,20 €/l"), ("de", "Versand 12,50 €, Preis pro Liter"), ("it", "Costo 12,50 €, prezzo al kg"),
    ("de", "Versand 12,50 €, 0,32 € je kWh"), ("fr", "Lavage 12,50 €, prix par litre")])
def test_no_evidence_or_evidence_for_both_stays_empty(lang, around):
    assert read("7.350 €", around, lang) is None


@pytest.mark.parametrize("around", ["Diesel. Wäsche 9,50 €", "Super E10. Wäsche 9,50 €", "Tankstelle Nord, Kaffee 2,50 €", "Gasolio, caffè 1,20 €",
                                    "Sans plomb 95, café 1,20 €", "Benzinpreise. Kaffee 2,50 €"])
def test_a_petrol_price_stays_empty_beside_a_price_with_a_comma(around):
    assert read("1.649 €", around) is None


@pytest.mark.parametrize("field", ["price_per_litre", "price_per_kg", "price_kwh"])
def test_a_field_for_a_price_of_a_small_unit_stays_empty(field):
    assert read("1.649 €", "Versand 12,50 €", field=field) is None


@pytest.mark.parametrize("cell", ["7.350 €/l", "ab 7.350 €", "7.350", "7.350 $", "7.350 € $", "7.350 – 9.000 €", "07.350 €",
                                  "Tel. 7.350", "7.350 € 12"])
def test_a_text_that_is_no_plain_euro_price_stays_empty(cell):
    assert read(cell, "Versand 12,50 €") is None


def test_only_a_money_field_is_changed():
    assert read("7.350 €", "Versand 12,50 €", kind="str") == "7.350 €"
    assert read("7.350 €", "Versand 12,50 €", kind="float") is None


def test_an_order_with_recipes_has_it_too():
    assert read("7.350 EUR", "Versand 12,50 €", ld="7.350", recipes="on") == eur("7350")
    assert read("7.350 EUR", ld="7.350", recipes="on") is None


@pytest.mark.parametrize(("lang", "around"), [("es", "Eurodizel 1,50 €"), ("hr", "Eurodizel, kava 1,50 €"), ("pl", "Olej napędowy. Kawa 2,50 €"),
                                              ("es", "Precio litro. Café 1,20 €"), ("de", "Versand 12,50 €")])
@pytest.mark.parametrize("cell", ["1.523 €", "3.999 €"])
def test_a_price_that_may_be_a_litre_of_fuel_stays_empty_whatever_the_page_calls_it(lang, around, cell):
    assert read(cell, around, lang) is None
