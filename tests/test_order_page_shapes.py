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
    page = "<h1>Molino del río de arriba</h1><dl><dt>Río</dt><dd>Tera</dd><dt>Siglo</dt><dd>XVIII</dd></dl>"
    got = read(page, **of_kind(order("name url río siglo"), "Molino"))
    assert got == [{"name": "Molino del río de arriba", "url": BASE, "río": "Tera", "siglo": "XVIII"}]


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

    marked = '<div itemscope itemtype="https://schema.org/Person"><h1 itemprop="name">Tenor bell</h1></div>'
    assert read(f"{marked}{FACTS}") == []


# -- the name under another property, the page's own address, bare structured records ---------------------------------------------
@pytest.mark.parametrize(("kind", "prop"), [("JobPosting", "title"), ("Article", "headline"), ("Organization", "legalName"), ("Demand", "itemOffered.name")])
def test_an_order_whose_name_is_another_property_reads_labels_too(kind, prop):
    o = order("name url metal weight", kind, prop)
    told = {"itemOffered": {"name": "Tenor bell"}} if "." in prop else {prop: "Tenor bell"}
    want = [{"name": "Tenor bell", "url": BASE, "metal": "bronze", "weight": "412 kg"}]
    assert read(f"<h1>Tenor bell</h1>{FACTS}", **o) == want
    assert read(f"<h1>Tenor bell</h1>{FACTS}", head=ld(kind, **told), **o) == want
    table = "<table><tr><th>Name</th><th>Metal</th><th>Weight</th></tr><tr><td>Treble</td><td>iron</td><td>90 kg</td></tr></table>"
    assert read(table, **o) == [{"name": "Treble", "url": BASE, "metal": "iron", "weight": "90 kg"}]


def test_a_page_without_a_main_heading_is_known_by_its_title():
    bell = ld("Product", name="Tenor bell")
    assert read("<p>Bronze.</p>", head=f"<title>Tenor bell | Bell Yard</title>{bell}") == [{"name": "Tenor bell", "url": BASE}]
    for title in ("Bells | Bell Yard", "Tenor bells"):
        assert read("<p>Bronze.</p>", head=f"<title>{title}</title>{bell}") == [{"name": "Tenor bell"}]


def test_things_of_a_list_without_addresses_get_the_list_s():
    two = ld("Product", name="Tenor bell") + ld("Product", name="Treble bell")
    assert read("<h1>Bells</h1>", head=two) == [{"name": "Tenor bell", "url": BASE}, {"name": "Treble bell", "url": BASE}]
    # one is the page's own thing, one says an address that is none, two have one name: nothing is said of the others' addresses
    assert read("<h1>Tenor bell</h1>", head=two) == [{"name": "Tenor bell", "url": BASE}, {"name": "Treble bell"}]
    assert read("<h1>Bells</h1>", head=ld("Product", name="Tenor bell") + ld("Product", name="Treble bell", url="javascript:x")) == [
        {"name": "Tenor bell"}, {"name": "Treble bell"}]
    assert all("url" not in r for r in read("<h1>Bells</h1>", head=two + ld("Product", name="Tenor bell", weight="3 kg"), **mapped("weight")))


TABLE = ("<h1>Bells</h1><table><tr><th>Name</th><th>Metal</th><th>Weight</th></tr>"
         "<tr><td><a href='/tenor'>Tenor bell</a></td><td>bronze</td><td>412 kg</td></tr>"
         "<tr><td><a href='/treble'>Treble bell</a></td><td>iron</td><td>90 kg</td></tr></table>")
TWO = order("name url metal weight")


def test_bare_structured_records_get_what_the_table_shows():
    head = ld("Product", name="Tenor bell", url="https://bells.example/tenor") + ld("Product", name="Treble bell | Bell Yard")
    assert read(TABLE, head=head, **TWO) == [
        {"name": "Tenor bell", "url": "https://bells.example/tenor", "metal": "bronze", "weight": "412 kg"},
        {"name": "Treble bell | Bell Yard", "url": "https://bells.example/treble", "metal": "iron", "weight": "90 kg"}]


