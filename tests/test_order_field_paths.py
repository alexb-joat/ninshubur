# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Where an order's field paths and a page's own shape differ by one step (``ninshubur/explorer/extract.py``): the thing's name kept under
another property than ``name``, and a plain text where the path asks for a
name inside it; and a count beside a column with the same word. The pages are invented."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://quay.example/open"
NAMES = [("JobPosting", "title"), ("Article", "headline"), ("Organization", "legalName"), ("Demand", "itemOffered.name")]


def read(body: str, kind: str = "JobPosting", name: str = "title", *, field: str = "name", facts=("metal", "weight"), types=None,
         more=None) -> list[dict]:
    fields = {field: {"type": "str"}, "url": {"type": "url"}, **{n: {"type": (types or {}).get(n, "str")} for n in (*facts, *(more or {}))}}
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": [kind], "map": {field: name, "url": "url", **(more or {})}}}
    return extract.extract(f"<html><body>{body}</body></html>".encode(), BASE, "text/html", extract.sent_how(how, fields))["mapped"]


def ld(kind: str, **told) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@type": kind, **told})}</script>'


def under(path: str, text: str) -> dict:
    first, _, rest = path.partition(".")
    return {first: {rest: text} if rest else text}


def table(*rows: str) -> str:
    """A table from lines such as ``Name | Metal``, the first of them its headings."""
    cells = [[c.strip() for c in row.split("|")] for row in rows]
    tags = ["th"] + ["td"] * (len(rows) - 1)
    return "<table>" + "".join(f"<tr>{''.join(f'<{t}>{c}</{t}>' for c in row)}</tr>" for t, row in zip(tags, cells, strict=True)) + "</table>"


def cards(*names: str, facts: str = "<p>Metal: bronze</p><p>Weight: 9 kg</p>") -> str:
    return "".join(f"<div><h3>{n}</h3>{facts}</div>" for n in names)


# -- the thing's name under another property -------------------------------------------------------------------------------------
@pytest.mark.parametrize(("kind", "prop"), NAMES)
def test_a_table_is_read_for_an_order_whose_name_is_another_property(kind, prop):
    want = [{"name": "Tenor bell", "url": BASE, "metal": "bronze", "weight": "9 kg"}, {"name": "Treble bell", "url": BASE, "metal": "iron", "weight": "8 kg"}]
    for label in ("Name", "Title"):
        assert read(table(f"{label} | Metal | Weight", "Tenor bell | bronze | 9 kg", "Treble bell | iron | 8 kg"), kind, prop) == want


@pytest.mark.parametrize(("kind", "prop"), NAMES)
def test_blocks_are_read_for_an_order_whose_name_is_another_property(kind, prop):
    assert [r["name"] for r in read(cards("Tenor bell", "Treble bell"), kind, prop)] == ["Tenor bell", "Treble bell"]


def test_a_title_in_capitals_is_read_under_a_column_that_says_title():
    assert [r["name"] for r in read(table("Title | Metal | Weight", "Bell Founder | bronze | 9 kg"))] == ["Bell Founder"]


@pytest.mark.parametrize("body", [
    table("Name | Metal | Weight", "Jane Roe | bronze | 9 kg", "Tom Reed | iron | 8 kg"),                  # may all be people
    cards("Jane Roe", "Tom Reed"),
    table("Name | Metal | Weight | Phone", "Tenor bell | bronze | 9 kg | 1"),                              # a list to reach people
    table("Name | Metal | Weight | Role", "Jane Roe | bronze | 9 kg | Tuner"),
    f"<h2>Our team</h2>{table('Name | Metal | Weight', 'Tenor bell | bronze | 9 kg')}",
    f"<footer>{table('Title | Metal | Weight', 'Tenor bell | bronze | 9 kg')}</footer>",
    f"<nav>{cards('Tenor bell', 'Treble bell')}</nav>",
    cards("Delivery", "Contact us"),
    table("Name | Opening hours", "Tenor bell | 9 to 5"),                                                    # nothing of the order
])
def test_people_and_parts_of_a_site_give_no_row_to_such_an_order(body):
    assert read(body) == []


