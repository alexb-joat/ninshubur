# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an order reads from the labels a page shows (``ninshubur/explorer/shown.py``), on pages about things no rehearsal has."""
from __future__ import annotations

import json
import time

import pytest

from ninshubur.explorer import extract, shown

BASE = "https://boats.example/list"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "hull": {"type": "str"}, "price": {"type": "money"}, "built": {"type": "date"}}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url", "price": "offers.price"}}}


def read(body: str, *, fields=FIELDS, how=HOW, base=BASE) -> list[dict]:
    return extract.extract(f"<html><body>{body}</body></html>".encode(), base, "text/html", extract.sent_how(how, fields))["mapped"]


def ld(name: str, **more) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@type": "Product", "name": name, **more})}</script>'


OWN = ld("Skiff", url=BASE)


# -- a page about one thing ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts", [
    "<table><tr><th>Hull</th><td>larch</td></tr><tr><th>Price</th><td>£40</td></tr></table>",
    "<dl><dt>Hull</dt><dd>larch</dd><dt>Price:</dt><dd>£40</dd></dl>",
    "<dl><div><dt>Hull</dt><dd>larch</dd></div><div><dt>Price</dt><dd>£40</dd></div></dl>",
    "<ul><li><b>Hull:</b> larch</li><li>Price: £40</li></ul>",
    "<p>Hull: larch<br>Price: £40</p>",
])
def test_a_page_about_one_thing_gives_the_values_it_shows_with_a_label(facts):
    assert read(f"{OWN}<h1>Skiff</h1>{facts}") == [{"name": "Skiff", "url": BASE, "hull": "larch", "price": "£40"}]


def test_the_structured_data_is_kept_where_the_page_does_not_contradict_it():
    page = f'{ld("Skiff", url=BASE, offers={"price": "35", "priceCurrency": "GBP"})}<h1>Skiff</h1><p>Price: %s</p>'
    assert read(page % "from £40 to £50")[0]["price"] == "35 GBP"
    assert read(page % "£40")[0]["price"] == "£40"   # another price beside its label: the page is what a buyer reads


@pytest.mark.parametrize("body", [
    "<p>Hull: larch</p><p>Hull: oak</p>",                                         # two values: none is picked
    "<p>Hull: larch Mast: ash</p>",                                               # where the first value ends is not said
    "<p hidden>Hull: larch</p>", '<p style="display: none">Hull: larch</p>',
    "<footer><p>Hull: larch</p></footer>", "<aside><p>Hull: larch</p></aside>",
    '<div><h3><a href="/punt">Punt</a></h3><p>Hull: larch</p></div>',             # another boat the page mentions
    "<ul><li>Hull: larch</li><li>Hull: larch</li><li>Hull: larch</li></ul>",      # a list's label
    "<p>Hull: <s>larch</s></p>", "<p>Hull: -</p>", f"<p>Hull: {'x' * 501}</p>", "<p>Hull number: 7</p>", "<p>Hull://larch</p>",
])
def test_a_label_that_does_not_surely_speak_of_the_page_s_thing_fills_nothing(body):
    assert read(f"{OWN}<h1>Skiff</h1>{body}") == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize("page", [
    f"{OWN}<h1>Boats we like</h1><p>Hull: larch</p>",                             # the page is about something else
    f'{ld("Skiff", url="https://boats.example/skiff")}<h1>Skiff</h1><p>Hull: larch</p>',
    f'{OWN}{ld("Punt")}<h1>Skiff</h1><p>Hull: larch</p>',
])
def test_the_labels_of_a_page_go_only_to_the_record_the_page_is_about(page):
    assert all("hull" not in r for r in read(page))


BESIDE = FIELDS | {"condition": {"type": "str"}, "place": {"type": "str"}, "length": {"type": "str"}, "closing_date": {"type": "date"}}