@pytest.mark.parametrize("head", [
    ld("Product", name="Tenor bell", url="https://bells.example/other-tenor") + ld("Product", name="Angelus"),     # one name, two addresses
    ld("Product", name="Tenor bell") + ld("Product", name="Tenor bell", color="green"),                            # which of the two is not said
])
def test_a_row_goes_to_no_record_when_it_is_not_surely_the_same_thing(head):
    o = mapped("weight")
    o["fields"]["color"], o["how"]["structured"]["map"]["color"] = STR, "color"
    assert all("metal" not in r for r in read(TABLE, head=head, **o) if r["name"] == "Tenor bell")


def test_a_table_beside_a_bare_record_of_something_else_is_read():
    got = read(TABLE, head=ld("Product", name="Gift voucher", url="https://bells.example/voucher"), **TWO)
    assert [r["name"] for r in got] == ["Gift voucher", "Tenor bell", "Treble bell"]
    assert len(read(TABLE, head=ld("Product", name="Gift voucher", weight="1 g"), **mapped("weight"))) == 1       # a record with facts goes first, as before
    assert len(read(TABLE, head=ld("Product", name="The tenor bell of 1902"), **TWO)) == 1        # perhaps the same bell under another name


def test_a_field_that_meets_a_person_is_not_filled_from_a_row():
    o = order("name url metal weight")
    o["how"]["structured"]["map"]["metal"] = "maker.name"
    head = ld("Product", name="Tenor bell", maker={"@type": "Person", "name": "Jane Roe"}) + ld("Product", name="Treble bell")
    assert all("metal" not in r for r in read(TABLE, head=head, **o))


# -- tables: a name column called after the kind of thing, and headings in plain cells -------------------------------------------
def table(head: str, *rows: str, cell: str = "th") -> str:
    """A table from rows written as ``a | b | c``; a name in ``<...>`` links to its own page."""
    def tr(row: str, tag: str) -> str:
        cells = (f'<a href="/{c.strip()[1:-1].lower()}">{c.strip()[1:-1]}</a>' if c.strip().startswith("<") else c.strip() for c in row.split("|"))
        return "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"
    return f"<table>{tr(head, cell)}{''.join(tr(row, 'td') for row in rows)}</table>"


KITE = order("name url stoff spannweite preis")


@pytest.mark.parametrize(("page", "names"), [
    (table("Drachen | Stoff | Spannweite", "<Bora> | Nylon | 2 m", "<Mistral> | Seide | 3 m"), ["Bora", "Mistral"]),
    (table("Drachen | Stoff | Spannweite", "Bora | Nylon | 2 m", "Mistral | Seide | 3 m"), ["Bora", "Mistral"]),                  # without links
    (table("Nr. | Drachen | Stoff | Spannweite", "1 | Bora | Nylon | 2 m", "2 | Mistral | Seide | 3 m"), ["Bora", "Mistral"]),
    (table("Typ | Drachen | Stoff | Spannweite", "Lenk | Bora | Nylon | 2 m", "Einleiner | Mistral | Seide | 3 m"), ["Bora", "Mistral"]),
    (table("Stoff | Spannweite | Drachen", "Nylon | 2 m | <Bora>", "Seide | 3 m | <Mistral>"), ["Bora", "Mistral"]),              # the links tell
    ("<table><tr><td colspan=3>Alle Drachen</td></tr>" + table("Drachen | Stoff | Spannweite", "Bora | Nylon | 2 m", "Drachen | Stoff | Spannweite",
                                                               "Mistral | Seide | 3 m")[7:], ["Bora", "Mistral"]),                # a title, headings twice
    (table("Name | Stoff | Spannweite", "Bora | Nylon | 2 m", "Mistral | Seide | 3 m", cell="td"), ["Bora", "Mistral"]),          # plain cells
    (table("Drachen | Stoff | Spannweite", "Bora | Nylon | 2 m", "Mistral | Seide | 3 m", cell="td"), ["Bora", "Mistral"]),
])
def test_a_table_is_read_when_its_name_column_or_its_headings_are_not_marked_so(page, names):
    got = read(page, **KITE)
    assert [(r["name"], r["stoff"], r["spannweite"]) for r in got] == list(zip(names, ("Nylon", "Seide"), ("2 m", "3 m"), strict=True))


