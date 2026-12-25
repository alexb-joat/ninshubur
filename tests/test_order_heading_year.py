# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A list under "Concerts 2027" that writes "Fri 12 March" gives the day with the heading's year, as the weekday agrees. Without a weekday
nothing says that the year is right. The pages are invented. 12 March 2027 is a Friday."""
from __future__ import annotations

import pytest

from ninshubur.explorer import extract
from ninshubur.explorer.days import year_of

BASE = "https://concerts.example/list"


def read(heading, days, field="date", label="Date", name=None, body=None):
    """The values of one date field for a table with one row a day, or a page about one thing."""
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Event"], "map": {"name": "name", "url": "url"}, "labels": {field: [label]}}}
    fields = {"name": {"type": "str"}, "url": {"type": "url"}, field: {"type": "date"}}
    rows = "".join(f'<tr><td><a href="/{i}">{name or f"Concert {i}"}</a></td><td>{d}</td></tr>' for i, d in enumerate(days))
    table = body or f"<table><tr><th>Name</th><th>{label}</th></tr>{rows}</table>"
    recs = extract.extract(f"<html><body>{heading}{table}</body></html>".encode(), BASE, "text/html", extract.sent_how(how, fields))["mapped"]
    return [r.get(field) for r in recs]


def h1(text):
    return f"<h1>{text}</h1>"


@pytest.mark.parametrize("text", ["Fri 12 March", "Friday 12th March, 7 pm", "Friday, March 12", "Freitag, 12. März", "Fr., 12. März", "vendredi 12 mars",
                                  "viernes, 12 de marzo", "пятница, 12 марта", "piątek, 12 marca", "12 March (Friday)", "Fri 12 March (matinee)"])
def test_a_day_with_its_weekday_gets_the_year_of_the_heading(text):
    assert read(h1("Concerts 2027"), [text, "20 March 2027"]) == ["2027-03-12", "2027-03-20"]


def test_a_span_gives_the_day_the_field_asks_for():
    assert read(h1("Festival dates 2027"), ["Fri 12 – Sun 14 March", "Sun 28 March – Fri 2 April"], "start", "Starts") == ["2027-03-12", "2027-03-28"]
    assert read(h1("Festival dates 2027"), ["Fri 12 – Sun 14 March", "12–14 March"], "end", "Ends") == ["2027-03-14", "12–14 March"]


@pytest.mark.parametrize("heading", [
    "", h1("Concerts"), h1("Concerts 2026/27"), h1("Concerts 2026–2027"), h1("Concerts 2026 and 2027"), h1("Concerts since 1998"), h1("Choir (founded 1998)"),
    h1("Winter 2027"), h1("Season 2027"), h1("Concerts until 2027"), h1("Tickets £2027"), h1("Hall 12027"), h1("Concerts '27"),
    h1("Concerts 2027") + h1("Talks 2026"), "<h2>Concerts 2027</h2>", "<title>Concerts 2027</title>", '<h1 hidden>Concerts 2027</h1>'])
def test_without_one_clear_year_in_the_heading_the_text_stays(heading):
    assert read(heading, ["Fri 12 March", "Sat 20 March"]) == ["Fri 12 March", "Sat 20 March"]


@pytest.mark.parametrize("text", [
    "Sat 12 March", "Montag, 12. März",
    "31 February", "Fri 12 March, postponed", "Fri 12 or Sat 13 March", "Fri 12 – Sun 14 March", "from Fri 12 March", "March", "12", "Friday",
    "12/03",
    "12.03.", "12 March 26", "Hall 4, Fri 12 March", "tbc"])
def test_a_text_that_is_not_one_day_stays_as_it_is(text):
    assert read(h1("Concerts 2027"), [text]) == [text]


def test_a_day_with_its_own_year_keeps_it():
    assert read(h1("Concerts 2027"), ["12 March 2026"]) == ["2026-03-12"]


def test_a_list_that_runs_over_new_year_needs_the_weekday():
    assert read(h1("Concerts 2027"), ["12 December", "9 January"]) == ["12 December", "9 January"]
    assert read(h1("Concerts 2027"), ["12 March", "12 December 2026"]) == ["12 March", "2026-12-12"]
    # 11 December is a Friday in 2026 and a Saturday in 2027, 8 January a Friday in 2027
    assert read(h1("Concerts 2027"), ["Fri 11 December", "Fri 8 January"]) == ["Fri 11 December", "2027-01-08"]
    assert read(h1("Concerts 2027"), ["Mon 28 December – Sun 3 January"], "start", "Starts") == ["Mon 28 December – Sun 3 January"]


def test_a_deadline_needs_the_weekday_as_a_grant_for_2027_closes_in_2026():
    assert read(h1("Grants 2027"), ["12 March"], "deadline", "Deadline") == ["12 March"]
    assert read(h1("Grants 2027"), ["Fri 12 March"], "deadline", "Deadline") == ["2027-03-12"]


def test_a_year_in_the_record_s_own_name_needs_the_weekday():
    page = "<dl><dt>Date</dt><dd>{}</dd></dl>"
    own = '<script type="application/ld+json">{"@type": "Event", "name": "Harbour Prize 2027", "url": "' + BASE + '"}</script>'
    assert read(own + h1("Harbour Prize 2027"), [], body=page.format("12 March")) == ["12 March"]
    assert read(own + h1("Harbour Prize 2027"), [], body=page.format("Fri 12 March")) == ["2027-03-12"]


def test_a_field_that_is_no_date_is_left_alone():
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Event"], "map": {"name": "name", "url": "url"}, "labels": {"when": ["Date"]}}}
    page = h1("Concerts 2027") + '<table><tr><th>Name</th><th>Date</th></tr><tr><td><a href="/1">Choir</a></td><td>Fri 12 March</td></tr></table>'
    [rec] = extract.extract(page.encode(), BASE, "text/html",
                        extract.sent_how(how, {"name": {"type": "str"}, "url": {"type": "url"}, "when": {"type": "str"}}))["mapped"]
    assert rec["when"] == "Fri 12 March"


def test_the_year_of_a_heading():
    assert [year_of(h) for h in ("Concerts 2027", "2027 concerts", "Konzerte 2027", "Concerts (2027)", "Concerts 2027: spring", "2027")] == [2027] * 6


@pytest.mark.parametrize("heading,field,label,text", [
    ("Scholarships 2027", "opens", "Opens", "1 October"), ("Tenders 2027", "published", "Published", "15 December"),
    ("Grants 2027", "start", "Starts", "1 October"),
    ("New Year concerts 2027", "date", "Date", "31 December"), ("Concerts 2027", "date", "Date", "12 March")])
def test_without_a_weekday_the_heading_s_year_is_never_taken(heading, field, label, text):
    assert read(h1(heading), [text], field, label) == [text]