@pytest.mark.parametrize("part", [
    '<h2>You may also like</h2><div><a href="/punt"><img src="p.jpg"></a><h3>Punt</h3><p>Price: £3</p><p>Condition: Broken</p></div>',
    '<div><a href="/punt"><img src="p.jpg"></a><h3>Punt</h3><p>Price: £3</p><p>Location: York</p><a href="/punt">View</a></div>',
    '<h2>Related</h2><ul><li><a href="/punt">Punt</a><br>Price: £3<br>Condition: Broken</li></ul>',
    '<ul><li><a href="/punt">Punt</a><br>Price: £3<br>Condition: Broken</li></ul>',
    '<div><p>Price: £3</p><p>Condition: Broken</p><a href="/punt">View</a></div>',        # the link comes after
    "<h2>Delivery</h2><p>Cost: £12</p><p>Duration: 3 days</p>",
    "<p><strong>Delivery</strong></p><p>Cost: £12</p><p>Duration: 3 days</p>", "<p>Delivery</p><p>Cost: £12</p>",
    "<h3>Reviews</h3><p>Condition: arrived scratched</p><p>Location: Bristol</p>",
    '<div class="product-reviews"><p>Condition: arrived scratched</p></div>',
    "<div>Customers also bought</div><div><p>Raft</p><p>Price: £3</p></div>", "<div>You might be interested in</div><div><p>Price: £3</p></div>",
    "<h2>Our shop</h2><p>Closes: 5 pm</p>",
    "<h2>Cookies</h2><table><tr><th>Name</th><td>_ga</td></tr><tr><th>Duration</th><td>2 years</td></tr><tr><th>Place</th><td>Third party</td></tr></table>",
    "<h2>Reviews</h2><h3>Details</h3><p>Condition: Broken</p>",                          # facts of the other part
])
def test_values_of_another_thing_or_another_part_of_the_page_are_not_taken(part):
    assert read(f"{OWN}<h1>Skiff</h1>{part}", fields=BESIDE) == [{"name": "Skiff", "url": BASE}]
    assert read(f"{OWN}<p>Hull: oak</p><h1>Skiff</h1><p>Hull: larch</p>{part}", fields=BESIDE) == [{"name": "Skiff", "url": BASE, "hull": "larch"}]


@pytest.mark.parametrize("heading", ["Details", "Key facts", "About the Skiff", "Skiff specifications"])
def test_a_heading_for_facts_goes_on_about_the_page_s_thing(heading):
    assert read(f"{OWN}<h1>Skiff</h1><h2>{heading}</h2><p>Hull: larch</p>")[0]["hull"] == "larch"


# -- people ------------------------------------------------------------------------------------------------------------------
PEOPLE = {"name": {"type": "str"}, "url": {"type": "url"}, "seller": {"type": "str"}, "owner": {"type": "str"}, "place": {"type": "str"},
          "price": {"type": "money"}, "made_by": {"type": "str"}, "posted_by": {"type": "str"},
          "condition": {"type": "str"}}


@pytest.mark.parametrize("line", [
    "Posted by: Jane Roe",
    "Seller: Jane Roe", "Owner: Jane Roe", "Seller: jane.roe@mail.example", "Seller: Jane Roe, 0777 123456", "Owner: Jane Roe, 14 Mill Lane",
    "Place: Ring Jane on 0777 123456", "Location: 14 Mill Lane, York YO1 7AA", "Place: 3 Oak Close", "Place: York YO1 7AA",
    "Place: Hauptstraße 5, Bonn", "Place: 12 rue du Port", "Price: email jane.roe@mail.example for price", "Price: ring +44 20 7946 0000",
    "Place: jane at mail dot example", "Place: Knez Mihailova 12, Beograd", "Place: Gran Via 22, Madrid", "Place: 14 Mill Gate",
    "Place: c/o Jane Roe, Elm House", "Place: Flat 2, Elm House", "Condition: jane(at)mail.example", "Condition: see 14 Mill Lane",
])
def test_nothing_about_a_person_is_taken_from_a_label(line):
    assert read(f"{OWN}<h1>Skiff</h1><p>{line}</p>", fields=PEOPLE) == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize("offer", [{"seller": {"@type": "Person", "name": "Jane Roe"}}, {"seller": [{"@type": "Person", "name": "Jane Roe"}]}])