@pytest.mark.parametrize("page", [
    table("Größe | Stoff | Spannweite", "Klein | Nylon | 2 m", "Groß | Seide | 3 m"),                          # sizes of one kite
    table("Spieler | Stoff | Spannweite", "Jana Roth | Nylon | 2 m", "Ole Sand | Seide | 3 m"),                # people
    table("Verkäufer | Stoff | Spannweite", "Jana Roth | Nylon | 2 m", "Ole Sand | Seide | 3 m"),
    table("Drachen | Beruf | Stoff | Spannweite", "Jana Roth | Lehrerin | Nylon | 2 m", "Ole Sand | Koch | Seide | 3 m"),
    table("Drachen | Stoff | Spannweite", "Bora | Nylon | 2 m", "Bora | Seide | 3 m"),                         # one name twice tells nothing apart
    table("Drachen | Stoff | Spannweite", "1021 | Nylon | 2 m", "1022 | Seide | 3 m"),
    table("Stoff | Spannweite | Werkstatt", "Nylon | 2 m | Norden", "Seide | 3 m | Watt"),
    table("Suppe | Brot | Getränk", "Linsen | Roggen | Tee", "Erbsen | Weizen | Saft"),                        # a menu
    table("Leistung | Preis | Dauer", "Reparatur | 20 € | 1 h", "Beratung | 10 € | 2 h"),                      # a price list of something else
    table("Stoff | Nylon", "Spannweite | 2 m", "Preis | 40 €", cell="td"),                                     # facts of one kite, two cells a row
    table("Stoff | Nylon | Spannweite | 2 m", "Preis | 40 € | Farbe | rot", "Schnur | 30 m | Alter | 2", cell="td"),
    table("Stoff | Spannweite", "Preis | Farbe", "Schnur | Alter", cell="td"),
])
def test_a_table_whose_names_are_not_surely_known_gives_nothing(page):
    assert read(page, **of_kind(order("name url stoff spannweite preis"), types=("Drachen",))) == []


def test_a_plain_row_of_headings_keeps_the_checks_on_people():
    rows = ("Bora | Nylon | 2 m", "Jana | Seide | 0777 123456", "Mistral | Hauptstraße 12a | 3 m")
    got = read(table("Drachen | Stoff | Spannweite", *rows, cell="td"), **KITE)
    assert [(r["name"], r.get("stoff")) for r in got] == [("Bora", "Nylon"), ("Mistral", None)]
    assert read(table("Drachen | Stoff | Spannweite | Telefon", "Bora | Nylon | 2 m | x", "Mistral | Seide | 3 m | y", cell="td"), **KITE) == []


