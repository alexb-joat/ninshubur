# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an order reads from the labels of a page (``ninshubur/explorer/shown.py``), on invented pages about bells, kites and mills, in English,
German and Serbian: more shapes of label fill the fields of a thing that is known already, and never make a row of their own."""
from __future__ import annotations

import json
import time

import pytest

from ninshubur.explorer import extract

BASE = "https://bells.example/bells/tenor"
STR = {"type": "str"}
BELL = {"name": STR, "url": {"type": "url"}, "metal": STR, "price": {"type": "money"}, "weight": STR, "place": STR}
KINDS = ["Bell", "Drachen", "Rundgang", "Mill", "Dom"]   # what the orders here call their things: the labels they name for the name
HOW = {"recipes": "off", "person_fields": "off",
       "structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}, "labels": {"name": KINDS}}}


def read(body: str, *, fields=BELL, how=HOW, base=BASE, head: str = "") -> list[dict]:
    page = f"<html><head>{head}</head><body>{body}</body></html>".encode()
    return extract.extract(page, base, "text/html", extract.sent_how(how, fields))["mapped"]


def order(names: str, types: str = "Product", name: str = "name", **labels) -> dict:
    """An order's fields and its ``how``, for a list of field names."""
    fields = {n: {"type": "url"} if n == "url" else STR for n in names.split()}
    structured = {"types": [types], "map": {"name": name, "url": "url"}, "labels": {"name": KINDS, **labels}}
    return {"fields": fields, "how": {**HOW, "structured": structured}}


def of_kind(o: dict, *kinds: str, types: tuple[str, ...] = ("Product",)) -> dict:
    """The order with these words for its kind of thing, in the labels it names or as the types it asks for."""
    o["how"]["structured"] = {**o["how"]["structured"], "types": list(types), "labels": {"name": list(kinds)} if kinds else {}}
    return o


def mapped(*paths: str) -> dict:
    """An order for a name, an address, a metal and a weight that reads these fields from the property of the same name."""
    o = order("name url metal weight")
    o["how"]["structured"]["map"].update({p: p for p in paths})
    return o


def ld(kind: str, **more) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@context": "https://schema.org", "@type": kind, **more})}</script>'


FACTS = "<ul><li>Metal: bronze</li><li>Weight: 412 kg</li><li>Price: £900</li></ul>"


# -- pages that give no row, whatever facts they show ------------------------------------------------------------------------------------
@pytest.mark.parametrize("page", [
    f"<h1>Tenor bell</h1>{FACTS}", f"<h1>Jane Roe</h1>{FACTS}", f"<h1>How to hang a bell</h1>{FACTS}", f"<h1>Jane Roe's bell</h1>{FACTS}",
    f"<h2>Tenor bell</h2>{FACTS}",                                                                              # one thing, and no structured data
    f"<h3>Tenor bell</h3>{FACTS}<h3>Treble bell</h3>{FACTS}", f"<h3>Jane Roe</h3>{FACTS}<h3>Tom Reed</h3>{FACTS}",       # headings in one block
    "<ul><li><b>Tenor</b> Metal: bronze, Weight: 9 kg, Price: £4</li><li><b>Treble</b> Metal: iron, Weight: 8 kg, Price: £5</li></ul>",
    "<table><tr><td>Name</td><td>Metal</td><td>Price</td></tr><tr><td>Tenor</td><td>bronze</td><td>£4</td></tr></table>",      # plain cells
    "<table><tr><th>Ringer</th><th>Metal</th><th>Price</th></tr><tr><td>Jane Roe</td><td>bronze</td><td>£4</td></tr></table>",
    "<table><tr><th>Product</th><th>Metal</th><th>Price</th></tr><tr><td>Tenor</td><td>bronze</td><td>£4</td></tr></table>",   # called after the type
    # labels in the other shapes alone make no row either
    *("".join(f"<div><h3>{n}</h3>{facts}</div>" for n in ("Tenor", "Treble")) for facts in (
        "<ul><li><b>Metal</b> bronze</li><li><b>Weight</b> 9 kg</li><li><b>Price</b> £4</li></ul>", "<p>Metal: bronze; Weight: 9 kg; Price: £4</p>",
        "<p>Metal <b>bronze</b></p><p>Weight <b>9 kg</b></p><p>Price <b>£4</b></p>")),
])
def test_a_page_gives_no_new_kind_of_row(page):
    assert read(page, head="<title>Tenor bell</title>", **order("name url metal weight price", types="Product")) == []