def test_a_person_among_things_is_left_out():
    assert [r["name"] for r in read(table("Name | Metal | Weight", "Tenor bell | bronze | 9 kg", "Jane Roe | iron | 8 kg"))] == ["Tenor bell"]
    assert [r["name"] for r in read(cards("Tenor bell", "Jane Roe", "Treble bell"))] == ["Tenor bell", "Treble bell"]


@pytest.mark.parametrize("path", ["author.name", "seller.name", "hiringOrganization.name", "brand.name", "jobTitle"])
def test_a_name_that_is_not_the_thing_s_own_makes_no_row_and_no_address(path):
    assert read(table("Name | Metal | Weight", "Tenor bell | bronze | 9 kg"), "Product", path) == []
    got = read(ld("Product", **under(path, "Tenor bell")) + "<h1>Tenor bell</h1>", "Product", path)
    assert not any("url" in r for r in got)


@pytest.mark.parametrize(("kind", "prop"), NAMES)
def test_a_page_about_one_thing_gives_its_address_whatever_property_names_it(kind, prop):
    own = ld(kind, **under(prop, "Tenor bell"))
    assert read(own + "<h1>Tenor bell</h1>", kind, prop) == [{"name": "Tenor bell", "url": BASE}]
    for other in ("<h1>All bells</h1>", "", "<h1>Tenor bell</h1><h1>More</h1>", "<h1 hidden>Tenor bell</h1>"):
        assert read(own + other, kind, prop) == [{"name": "Tenor bell"}], other
    two = own + ld(kind, **under(prop, "Tenor bell - small"))
    assert not any("url" in r for r in read(two + "<h1>Tenor bell</h1>", kind, prop))
    assert read(ld(kind, **under(prop, "Tenor bell"), url="javascript:go()") + "<h1>Tenor bell</h1>", kind, prop) == [{"name": "Tenor bell"}]


# -- a plain text where the path goes one step further -----------------------------------------------------------------------------
def told(prop: str, value, path: str = "", field: str = "made"):
    """What one field gets from an object that has this value."""
    head = ld("Product", name="Tenor bell", url=BASE, **{prop: value})
    return read(head, "Product", "name", facts=(), more={field: path or f"{prop}.name"})[0].get(field)


@pytest.mark.parametrize(("prop", "value", "want"), [
    ("maker", "Abc Works", "Abc Works"), ("maker", ["Abc Works"], "Abc Works"), ("maker", {"name": "Abc"}, "Abc"), ("manufacturer", "Bell Yard", "Bell Yard"),
    ("brand", "Oak Works", "Oak Works"), ("hiringOrganization", "Quay Metals", "Quay Metals"), ("isPartOf", "Bells of the coast", "Bells of the coast"),
    ("location", "Village Hall", None),
])
def test_a_plain_text_is_the_name_the_path_asks_for(prop, value, want):
    assert told(prop, value) == want


@pytest.mark.parametrize(("prop", "value"), [
    ("maker", "Jane Roe"), ("provider", "Jane Roe"), ("seller", "Quay"), ("author", "Quay"), ("location", "Jane Roe's home"),   # people
    ("maker", "jane@quay.example"), ("maker", "Call 0777 123456"), ("location", "12 Mill Lane, Leeds"), ("location", "Mill Lane 12"),
    ("maker", "https://quay.example/abc"), ("maker", "/makers/abc"), ("maker", "makers/abc.html"), ("maker", "#abc"), ("maker", "abc.example"),
    ("maker", ["Abc", "Def"]), ("maker", ["Abc", {"@type": "Person", "name": "Jane Roe"}]), ("maker", 7), ("maker", True), ("maker", "-"), ("maker", ""),
])
def test_a_text_that_is_no_name_or_may_be_a_person_s_leaves_the_field_empty(prop, value):
    assert told(prop, value) is None


def test_only_a_name_one_step_further_is_taken_from_a_text():
    assert told("offers", "40", "offers.price") is None
    assert told("maker", "Abc", "maker.address.name") is None
    assert told("location", "Leeds", "location.address") is None


