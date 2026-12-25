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
    ("<div><p><s><span>£</span><span>11</span></s></p><p>Now only £9</p></div>", "11.00"),
    ("<p>Was <s>£13.50</s></p><p>Now £11</p>", "13.50"),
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


# -- a price of 0 ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body", [
    "<p>Price on request</p><p>Free pick-up</p>",
    "<p>Admission to the yard is free</p>",
    "<ul><li>Delivery: free</li><li>Delivery cost: £0</li></ul>",
    "<ul><li>Price: free shipping</li></ul>",
    "<ul><li>Admission: free for members</li></ul>",
    "<ul><li>Deposit: £0</li></ul>",
    "<p>Price: £12</p>",
    "<aside><p>Price: free</p></aside><p>A lamp</p>",
])
@pytest.mark.parametrize("zero", ["0", 0, "0.00"])
def test_a_price_of_0_needs_the_pages_own_word(body, zero):
    assert price_of(body, zero) is None


@pytest.mark.parametrize("body", [
    "<ul><li>Admission: free</li></ul>",
    "<p>Price: £0</p>",
    "<p><strong>Entry fee:</strong> Free of charge.</p>",
    "<dl><dt>Price</dt><dd>0,00 €</dd></dl>",
    "<table><tr><th>Tickets</th><td>Free, booking needed</td></tr></table>",
    "<p>Eintritt: kostenlos</p>",
    "<p>Prix : gratuit</p>",
    "<p>Цена: бесплатно</p>",
    '<div id="app"></div><script>draw()</script>',   # nothing visible
])
def test_a_price_of_0_stays_where_the_page_says_so(body):
    [rec] = read(body, lamp("0"))
    assert rec.get("price") == "0 GBP"


def test_a_price_that_is_not_0_needs_no_word():
    assert price_of("<p>A lamp</p>", "0.50") == "0.50 GBP"


# -- a date of another year -----------------------------------------------------------------------------------------------------------
def day_of(body: str, starts: str = "2026-05-08") -> str | None:
    [rec] = read(f"<h1>Brass lamp</h1>{body}", lamp(startDate=starts))
    return rec.get("starts")


@pytest.mark.parametrize("body", [
    "<ul><li>Starts: 7 May 2027</li></ul>",
    "<dl><dt>Starts</dt><dd>7–9 May 2027</dd></dl>",
    "<table><tr><th>Starts</th><td>07.05.2027</td></tr></table>",
    "<p>Starts: 2027-05-07</p>",
    "<p>Starts: 7. Mai 2027</p>",
])
def test_a_date_of_another_year_than_the_pages_label_is_left_empty(body):
    assert day_of(body) is None


@pytest.mark.parametrize("body", [
    "<p>Starts: 8 May 2026</p>",
    "<p>Starts: 9 May 2026</p>",                      # another day of the same year is not judged
    "<p>Starts: 7 May</p>",                           # no year
    "<p>Starts: 07.05.27</p>",
    "<p>Starts: 2025–2027</p>",                       # a span that holds the data's year
    "<p>Starts: 2025/27</p>",
    "<p>Starts: 2027–28</p>",                         # no day or month to belong to
    "<p>Starts: 7 May 2027</p><p>Starts: 8 May 2026</p>",   # two values: the label says neither
    "<p>Opened in 2027</p>",                          # no label
    "<p>Built: 2027</p>",                             # another field's label
    '<div id="app"></div><script>draw("Starts: 2027")</script>',
])
def test_a_date_the_page_does_not_speak_against_stays(body):
    assert day_of(body) == "2026-05-08"


def test_of_two_things_a_label_speaks_against_neither():
    recs = read("<p>Starts: 7 May 2027</p>", lamp(startDate="2026-05-08"), {"name": "Tin lamp", "startDate": "2026-05-08"})
    assert [r.get("starts") for r in recs] == ["2026-05-08", "2026-05-08"]


@pytest.mark.parametrize("body", [
    "<table><tr><td>Town</td><td>Lipa</td></tr><tr><td>Size</td><td>450 m²</td></tr><tr><td>Price</td><td>0 €</td></tr></table>",
    '<div class="card"><h3>Brass lamp</h3><div class="price">Price 0 €</div></div>',
    "<p><span>Admission</span> <span>free</span></p>",
])
def test_a_price_label_without_a_colon_says_it_too(body):
    assert price_of(body, "0") is not None


@pytest.mark.parametrize("body", ["<p>Delivery 0 €</p>", "<p>Free lamp</p>", "<p>Get yours, 0 €</p>", "<p><s>Price 0 €</s></p><p>Ask us</p>"])
def test_a_line_that_is_no_price_label_says_nothing(body):
    assert price_of(body, "0") is None


# -- the ways a page's own line says there is nothing to pay --------------------------------------------------------------------------
@pytest.mark.parametrize("line", [
    "Free", "Free entry", "Free admission", "Free event", "Admission free", "Free of charge.", "£0.00", "0 €", "Gratis toegang", "Fri entré",
    "Ingresso libero", "Ingresso: libero", "Entrada libre", "Der Eintritt ist frei", "Вход свободный", "Вход: свободный", "Бесплатно",
    "Vstup: zdarma", "Belépés: ingyenes", "Ulaz: besplatan", "Admission: free entry for all",
])
@pytest.mark.parametrize("shape", ["<p>{}</p>", '<div><span class="price">{}</span></div>', "<h3>Price</h3><p>{}</p>"])
def test_a_line_that_says_nothing_to_pay_keeps_the_0(line, shape):
    assert price_of(shape.format(line), "0") == "0 GBP"