# -- the name under another property, bare structured records -----------------------------------------------------------------------------
@pytest.mark.parametrize(("kind", "prop"), [("JobPosting", "title"), ("Article", "headline"), ("Organization", "legalName"), ("Demand", "itemOffered.name")])
def test_an_order_whose_name_is_another_property_reads_labels_too(kind, prop):
    o = order("name url metal weight", kind, prop)
    told = {"itemOffered": {"name": "Tenor bell"}} if "." in prop else {prop: "Tenor bell"}
    [got] = read(f"<h1>Tenor bell</h1>{FACTS}", head=ld(kind, **told), **o)
    assert (got["name"], got["metal"], got["weight"]) == ("Tenor bell", "bronze", "412 kg")


TABLE = ("<h1>Bells</h1><table><tr><th>Name</th><th>Metal</th><th>Weight</th></tr>"
         "<tr><td><a href='/tenor'>Tenor bell</a></td><td>bronze</td><td>412 kg</td></tr>"
         "<tr><td><a href='/treble'>Treble bell</a></td><td>iron</td><td>90 kg</td></tr></table>")
TWO = order("name url metal weight")


def test_bare_structured_records_get_the_facts_the_table_shows():
    head = ld("Product", name="Tenor bell", url="https://bells.example/tenor") + ld("Product", name="Treble bell | Bell Yard")
    assert read(TABLE, head=head, **TWO) == [
        {"name": "Tenor bell", "url": "https://bells.example/tenor", "metal": "bronze", "weight": "412 kg"},
        {"name": "Treble bell | Bell Yard", "metal": "iron", "weight": "90 kg"}]


@pytest.mark.parametrize("head", [
    ld("Product", name="Tenor bell", url="https://bells.example/other-tenor") + ld("Product", name="Angelus"),     # one name, two addresses
    ld("Product", name="Tenor bell") + ld("Product", name="Tenor bell", color="green"),                            # which of the two is not said
])
def test_a_row_goes_to_no_record_when_it_is_not_surely_the_same_thing(head):
    o = mapped("weight")
    o["fields"]["color"], o["how"]["structured"]["map"]["color"] = STR, "color"
    assert all("metal" not in r for r in read(TABLE, head=head, **o) if r["name"] == "Tenor bell")


def test_a_table_adds_no_row_to_the_structured_records():
    got = read(TABLE, head=ld("Product", name="Gift voucher", url="https://bells.example/voucher"), **TWO)
    assert got == [{"name": "Gift voucher", "url": "https://bells.example/voucher"}]


def test_a_field_that_meets_a_person_is_not_filled_from_a_row():
    o = order("name url metal weight")
    o["how"]["structured"]["map"]["metal"] = "maker.name"
    head = ld("Product", name="Tenor bell", maker={"@type": "Person", "name": "Jane Roe"}) + ld("Product", name="Treble bell")
    assert all("metal" not in r for r in read(TABLE, head=head, **o))


KITE = order("name url stoff spannweite preis")


# -- labels and values in other shapes --------------------------------------------------------------------------------------------
MILL = order("name url river stones built")
WANT = {"name": "Upper mill", "url": BASE, "river": "Ash", "stones": "French burr"}


@pytest.mark.parametrize("facts", [
    "<div><div><span>River</span><span>Ash</span></div><div><span>Stones</span><span>French burr</span></div></div>",
    "<ul><li><div>River</div><div>Ash</div></li><li><div>Stones</div><div>French burr</div></li></ul>",
    "<div><p><b>Ash</b><small>River</small></p><p><b>French burr</b><small>Stones</small></p></div>",               # the value first
    '<div><div class="l">River</div><div class="v">Ash</div><div class="l">Stones</div><div class="v">French burr</div></div>',
    "<ul><li><b>River</b> Ash</li><li><strong>Stones</strong> French burr</li></ul>", "<p><b>River</b> Ash<br><b>Stones</b> French burr</p>",
    "<ul><li>River – Ash</li><li>Stones – French burr</li></ul>",
    "<table><tr><td>River</td><td>Ash</td></tr><tr><td>Stones</td><td>French burr</td></tr></table>",
    "<table><tr><th>River</th><td>Ash</td><th>Stones</th><td>French burr</td></tr></table>",
    "<p>River: Ash. Stones: French burr.</p>", "<p>River: Ash; Stones: French burr</p>", "<p>River: Ash | Floors: 3 | Stones: French burr</p>",
    "<p>River: Ash, Stones: French burr</p>",
])
def test_labels_are_read_in_the_shapes_pages_write_them(facts):
    assert read(f"<div><h1>Upper mill</h1><div>{facts}</div></div>", head=ld("Product", name="Upper mill"), **MILL) == [WANT]
    assert read(f"<div><h1>Upper mill</h1><div>{facts}</div></div>", **MILL) == []


