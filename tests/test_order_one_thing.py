# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page about one single thing, without structured data, gives a record (``shown.one_thing``) only when nothing on it leaves a doubt: invented
pages about things that do, and pages about people, parts of a site and several things that don't."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://yard.example/things/7"
STR, MUST = {"type": "str"}, {"type": "str", "required": True}


def order(needs: str, more: str = "", **structured) -> tuple[dict, dict]:
    """An order that requires the fields in ``needs`` beside the name and the address, and asks for the ones in ``more``."""
    fields = {"name": MUST, "url": {"type": "url", "required": True}, **dict.fromkeys(needs.split(), MUST), **dict.fromkeys(more.split(), STR)}
    return {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}, **structured}}, fields


BELL = order("metal", "weight price")


def read(body: str, asked=BELL, head: str = "") -> list[dict]:
    page = f"<html><head>{head}</head><body>{body}</body></html>".encode()
    return extract.extract(page, BASE, "text/html", extract.sent_how(*asked))["mapped"]


def ld(kind: str, **more) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@context": "https://schema.org", "@type": kind, **more})}</script>'


FACTS = "<ul><li>Metal: bronze</li><li>Weight: 412 kg</li><li>Price: £900</li></ul>"
SAID = {"metal": "bronze", "weight": "412 kg", "price": "£900"}


# -- pages that give their one record --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body, asked, want", [
    (f"<nav><a href=/>Home</a></nav><h1>Tenor bell</h1>{FACTS}<h2>You may also like</h2><a href=/8>Treble bell</a>", BELL, {"name": "Tenor bell", **SAID}),
    ("<h1>Oak desk 120</h1><table><tr><th>Wood</th><td>oak</td></tr><tr><th>Width</th><td>120 cm</td></tr></table>",
     order("wood width"), {"name": "Oak desk 120", "wood": "oak", "width": "120 cm"}),
    ("<h1>Evening pottery course</h1><dl><dt>Starts</dt><dd>4 March 2027</dd><dt>Level</dt><dd>beginners</dd><dt>Fee</dt><dd>£60</dd></dl>",
     order("starts", "level fee"), {"name": "Evening pottery course", "starts": "4 March 2027", "level": "beginners", "fee": "£60"}),
    ("<nav><h2>Menu</h2></nav><h2>Village hall</h2><p>Seats: 80</p><p>Heating: gas</p><footer><h2>Contact</h2></footer>",
     order("seats", "heating"), {"name": "Village hall", "seats": "80", "heating": "gas"}),
    ("<h1>Small repair grant</h1><h2>Key facts</h2><p>Deadline: 1 May 2027</p><p>Amount: up to £500</p>",
     order("deadline amount"), {"name": "Small repair grant", "deadline": "1 May 2027", "amount": "up to £500"}),
    ("<h1>Rote laterne</h1><p>Farbe: rot</p><p>Höhe: 30 cm</p>", order("farbe höhe"), {"name": "Rote laterne", "farbe": "rot", "höhe": "30 cm"}),
])
def test_a_page_about_one_thing_gives_its_record(body, asked, want):
    assert read(body, asked) == [{"url": BASE, **want}]


def test_the_site_s_own_data_leaves_the_record():
    head = ld("WebSite", name="Bell yard") + ld("Organization", name="Bell yard") + ld("BreadcrumbList", itemListElement=[{"@type": "ListItem"}])
    assert read(f"<h1>Tenor bell</h1>{FACTS}", head=head) == [{"name": "Tenor bell", "url": BASE, **SAID}]