def test_a_field_whose_path_meets_a_person_stays_empty(offer):
    how = {**HOW, "structured": {"types": ["Product"], "map": {"name": "name", "url": "url", "made_by": "offers.seller.name"}}}
    assert read(f'{ld("Skiff", url=BASE, offers=offer)}<h1>Skiff</h1><p>Made by: Jane Roe</p>', fields=PEOPLE, how=how) == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize("value", ["York", "Larch, 3.5 m", "£1,250", "2027-01-15", "15/01/2027 - 20/01/2027", "1200 x 800 x 650 mm", "0.75 m", "St Ives",
                                   "2 weeks", "4 Wheel Drive", "1 TB Drive", "good, some off road use", "3 miles off road", "off road tyres",
                                   "Silk Road Museum", "M8 4PX", "sent via courier 3 days", "2 rooms, St Ives", "Abbey Road"])
def test_an_ordinary_value_is_not_taken_for_a_person_s(value):
    fields = FIELDS | {"note": {"type": "str"}}
    assert read(f"{OWN}<h1>Skiff</h1><p>Note: {value}</p>", fields=fields)[0].get("note") == value


@pytest.mark.parametrize("line", [
    "Condition: Good, barcode on the box, call 0777 123456", "Condition: New, ISBN 0 306 40615 2, call Jane +44 7700 900123",
    "Condition: Good, call Ean 0777 123456", "Condition: Good, 06.12.34.56.78", "Condition: Good, 06-12-34-56-78", "Condition: tel.0777 123456",
    "Condition: Good, Jane,0777 123456", "Condition: Good, 5550100199", "Condition: Good, 555-0100199", "Condition: 15/01/2027, 0777 123456",
    "Condition: ring 555 0199", "Condition: Good, 120 x 80 cm, 0777 123456", "Condition: Hauptstraße 12a", "Condition: Good, 10 Downing St London",
    "Condition: Good, at 12 acacia drive", "Condition: good, ask Jane Roe", "Condition: Good, call for Jane", "Condition: Sold by Jane Roe",
    "Place: Knez Mihailova 12/4", "Place: Knez Mihailova 12 Beograd", "Place: Hauptstraße 12a 10115 Musterstadt", "Place: 12 acacia close",
    "Place: collect from 10 Downing St London", "Place: 1998 Sunset Boulevard", "Place: ulica Lipowa 4a",
])
def test_a_phone_number_a_street_or_a_name_is_seen_beside_other_words(line):
    assert read(f"{OWN}<h1>Skiff</h1><p>{line}</p>", fields=PEOPLE) == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize("value", [
    "2015 Harley-Davidson Street Glide", "2018 Triumph Street Triple", "1998 Buick Park Avenue", "4 Door Front Wheel Drive", "2015 Ford Right Hand Drive",
    "56 cm road frame", "21 speed road bike", "28 inch road tyres", "1200 800 750 mm", "15/01/2027-20/01/2027", "2027-01-15 - 2027-01-20",
    "31.12.26", "ISBN 978-1-4028-9462-6", "5368709120 bytes", "item no 5550100199", "120 x 80 x 75 cm", "call before you visit", "1200-800-750 mm",
])
def test_a_model_a_size_a_day_and_a_book_s_number_are_kept(value):
    assert read(f"{OWN}<h1>Skiff</h1><p>Note: {value}</p>", fields=FIELDS | {"note": {"type": "str"}})[0].get("note") == value