@pytest.mark.parametrize("body", [
    "<p>£0 - ask us</p>",
    "<p>Price: £0 – ask us</p>",
    "<p>Price: 0 (on request)</p>",
    "<p>Free pick-up</p>",
    "<p>Free delivery</p>",
    "<p>0</p>",
    "<h3>Delivery</h3><p>Free</p>",
    "<dl><dt>Parking</dt><dd>Free</dd></dl>",
    "<table><tr><td>Wifi</td><td>Free</td></tr></table>",
    "<p><b>Returns:</b><br>Free</p>",
    '<header><a href="/cart">£0.00</a></header>',
    '<div class="cart"><span>£0.00</span></div>',
    '<p><a href="/free">Free</a></p>',
    "<p>Get it <b>free</b></p>",
])
def test_free_said_of_something_else_keeps_no_0(body):
    assert price_of(body, "0") is None


@pytest.mark.parametrize("said", [
    "8 May 2027", "May 2027", "May 8, 2027", "May 7–9, 2027", "7 de mayo de 2027", "Spring 2027", "2027 May 7", "7 мая 2027 г.",
    "7 May 2027 (last held in 2025)", "Friday, 7th May 2027, 19:00",
])
def test_a_year_of_a_day_or_month_counts(said):
    assert day_of(f"<p>Starts: {said}</p>") is None


@pytest.mark.parametrize("said", [
    "8 May, 2000 hrs", "Fri 8 May 1930h", "8 May, 2000 Uhr", "8 May, 19:00, Room 2012", "8 May (yearly since 1987)",
    "8 May, 40th edition, first held 1987", "8 May (updated 3 December 2025)", "8 May (moved from 2025)", "2027", "Season 2027",
    "May 2025 – June 2027", "31 December 2025 to 1 January 2027",
])
def test_another_number_is_no_year_of_the_event(said):
    assert day_of(f"<p>Starts: {said}</p>") == "2026-05-08"


@pytest.mark.parametrize("starts, said", [
    ("2026-12-31T23:30:00Z", "1 January 2027, 00:30"),
    ("2027-01-01T01:00:00Z", "31 December 2026, 20:00"),
    ("2026-12-31T23:30:00+00:00", "1 January 2027"),
    ("2026-12-31T23:30:00Z", "1. Januar 2027"),
    ("2027-01-01T01:00:00Z", "31 декабря 2026"),
])
def test_the_neighbouring_day_at_new_year_is_no_disagreement(starts, said):
    assert day_of(f"<p>Starts: {said}</p>", starts) == starts


@pytest.mark.parametrize("starts, said", [
    ("2026-12-31T23:30:00Z", "3 January 2027"), ("2026-12-31T23:30:00Z", "1 January 2028"), ("2026-12-31", "1 January 2027"),
    ("2027-01-01T01:00:00Z", "31 December 2025"), ("2026-06-30T23:30:00Z", "1 July 2027"),
])
def test_another_day_or_year_is_still_one(starts, said):
    assert day_of(f"<p>Starts: {said}</p>", starts) is None


@pytest.mark.parametrize("body, price", [
    ("<p><s>£1,890.00</s> £1,490</p><p>Admission: free</p>", "0"),
    ("<p><s>1 290 kr</s> 990 kr</p>", "290"),
    ("<p><s>£1,890.50</s> £1,490</p>", "890.50"),
    ("<p><s>₹1,25,000</s> ₹99,000</p>", "1.25"),
])
def test_a_part_of_a_struck_amount_is_no_struck_amount(body, price):
    assert price_of(body, price) is not None


@pytest.mark.parametrize("body", [
    "<p><s>£11.00</s> Sold out</p>",
    "<p><s>£11.00</s> Sold out, was £12</p>",
    "<p><s>£11.00</s></p><p>Price on request</p>",
    "<ul><li><s>S £11</s></li><li>L £14</li></ul>",
    "<ul><li><s>£11</s></li><li>£14</li></ul>",
    "<section><h2>You may also like</h2><p>Tin lamp <s>£11.00</s> £9</p></section>",
    '<div class="related"><p>Tin lamp <s>£11.00</s> £9</p></div>',
    '<ul><li><a href="/8">Tin lamp</a> <s>£11.00</s> £9</li></ul>',
    "<p><s>£11.00</s> 14 €</p>",
    "<div><p><s>£11.00</s> Small size</p></div><p>Tin lamp £9</p>",
])
def test_a_price_struck_for_another_reason_or_of_another_thing_stays(body):
    assert price_of(body, "11.00") == "11.00 GBP"


def test_in_a_list_a_struck_price_says_nothing_of_the_others():
    body = '<div><h3>Brass lamp</h3><p><s>£8</s> £6</p></div><div><h3>Tin lamp</h3><p>Ask us</p></div>'
    recs = read(body, lamp("8"), {"name": "Tin lamp", "offers": {"price": "8"}})
    assert [r.get("price") for r in recs] == [None, "8"]