# -- names that may be a person's, or of a part of a site: nothing, whatever facts stand under them ------------------------------------------
@pytest.mark.parametrize("name", [
    "Anna Kowalski", "Anna van der Berg", "Maria Jose Lopez de Vega", "Anna-Lena O’Brien", "Hugh Sail", "Jane Hill", "anna kowalski", "ANNA KOWALSKI", "Anna",
    "Anna Kowalski – Sail no. 12", "Anna Kowalski's bell", "Anna’s bell", "Bell of Anna Kowalski", "Bell of Anna", "Bell owner: Anna Kowalski",
    "Boat captain Anna", "Course leader Tom Reed", "Anna Kowalski casts her bell", "In memory of Anna Kowalski, bell ringer", "In memory of Anna",
    "Dr. A. Kowalski", "Family Novak", "Анна Соколова", "Јелена", "tomreed81", "Seller tomreed81", "Kowalski, Anna", "Chez Mme Lefèvre", "By Tom Reed",
    "Our team", "Contact", "Contact us", "About us", "Terms and conditions", "Opening hours", "Bell tower opening times", "Delivery", "Page not found",
    "Seite nicht gefunden", "Sign in to see more", "How to hang a bell", "Why bells cost more", "Bells for sale", "Bells", "All bells", "Bell fees and dates",
    "Before you book a course", "Sell your bell with us", "This bell has been sold", "Do bells rust?", "Über uns", "Impressum", "", "5 Mill lane",
    "Anna 34", "Jane 1950", "Mrs. novak", "Anna sails her bell", "Remembering anna", "User profile", "О нама", "Meet Anna", "Mill lane 5", "Obituary notice",
])
@pytest.mark.parametrize("tag", ["h1", "h2"])
def test_a_heading_that_may_be_a_person_s_or_a_site_part_s_gives_nothing(name, tag):
    assert read(f"<{tag}>{name}</{tag}>{FACTS}") == []


# -- pages with a sign of a person, an article or a second thing ---------------------------------------------------------------------------
THING = f"<h1>Tenor bell</h1>{FACTS}"
LONG = f"<p>{'The bell was cast in the old yard and hung in the tower. ' * 5}</p>"


@pytest.mark.parametrize("name", ["Памяти анны", "Pamięci anny", "Frau anna", "Hommage à anna", "In ricordo di anna", "Sećanje na anu"])
def test_a_heading_that_begins_as_one_about_a_person_gives_nothing(name):
    for facts in (FACTS, "Metal: bronze<br>Weight: 412 kg<br>Price: £900"):
        assert read(f"<h1>{name}</h1>{facts}") == []


@pytest.mark.parametrize("body", [
    *(f"{THING}<p>{label}: x</p>" for label in ("Born", "Geboren", "Role", "Team", "Staff", "Occupation", "Age", "Seller", "Owner", "Verkäufer", "Phone",
                                                "E-mail", "Member since", "Рођена", "Recruiter",
                                                "Led by", "Author", "Nationality", "Died", "Funeral", "Spouse", "Username", "Joined")),
    f"{THING}<p>Ask for Tom</p>", f"{THING}<a rel=author href=/t>Tom Reed</a>",
    f"{THING}<table><tr><td>Born</td><td>1950</td></tr></table>", f"{THING}<p><b>Born</b> 1950</p>",
    f"{THING}<div><span>Occupation</span><span>ringer</span></div>",
    f"{THING}<table><tr><th>Name</th><th>Phone</th></tr><tr><td>Anna Kowalski</td><td>0777 123456</td></tr></table>",
    f"{THING}<p>Name: Anna Kowalski</p>",
    f"<h1>Tenor bell</h1><p>By Jane Roe</p>{FACTS}", f"{THING}<p>Posted by Jane Roe</p>", f"<h1>Tenor bell</h1><p class='byline'>Jane Roe</p>{FACTS}",
    f"<div class='h-card'>{THING}</div>", f"<h1>Tenor bell</h1>{LONG}{LONG}{FACTS}",
], ids=lambda body: body[-60:])
def test_a_page_with_a_sign_of_a_person_gives_nothing(body):
    assert read(body) == []


