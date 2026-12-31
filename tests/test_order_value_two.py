# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Two days or two numbers in one text: one of them fills a field only when the field's name or label says which. The texts are invented."""
from __future__ import annotations

import pytest

from ninshubur.explorer import days, values


@pytest.mark.parametrize("field,labels,text,day", [
    ("when", ("Start date",), "12–14 March 2027", "2027-03-12"), ("when", ("Beginn",), "12.–14. März 2027", "2027-03-12"),
    ("when", ("Ends",), "12–14 March 2027", "2027-03-14"), ("when", ("Starts", "Begins"), "2027-03-12 – 2027-03-14", "2027-03-12"),
    ("begin_date", (), "12–14 March 2027", "2027-03-12")])
def test_a_label_can_say_which_day_of_a_span_is_wanted(field, labels, text, day):
    assert days.day(field, text, labels)[0] == day


@pytest.mark.parametrize("field,labels", [
    ("when", ()), ("when", ("Dates",)), ("when", ("Starts", "Ends")), ("when", ("Start and end",)), ("when", ("Starts", "Dates")), ("end", ("Starts",))])
def test_without_one_clear_end_a_span_stays_empty(field, labels):
    assert days.day(field, "12–14 March 2027", labels)[0] == ("2027-03-14" if field == "end" and labels != ("Starts",) else None)


TWO = [
    # the lower or the upper number of a range
    ("min_guests", "2–6 guests", 2), ("max_guests", "2–6 guests", 6), ("max_guests", "2 to 6", 6), ("minimum_age", "8 - 12 years", 8),
    ("max_guests", "2 bis 6", 6),
    ("max_length_cm", "120–180 cm", 180), ("min_length_cm", "1.2–1.8 m", 120),
    # one size in two units
    ("length_cm", "640 cm (21 ft)", 640), ("length_ft", "640 cm (21 ft)", 21), ("length_ft", "6.4 m / 21 ft", 21), ("weight_kg", "85 kg / 187 lb", 85),
    ("weight_lb", "85 kg = 187 lb", 187), ("temp_c", "20 °C (68 °F)", 20), ("distance_km", "10 km (6.2 miles)", 10),
    # one size said in two steps
    ("duration_min", "1 h 30 min", 90), ("duration_min", "1h30min", 90), ("duration_min", "2 hours and 15 minutes", 135), ("length_cm", "6 ft 2 in", 187.96),
    ("height_cm", "6' 2\"", 187.96), ("duration_h", "1 h 30 min", 1.5), ("weight_kg", "2 kg 500 g", 2.5)]


@pytest.mark.parametrize("field,text,value", TWO)
def test_the_name_says_which_of_two_numbers_is_wanted(field, text, value):
    assert values.number("float", field, text)[0] == pytest.approx(value)


@pytest.mark.parametrize("field,text", [
    # no end asked for, or one that is not clear
    ("guests", "2–6 guests"), ("duration_min", "30–45 min"), ("min_max_guests", "2–6"), ("max_guests", "6–2"), ("max_guests", "2–6 berths"),
    ("max_guests", "2–6–8"),
    ("max_guests", "2027–2028"), ("max_guests", "2, 6"), ("max_guests", "2 or 6"), ("max_guests", "2–6, children 8"), ("max_guests", "2–6 (not in winter)"),
    ("max_length_cm", "120 cm – 180 in"), ("max_guests", "about 2–6"), ("max_guests", "0161-4960"), ("max_length_cm", "2–6 kg"),
    # two sizes that are not one, or no unit asked for
    ("length_cm", "640 cm (2 ft)"), ("length_cm", "640 cm x 21 ft"), ("length", "640 cm (21 ft)"), ("length_cm", "640 cm (21 kg)"),
    ("length_cm", "6.4 m (21 ft)"),
    ("length_cm", "640 cm (21 ft wide)"), ("length_cm", "from 640 cm (21 ft)"), ("length_cm", "640 cm (approx. 21 ft)"),
    # steps that don't fit each other
    ("duration_min", "1 h 90 min"), ("duration_min", "30 min 1 h"), ("duration_min", "1 h 30 s"), ("duration_min", "1 h, 30 min break"),
    ("duration", "1 h 30 min"),
    ("duration_min", "1.5 h 30 min"), ("length_cm", "6 ft 14 in"), ("duration_min", "1 h or 30 min"), ("price_min", "1 h 30 min")])
def test_two_numbers_without_a_clear_wish_stay_empty(field, text):
    for kind in ("int", "float"):
        assert values.number(kind, field, text)[0] is None


def test_a_label_can_say_which_number_is_wanted():
    assert values.number("int", "guests", "2–6 guests", ("Max. guests",))[0] == 6
    assert values.number("int", "guests", "2–6 guests", ("Guests",))[0] is None
    assert values.number("int", "length", "640 cm (21 ft)", ("Length (cm)",))[0] == 640