def test_the_same_in_microdata_and_never_the_address_of_a_link():
    page = '<div itemscope itemtype="https://schema.org/Product"><b itemprop="name">Tenor bell</b>{}</div>'
    link, person = '<a itemprop="maker" href="/abc">Abc</a>', '<i itemprop="maker">Jane Roe</i>'
    for own, want in (('<i itemprop="maker">Abc Works</i>', "Abc Works"), (link, None), (person, None)):
        assert read(page.format(own), "Product", "name", facts=(), more={"made": "maker.name"})[0].get("made") == want, own


# -- a count beside a column whose label has the same word -------------------------------------------------------------------------
def count(*rows: str, field: str = "sites", kind: str = "int") -> list:
    """What a number field gets from each row of a table."""
    return [r.get(field) for r in read(table(*rows), "Product", "name", facts=(field, "metal"), types={field: kind})]


@pytest.mark.parametrize("kind", ["int", "float"])
def test_a_number_field_takes_the_column_of_numbers(kind):
    assert count("Name | Site | Sites | Metal", "Tenor bell | North dock | 4 | iron", "Treble bell | Quay | 1,200 | iron", kind=kind) == ["4", "1,200"]
    assert count("Name | Sites | Site | Metal", "Tenor bell | 4 | Dock 4 | iron", "Treble bell | - | Quay | iron", "Angelus | 2 | Mill | iron",
                 kind=kind) == ["4", None, "2"]
    assert count("Name | Site | Sites | Metal", "Tenor bell | Quay | 4 | iron", field="number_of_sites", kind=kind) == ["4"]


@pytest.mark.parametrize("rows", [
    ("Name | Site | Sites | Metal", "Tenor bell | 101 | 4 | iron", "Treble bell | 102 | 2 | iron"),                     # two of numbers
    ("Name | Site | Sites | Metal", "Tenor bell | Quay | many | iron", "Treble bell | Mill | few | iron"),              # none
    ("Name | Site | Sites | Metal", "Tenor bell | 101 | about 5 | iron", "Treble bell | 102 | unknown | iron"),         # the other is the count
    ("Name | Site | Site no. | Metal", "Tenor bell | Dock 1 | 101 | iron", "Treble bell | Dock 2 | 102 | iron"),        # numbers in both
    ("Name | Site | Sites | Metal", "Tenor bell | Quay | 4 | iron", "Treble bell | Mill | 3 to 5 | iron"),              # not all numbers
    ("Name | Site | Sites | Metal", "Tenor bell | Quay | - | iron", "Treble bell | Mill | | iron"),                     # no number at all
    ("Name | Site | Sites | Metal", "Tenor bell | Quay | 0777 123456 | iron", "Treble bell | Mill | 0777 123457 | iron"),   # dialled
])
def test_a_number_field_stays_empty_when_the_cells_leave_a_doubt(rows):
    assert set(count(*rows)) <= {None}


def test_a_text_field_with_two_such_columns_stays_empty():
    assert count("Name | Site | Sites | Metal", "Tenor bell | North dock | 4 | iron", kind="str") == [None]


# -- a heading that may be a person's name ---------------------------------------------------------------------------------------
PEOPLE = ["Anna de Vries", "Tom van Dam", "Anna van der Berg", "Juan de la Cruz", "Omar al-Farsi", "Anna De Wood", "Anna Hill", "Anna van Hall",
          "In memory of Anna Kowalski", "Remembering Anna Kowalski", "widow Anna Kowalski", "Anna Kowalski potter", "Happy birthday Anna",
          "Anna Kowalski, 84", "Kowalski, 84", "Anna Kowalski (1950-2026)", "Kowalski (private)", "Anna Kowalski, potter", "Kowalski, potter",
          "Kowalski - retired teacher", "anna kowalski", "jan de vries", "Kowalski", "Anna", "A. Kowalski", "J.R. Kowalski", "Dr Kowalski",
          "Mr Jan Kowalski", "Kowalski Anna", "Anna Kowalski Ltd", "Family Kowalski", "Željka Đorđević", "Анна Ковальская", "Анна де Фриз",
          "María José García", "Jürgen von Müller"]