@pytest.mark.parametrize("column", ["eISBN", "EANCode", "Barcodenummer", "pISSN"])
def test_a_column_of_book_numbers_costs_no_row(column):
    fields = {n: {"type": "str"} for n in ("name", "condition", column.casefold())}
    head = f"<tr><th>Title</th><th>Condition</th><th>{column}</th></tr>"
    got = read(f"<table>{head}<tr><td>Weaving</td><td>good</td><td>978-1-4028-9462-6</td></tr><tr><td>Knots</td><td>worn</td><td>4 006381 333931</td></tr>"
               "<tr><td>Jane</td><td>x</td><td>ring 0777 123456</td></tr></table>", fields=fields)
    assert [r["name"] for r in got] == ["Weaving", "Knots"] and got[0][column.casefold()] == "978-1-4028-9462-6"


@pytest.mark.parametrize("value", ["York", "Silk Road Museum", "Hall 4, Leeds", "75011 Paris", "St Ives", "Prague, near Zone 2"])
def test_an_ordinary_place_is_not_taken_for_a_street(value):
    assert read(f"{OWN}<h1>Skiff</h1><p>Place: {value}</p>", fields=PEOPLE)[0].get("place") == value


def test_a_word_with_ean_in_it_does_not_switch_the_phone_check_off():
    for value in ("Clean, call Jean 0777 123456", "ocean swimmer, 0777 123456", "European spec 0777 123456"):
        assert shown.reaches_a_person(value, "condition")
        assert shown.reaches_a_person("0777 123456", value.split()[0])
    for label in ("ISBN", "isbn_13", "EAN13", "ean code", "GTIN-14", "barcodes"):
        assert not shown.reaches_a_person("0 306 40615 2", label)
    assert not shown.reaches_a_person("ISBN: 0 306 40615 2")


def test_an_isbn_is_not_taken_for_a_phone_number():
    fields = {**FIELDS, "isbn": {"type": "str"}}
    assert read(f"{OWN}<h1>Skiff</h1><p>ISBN: 0 306 40615 2</p>", fields=fields)[0]["isbn"] == "0 306 40615 2"
    table = "<table><tr><th>Title</th><th>ISBN</th><th>Hull</th></tr><tr><td>Boats</td><td>0 306 40615 2</td><td>x</td></tr></table>"
    assert read(table, fields={n: fields[n] for n in ("name", "url", "isbn", "hull")})[0]["isbn"] == "0 306 40615 2"


def test_a_street_empties_its_own_cell_and_an_everyday_word_empties_none():
    fields = {n: {"type": "str"} for n in ("name", "url", "drive", "condition", "place")}
    head = "<tr><th>Name</th><th>Drive</th><th>Condition</th><th>Place</th></tr>"
    rows = (("Van A", "4 Wheel Drive", "good", "York"), ("Bike A", "chain", "off road tyres", "Hull"), ("Van C", "front", "good", "14 Mill Lane, York"))
    got = read(f"<table>{head}{''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in row) + '</tr>' for row in rows)}</table>", fields=fields)
    assert [(r["name"], r["drive"], r["condition"], r.get("place")) for r in got] == [*rows[:2], ("Van C", "front", "good", None)]
    cards = "".join(f"<div><h3>{n}</h3><p>Drive: {d}</p><p>Condition: {c}</p><p>Place: {p}</p></div>" for n, d, c, p in rows)
    assert [(r["name"], r["drive"], r["condition"], r.get("place")) for r in read(cards, fields=fields)] == [*rows[:2], ("Van C", "front", "good", None)]