def test_a_block_that_is_a_row_already_gets_the_facts_in_other_shapes():
    o = order("name url river stones built floors")
    more = ("<ul><li><b>Built</b> 1802</li><li><b>Floors</b> 3</li></ul>", "<p>Built: 1802; Floors: 3</p>")
    for facts in more:
        page = "".join(f"<div><h2>{n}</h2><p>River: Ash</p><p>Stones: burr</p>{facts}</div>" for n in ("Upper mill", "Low mill"))
        assert [(r["name"], r["river"], r["built"], r["floors"]) for r in read(page, **o)] == [
            ("Upper mill", "Ash", "1802", "3"), ("Low mill", "Ash", "1802", "3")]
        # one of them for a person: the row stays as it was
        page = page.replace("</ul>", "<li><b>Phone</b> 0777 123456</li></ul>").replace("Floors: 3</p>", "Floors: 3; Phone: 0777 123456</p>")
        assert [set(r) for r in read(page, **o)] == [{"name", "url", "river", "stones"}] * 2


def test_a_value_with_marks_in_it_stays_whole():
    got = read("<h1>Горњи млин</h1><p>Река: Св. Петка. Камен: гранит, бели; Спратова: 3</p>",
               head=ld("Product", name="Горњи млин"), **of_kind(order("name url река камен"), "Млин"))
    assert got == [{"name": "Горњи млин", "url": BASE, "река": "Св. Петка", "камен": "гранит, бели"}]


@pytest.mark.parametrize("facts", [
    "<p>River: Ash Stones: French burr</p>",                                                                   # where the first value ends is not said
    "<ul><li><b>River</b> walks for all</li><li><b>Stones</b> and more to see</li></ul>",                       # sentences
    "<div><div><span>River</span><span>Stones</span></div><div><span>Ash</span><span>French burr</span></div></div>",   # headings over values
    "<table><tr><td>River</td><td>Stones</td></tr><tr><td>Ash</td><td>burr</td></tr></table>",
    "<table><tr><td>River</td><td>Trout</td></tr><tr><td>Sea</td><td>Cod</td></tr></table>",                     # one word alike in plain cells
    "<p>River: Ash, Stones: burr; River: Elm, Stones: granite</p>",                                             # two mills in one line
    "<div><div><span>River</span><span>Ash</span></div></div>",                                                 # one pair is no list of facts
    "<ul><li><b>River</b> 0777 123456</li><li><b>Stones</b> ask Jane Roe</li></ul>",
    "<ul><li>Soup – £4</li><li>Bread – £2</li></ul>",
])
def test_a_shape_that_is_not_surely_labels_and_values_gives_nothing(facts):
    assert read(f"<h1>Upper mill</h1><div>{facts}</div>", head=ld("Product", name="Upper mill"), **MILL) == [{"name": "Upper mill", "url": BASE}]


def test_private_details_stay_out_of_the_new_shapes():
    for more in ("<li><b>Miller</b> Jane Roe</li><li><b>Phone</b> 0777 123456</li>", "<li><b>Phone</b> x</li>"):
        facts = f"<ul><li><b>River</b> Ash</li><li><b>Stones</b> burr</li>{more}</ul>"
        [got] = read(f"<h1>Upper mill</h1>{facts}", head=ld("Product", name="Upper mill"), **MILL)
        assert "Jane" not in str(got) and "0777" not in str(got)


# -- old pages that leave out the closing tags -----------------------------------------------------------------------------------
def test_a_table_without_closing_tags_is_read():
    page = ("<h1>Kites</h1><table><tr><th>Name<th>Stoff<th>Preis"
            "<tr><td><a href='/k/bora'>Bora</a><td>Nylon<td>40 €<tr><td><a href='/k/jugo'>Jugo</a><td>Seide<td>90 €</table>")
    assert read(page, **KITE) == [{"name": "Bora", "url": "https://bells.example/k/bora", "stoff": "Nylon", "preis": "40 €"},
                                  {"name": "Jugo", "url": "https://bells.example/k/jugo", "stoff": "Seide", "preis": "90 €"}]
    people = ("<h1>Team</h1><table><tr><th>Name<th>Phone<th>Stoff<th>Preis"
              "<tr><td>Ana Kos<td>555 0100<td>Nylon<td>4 €<tr><td>Ivo Lam<td>555 0101<td>Seide<td>5 €</table>")
    assert read(people, **KITE) == []