@pytest.mark.parametrize("name", PEOPLE)
def test_a_heading_that_may_be_a_person_s_name_makes_no_row(name):
    for body in (cards(name, "Tenor bell"), cards(name, name + " "), table("Name | Metal | Weight", f"{name} | bronze | 9 kg", f"{name} | iron | 8 kg")):
        assert [r["name"] for r in read(body)] in ([], ["Tenor bell"])
        assert [r["name"] for r in read(body, "Article", "headline")] in ([], ["Tenor bell"])


@pytest.mark.parametrize("title", ["Senior welder", "Boat builder", "Staff nurse", "Delivery driver", "Shop assistant", "Team leader",
                                   "Senior welder (m/f/d)", "Welder for night shifts", "Teacher of English", "Senior QA engineer", "Oak desk 120",
                                   "Society of bell founders", "Village Hall", "Старший сварщик", "Soudeur de nuit"])
def test_a_title_that_is_surely_no_name_is_read(title):
    if title == "Teacher of English":   # a capital further on may start a name
        assert read(cards(title, "Tenor bell")) == []
    else:
        assert [r["name"] for r in read(cards(title, "Tenor bell"))] == [title, "Tenor bell"]


@pytest.mark.parametrize("name", [n for n in PEOPLE if n != "Anna Kowalski Ltd"] + ["Kowalski & Sons"])
def test_a_plain_text_that_may_be_a_person_s_name_fills_no_field(name):
    if name not in ("Kowalski", "Anna"):   # one word: a maker such as "Abc" looks the same
        assert told("maker", name) is None


@pytest.mark.parametrize("text", ["Abc Works", "Bells Ltd", "Society of Bell Founders", "Quay bell foundry", "Harbour Press", "Glockengießerei Lipa",
                                  "Fonderie de Lipa",
                                  "Odlewnia Lipa", "Ljevaonica Lipa", "Литейная Липа", "Lipa d.o.o.", "Kowalski & Sons Ltd."])
def test_a_plain_text_that_is_surely_no_person_s_name_fills_the_field(text):
    assert told("maker", text) == text


@pytest.mark.parametrize("text", ["Abc", "anna", "Jan de vries", "Мария портниха", "Kowalski", "Anna the potter", "Anna Kowalski, press officer",
                                  "Bells of the coast", "J.R. Kowalski", "S.A. Kowalski"])
def test_a_plain_maker_or_publisher_without_an_organisation_s_word_stays_empty(text):
    assert told("maker", text) is None
    assert told("publisher", text) is None


def test_a_plain_category_is_text_and_a_plain_location_is_no_name():
    assert told("category", "Garden Furniture") == "Garden Furniture"
    assert told("location", "Riverside Arts Club") is None
    assert told("jobLocation", "Lipa") is None


@pytest.mark.parametrize("title", ["Schweißer (m/w/d)", "Erfahrener Schweißer (w/m/d)", "Senior Welder (m/f/d)", "Soudeur Confirmé (H/F)",
                                   "Konzert im Park", "Kurs für Anfänger"])
def test_a_work_code_or_a_german_im_or_fur_tells_a_thing(title):
    assert [r["name"] for r in read(cards(title, "Tenor bell"))] == [title, "Tenor bell"]


@pytest.mark.parametrize("name", ["Remembering anna kowalski", "In loving memory of anna", "in memory of anna",
                                  "widow anna kowalski", "Widow anna", "The late jan", "Frau für alle", "Zum Gedenken an anna", "Hommage à anna",
                                  "En memoria de ana", "In ricordo di anna", "Ter nagedachtenis aan jan", "Pamięci anny", "U spomen na anu",
                                  "Памяти анны", "Mrs anna kowalski", "In memory of Anna (m/f/d)"])
def test_a_lead_in_for_a_person_never_makes_a_row(name):
    for column in ("Name", "Title"):
        assert read(table(f"{column} | Metal | Weight", f"{name} | bronze | 9 kg", f"{name} two | iron | 8 kg")) == []
    assert read(cards(name, "Tenor bell")) == []


@pytest.mark.parametrize("name", ["Anna mit Hund", "Anna bei Lipa"])
def test_a_second_word_mit_or_bei_tells_no_thing(name):
    assert read(cards(name, "Tenor bell")) == []