@pytest.mark.parametrize("head", [
    ld("Person", name="Jane Roe"), ld("WebPage", author={"@type": "Person", "name": "Jane Roe"}), ld("ProfilePage"), ld("ContactPage"), ld("AboutPage"),
    ld("Article", headline="Tenor bell"), ld("NewsArticle"), ld("ItemList"), ld("CollectionPage"), ld("FAQPage"),
    "<meta property='og:type' content='article'>", "<meta property='og:type' content='profile'>",
])
def test_a_page_whose_data_says_it_is_something_else_gives_nothing(head):
    assert read(THING, head=head) == []


def test_a_person_in_microdata_gives_nothing():
    assert read(f"{THING}<div itemscope itemtype='https://schema.org/Person'><span itemprop=name>Jane Roe</span></div>") == []


@pytest.mark.parametrize("body", [
    f"{THING}<h1>Treble bell</h1>", f"<h2>Tenor bell</h2>{FACTS}<h2>Treble bell</h2>",                             # two names
    f"{THING}<h2>Treble bell</h2><p>Metal: iron</p><p>Weight: 9 kg</p>",                                          # another thing's facts lower down
    f"<h1>Old bells in stock</h1><div><h2>Tenor bell</h2>{FACTS}</div>",                                        # a list with one item
    "<h1>Tenor bell</h1><p>Metal: bronze</p>", "<h1>Tenor bell</h1><p>Weight: 9 kg</p><p>Price: £4</p>",           # one field; the required one missing
    "<h1>Tenor bell</h1><p>Metal: bronze</p><h2>Delivery</h2><p>Weight: 9 kg</p>",                              # the second one is not the thing's
    "<h1>Tenor bell</h1><p>The metal is bronze. It weighs 412 kg.</p>", "<h1 hidden>Tenor bell</h1>" + FACTS,
    "<h1>Tenor bell</h1><p>Metal: bronze</p><p>Metal: iron</p><p>Weight: 9 kg</p><p>Price: £4</p>",
    f"<nav><h2>Tenor bell</h2></nav>{FACTS}", f"<h1><s>Tenor bell</s></h1>{FACTS}",
])
def test_a_page_that_is_not_surely_about_one_thing_gives_nothing(body):
    assert read(body) == []


def test_a_page_that_gives_a_list_gives_no_thing_beside_it():
    row = "<table><tr><th>Name</th><th>Metal</th><th>Weight</th></tr><tr><td>Treble</td><td>iron</td><td>9 kg</td></tr></table>"
    assert [r["name"] for r in read(THING + row)] == ["Treble"]


def test_an_order_that_requires_no_fact_or_keeps_its_pages_for_a_recipe_gets_nothing():
    assert read(THING, order("", "metal weight")) == []
    how, fields = BELL
    assert read(THING, ({**how, "recipes": "on"}, fields)) == []


def test_a_value_that_may_be_a_person_s_name_stays_empty():
    page = "<h1>Tenor bell</h1><p>Metal: bronze</p><p>Weight: 9 kg</p><p>Price: Jane Roe</p>"
    assert read(page) == [{"name": "Tenor bell", "url": BASE, "metal": "bronze", "weight": "9 kg"}]
    assert read("<h1>Tenor bell</h1><p>Metal: Jane Roe</p><p>Weight: 9 kg</p><p>Price: £4</p>") == []


def test_the_rest_of_a_value_two_fields_share_stays_empty():
    how, fields = order("fee wood", "hall", labels={"fee": ["Entry"], "hall": ["Entry"]})
    fields["fee"] = {"type": "money"}
    got = read("<h1>Night walk</h1><p>Entry: £5, Anna</p><p>Wood: oak</p>", (how, fields))
    assert got == [{"name": "Night walk", "url": BASE, "fee": "£5", "wood": "oak"}]


def test_a_required_field_for_a_person_is_never_filled():
    assert read(f"{THING}<p>Curator: Jane Roe</p>", order("metal curator", "weight")) == []
