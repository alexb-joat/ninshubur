# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A value from a page's structured data that its visible text speaks against is left empty (``extract``): invented pages with a struck old
price, a placeholder price of 0 and a date left from another year. A doubt only ever empties a cell, never fills one."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://shop.example/items/7"
FIELDS = {"name": {"type": "str", "required": True}, "url": {"type": "url"}, "price": {"type": "money"}, "starts": {"type": "date"}}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {
    "name": "name", "url": "url", "price": "offers.price", "starts": "startDate"}}}


def read(body: str, *things: dict) -> list[dict]:
    blob = json.dumps([{"@context": "https://schema.org", "@type": "Product", **t} for t in things])
    page = f'<html><head><script type="application/ld+json">{blob}</script></head><body>{body}</body></html>'.encode()
    return extract.extract(page, BASE, "text/html", extract.sent_how(HOW, FIELDS))["mapped"]


def lamp(price=None, **more) -> dict:
    return {"name": "Brass lamp", **({} if price is None else {"offers": {"price": price, "priceCurrency": "GBP"}}), **more}


def price_of(body: str, price, **more) -> str | None:
    [rec] = read(f"<h1>Brass lamp</h1>{body}", lamp(price, **more))
    return rec.get("price")


# -- a struck price -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body, price", [
    ('<p>£11.00 <s class="was">£13.50</s></p>', "13.50"),
    ("<p><del>£13.50</del> <ins>£11</ins></p>", "13.50"),
    ("<p><strike>13.50</strike> £11</p>", 13.5),
    ("<p>£<s>13.50</s> £11.00</p>", "13.5"),
    ("<p>Jetzt 1.490 € <s>statt 1.890 €</s></p>", "1890.00"),
    ("<p><s>£1,890.00</s> £1,490.00</p>", 1890),
    ("<p><s>1 890,00 zł</s> 1 490,00 zł</p>", "1890"),
    ("<p><s><span>£</span><span>11</span></s></p><p>Price on request</p>", "11.00"),
    ("<main><p>Ancien prix <del>20,00 €</del>, nouveau 15,00 €</p></main>", "20.00"),
])
def test_a_struck_price_is_left_empty(body, price):
    assert price_of(body, price) is None


@pytest.mark.parametrize("body, price", [
    ('<p>£11.00 <s>£13.50</s></p>', "11.00"),                        # the data tells the new price
    ('<p><s>£13.50</s> Now £13.50 with a free shade</p>', "13.50"),    # also shown unstruck
    ('<p>£13.50</p>', "13.50"),
    ('<div id="app"></div><script>draw("<s>13.50</s>")</script>', "13.50"),   # nothing visible
    ('<p hidden><s>£13.50</s></p><p>Lamp</p>', "13.50"),
    ('<p>Call</p><aside><p>Other lamp <s>£13.50</s> £9</p></aside>', "13.50"),
    ('<p><s>Closed on day 13 of each month</s></p>', "13"),            # no price is struck
    ('<p><s>£113.50</s></p>', "13.50"),
])
def test_a_price_that_is_not_only_struck_stays(body, price):
    assert price_of(body, price) is not None


def test_the_first_of_several_offers_is_the_struck_old_one():
    offers = [{"price": "13.50", "priceCurrency": "GBP"}, {"price": "11.00", "priceCurrency": "GBP"}]
    [rec] = read("<h1>Brass lamp</h1><p><s>£13.50</s> £11.00</p>", {"name": "Brass lamp", "offers": offers})
    assert "price" not in rec   # emptied, not filled with the other offer


def test_of_two_things_only_the_struck_one_loses_its_price():
    recs = read("<p>Brass lamp <s>£13.50</s> £11</p><p>Tin lamp £8</p>", lamp("13.50"), {"name": "Tin lamp", "offers": {"price": "8"}})
    assert [r.get("price") for r in recs] == [None, "8"]


def test_an_emptied_price_is_not_filled_from_the_page():
    assert price_of("<p><s>£13.50</s></p><ul><li>Price: £11.00</li></ul>", "13.50") is None