# -- a cell that may hold more than the name ---------------------------------------------------------------------------
def names(page: str, **kw) -> list[str]:
    return [r["name"] for r in read(page, **(kw or KITE))]


def _kites(a: str, b: str) -> str:
    return ("<table><tr><th>Name</th><th>Stoff</th><th>Preis</th></tr>"
            f"<tr><td>{a}</td><td>Nylon</td><td>4 €</td></tr><tr><td>{b}</td><td>Seide</td><td>9 €</td></tr></table>")


@pytest.mark.parametrize("a, b, whole", [
    ("<b>Alder</b><br>Oak desk", "<b>Birch</b><br>Ash desk", ["Alder Oak desk", "Birch Ash desk"]),
    ("1. FC Lipa", "2. FC Brezje", ["1. FC Lipa", "2. FC Brezje"]),
])
def test_a_name_stays_whole(a, b, whole):
    assert names(_kites(a, b)) == whole


def test_a_second_line_that_reaches_a_person_still_takes_the_row_out():
    assert names(_kites("<b>Bora</b><br>Tel. 0777 123456", "<b>Jugo</b><br>neu")) == ["Jugo neu"]


# -- a clock time in a line ---------------------------------------------------------------------------------------------------------
TOUR = order("name url start preis treffpunkt")
WALK = ld("Product", name="Rundgang durch die Stadt")


@pytest.mark.parametrize("facts, want", [
    ("<p>Start: 10:30, Preis: 4 €</p>", {"start": "10:30", "preis": "4 €"}),
    ("<p>Start: 10:30 – 12:00<br>Preis: 4 €</p>", {"start": "10:30 – 12:00", "preis": "4 €"}),
    ("<p>Start 10:30<br>Preis: 4 €<br>Treffpunkt: Tor 2</p>", {"preis": "4 €", "treffpunkt": "Tor 2"}),   # no label is marked there
    ("<p><b>Start</b> 10:30<br><b>Preis</b> 4 €</p>", {"start": "10:30", "preis": "4 €"}),
    ("<p>Start – 9:15 Uhr<br>Preis – 4 €</p>", {"start": "9:15 Uhr", "preis": "4 €"}),
    ("<p>Start um 10:30: Preis: 4 €</p><p>Preis: 4 €<br>Treffpunkt: Tor 2</p>", {"preis": "4 €", "treffpunkt": "Tor 2"}),
])
def test_the_colon_of_a_clock_time_marks_no_label(facts, want):
    assert read(f"<h1>Rundgang durch die Stadt</h1>{facts}", head=WALK, **TOUR) == [{"name": "Rundgang durch die Stadt", "url": BASE, **want}]


def test_a_label_with_a_clock_time_in_it_is_not_cut_there():
    got = read("<h1>Rundgang durch die Stadt</h1><p>Start 10:30<br>Preis: 4 €<br>Treffpunkt: Tor 2</p>", head=WALK,
               **order("name url start_10 preis treffpunkt"))
    assert "start_10" not in got[0]


# -- a number without a label ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line", ["<p>3 seats</p><p>left</p>", "<p>Our café</p><p>40 seats</p>", "<p>400 m</p><p>from the station</p>", "<p>36 seats</p>"])
def test_a_number_without_a_label_fills_nothing(line):
    got = read(f"<h1>Dom kulture i sporta</h1><p>Heating: gas</p><p>Roof: slate</p>{line}",
               head=ld("Product", name="Dom kulture i sporta"), **order("name url heating roof seats height_m"))
    assert got == [{"name": "Dom kulture i sporta", "url": BASE, "heating": "gas", "roof": "slate"}]


@pytest.mark.parametrize("one", ["<p>5 m</p>", "<span>36 seats</span>", "<p>Heating <b>5 m</b></p>", "<p>Heating: gas</p>", "<a href=/x/bora>more</a>"])
def test_a_long_run_of_short_facts_does_not_hold_the_parser_up(one):
    fields = order("name url heating roof seats height_m")
    start = time.process_time()
    read(f"<h1>Dom kulture i sporta</h1><div>{one * 20_000}</div>", head=ld("Product", name="Dom kulture i sporta"), **fields)
    assert time.process_time() - start < 8   # it took 25 s when each line looked at all the others; about 1 s now


