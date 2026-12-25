# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A value from a page's structured data is left empty only where the visible text surely speaks against it (``extract``): invented pages with a
struck old price, a placeholder price of 0 and a date left from another year. A doubt only ever empties a cell, never fills one, and a page that
leaves room for the data's value keeps it."""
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
    ("<p><s><span>£</span><span>11</span></s> now only £9</p>", "11.00"),
    ("<main><p>Ancien prix <del>20,00 €</del>, nouveau 15,00 €</p></main>", "20.00"),
    ("<p><s>£13.50</s> £11 -20%</p>", "13.50"),
    ("<p><s>£13.50</s> £11</p><h2>You may also like</h2><p>Tin £8</p>", "13.50"),        # another heading ends the thing's own part
    ("<p><s>£13.50</s> £11</p><h2>Weitere ähnliche Artikel</h2><p>Tin £8</p>", "13.50"),
])
def test_a_struck_price_is_left_empty(body, price):
    assert price_of(body, price) is None


@pytest.mark.parametrize("body, price", [
    ('<p>£11.00 <s>£13.50</s></p>', "11.00"),                        # the data tells the new price
    ('<p><s>£13.50</s> £11</p><h2>Sizes</h2><p>Large £13.50</p>', "13.50"),   # also shown unstruck
    ('<p>£13.50</p>', "13.50"),
    ('<div id="app"></div><script>draw("<s>13.50</s>")</script>', "13.50"),   # nothing visible
    ('<p hidden><s>£13.50</s> £11</p><p>Lamp</p>', "13.50"),
    ('<p><s>Closed on day 13 of each month</s></p>', "13"),            # no price is struck
    ('<p><s>£113.50</s> £99</p>', "13.50"),
    ("<p><s>1 290 kr</s> 990 kr</p>", "290"),                          # a part of an amount is no amount
    ("<p><s>£1,890.50</s> £1,490</p>", "890.50"),
    ("<p><s>₹1,25,000</s> ₹99,000</p>", "1.25"),
])
def test_a_price_that_is_not_only_struck_stays(body, price):
    assert price_of(body, price) is not None


@pytest.mark.parametrize("body", [
    "<p><s>£13.50</s></p>",
    "<p><s>£13.50</s> Sold out</p>",
    "<p><s>£13.50</s> £11 Rupture de stock</p>",
    "<p><s>£13.50</s></p><p>Price on request</p>",
    "<p><s>£13.50</s> £14</p>",                                        # no old price is below the new one
    "<p><s>£13.50</s> 11 €</p>",
    "<p><s>S £13.50</s> L £11</p>",
    "<p>Delivery <s>£13.50</s> £5</p>",
    "<dl><dt>Delivery</dt><dd><s>£13.50</s> £5</dd></dl>",
    "<ul><li><s>£13.50</s></li><li>£11</li></ul>",
    "<table><tr><td>Tin lamp</td><td><s>£13.50</s> £9</td></tr></table>",
    "<p>Tin lamp <s>£13.50</s> £9</p>",
    '<p><a href="/8"><s>£13.50</s> £9</a></p>',
    '<ul><li><a href="/8">Tin lamp</a> <s>£13.50</s> £9</li></ul>',
    "<h2>Vous aimerez aussi</h2><p><s>£13.50</s> £9</p>",
    "<h2>Das könnte Ihnen auch gefallen</h2><p>Tin <s>£13.50</s> £9</p>",
    "<h2>Complete the look</h2><p><s>£13.50</s> £9</p>",
    "<div><h3>Tin lamp</h3><p><s>£13.50</s> £9</p></div>",
    '<div id="related"><p>Tin lamp</p><p><s>£13.50</s> £9</p></div>',
    '<div class="cross-sell"><p><s>£13.50</s> £9</p></div>',
    '<div class="relatedProducts"><p><s>£13.50</s> £9</p></div>',
    "<aside><p><s>£13.50</s> £9</p></aside>",
    "<p>Delivery £5</p><p><s>£13.50</s> £9</p>",                       # not the first price under the thing's name
])
def test_a_price_struck_for_another_reason_or_of_another_thing_stays(body):
    assert price_of(body, "13.50") == "13.50 GBP"


@pytest.mark.parametrize("body", [
    '<p><s>£13.50</s> £11 <a href="/finance">Pay in 3</a></p>',
    "<p>Was <s>£13.50</s></p><p>Now £11</p>",
    "<table><tr><td>Old price<td><s>£13.50</s><tr><td>New price<td>£11</table>",
    "<p><s>£13.50</s> £11 - 5 colours, red sold out</p>",
    "<h2>Buy</h2><p><s>£13.50</s> £11</p>",
])
def test_an_old_price_told_less_plainly_is_not_doubted(body):   # limits, named in the manual: as before there were doubts
    assert price_of(body, "13.50") == "13.50 GBP"