@pytest.mark.parametrize("word", ["Verkäufer", "Händler", "Vendeur", "Vendedor", "Prodavac", "Verkoper", "Sprzedawca", "Продавец", "Dealer", "Manager"])
def test_a_label_for_a_seller_fills_no_field_of_that_name(word):
    page = f"{OWN}<h1>Skiff</h1><p>{word}: Jane Roe</p>"
    assert read(page, fields=FIELDS | {word.casefold(): {"type": "str"}}) == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize(("field", "label"), [
    ("designer", "Designer"), ("designer", "Designers"), ("designers", "Designer"), ("type_designer", "Type designer"), ("designed_by", "Designed by"),
    ("design_by", "Design by"), ("designer_or_foundry", "Foundry"), ("designer", "Diseñadora"), ("created_by", "Created by"),
])
def test_a_designer_is_a_person_as_an_author_is(field, label):
    page = f"{OWN}<h1>Skiff</h1><p>{label}: Jane Roe</p><p>Design: clinker</p><p>Hull: larch</p>"
    assert read(page, fields=FIELDS | {field: {"type": "str"}}) == [{"name": "Skiff", "url": BASE, "hull": "larch"}]
    assert read(page, fields=FIELDS | {"design": {"type": "str"}})[0]["design"] == "clinker"   # how it is made is no person


@pytest.mark.parametrize("column", ["Telefon", "Cell", "Contact", "Téléphone", "Kontakt", "E-Mail", "Teléfono", "WhatsApp", "Телефон"])
def test_a_table_of_people_is_not_read(column):
    head = f"<tr><th>Name</th><th>Location</th><th>Condition</th><th>Price</th><th>{column}</th></tr>"
    assert read(f"<table>{head}<tr><td>Jane Roe</td><td>York</td><td>member</td><td>£4</td><td>x</td></tr></table>", fields=PEOPLE) == []


@pytest.mark.parametrize(("place", "other"), [("York", "0777 123456"), ("York", "jane@mail.example")])
def test_a_row_or_a_block_that_shows_how_to_reach_someone_is_not_read(place, other):
    fields = {n: PEOPLE[n] for n in ("name", "url", "place", "condition")}
    head = "<tr><th>Name</th><th>Location</th><th>Condition</th><th>Nr</th></tr>"
    row = f"<tr><td>Jane Roe</td><td>{place}</td><td>member</td><td>{other}</td></tr>"
    got = read(f"<table>{head}{row}<tr><td>Skiff</td><td>Hull</td><td>good</td><td>7</td></tr></table>", fields=fields)
    assert [r["name"] for r in got] == ["Skiff"]
    card = f"<div><h3>Jane Roe</h3><p>Location: {place}</p><p>Condition: member</p><p>Nr: {other}</p></div>"
    assert read(card * 2, fields=fields) == []


@pytest.mark.parametrize("heading", ["<h2>Cookies</h2>", "<h2>Our team</h2>", "<h2>Delivery</h2>"])
def test_a_table_under_a_heading_for_another_part_of_the_page_is_not_read(heading):
    assert read(f"{heading}<table><tr><th>Name</th><th>Hull</th><th>Price</th></tr><tr><td>_ga</td><td>x</td><td>£4</td></tr></table>") == []


# -- a page that lists things ------------------------------------------------------------------------------------------------
HEAD = "<tr><th>Item</th><th>Hull</th><th>Asking price</th></tr>"


def test_a_table_with_a_row_of_headings_gives_a_record_a_row():
    got = read(f'<table>{HEAD}<tr><td><a href="/skiff">Skiff</a></td><td>larch</td><td>£40</td></tr><tr><td>Punt</td><td>—</td><td>£25</td></tr></table>')
    assert got == [{"name": "Skiff", "url": "https://boats.example/skiff", "hull": "larch", "price": "£40"}, {"name": "Punt", "url": BASE, "price": "£25"}]


def test_blocks_with_a_heading_each_give_a_record_each():
    card = "<div class=card><h3>{}</h3><ul><li>Hull: {}</li><li>Price: £{}</li></ul></div>"
    got = read(f"<h1>Boats</h1><div>{card.format('Skiff', 'larch', 40)}{card.format('Punt', 'oak', 25)}</div>")
    assert got == [{"name": "Skiff", "url": BASE, "hull": "larch", "price": "£40"}, {"name": "Punt", "url": BASE, "hull": "oak", "price": "£25"}]