# -- a label, then a value that is marked up ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts, want", [
    ("<p>Preis <strong>4 €</strong></p>", {"preis": "4 €"}),
    ("<p>Preis <strong>4 €</strong>.</p>", {"preis": "4 €"}),
    ("<p>Stoff <b>Nylon</b><br>Preis <b>4 €</b></p>", {"stoff": "Nylon", "preis": "4 €"}),
    ("<ul><li>Stoff <em>Nylon</em></li><li>Preis <em>4 €</em></li></ul>", {"stoff": "Nylon", "preis": "4 €"}),
    ("<p>Preis <b>Liste</b></p>", {}),                                        # one alone needs a number
    ("<p>Preis <b>4 €</b> für Kinder</p>", {}),                               # the sentence goes on
    ("<p>Der alte Preis <b>4 €</b></p>", {}), ("<p>Preis <b>4 €</b> <b>5 €</b></p>", {}),
    ("<p>Preis <b>4 €</b></p><p>Preis <b>5 €</b></p>", {}),   # two things may stand there
    ("<p>Preis <s>4 €</s></p>", {}),
    ("<p>Stoff <b>0777 123456</b></p>", {}),
])
def test_a_label_before_a_marked_value_is_read(facts, want):
    got = read(f"<h1>Drachen „Bora“</h1><p>Spannweite: 2 m</p><p>Gewicht: 1 kg</p>{facts}",
               head=ld("Product", name="Drachen „Bora“"), **order("name url stoff spannweite preis gewicht"))
    got = [{n: v for n, v in r.items() if n in ("stoff", "preis")} for r in got]
    assert got == [want]


# -- structured data comes before what the page shows ---------------------------------------------------------------------------------
def _sale(price, day, facts: str) -> dict:
    o = order("name url metal")
    o["fields"].update(price={"type": "money"}, closes={"type": "date"})
    o["how"]["structured"]["map"].update(price="offers.price", closes="offers.validThrough")
    offer = {"@type": "Offer", "price": price, "priceCurrency": "GBP", "validThrough": day}
    [got] = read(f"<h1>Tenor bell</h1>{facts}", head=ld("Product", name="Tenor bell", offers=offer), **o)
    return {"price": got.get("price"), "closes": got.get("closes")}


SAID = {"price": "900 GBP", "closes": "2027-03-01"}


@pytest.mark.parametrize("facts", [
    "<p>Price: £750</p>", "<p>Closes: 15 April 2027</p>", "<p>Price: from £750 to £800</p>", "<p>Price: £75 deposit</p>",
    "<p>Price: £75 per month for 12 months</p>", "<h2>Reviews</h2><p>Price: £5</p>",
])
def test_a_price_or_day_in_the_data_is_kept_whatever_the_page_shows(facts):
    assert _sale("900", "2027-03-01", facts) == SAID


# -- where a thing is, when the order has a field for it without a path ----------------------------------------------------------------
def _at(*places, **more) -> dict:
    head = ld("Event", name="Glockentag", url=BASE, location=list(places) if len(places) != 1 else places[0], **more)
    [got] = read("<h1>Glockentag</h1>", head=head, **order("name url town", types="Event"))
    return got


def _place(town, **more) -> dict:
    return {"@type": "Place", "address": {"@type": "PostalAddress", "addressLocality": town, "streetAddress": "Glockengasse 4"}, **more}


def test_a_thing_s_own_place_fills_the_town():
    assert _at(_place("Aachen", name="Alte Halle")) == {"name": "Glockentag", "url": BASE, "town": "Aachen"}
    assert _at(_place("Aachen"), _place("aachen"))["town"] == "Aachen"
    job = ld("JobPosting", name="Glockengießer", url=BASE, jobLocation=_place("Aachen"))
    assert read("<h1>Glockengießer</h1>", head=job, **order("name url city", types="JobPosting"))[0]["city"] == "Aachen"


@pytest.mark.parametrize("places", [
    [_place("Aachen"), _place("Bonn")], [_place("Aachen"), {"@type": "Place", "name": "Online"}], ["Glockengasse 4, Aachen"],
    [{"@type": "Person", "name": "Ana Kos", "address": {"addressLocality": "Aachen"}}], [_place("Glockengasse 4")], [_place("0777 123456")],
    [{"@type": "Place", "address": "Glockengasse 4, Aachen"}],
])
def test_a_place_that_is_not_surely_one_town_fills_nothing(places):
    assert "town" not in _at(*places)