def test_a_row_or_a_block_gets_the_one_link_beside_its_name():
    def rows(*links: str) -> list:
        body = "".join(f"<tr><td>{n}</td><td>Nylon</td><td>2 m</td><td>{a}</td></tr>" for n, a in zip(("Bora", "Mistral"), links, strict=True))
        page = f"<table><tr><th>Drachen</th><th>Stoff</th><th>Spannweite</th><th></th></tr>{body}</table>"
        cards = "".join(f"<div><h3>{n}</h3><p>Stoff: Nylon</p><p>Spannweite: 2 m</p>{a}</div>" for n, a in zip(("Bora", "Mistral"), links, strict=True))
        assert [r["url"] for r in read(page, **KITE)] == [r["url"] for r in read(cards, **KITE)]
        return [r["url"].removeprefix("https://bells.example") for r in read(page, **KITE)]
    assert rows("<a href='/d/1'>mehr</a>", "<a href='/d/2'><img src='b.jpg'></a> <a href='/d/2'>mehr</a>") == ["/d/1", "/d/2"]
    here = [BASE.removeprefix("https://bells.example")] * 2
    assert rows("<a href='/faq'>mehr</a>", "<a href='/faq'>mehr</a>") == here                        # one page for both
    assert rows("<a href='/d/1'>mehr</a><a href='/x'>x</a>", "<a href='/d/2'>mehr</a><a href='/y'>y</a>") == ["/d/1", "/d/2"]   # what x is, is not said
    assert rows("<a href='/d/1'>mehr</a><a href='/x'>mehr</a>", "<a href='/d/2'>mehr</a><a href='/y'>mehr</a>") == here   # which one is not said
    assert rows("<a href='/kontakt?d=1'>Anfrage</a>", "<a href='/kontakt?d=2'>Anfrage</a>") == here
    assert rows("<a href='https://norden.example/1'>mehr</a>", "<a href='https://watt.example/2'>mehr</a>") == here  # other sites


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
    assert read(f"<div><h1>Upper mill</h1><div>{facts}</div></div>", **MILL) == [WANT]
    assert read(f"<div><h1>Upper mill</h1><div>{facts}</div></div>", head=ld("Product", name="Upper mill"), **MILL) == [WANT]
    two = f"<h1>Mills</h1><div><div><h2>Upper mill</h2>{facts}</div><div><h2>Low Mill</h2>{facts}</div></div>"
    assert read(two, **MILL) == [WANT, WANT | {"name": "Low Mill"}]


def test_a_value_with_marks_in_it_stays_whole():
    got = read("<h1>Горњи млин</h1><p>Река: Св. Петка. Камен: гранит, бели; Спратова: 3</p>", **of_kind(order("name url река камен"), "Млин"))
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
        assert read(f"<h1>Jane Roe</h1>{facts}", **MILL) == []
        assert read(f"<h1>Mills</h1><div><h2>Jane Roe</h2>{facts}</div><div><h2>Ole Sand</h2>{facts}</div>", **MILL) == []


# -- old pages that leave out the closing tags -----------------------------------------------------------------------------------
def test_a_table_without_closing_tags_is_read():
    page = ("<h1>Kites</h1><table><tr><th>Name<th>Stoff<th>Preis"
            "<tr><td><a href='/k/bora'>Bora</a><td>Nylon<td>40 €<tr><td><a href='/k/jugo'>Jugo</a><td>Seide<td>90 €</table>")
    assert read(page, **KITE) == [{"name": "Bora", "url": "https://bells.example/k/bora", "stoff": "Nylon", "preis": "40 €"},
                                  {"name": "Jugo", "url": "https://bells.example/k/jugo", "stoff": "Seide", "preis": "90 €"}]
    people = ("<h1>Team</h1><table><tr><th>Name<th>Phone<th>Stoff<th>Preis"
              "<tr><td>Ana Kos<td>555 0100<td>Nylon<td>4 €<tr><td>Ivo Lam<td>555 0101<td>Seide<td>5 €</table>")
    assert read(people, **KITE) == []


# -- a cell or a heading that holds more than the name ---------------------------------------------------------------------------
def names(page: str, **kw) -> list[str]:
    return [r["name"] for r in read(page, **(kw or KITE))]


def _kites(a: str, b: str) -> str:
    return ("<table><tr><th>Name</th><th>Stoff</th><th>Preis</th></tr>"
            f"<tr><td>{a}</td><td>Nylon</td><td>4 €</td></tr><tr><td>{b}</td><td>Seide</td><td>9 €</td></tr></table>")