def test_the_first_of_several_offers_is_the_struck_old_one():
    offers = [{"price": "13.50", "priceCurrency": "GBP"}, {"price": "11.00", "priceCurrency": "GBP"}]
    [rec] = read("<h1>Brass lamp</h1><p><s>£13.50</s> £11.00</p>", {"name": "Brass lamp", "offers": offers})
    assert "price" not in rec   # emptied, not filled with the other offer


def test_an_emptied_price_is_not_filled_from_the_page():
    assert price_of("<p><s>£13.50</s> £11</p><ul><li>Price: £11.00</li></ul>", "13.50") is None


def test_a_list_of_things_is_not_doubted():
    body = '<div><h3>Brass lamp</h3><p><s>£8</s> £6</p></div><div><h3>Tin lamp</h3><p>Price on request</p></div>'
    recs = read(body, lamp("8", startDate="2026-05-08"), {"name": "Tin lamp", "offers": {"price": "0"}})
    assert [r.get("price") for r in recs] == ["8 GBP", "0"]


# -- a price of 0 ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body", [
    "<p>Price on request</p>",
    "<p>Price: on request</p><p>Free pick-up</p>",
    "<div class='topbar'>Free delivery over £75</div><p>POA</p>",
    "<p>Preis auf Anfrage</p>",
    "<p>Prix sur demande</p>",
    "<p>Цена по запросу</p>",
    "<p>Price on request</p><h2>You may also like</h2><p>Tin £8</p>",
])
@pytest.mark.parametrize("zero", ["0", 0, "0.00"])
def test_a_price_of_0_is_left_empty_where_the_page_gives_its_price_on_request(body, zero):
    assert price_of(body, zero) is None


@pytest.mark.parametrize("said", [
    "Admission: free", "Price: £0", "Entry fee: Free of charge.", "Tickets: Free, booking needed", "Eintritt: kostenlos", "Prix : gratuit",
    "Free", "Free entry", "£0.00", "0 €", "Gratis toegang", "Fri entré", "Ingresso libero", "Entrada libre", "Вход свободный", "Vstup: zdarma",
    "Belépés: ingyenes", "Ulaz: besplatan", "Tickets: £0–£10", "Tickets: £0 – £10", "£0 - £10", "Price: from £0", "Registration: free",
    "Free, drop in", "Free entry, donations welcome", "Eintritt frei, Spenden erbeten", "Entrée libre sur réservation", "Tickets are free",
    "Gratis entré", "Fri adgang", "Vapaa pääsy", "Acceso libre", "Вхід вільний", "Улаз слободан", "Admission to the yard is free",
    "Admission: free for members",
])
@pytest.mark.parametrize("shape", ["<p>{}</p>", "<p>{}</p><p>Price on request</p>", "<p>Price on request</p><h2>Visit</h2><p>{}</p>",
                                   "<table><tr><th>What</th><th>Price</th></tr><tr><td>Entry</td><td>{}</td></tr></table>"])
def test_a_price_of_0_stays_where_the_page_says_0_or_free_in_any_form(said, shape):
    assert price_of(shape.format(said), "0") == "0 GBP"


@pytest.mark.parametrize("body", [
    "",
    "<p>A talk about lamps.</p>",                                      # the page says nothing of a price
    '<div id="app"></div><script>draw()</script>',
    "<h2>Private hire</h2><p>Price on request</p>",                    # of something else
    "<dl><dt>Private hire</dt><dd>Price on request</dd></dl>",
    "<p>For groups: price on request</p>",
    "<p>Viewing on request</p>",
    "<p>Price: £12</p>",
    "<p>Free pick-up</p>",
])
def test_a_price_of_0_stays_where_nothing_speaks_against_it(body):
    assert price_of(body, "0") == "0 GBP"


def test_a_price_that_is_not_0_needs_no_word():
    assert price_of("<p>Price on request</p>", "0.50") == "0.50 GBP"


# -- a date of another year -----------------------------------------------------------------------------------------------------------
def day_of(body: str, starts: str = "2026-05-08") -> str | None:
    [rec] = read(f"<h1>Brass lamp</h1>{body}", lamp(startDate=starts))
    return rec.get("starts")


@pytest.mark.parametrize("body", [
    "<ul><li>Starts: 7 May 2027</li></ul>",
    "<dl><dt>Starts</dt><dd>7 May 2027</dd></dl>",
    "<table><tr><th>Starts</th><td>07.05.2027</td></tr></table>",
    "<p>Starts: 2027-05-07</p>",
    "<p>Starts: 7. Mai 2027</p>",
    "<p><b>Starts</b> May 7th, 2027</p>",
    "<p>Starts: 7 de mayo de 2027</p>",
    "<p>Starts: 7 мая 2027 г.</p>",
    "<p>Starts: 7 May 2027, 19:00</p>",
    "<p>Starts: 7 May 2027</p><footer>© 2026 Lamps</footer>",
])
def test_a_date_of_another_year_than_the_pages_label_is_left_empty(body):
    assert day_of(body) is None