# -- pages about people, by the review of 24 December ------------------------------------------------------------------------------------
BOAT = order("name url class boat colour")
CREW = "<tr><td>Anna Kowalski</td><td>Senior</td><td>Laser</td></tr><tr><td>Tom Reed</td><td>Junior</td><td>Optimist</td></tr></table>"


@pytest.mark.parametrize("page", [
    *(f"<h1>{n}</h1><p>Class: Senior</p><p>Boat: Laser</p><p>Colour: red</p>" for n in
      ("Anna Kowalski", "Anna van der Berg", "Maria Jose Lopez de Vega", "Anna-Lena O’Brien", "Hugh Sail", "anna kowalski", "Anna Kowalski – Sail no. 12")),
    *(f"<table><tr><th>{h}</th><th>Class</th><th>Boat</th></tr>{CREW}" for h in ("Sailor", "Helm", "Guest", "Child", "Parent", "Holder", "Donor", "Halter")),
    f"<table><tr><td>Helm</td><td>Class</td><td>Boat</td></tr>{CREW}",
    "<ul><li><a href='/m/anna'>Anna Kowalski</a> – Boat: Laser, Class: Senior</li><li><a href='/m/tom'>Tom Reed</a> – Boat: Optimist, Class: Junior</li></ul>",
])
@pytest.mark.parametrize("fields", [of_kind(order("name url class boat colour")), of_kind(order("name url class boat colour"), "Sail"), BOAT])
def test_a_page_about_people_gives_no_name(page, fields):
    assert read(page, **fields) == []


def _table(head: str, *rows: str) -> str:
    cells = ["".join(f"<{tag}>{c}</{tag}>" for c in row.split("|")) for tag, row in [("th", head), *(("td", r) for r in rows)]]
    return "<table>" + "".join(f"<tr>{c}</tr>" for c in cells) + "</table>"


@pytest.mark.parametrize("names, page", [
    ("duration purpose", "<h1>Cookies</h1>" + _table("Cookie|Duration|Purpose", "_sid|30 days|login", "_an|90 days|counting")),
    ("duration purpose", "<p><strong>Cookies</strong> Duration: 30 days</p><p><strong>Analytics</strong> Duration: 90 days</p>"),
    ("departs platform", _table("Stop|Departs|Platform", "Elsbeck|09:10|2", "Lipa|09:40|1")),
    ("room level", _table("Time|Room|Level", "Morning|A1|beginners", "Evening|B2|advanced")),
    ("price seats", _table("Plan|Price|Seats", "Basic|£5|1", "Pro|£15|10")),
    ("price opens", "<ul><li><b>Monday</b> Opens: 9:00, Price: £4</li><li><b>Tuesday</b> Opens: 10:00, Price: £5</li></ul>"),
    ("price wood", "<h3>How do I pay?</h3><p>Price: £4</p><p>Wood: any</p><h3>Do you deliver?</h3><p>Price: £9</p><p>Wood: oak</p>"),
    ("price wood", "<ul><li><a href=/a>Ähnliche Artikel</a> – Price: £4</li><li><a href=/b>Oak</a> – Price: £9</li></ul>"),
    ("price wood", _table("Valley|Wood|Price", "Upper|oak|£4", "Lower|ash|£9")),
    *(("price wood", f"<h1>{h}</h1><p>Price: £4</p><p>Wood: oak</p>") for h in
      ("Page not found", "Sign in to see more", "Seite nicht gefunden", "Opening hours", "Delivery")),
])
def test_a_page_about_none_of_the_things_gives_no_row(names, page):
    for fields in (order(f"name url {names}"), of_kind(order(f"name url {names}"), "Desk", "Kite"), of_kind(order(f"name url {names}"))):
        assert read(page, **fields) == []


@pytest.mark.parametrize("link", ["With <a href='/t/%s'>Tom Reed</a>", "by <a href='/u/%s'>Tom Reed</a>", "<a href='/u/%s'><img src=a.jpg></a>",
                                  "<a href='/wood/%s'>oak</a>", "<a href='/compare/add/%s'>Compare</a>", "<a href='/people/%s'>more</a>"])
def test_the_address_of_a_row_is_its_name_s_link_or_the_page_s(link):
    page = "".join(f"<div><h3>{n}</h3><p>Stoff: Nylon</p><p>Preis: {i} €</p>{link % i}</div>" for i, n in enumerate(("Bora", "Jugo"), 1))
    assert [r["url"] for r in read(page, **KITE)] == [BASE, BASE]