@pytest.mark.parametrize("a, b", [
    ("<b>Bora</b><br>für viel Wind", "<b>Jugo</b><br>für wenig Wind"),
    ("<a href='/k/bora'>Bora</a><br><small>neu</small>", "<a href='/k/jugo'>Jugo</a><br><small>neu</small>"),
    ("<img alt='x'><div class=n>Bora</div><div class=s>rot</div>", "<img alt='x'><div class=n>Jugo</div><div class=s>rot</div>"),
    ("1. Bora", "2. Jugo"), ("12) Bora", "11) Jugo"),
])
def test_a_name_stands_without_its_number_and_its_second_line(a, b):
    assert names(_kites(a, b)) == ["Bora", "Jugo"]
    cards = f"<div><h3>{a}</h3><p>Stoff: Nylon<br>Preis: 4 €</p></div><div><h3>{b}</h3><p>Stoff: Seide<br>Preis: 9 €</p></div>"
    assert names(cards) == ["Bora", "Jugo"]


@pytest.mark.parametrize("a, b, whole", [
    ("<b>Bora</b> 2009", "<b>Jugo</b> 2010", ["Bora 2009", "Jugo 2010"]),                              # one line
    ("<b>Bora</b><br>2 m", "<b>Bora</b><br>3 m", ["Bora 2 m", "Bora 3 m"]),                            # the second line tells them apart
    ("<b>Roter</b><br><b>Drache</b>", "<b>Blauer</b><br><b>Drache</b>", ["Roter Drache", "Blauer Drache"]),   # both lines marked up alike
    ("<b>Bora,</b><br>der Große", "<b>Jugo und</b><br>Sohn", ["Bora, der Große", "Jugo und Sohn"]),    # the first line goes on
    ("Bora<br>der Große", "Jugo<br>der Kleine", ["Bora der Große", "Jugo der Kleine"]),                # not marked up
    ("7. Himmel", "Jugo", ["7. Himmel", "Jugo"]), ("7. Himmel", "7. Hölle", ["7. Himmel", "7. Hölle"]),
    ("3. Mond", "90. Meile", ["3. Mond", "90. Meile"]), ("1984. Bora", "1985. Jugo", ["1984. Bora", "1985. Jugo"]),
])
def test_a_name_stays_whole_when_both_parts_may_belong_to_it(a, b, whole):
    assert names(_kites(a, b)) == whole


def test_a_second_line_that_reaches_a_person_still_takes_the_row_out():
    assert names(_kites("<b>Bora</b><br>Tel. 0777 123456", "<b>Jugo</b><br>neu")) == ["Jugo"]


# -- headings with their facts loose below them ------------------------------------------------------------------------------------------
BORA_JUGO = [("Bora", "Nylon", "4 €"), ("Jugo", "Seide", "9 €")]


@pytest.mark.parametrize("page", [
    "<h3>Bora</h3>Stoff: Nylon<br>Preis: 4 €<h3>Jugo</h3>Stoff: Seide<br>Preis: 9 €",
    "<h3>Bora</h3><p>Stoff: Nylon</p><p>Preis: 4 €</p><h3>Jugo</h3><p>Stoff: Seide</p><p>Preis: 9 €</p><hr><p>Preis: 1 €</p>",
    # the last thing takes no more than the others have
    "<h3>Bora</h3><p>Stoff: Nylon<br>Preis: 4 €</p><h3>Jugo</h3><p>Stoff: Seide<br>Preis: 9 €</p><p>Stoff: Papier</p>",
    "<h3>Bora</h3>Stoff: Nylon<br>Preis: 4 €<h3>Jugo</h3>Stoff: Seide<br>Preis: 9 €<p>Contact: Ana Kos, 0777 123456</p>",
])
def test_things_without_blocks_of_their_own_are_read(page):
    got = read(f"<h1>Drachen</h1>{page}", **KITE)
    assert [(r["name"], r.get("stoff"), r.get("preis")) for r in got] == BORA_JUGO