@pytest.mark.parametrize("rows", [
    "<tr><td><s>Skiff</s> SOLD</td><td>larch</td><td>£40</td></tr>",              # the page takes it back
    "<tr><td>Skiff</td><td>larch</td></tr>", '<tr><td>Skiff</td><td colspan=2>larch</td></tr>',
    "<tr hidden><td>Skiff</td><td>larch</td><td>£40</td></tr>", "<tr><td></td><td>larch</td><td>£40</td></tr>",
])
def test_a_row_that_is_not_surely_a_record_gives_none(rows):
    assert read(f"<table>{HEAD}{rows}</table>") == []


@pytest.mark.parametrize("head", [
    "<th>Item</th><th>Hull</th><th>Email</th>",                                   # people and how to reach them
    "<th>Name</th><th>Hull</th><th>Mobile phone</th>",
    "<th>Item</th><th>Colour</th><th>Mast</th>",                                  # nothing the order asks for
    "<td>Item</td><td>Skiff</td><td>Price</td>",                                  # no headings
    "<th>Ref</th><th>Hull</th><th>Price</th>",                                    # which column is the name is not said
])
def test_a_table_that_is_not_a_list_of_what_the_order_asks_for_is_not_read(head):
    assert read(f"<table><tr>{head}</tr><tr><td>Skiff</td><td>larch</td><td>£40</td></tr></table>") == []


def test_an_order_with_recipes_on_or_without_a_name_reads_no_labels():
    page = f"<table>{HEAD}<tr><td>Skiff</td><td>larch</td><td>£40</td></tr></table>"
    assert read(page) and read(page, how={**HOW, "recipes": "on"}) != read(page)
    assert read(page, how={**HOW, "structured": {"types": ["Product"], "map": {"price": "offers.price"}}}) == []


# -- labels and dates --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("field", "label", "same"), [
    ("hull", "Hull", True), ("fee_or_stipend", "Fee / stipend", True), ("fee_or_stipend", "Fee", True), ("application_deadline", "Apply by", True),
    ("application_deadline", "Closing date", True), ("place", "Where", True), ("number_of_rooms", "Rooms", True), ("licence", "License", True),
    ("styles", "Style", True), ("price", "Current price", True),
    ("application_deadline", "Application", False), ("start_date", "Date", False), ("price", "Shipping price", False), ("place", "Place of birth", False),
    ("length_of_stay", "Stay", True), ("length_of_stay", "Length", False), ("country_of_origin", "Country", False), ("place_of_birth", "Place", False),
    ("birth_place", "Location", False), ("delivery_cost", "Cost", False), ("rental_price", "Price", False), ("size", "Size guide", False),
    ("house_price", "House", False), ("hull", "", False), ("date_of_birth", "Date", False),
])
def test_a_label_is_a_field_s_when_it_has_its_words(field, label, same):
    assert shown.matches(field, label) is same


@pytest.mark.parametrize(("written", "read_as"), [
    (["5/1/2027", "14/1/2027"], ["2027-01-05", "2027-01-14"]), (["5/1/2027", "1/14/2027"], ["2027-05-01", "2027-01-14"]),
    (["5/1/2027"], ["5/1/2027"]), (["14/1/2027", "1/14/2027"], ["14/1/2027", "1/14/2027"]), (["31/02/2027"], ["31/02/2027"]),
    (["1 March 2027", "February 1, 2027", "3rd Sept 2026"], ["2027-03-01", "2027-02-01", "2026-09-03"]), (["Rolling", "2027-03-01"], ["Rolling", "2027-03-01"]),
])
def test_a_date_is_read_when_the_list_itself_says_which_number_is_the_day(written, read_as):
    assert shown.dates(written) == read_as


def test_only_a_date_field_has_its_dates_rewritten():
    page = f"{OWN}<h1>Skiff</h1><p>Built: 1 March 2020</p><p>Hull: 1 March 2020</p>"
    assert read(page) == [{"name": "Skiff", "url": BASE, "built": "2020-03-01", "hull": "1 March 2020"}]


