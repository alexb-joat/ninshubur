# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an order reads from the labels of a page (``ninshubur/explorer/shown.py``), on invented pages about bells, kites and mills, in English,
German and Serbian: its facts fill the fields of a thing that is known already, and make no new kind of row."""
from __future__ import annotations

import json
import re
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
    # labels without a colon, or several in a line, make no row either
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
    head = ld("Product", name="Tenor bell", url="https://bells.example/tenor") + ld("Product", name="TREBLE  bell")
    assert read(TABLE, head=head, **TWO) == [
        {"name": "Tenor bell", "url": "https://bells.example/tenor", "metal": "bronze", "weight": "412 kg"},
        {"name": "TREBLE bell", "metal": "iron", "weight": "90 kg"}]


@pytest.mark.parametrize("name", ["Tenor bell - large", "Tenor bell | Bell Yard", "Tenor", "The tenor bell"])
def test_a_record_with_a_name_only_like_the_row_s_gets_nothing(name):
    for more in ("", ld("Product", name="Angelus")):
        assert "metal" not in read(TABLE, head=ld("Product", name=name) + more, **TWO)[0]


def test_a_field_for_a_person_gets_no_person_s_name():
    labels = "<p>Recruiter: Ana Novak</p><p>Coach: Tom Reed</p><p>Author: Jane Roe</p><p>Metal: bronze</p>"
    for prop in ("name", "title"):
        o = order("name url recruiter coach author metal", "JobPosting", prop)
        got = read(f"<h1>Ringer</h1>{labels}", head=ld("JobPosting", **{prop: "Ringer"}), **o)
        assert [{k: v for k, v in r.items() if k != "url"} for r in got] == [{"name": "Ringer", "metal": "bronze"}]
    rows = "<table><tr><th>Name</th><th>Metal</th><th>Recruiter</th><th>Coach</th></tr>"
    rows += "<tr><td>Ringer</td><td>bronze</td><td>Ana Novak</td><td>Tom Reed</td></tr></table>"
    got = read(rows, head=ld("JobPosting", name="Ringer") + ld("JobPosting", name="Tuner"), **order("name url recruiter coach metal", "JobPosting"))
    assert "Novak" not in str(got) and "Reed" not in str(got) and got[0]["metal"] == "bronze"


@pytest.mark.parametrize("told, want", [
    ("Ana Novak", None), ({"name": "Ana Novak"}, None), ({"@type": "ContactPoint", "name": "Ana Novak"}, None),
    ({"@type": "Person", "name": "Ana Novak"}, None),
    (["Ana Novak", {"@type": "Organization", "name": "Bell Yard"}], None), ({"@type": "Organization", "name": "Bell Yard"}, "Bell Yard"),
    ([{"@type": "Person", "name": "Ana Novak"}, {"@type": "LocalBusiness", "name": "Bell Yard"}], "Bell Yard"),
])
@pytest.mark.parametrize("field, prop", [("recruiter", "applicationContact"), ("by", "author"), ("coach", "sponsor")])
def test_only_an_organisation_s_name_fills_a_field_for_a_person(told, want, field, prop):
    o = order(f"name url {field}")
    for path in (prop, f"{prop}.name"):
        o["how"]["structured"]["map"][field] = path
        [got] = read("<h1>Bells</h1>", head=ld("Product", name="Tenor", **{prop: told}), **o)
        assert got.get(field) in (want, want and [want])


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


# -- a label and a value without a colon between them -------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts", [
    "<div><div><span>Stoff</span><span>Preis</span></div><div><span>Nylon</span><span>4 €</span></div></div>",
    "<ul><li><div>Stoff</div><div>Preis</div></li><li><div>Lieferung</div><div>Rückgabe</div></li></ul>",
    "<p><b>Stoff</b> Nylon<br><b>Preis</b> 4 €</p>", "<p>Stoff – Nylon<br>Preis – 4 €</p>", "<p>Stoff: Nylon; Preis: 4 €</p>",
])
def test_labels_without_a_line_of_their_own_and_a_colon_fill_nothing(facts):
    assert read(f"<h1>Bora</h1>{facts}", head=ld("Product", name="Bora"), **KITE) == [{"name": "Bora", "url": BASE}]


# -- old pages that leave out the closing tags -----------------------------------------------------------------------------------
ROW = "<tr><td><a href='/k/{0}'>{0}</a></td><td>Nylon</td><td>{1} €</td></tr>"
CLOSED = [
    "<h1>Kites</h1><table><thead><tr><th>Name</th><th>Stoff</th><th>Preis</th></tr></thead><tbody>" + ROW.format("Bora", 4) + ROW.format("Jugo", 9)
    + "</tbody></table><p>Preis: 1 €</p>",
    "<ul>" + "".join(f"<li><h3>{n}</h3><p>Stoff: Nylon</p><p>Preis: {p} €</p></li>" for n, p in (("Bora", 4), ("Jugo", 9))) + "</ul>",
    "<table><tr><td>" + "<table>" + "<tr><th>Name</th><th>Stoff</th><th>Preis</th></tr>" + ROW.format("Bora", 4)
    + "</table></td><td>Preis: 1 €</td></tr></table>",
    # none of these gives a row, closed or open
    "<table><tr><th>Name</th><th>Phone</th><th>Stoff</th><th>Preis</th></tr><tr><td>Ana Kos</td><td>555 0100</td><td>Nylon</td><td>4 €</td></tr></table>",
    "<table><tr><th>Segler</th><th>Stoff</th><th>Preis</th></tr><tr><td>Ana Kos</td><td>Nylon</td><td>4 €</td></tr></table>",
    "<table><tr><td>Name</td><td>Stoff</td><td>Preis</td></tr><tr><td>Bora</td><td>Nylon</td><td>4 €</td></tr></table>",
    "<ul><li><b>Ana Kos</b> Stoff: Nylon</li><li><b>Ivo Lam</b> Stoff: Seide</li></ul>",
    "<h1>Bora</h1><dl><dt>Stoff</dt><dd>Nylon</dd><dt>Preis</dt><dd>4 €</dd></dl>",
]


@pytest.mark.parametrize("closed, names", list(zip(CLOSED, (["Bora", "Jugo"], ["Bora", "Jugo"], ["Bora"], [], [], [], [], []), strict=True)))
def test_a_page_without_closing_tags_gives_what_it_gives_with_them(closed, names):
    left_out = re.sub(r"</(?:td|th|tr|thead|tbody|li|dt|dd)>", "", closed)
    got = read(left_out, **KITE)
    assert left_out != closed and got == read(closed, **KITE) and [r["name"] for r in got] == names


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
    ("<p>Start: 10:30 – 12:00<br>Preis: 4 €</p>", {"start": "10:30 – 12:00", "preis": "4 €"}),
    ("<p>Start 10:30<br>Preis: 4 €<br>Treffpunkt: Tor 2</p>", {"preis": "4 €", "treffpunkt": "Tor 2"}),   # no label is marked there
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