@pytest.mark.parametrize("page", [
    "<ul><li><b>Bora</b> Stoff: Nylon, Preis: 4 €</li><li><b>Jugo</b> Stoff: Seide, Preis: 9 €</li></ul>",   # a bold start may be anything
    "<h3>Delivery</h3><p>Stoff: Nylon<br>Preis: 4 €</p><h3>Returns</h3><p>Stoff: Seide<br>Preis: 9 €</p>",
    "<p>Preis: 4 €</p><h3>Bora</h3><p>Stoff: Nylon</p><p>Preis: 9 €</p><h3>Jugo</h3><p>Stoff: Seide</p><p>Preis: 1 €</p>",   # facts stand above
])
def test_a_list_that_is_not_surely_of_things_gives_nothing(page):
    assert read(f"<h1>Drachen</h1>{page}", **KITE) == []


# -- a page without a main heading -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title, body", [
    ("Tenor bell | Bells", f"<h2>Tenor bell</h2>{FACTS}"),
    ("Bells: Tenor bell", f"<h2>Tenor bell</h2><h2>Details</h2>{FACTS}<h2>Contact</h2><p>Place: Leeds</p>"),
])
def test_the_one_heading_under_it_stands_in_for_a_main_heading(title, body):
    assert read(body, head=f"<title>{title}</title>") == [TENOR]


@pytest.mark.parametrize("title, body", [
    ("Bells", f"<h2>Tenor bell</h2>{FACTS}"),                                               # the title doesn't say that the page is about it
    ("", f"<h2>Tenor bell</h2>{FACTS}"),
    ("Tenor bell and treble bell", f"<h2>Tenor bell</h2>{FACTS}<h2>Treble bell</h2><p>Out of stock</p>"),
    ("Tenor bell", f"<h1>Bells</h1><h1>Tenor</h1><h2>Tenor bell</h2>{FACTS}"),               # it has main headings, but not one
    ("Contact us", f"<h2>Contact us</h2>{FACTS}"),
    ("Ana Kos", "<h2>Ana Kos</h2><ul><li>Metal: bronze</li><li>Weight: 4 kg</li><li>Price: £9</li><li>Phone: 0777 123456</li></ul>"),
])
def test_another_heading_does_not_stand_in(title, body):
    assert read(body, head=f"<title>{title}</title>" if title else "") == []


def test_an_order_that_waits_for_a_recipe_reads_only_names_marked_as_names():
    waits = {**KITE, "how": {**KITE["how"], "recipes": "on"}}
    kinds = _kites("Bora", "Jugo").replace("<th>Name</th>", "<th>Drachen</th>")
    assert names(kinds) == ["Bora", "Jugo"] and names(kinds, **waits) == []
    one = "<h1>Drachen „Bora“</h1><p>Stoff: Nylon<br>Preis: 4 €</p>"
    assert names(one) == ["Drachen „Bora“"] and names(one, **waits) == []


# -- a clock time in a line ---------------------------------------------------------------------------------------------------------
TOUR = order("name url start preis treffpunkt")


@pytest.mark.parametrize("facts, want", [
    ("<p>Start: 10:30, Preis: 4 €</p>", {"start": "10:30", "preis": "4 €"}),
    ("<p>Start: 10:30 – 12:00<br>Preis: 4 €</p>", {"start": "10:30 – 12:00", "preis": "4 €"}),
    ("<p>Start 10:30<br>Preis: 4 €<br>Treffpunkt: Tor 2</p>", {"preis": "4 €", "treffpunkt": "Tor 2"}),   # no label is marked there
    ("<p><b>Start</b> 10:30<br><b>Preis</b> 4 €</p>", {"start": "10:30", "preis": "4 €"}),
    ("<p>Start – 9:15 Uhr<br>Preis – 4 €</p>", {"start": "9:15 Uhr", "preis": "4 €"}),
    ("<p>Start um 10:30: Preis: 4 €</p><p>Preis: 4 €<br>Treffpunkt: Tor 2</p>", {"preis": "4 €", "treffpunkt": "Tor 2"}),
])
def test_the_colon_of_a_clock_time_marks_no_label(facts, want):
    assert read(f"<h1>Rundgang durch die Stadt</h1>{facts}", **TOUR) == [{"name": "Rundgang durch die Stadt", "url": BASE, **want}]


