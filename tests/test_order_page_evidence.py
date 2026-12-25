# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A day written in figures only (``07.03.2027``) is read where one reading is possible, or where the page shows which number is the day.
The pages are invented. 12 March 2027 is a Friday, 5 March too, 3 May a Monday."""
from __future__ import annotations

import pytest

from ninshubur.explorer import extract

BASE = "https://halls.example/list"


def read(cells, lang="", around="", field="date", kind="date", label="Date", labels=None, ld=""):
    """The values of one field for a table with one row a thing, on a page with ``around`` in its text."""
    how = {"recipes": "off", "person_fields": "off",
           "structured": {"types": ["Event"], "map": {"name": "name", "url": "url"}, "labels": {field: labels or [label]}}}
    fields = {"name": {"type": "str"}, "url": {"type": "url"}, field: {"type": kind}}
    rows = "".join(f'<tr><td><a href="/{i}">Thing {"abcdefgh"[i]}</a></td><td>{c}</td></tr>' for i, c in enumerate(cells))
    page = (f'<html{f" lang={lang}" if lang else ""}><head>{ld}</head><body><h1>Things</h1><table><tr><th>Name</th><th>{label}</th></tr>{rows}</table>'
            f"<p>{around}</p></body></html>")
    return [r.get(field) for r in extract.extract(page.encode(), BASE, "text/html", extract.sent_how(how, fields))["mapped"]]


@pytest.mark.parametrize("text,day", [
    ("23/04/2027 14:00", "2027-04-23"), ("23.04.2027, 19 Uhr", "2027-04-23"), ("04/23/2027 at 7 pm", "2027-04-23"), ("05/05/2027 14:00", "2027-05-05"),
    ("23.04.2027 ab 19 Uhr", "2027-04-23"), ("Fri 05/03/2027", "2027-03-05"),
    ("Monday 05/03/2027", "2027-05-03"), ("Freitag, 05.03.2027, 19 Uhr", "2027-03-05")])
def test_a_day_in_figures_with_one_reading_is_read(text, day):
    assert read([text]) == [day]


@pytest.mark.parametrize("lang", ["de", "de-DE", "de-AT", "fr", "fr-FR", "es", "it", "nl", "da", "nb", "pl", "sr", "ru", "en-GB", "EN-gb", "en-IE", "en-AU"])
def test_a_language_with_one_custom_says_which_number_is_the_day(lang):
    assert read(["07.03.2027", "07/03/2027 14:00", "7. 3. 2027"], lang) == ["2027-03-07"] * 3


@pytest.mark.parametrize("lang", ["", "en", "en-US", "en-CA", "fr-CA", "es-US", "hu", "sv-SE", "zh", "xx"])
def test_a_language_with_two_customs_or_none_known_says_nothing(lang):
    # "en" and "en-US" are what many a site's template says, wherever the site is
    assert read(["07.03.2027", "07/03/2027 14:00"], lang) == ["07.03.2027", "07/03/2027 14:00"]


def test_another_date_on_the_page_says_which_number_is_the_day():
    assert read(["07/03/2027 14:00"], around="Closed on 24/12/2026.") == ["2027-03-07"]
    assert read(["07/03/2027 14:00"], around="Closed on 12/24/2026.") == ["2027-07-03"]
    assert read(["07/03/2027 14:00"], around="Closed on 24/12/2026 and 12/24/2026.") == ["07/03/2027 14:00"]
    assert read(["07/03/2027 14:00"], around="Closed on 01/02/2027, call 24/12.") == ["07/03/2027 14:00"]
    assert read(["07/03/2027"], "de", "Stand: 12/24/2026") == ["07/03/2027"]   # the page writes against its language


def test_a_short_year_needs_the_page_s_order_and_the_same_year_in_full():
    assert read(["14.05.27"], "de", "Programm 2027") == ["2027-05-14"]
    assert read(["14.05.27, 19 Uhr"], "de", "Programm 2027") == ["2027-05-14"]
    assert read(["14.05.27"], "de") == ["14.05.27"]
    assert read(["14.05.27"], "", "Programm 2027") == ["14.05.27"]
    assert read(["14.05.27"], "de", "Geboren 1927, Ausstellung 2027") == ["14.05.27"]


@pytest.mark.parametrize("text", [
    "07.03.2027 verschoben", "07.03.2027 oder 08.03.2027", "07.03.2027 – 09.03.2027", "31.02.2027", "13.14.2027", "Montag, 07.03.2027", "07.03.", "7.3",
    "07.03.2027, 40 Plätze"])
def test_a_text_that_is_no_one_day_stays_as_it_is(text):
    assert read([text], "de") == [text]


def test_a_longer_run_of_figures_is_no_day_and_is_left_out_as_a_phone_number_may_look_like_it():
    assert read(["Version 07.03.2027.1"], "de") == []


def test_a_span_in_figures_gives_the_day_the_field_asks_for():
    assert read(["07.03.2027 – 09.03.2027"], "de", field="start", label="Zeitraum") == ["2027-03-07"]
    assert read(["07.03.2027 – 09.03.2027"], "de", field="end", label="Zeitraum") == ["2027-03-09"]
    assert read(["07/03/2027 – 09/03/2027"], field="start", label="Dates") == ["07/03/2027 – 09/03/2027"]


def test_a_day_only_the_markup_writes_is_not_settled_by_the_page():
    """A shop's plugin may write its own country's order into the markup, whatever the page is written in."""
    ld = '<script type="application/ld+json">{"@type": "Event", "name": "Fair", "url": "' + BASE + '", "startDate": "07/03/2027"}</script>'
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Event"], "map": {"name": "name", "url": "url", "date": "startDate"}}}
    sent = extract.sent_how(how, {"name": {"type": "str"}, "url": {"type": "url"}, "date": {"type": "date"}})
    for shown, value in (("", "07/03/2027"), ("<p>07/03/2027</p>", "2027-03-07")):
        page = f"<html lang=de><head>{ld}</head><body><h1>Fair</h1>{shown}</body></html>"
        assert extract.extract(page.encode(), BASE, "text/html", sent)["mapped"][0]["date"] == value