@pytest.mark.parametrize("said", [
    "8 May 2026", "9 May 2026", "7 May", "07.05.27", "2027", "Season 2027", "May 2027", "Spring 2027",
    "2025–2027", "2025/27", "2027–28", "7–9 May 2027", "May 7–9, 2027", "May 2025 – June 2027", "31 December 2025 to 1 January 2027",
    "7 May 2027 to 9 May 2027", "until 7 May 2027", "from 7 May 2027",
    "8 May, updated 3 December 2025", "8 May - last updated 03.12.2025", "8 May, booking opens 1 December 2025", "8 May, moved from 9 May 2025",
    "8 May, last held May 2025", "8 May [updated 3 December 2025]", "8 May (updated 3 December 2025)", "updated 3 December 2025",
    "8 May, 2000 till late", "8 May 2000-2200", "8 May, 1930 doors", "8 May, 2000 hrs", "Fri 8 May 1930h", "8 May, 2000 Uhr",
    "8 May, 19:00, Room 2012", "8 May (yearly since 1987)", "7 May 2027, last held May 2025", "35 May 2027",
    "8 May 2000", "8 May 1930", "8 May 2030", "8 May 2569",            # clock times, and the year of another calendar
])
def test_a_label_that_holds_more_or_less_than_one_whole_date_says_nothing(said):
    assert day_of(f"<p>Starts: {said}</p>") == "2026-05-08"


@pytest.mark.parametrize("starts, said", [
    ("2026-11-28", "28 November – 6 January 2027"), ("2026-12-20", "20 Dec to 3 Jan 2027"), ("2026-12-20", "20.12. – 03.01.2027"),
    ("2026-12-20", "20. Dezember bis 3. Januar 2027"), ("2026-12-20", "20 December 2026 to 3 January 2027"),
    ("2027-01-08", "Winter 2026/27"), ("2027-01-08", "Winter 2026-27"), ("2027-01-08", "Hiver 2026/2027"),
])
def test_a_span_over_new_year_says_nothing(starts, said):
    assert day_of(f"<p>Starts: {said}</p>", starts) == starts


@pytest.mark.parametrize("starts", ["2026-12-31T23:00:00Z", "2026-12-31 23:30:00Z", "2026-12-31"])
@pytest.mark.parametrize("said", ["01.01.2027", "1/1/2027", "2027/1/1", "2027-01-01", "1er janvier 2027", "1 January 2027, 00:30", "1. Januar 2027"])
def test_the_neighbouring_day_at_new_year_is_no_disagreement(starts, said):
    assert day_of(f"<p>Starts: {said}</p>", starts)[:10] == "2026-12-31"


@pytest.mark.parametrize("said", ["31 December 2026", "31.12.2026", "12/31/2026", "31 декабря 2026"])
def test_nor_is_the_day_before(said):
    assert day_of(f"<p>Starts: {said}</p>", "2027-01-01T01:00:00Z") is not None


@pytest.mark.parametrize("starts, said", [
    ("2026-12-31T23:30:00Z", "3 January 2027"), ("2026-12-31T23:30:00Z", "1 January 2028"), ("2027-01-01T01:00:00Z", "31 December 2025"),
])
def test_another_day_of_another_year_is_one(starts, said):
    assert day_of(f"<p>Starts: {said}</p>", starts) is None


@pytest.mark.parametrize("body", [
    "<p>Starts: 7 May 2027</p><p>Starts: 8 May 2026</p>",
    "<dl><dt>Starts</dt><dd>7 May 2027</dd><dd>8 May 2026</dd></dl>",
    "<p>Starts: 7 May 2027</p><h2>Dates</h2><p>8 May 2026</p>",        # the page names the data's year too
    "<p>Opened: 7 May 2027</p>",                                       # another field's label
    "<p>7 May 2027</p>",
    "<h2>The next one</h2><p>Starts: 7 May 2027</p>",
    "<aside><p>Starts: 7 May 2027</p></aside>",
    '<div id="app"></div><script>draw("Starts: 7 May 2027")</script>',
])
def test_a_date_the_page_does_not_speak_against_stays(body):
    assert day_of(body) == "2026-05-08"


def test_of_two_things_a_label_speaks_against_neither():
    recs = read("<p>Starts: 7 May 2027</p>", lamp(startDate="2026-05-08"), {"name": "Tin lamp", "startDate": "2026-05-08"})
    assert [r.get("starts") for r in recs] == ["2026-05-08", "2026-05-08"]


# -- the work ------------------------------------------------------------------------------------------------------------------------------
def test_a_page_of_too_many_elements_raises_no_doubt(monkeypatch):
    assert price_of("<p><s>£13.50</s> £11</p>" + "<h2>a</h2>" * 50, "13.50") is None
    monkeypatch.setattr(extract, "MAX_DOUBT_VISITS", 20)
    assert price_of("<p><s>£13.50</s> £11</p>" + "<h2>a</h2>" * 50, "13.50") == "13.50 GBP"