def test_a_label_with_a_clock_time_in_it_is_not_cut_there():
    got = read("<h1>Rundgang durch die Stadt</h1><p>Start 10:30<br>Preis: 4 €<br>Treffpunkt: Tor 2</p>", **order("name url start_10 preis treffpunkt"))
    assert "start_10" not in got[0]


# -- a number beside its own word or unit, without a label ----------------------------------------------------------------------------
HALL = order("name url seats height_m heating")


def halls(facts: str) -> dict:
    [got] = read(f"<h1>Dom kulture</h1><p>Heating: gas</p>{facts}", **HALL) or [{}]
    return {n: v for n, v in got.items() if n in ("seats", "height_m")}


@pytest.mark.parametrize("facts, want", [
    ("<p>36 seats</p>", {"seats": "36"}),
    ("<div><span>Main hall, 2nd floor</span><span>1,200 Seats</span></div>", {"seats": "1,200"}),
    ("<h2>Details</h2><p>36 seats</p><p>(940 m)</p>", {"seats": "36", "height_m": "940 m"}),
    ("<ul><li><b>36 seats</b></li></ul>", {"seats": "36"}),
])
def test_a_number_beside_the_field_s_own_word_is_its_value(facts, want):
    assert halls(facts) == want


@pytest.mark.parametrize("facts", [
    "<p>Bring <b>36 seats</b> more</p>", "<p>We have 36 seats in all</p>",               # running text
    "<p>36 seats</p><p>40 seats</p>", "<p>36 seats</p><p>36 seats</p>",                  # twice
    "<div><span>Extra seats</span><span>4 seats</span></div>",                           # another label says what it is
    "<div><span>Next station</span><span>940 m</span></div>", "<p>Way to the sea</p><p>940 m</p>",
    "<p>Seat 36</p>", "<p>36 reserved seats</p>", "<p>2-4 seats</p>", "<p>36 metal</p>",
    "<table><tr><td>Balcony</td><td>36 seats</td></tr></table>",
])
def test_a_number_that_may_mean_something_else_is_left_out(facts):
    assert halls(facts) == {}


def test_a_labelled_value_goes_before_a_number_alone():
    assert halls("<p>Seats: 40</p><p>36 seats</p>") == {"seats": "40"}


def test_a_unit_that_two_fields_share_tells_neither():
    got = read("<h1>Drachen „Bora“</h1><p>Stoff: Nylon</p><p>Preis: 4 €</p><p>2 m</p>", **order("name url stoff preis length_m width_m"))
    assert got == [{"name": "Drachen „Bora“", "url": BASE, "stoff": "Nylon", "preis": "4 €"}]


def test_each_block_of_a_list_has_its_own_number():
    page = "".join(f"<div><h3>{n}</h3><p>{k} Sitze</p><p>Preis: {k} €</p></div>" for n, k in (("Bora", 1), ("Jugo", 2)))
    assert [r.get("sitze") for r in read(page, **order("name url sitze preis"))] == [None, "2"]   # "1 Sitze" is no way to write one


