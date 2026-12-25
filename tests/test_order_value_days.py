# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``date`` field reads the one day a text names, with an hour, a weekday or a remark around it, in the languages the labels are checked
in, and nothing where the text says more than one day or moves it. The texts are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur.explorer.reach.orders import read_fields
from ninshubur.orders import parse

# 12 March 2027 is a Friday.


def read(field, text, labels=None, kind="date"):
    how = {"types": ["Event"], "map": {"name": "name"}, **({"labels": {field: labels}} if labels else {})}
    order = parse(yaml.safe_dump({
        "id": "days", "title": "Days", "question": "When?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, field: {"type": kind}},
        "where": {"sites": ["days.example"], "search": [], "sources": []},
        "how": {"structured": how, "recipes": "off", "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    fields, left = read_fields(order, {"name": "x", field: text})
    return fields.get(field), left.get(field, "")


READ = [
    # an hour
    ("date", "12 March 2027 at 19:00"), ("date", "12 March 2027, 7 pm"), ("date", "12 March 2027, 7.30pm"), ("date", "19:00, 12 March 2027"),
    ("date", "Friday 12 March 2027, 18:00 – 20:30"), ("date", "12. März 2027, 19 Uhr"), ("date", "12. März 2027 um 19.30 Uhr"),
    ("date", "12 mars 2027 à 19h30"), ("date", "12 mars 2027 kl. 19.00"), ("date", "2027-03-12 (19:00)"), ("deadline", "12 March 2027, 23:59 UTC+1"),
    ("deadline", "12 March 2027 at midnight"), ("deadline", "Noon on 12 March 2027"),
    ("date", "12 March 2027 from 7pm"), ("date", "12 March 2027, 10am to 4pm"), ("date", "12 March 2027, 10–16 Uhr"), ("date", "12. März 2027 ab 19 Uhr"),
    ("date", "12 mars 2027 de 10h à 18h"), ("date", "Friday, March 12th, 2027 @ 7:00 PM"), ("deadline", "12 March 2027 until 17:00"),
    ("date", "12 March 2027 in the evening"), ("date", "12 de marzo de 2027 a las 20:00"), ("date", "12 marca 2027, godz. 19:00"),
    ("date", "12 марта 2027 г. в 19:00"), ("date", "12 maart 2027, 20.00 uur"), ("date", "12 March 2027 (sold out)"),
    # a weekday
    ("date", "Freitag, 12. März 2027"), ("date", "Fr., 12. März 2027"), ("date", "vendredi 12 mars 2027"), ("date", "viernes, 12 de marzo de 2027"),
    ("date", "venerdì 12 marzo 2027"), ("date", "vrijdag 12 maart 2027"), ("date", "fredag den 12. marts 2027"), ("date", "piątek, 12 marca 2027"),
    ("date", "petak, 12. mart 2027."), ("date", "пятница, 12 марта 2027 г."), ("date", "петак, 12. март 2027"), ("date", "12 March 2027 (Friday)"),
    # other ways to write the day
    ("date", "12-Mar-2027"), ("date", "the 12th of March 2027"), ("date", "FRIDAY 12TH MARCH, 2027"), ("date", "March 12, 2027 (Friday)"),
    ("date", "le 12 mars 2027"),
    # a remark
    ("date", "12 March 2027 (doors open 18:00)"), ("date", "Date: 12 March 2027"),
    ("sale_date", "Sale date: 12 March 2027"),
    # the field asks for the end, and the text says it is one
    ("deadline", "Deadline: 12 March 2027"), ("deadline", "by 12 March 2027"), ("deadline", "Apply by 12 March 2027"),
    ("deadline", "No later than 12 March 2027"), ("deadline", "Applications close 12 March 2027"), ("deadline", "bis 12. März 2027"),
    ("end", "until 12 March 2027"),
    ("end_date", "до 12 марта 2027"), ("closes", "Closes 12 March 2027"), ("start", "from 12 March 2027"), ("start_date", "ab 12. März 2027"),
    ("opens", "à partir du 12 mars 2027"), ("start", "12 March 2027 –"),
    # a span, for a field that asks for its first or last day
    ("start", "12–14 March 2027"), ("end", "5–12 March 2027"), ("start_date", "12 March – 3 April 2027"), ("end_date", "28 December 2026 – 12 March 2027"),
    ("end_date", "28 December – 12 March 2027"), ("start", "March 12–14, 2027"), ("end", "February 27 – March 12, 2027"), ("start", "12.–14. März 2027"),
    ("start", "du 12 au 14 mars 2027"), ("start", "Vom 12. bis 14. März 2027"), ("end", "del 5 al 12 de marzo de 2027"), ("first_day", "12 to 14 March 2027"),
    ("end", "Fri 5 – Fri 12 March 2027"), ("start", "2027-03-12 – 2027-03-14"), ("start", "с 12 по 14 марта 2027"),
    ("end", "5 March 2027, 10:00 – 12 March 2027, 17:00"),
]


@pytest.mark.parametrize("field,text", READ)
def test_the_one_day_a_text_names_is_read(field, text):
    assert read(field, text) == ("2027-03-12", "")


def test_a_span_over_new_year_starts_in_the_year_before():
    assert read("start", "28 December – 3 January 2027")[0] == "2026-12-28"
    assert read("end", "28 December – 3 January 2027")[0] == "2027-01-03"


def test_the_label_the_order_names_may_stand_before_the_day():
    assert read("deadline", "Einsendeschluss 12. März 2027")[0] is None
    assert read("deadline", "Einsendeschluss 12. März 2027", ["Einsendeschluss"])[0] == "2027-03-12"


EMPTY = [
    # no full day
    ("date", "March 2027"), ("date", "12 March"), ("date", "Friday 12 March"), ("date", "spring 2027"), ("date", "2027"), ("date", "week 12, 2027"),
    ("date", "12 March '27"), ("date", "31 February 2027"), ("date", "31. Februar 2027, 19 Uhr"), ("date", "12 Marchember 2027"), ("date", "Friday"),
    # day and month in figures: two readings
    ("date", "05/01/2027, 19:00"), ("date", "Fri 05/03/2027"), ("date", "5.3.2027 um 19 Uhr"),
    # more than one day
    ("date", "12 March 2027 or 13 March 2027"), ("date", "12 and 13 March 2027"), ("date", "12, 13 March 2027"), ("date", "12 & 13 March 2027"),
    ("start", "12 or 13 March 2027"), ("date", "12 March 2027, 14 April 2027"), ("start", "12 March 2027, 14 April 2027"),
    ("date", "12 March 2027 and 14.04."), ("date", "12 March 2027, 14.04"), ("deadline", "12 March 2027 (was 3 March 2027)"),
    # a span, for a field that does not say which day
    ("date", "12–14 March 2027"), ("date", "12 March – 3 April 2027"), ("deadline", "1–12 March 2027"), ("date", "March 12–14, 2027"),
    ("date", "du 12 au 14 mars 2027"), ("date", "12.–14. März 2027"), ("start_end", "12–14 March 2027"), ("date", "2027-03-12/2027-03-14"),
    ("last_updated", "12–14 March 2027"),
    # a span that runs backwards or has no such day
    ("start", "14–12 March 2027"), ("start", "30 February – 3 March 2027"), ("end", "12–32 March 2027"),
    # the first day where the last is asked for, and the other way round
    ("deadline", "from 12 March 2027"), ("end", "ab 12. März 2027"), ("start", "until 12 March 2027"), ("start", "bis 12. März 2027"),
    ("date", "until 12 March 2027"), ("date", "from 12 March 2027"), ("deadline", "Opens 12 March 2027"), ("deadline", "Applications open 12 March 2027"),
    ("start", "until 19:00, 12 March 2027"), ("date", "12 March 2027 from 7pm to 13 March"), ("deadline", "12 March 2027 –"),
    ("start", "– 12 March 2027"), ("end", "12 March 2027 onwards"), ("date", "dès le 12 mars 2027"),
    # a remark that moves the day or takes it back
    ("date", "12 March 2027 (cancelled)"), ("date", "12 March 2027 – postponed"), ("date", "12. März 2027 (verschoben)"), ("date", "12 mars 2027 (annulé)"),
    ("date", "12 marzo 2027, rinviato"), ("date", "12 marca 2027 (odwołane)"), ("date", "12 марта 2027 (перенесено)"), ("date", "not 12 March 2027"),
    ("date", "12 March 2027 (tbc)"), ("date", "around 12 March 2027"), ("date", "before 12 March 2027"), ("date", "after 12 March 2027"),
    ("date", "12 March 2027 or later"), ("date", "12 March 2027?"), ("date", "~12 March 2027"), ("date", "every year on 12 March 2027"),
    ("date", "12 March 2027, weekly"),
    # a word nobody knows, a bare name of a town too: it may be harmless, but nothing here can tell
    ("date", "12. März 2027, Kassel"),
    ("date", "12. März 2027 in Kassel"), ("date", "2027-03-12 in Leeds"), ("date", "12. März 2027 in Prüfung"), ("deadline", "12 March 2027 (early deadline)"),
    # another day's
    ("date", "Posted 12 March 2027"), ("deadline", "Updated 12 March 2027"), ("deadline", "12 March 2027 (last updated)"), ("date", "Born 12 March 2027"),
    # the weekday is another day's
    ("date", "Saturday, 12 March 2027 at 19:00"), ("date", "Montag, 12. März 2027"), ("date", "Monday: 12 March 2027"),
    ("date", "12 March 2027 (Thursday)"), ("start", "Mon 12 – Sun 14 March 2027"),
    # another number
    ("date", "Lot 4, 12 March 2027"), ("date", "12 March 2027, £12"), ("date", "12 March 2027, 40 seats"), ("date", "12 March 2027, 0161 496 0000"),
    ("date", "12 March 2027, jo@days.example"),
]


@pytest.mark.parametrize("field,text", EMPTY)
def test_a_text_that_says_more_or_less_than_one_day_leaves_the_field_empty(field, text):
    value, why = read(field, text)
    assert value is None and why.startswith("not a full date")


def test_the_reason_says_what_was_in_the_way():
    assert read("date", "12–14 March 2027")[1].endswith("(a span of days)")
    assert read("date", "Saturday, 12 March 2027 at 19:00")[1].endswith("(its weekday is another day's)")
    assert read("date", "12 March 2027 (cancelled)")[1].endswith("(a word beside it that may change which day is meant)")
    assert read("date", "12 March 2027, 14 April 2027")[1].endswith("(more than one date)")


def test_a_field_for_a_time_is_read_as_before():
    assert read("start", "12 March 2027, 19 Uhr", kind="datetime")[0] is None