def test_a_long_text_beside_a_label_never_costs_the_record():
    fields = FIELDS | {n: {"type": "str"} for n in ("mast", "sail", "keel")}
    facts = "".join(f"<p>{n}: {c * 480}</p>" for n, c in (("Mast", "a"), ("Sail", "b"), ("Keel", "c")))
    [got] = read(f"{OWN}<h1>Skiff</h1><p>Hull: larch</p>{facts}", fields=fields)
    assert got["name"] == "Skiff" and got["hull"] == "larch" and len(got) == 5   # two of the three long ones have room
    rows = "<tr><th>Item</th><th>Hull</th><th>Mast</th><th>Sail</th><th>Keel</th></tr><tr><td>Skiff</td><td>larch</td>"
    [got] = read(f"<table>{rows}<td>{'a' * 480}</td><td>{'b' * 480}</td><td>{'c' * 480}</td></tr></table>", fields=fields)
    assert got["hull"] == "larch" and len(got) == 5


@pytest.mark.parametrize("field", ["contact", "phone", "contact_email", "seller_mobile"])
def test_no_label_for_reaching_a_person_is_read_even_when_a_field_has_its_name(field):
    page = f"{OWN}<h1>Skiff</h1><p>{field.replace('_', ' ').capitalize()}: Jo Example, 0123</p>"
    assert read(page, fields=FIELDS | {field: {"type": "str"}}) == [{"name": "Skiff", "url": BASE}]


# -- limits ------------------------------------------------------------------------------------------------------------------
def test_the_limits_are_the_reader_s():
    assert (shown.MAX_ROWS, shown.MAX_VALUE) == (extract.MAX_RECORDS, extract.MAPPED_CAPS["value"])


def test_the_names_are_left_out_of_a_large_request():
    fields = FIELDS | {f"a_field_with_a_long_name_{i}": {"type": "str"} for i in range(39)}
    assert "shown" not in extract.sent_how(HOW, fields)["structured"]
    assert extract.sent_how(HOW, FIELDS)["structured"]["shown"] == ["hull", "built"]


@pytest.mark.parametrize("body", [
    "<table>" + HEAD + "<tr><td>Skiff</td><td>larch</td><td>£4</td></tr>" * 20_000 + "</table>",
    "<dl>" + "<dt>Hull</dt><dd>larch</dd>" * 40_000 + "</dl>",
    "<div><h3>Skiff</h3><p>Hull: larch</p><p>Price: £4</p></div>" * 20_000,
    "<table>" * 150 + HEAD + "</table>" * 150, "<h3>Skiff</h3>" * 60_000, "<p>" + "Hull: " * 100_000 + "</p>",
])
def test_a_huge_page_is_read_in_seconds(body):
    t = time.monotonic()
    read(body)
    read(f"{OWN}<h1>Skiff</h1>{body}")
    assert time.monotonic() - t < 8


@pytest.mark.parametrize("body", [
    "".join(f"<p>L{i}: v</p>" for i in range(60_000)), "<table><tr>" + "".join(f"<th>L{i}</th>" for i in range(90_000)) + "</tr></table>",
    "<table><tr><th>Name</th><th>F1</th></tr></table>" * 20_000, "<div>" * 5_000 + "".join(f"<p>L{i}: v</p>" for i in range(30_000)),
    "<p>" + '<a href="/x">y</a>' * 60_000 + "</p>", "".join(f"<p><b>Details</b></p><p>L{i}: v</p>" for i in range(30_000)),
])
def test_many_different_labels_and_many_fields_cost_no_time_and_no_record(body):
    fields = FIELDS | {f"f{i}": {"type": "str"} for i in range(24)}
    t = time.process_time()
    [got] = read(f"{OWN}<h1>Skiff</h1>{body}", fields=fields)
    assert got["name"] == "Skiff" and time.process_time() - t < 5   # the sandbox stops a parser at 10 CPU seconds
    read(body, fields=fields)
    assert time.process_time() - t < 10