# -- a label, then a value that is marked up ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("facts, want", [
    ("<p>Preis <strong>4 €</strong></p>", {"preis": "4 €"}),
    ("<p>Preis <strong>4 €</strong>.</p>", {"preis": "4 €"}),
    ("<p>Stoff <b>Nylon</b><br>Preis <b>4 €</b></p>", {"stoff": "Nylon", "preis": "4 €"}),
    ("<ul><li>Stoff <em>Nylon</em></li><li>Preis <em>4 €</em></li></ul>", {"stoff": "Nylon", "preis": "4 €"}),
    ("<p>Preis <b>Liste</b></p>", {}),                                        # one alone needs a number
    ("<p>Preis <b>4 €</b> für Kinder</p>", {}),                               # the sentence goes on
    ("<p>Der alte Preis <b>4 €</b></p>", {}), ("<p>Preis <b>4 €</b> <b>5 €</b></p>", {}),
    ("<p>Preis <b>4 €</b></p><p>Preis <b>5 €</b></p>", None),   # two things may stand there
    ("<p>Preis <s>4 €</s></p>", {}),
    ("<p>Stoff <b>0777 123456</b></p>", {}),
])
def test_a_label_before_a_marked_value_is_read(facts, want):
    got = read(f"<h1>Drachen „Bora“</h1><p>Spannweite: 2 m</p><p>Gewicht: 1 kg</p>{facts}", **order("name url stoff spannweite preis gewicht"))
    got = [{n: v for n, v in r.items() if n in ("stoff", "preis")} for r in got]
    assert got == ([] if want is None else [want])


# -- structured data that the page itself contradicts ---------------------------------------------------------------------------------
def _sale(price, day, facts: str) -> dict:
    o = order("name url metal")
    o["fields"].update(price={"type": "money"}, closes={"type": "date"})
    o["how"]["structured"]["map"].update(price="offers.price", closes="offers.validThrough")
    offer = {"@type": "Offer", "price": price, "priceCurrency": "GBP", "validThrough": day}
    [got] = read(f"<h1>Tenor bell</h1>{facts}", head=ld("Product", name="Tenor bell", offers=offer), **o)
    return {"price": got.get("price"), "closes": got.get("closes")}


SAID = {"price": "900 GBP", "closes": "2027-03-01"}


@pytest.mark.parametrize("facts, want", [
    ("<p>Price: £750</p>", {**SAID, "price": "£750"}), ("<p>Price: £1,250.50</p>", {**SAID, "price": "£1,250.50"}),
    ("<p>Closes: 15 April 2027</p>", {**SAID, "closes": "2027-04-15"}),
    ("<p>Price: £900.00<br>Closes: 1 March 2027</p>", SAID),                 # the same, written in another way
    ("<p>Price: from £750 to £800</p>", SAID), ("<p>Price: on request</p>", SAID),   # no one number to hold against it
    ("<p>Price: £1.250</p>", SAID), ("<p>Price: £75 per month for 12 months</p>", SAID),
    ("<p>Price: £75 deposit</p>", SAID), ("<p>Closes: soon</p>", SAID),
    ("<p>Price: £750</p><p>Price: £700</p>", SAID),                          # the page itself has two
    ("<p>Delivery price: £5</p>", SAID), ("<h2>Reviews</h2><p>Price: £5</p>", SAID),
])
def test_a_labelled_price_or_day_on_the_page_goes_before_an_old_one_in_its_data(facts, want):
    assert _sale("900", "2027-03-01", facts) == want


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


@pytest.mark.parametrize("link", ["With <a href='/t/%s'>Tom Reed</a>", "by <a href='/u/%s'>Tom Reed</a>", "<a href='/u/%s'><img src=a.jpg></a>",
                                  "<a href='/wood/%s'>oak</a>", "<a href='/compare/add/%s'>Compare</a>", "<a href='/people/%s'>more</a>"])
def test_the_address_of_a_row_is_never_a_person_s_or_a_material_s(link):
    page = "".join(f"<div><h3>{n}</h3><p>Stoff: Nylon</p><p>Preis: {i} €</p>{link % i}</div>" for i, n in enumerate(("Bora", "Jugo"), 1))
    assert [r["url"] for r in read(page, **KITE)] == [BASE, BASE]
