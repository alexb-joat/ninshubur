# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A list under "Concerts 2027" that writes "Fri 12 March" gives the day with the heading's year, where nothing says that it may be
another year's. The pages are invented. 12 March 2027 is a Friday."""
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


@pytest.mark.parametrize("text", ["12 March", "Fri 12 March", "Friday 12th March, 7 pm", "March 12", "12. März", "vendredi 12 mars", "12 de marzo",
    "12 марта", "12 marca",
                                  "12 March (matinee)"])
def test_a_day_without_its_year_gets_the_one_of_the_heading(text):
    assert read(h1("Concerts 2027"), [text, "20 March 2027"]) == ["2027-03-12", "2027-03-20"]


def test_a_span_gives_the_day_the_field_asks_for():
    assert read(h1("Festival dates 2027"), ["12–14 March", "28 March – 2 April"], "start", "Starts") == ["2027-03-12", "2027-03-28"]
    assert read(h1("Festival dates 2027"), ["12–14 March", "March 28–30"], "end", "Ends") == ["2027-03-14", "2027-03-30"]


@pytest.mark.parametrize("heading", [
    "", h1("Concerts"), h1("Concerts 2026/27"), h1("Concerts 2026–2027"), h1("Concerts 2026 and 2027"), h1("Concerts since 1998"), h1("Choir (founded 1998)"),
    h1("Winter 2027"), h1("Season 2027"), h1("Concerts until 2027"), h1("Tickets £2027"), h1("Hall 12027"), h1("Concerts '27"),
    h1("Concerts 2027") + h1("Talks 2026"), "<h2>Concerts 2027</h2>", "<title>Concerts 2027</title>", '<h1 hidden>Concerts 2027</h1>'])
def test_without_one_clear_year_in_the_heading_the_text_stays(heading):
    assert read(heading, ["12 March", "20 March"]) == ["12 March", "20 March"]


@pytest.mark.parametrize("text", [
    "Sat 12 March", "Montag, 12. März", "31 February", "12 March, postponed", "12 or 13 March", "12–14 March", "from 12 March", "March", "12", "Friday",
    "12/03",
    "12.03.", "12 March 26", "Hall 4, 12 March", "tbc"])
def test_a_text_that_is_not_one_day_stays_as_it_is(text):
    assert read(h1("Concerts 2027"), [text]) == [text]


def test_a_day_with_its_own_year_keeps_it():
    assert read(h1("Concerts 2027"), ["12 March 2026"]) == ["2026-03-12"]


def test_a_list_that_runs_over_new_year_needs_the_weekday():
    assert read(h1("Concerts 2027"), ["12 December", "9 January"]) == ["12 December", "9 January"]
    assert read(h1("Concerts 2027"), ["12 March", "12 December 2026"]) == ["12 March", "2026-12-12"]
    # 11 December is a Friday in 2026 and a Saturday in 2027, 8 January a Friday in 2027
    assert read(h1("Concerts 2027"), ["Fri 11 December", "Fri 8 January"]) == ["Fri 11 December", "2027-01-08"]
    assert read(h1("Concerts 2027"), ["28 December – 3 January"], "start", "Starts") == ["28 December – 3 January"]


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
    page = h1("Concerts 2027") + '<table><tr><th>Name</th><th>Date</th></tr><tr><td><a href="/1">Choir</a></td><td>12 March</td></tr></table>'
    [rec] = extract.extract(page.encode(), BASE, "text/html",
                        extract.sent_how(how, {"name": {"type": "str"}, "url": {"type": "url"}, "when": {"type": "str"}}))["mapped"]
    assert rec["when"] == "12 March"


def test_the_year_of_a_heading():
    assert [year_of(h) for h in ("Concerts 2027", "2027 concerts", "Konzerte 2027", "Concerts (2027)", "Concerts 2027: spring", "2027")] == [2027] * 6
