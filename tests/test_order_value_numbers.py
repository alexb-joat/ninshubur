# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A number as a page writes it for a reader, with a unit or a remark (``ninshubur/explorer/values.py``): read when the text leaves one
meaning, else empty. The texts are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer.reach.orders import read_fields


def read(field: str, kind: str, text: str, labels: list[str] | None = None):
    """What an order's one field holds after ``text``, and why it is empty."""
    how = {"types": ["Product"], "map": {"name": "name"}, **({"labels": {field: labels}} if labels else {})}
    o = orders.parse(yaml.safe_dump({
        "id": "boats", "title": "Boats", "question": "Which boats are for sale?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, field: {"type": kind}},
        "where": {"sites": ["boats.example"]}, "how": {"structured": how}, "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    got, left = read_fields(o, {"name": "x", field: text})
    return got.get(field), left.get(field, "")


READ = [
    # a remark, and a thing that is counted
    ("berths", "int", "6 berths", 6), ("berths", "int", "6 in total", 6), ("score", "float", "Score 7.5", 7.5),
    ("capacity", "int", "60 people", 60), ("pages", "int", "312 pp.", 312), ("rating", "float", "4.5 stars", 4.5),
    ("berths", "int", "Berths: 6", 6), ("zimmer", "int", "4 Zimmer", 4), ("pieces", "int", "8 pièces", 8), ("berths", "int", "12 мест", 12, ["мест"]),
    ("berths", "int", "6-berth", 6), ("visitors", "int", "91,450 visitors", 91450), ("berths", "int", "6 Plätze", 6, ["Plätze"]),
    # the unit the field names
    ("length_cm", "float", "640 cm", 640.0), ("length_cm", "float", "640cm", 640.0), ("length_cm", "float", "640 cm (outside)", 640.0),
    ("weight_kg", "float", "12,5 kg", 12.5), ("weight_kg", "float", "12.5 kilograms (total)", 12.5), ("size_m2", "float", "46 m²", 46.0),
    ("size_m2", "float", "46,5 qm", 46.5), ("size_m2", "int", "46 м²", 46), ("miles", "int", "91,450 miles", 91450), ("km", "int", "91 450 km", 91450),
    ("km", "int", "91'450 km", 91450), ("weight_kg", "float", "1.049,90 kg", 1049.9), ("weight_kg", "float", "1,049.90 kg", 1049.9),
    ("km", "float", "1.234.567 km", 1234567.0), ("hours", "int", "36 Stunden", 36), ("length_cm", "int", "640", 640),
    ("temp_c", "int", "-5 °C", -5), ("temp_c", "int", "−5 °C", -5), ("weight_kg", "float", "0,125 kg", 0.125), ("length_cm", "int", "640 (cm)", 640),
    # another unit of the same kind is converted
    ("length_cm", "float", "6.4 m", 640.0), ("length_cm", "int", "6,4 m", 640), ("length_cm", "float", "20 inches", 50.8),
    ("length_cm", "float", '20"', 50.8), ("length_cm", "float", "25 (inches)", 63.5),
    ("length_m", "float", "21 ft", 6.4008), ("weight_kg", "float", "900 g", 0.9), ("weight_kg", "float", "10 lb", 4.53592),
    ("minutes", "int", "1.5 hours", 90),
    ("size_m2", "float", "2 Hektar", 20000.0), ("age_months", "int", "2 years", 24), ("miles", "float", "100 km", 62.1371),
    ("temp_c", "float", "50 °F", 10.0),
    # a label the order names may say the unit
    ("beam", "float", "2.4 m", 240.0, ["Beam (cm)"]),
    # no unit named by the field: the number as written, when the unit is of the field's kind
    ("length", "float", "640 cm", 640.0), ("weight", "int", "85 kg", 85), ("mileage", "int", "91,450 miles", 91450), ("age", "int", "12 years old", 12),
    # a bound, for a field that asks for one
    ("max_people", "int", "up to 12 people", 12), ("min_age", "int", "from 16", 16), ("max_people", "int", "höchstens 12", 12),
    # a year
    ("year_built", "int", "1998 in Kiel", 1998), ("baujahr", "int", "Baujahr 1998", 1998),
]


@pytest.mark.parametrize("case", READ, ids=lambda c: f"{c[0]}-{c[2]}")
def test_one_number_with_its_unit_or_a_remark_is_read(case):
    field, kind, text, value, *labels = case
    got = read(field, kind, text, *labels)[0]
    assert got == value and type(got).__name__ == kind


EMPTY = [
    # two numbers, a range, a sum, a number in words
    ("berths", "int", "4-6 berths"), ("berths", "int", "4 or 5"), ("berths", "int", "4 to six"), ("berths", "int", "4 + 2"),
    ("length_cm", "float", "640 cm (21 ft)"),
    ("length_cm", "float", "6 ft 2 in"), ("length_cm", "float", "640 x 210 cm"), ("berths", "int", "3 oder vier"), ("berths", "int", "2 à quatre"),
    ("hours", "float", "3 ½ hours"), ("hours", "float", "3½ hours"), ("hours", "int", "3 and a half hours"), ("berths", "int", "6, was 8"),
    ("berths", "int", "12, 14"),
    ("berths", "int", "6 (two of them small)"),
    # a remark nobody knows: it may be harmless, but nothing here can tell
    ("berths", "int", "6 (all in the bow)"), ("berths", "int", "6 Plätze"), ("weight_kg", "float", "12.5 kg (dry)"), ("year", "int", "1998 (refitted)"),
    # a separator with two readings
    ("km", "float", "1,649 km"), ("km", "float", "1.649 km"), ("km", "int", "1.649 km"), ("weight_kg", "float", "4,625 kg"), ("size_m2", "float", "1.250 m²"),
    ("weight_kg", "float", "1,23,456 kg"), ("weight_kg", "int", "12,5 kg"), ("visitors", "int", "91 450 visitors"), ("km", "int", "0,649 km"),
    # a unit that is not the field's, or that the field cannot have
    ("length_cm", "float", "85 kg"), ("weight_kg", "float", "640 cm"), ("weight", "float", "640 cm"), ("rooms", "int", "40 m²"),
    ("berths", "int", "12 hours"),
    ("length_cm", "float", "12 ells"), ("miles", "int", "100 km"), ("days", "int", "2 months"),
    ("price_per_kg", "float", "12 kg"), ("age", "int", "8 months"), ("duration", "int", "2 weeks"), ("nights", "int", "3 days"),
    ("power_kw", "float", "90 hp"),
    ("speed_kmh", "float", "3 km"), ("berths", "int", "50%"), ("memory_gb", "int", "512 MB"),
    # a remark that changes the number
    ("length_cm", "float", "about 640 cm"), ("length_cm", "int", "ca. 640"), ("length_cm", "float", "~640 cm"),
    ("berths", "int", "approx. 6"),
    ("berths", "int", "около 6 мест"), ("berths", "int", "not 6"), ("berths", "int", "6, no longer"), ("berths", "int", "more than 6"),
    ("berths", "int", "up to 6"),
    ("berths", "int", "6 or more"),
    ("berths", "int", "6+"), ("visitors", "int", "12 per day"), ("visitors", "int", "12/day"), ("visitors", "int", "12k"), ("visitors", "int", "3 million"),
    ("visitors", "int", "12 Tausend"), ("berths", "int", "1 of them"), ("berths", "int", "mindestens 6"), ("berths", "int", "без 6"),
    ("berths", "int", "pas 6"),
    ("max_people", "int", "more than 12"), ("max_people", "int", "from 12"), ("berths", "int", "a dozen, 12 dozen"), ("berths", "int", "6 –"),
    # a phone number, an order number, a year, a day, a time, a place in a row, a street, an amount
    ("berths", "int", "Tel. 5550142"), ("berths", "int", "0161 496 0000"), ("berths", "int", "5550142 (ask for the skipper)"), ("berths", "int", "555-0142"),
    ("berths", "int", "No. 6"), ("berths", "int", "Order 48213"), ("berths", "int", "48213 (order no.)"), ("berths", "int", "#6"),
    ("berths", "int", "Berth 6"),
    ("rooms", "int", "Room 6"), ("berths", "int", "A6"), ("length", "float", "1998 model"), ("length_m", "float", "2019 (refitted)"),
    ("berths", "int", "since 1998"),
    ("berths", "int", "6 March"), ("berths", "int", "6 марта"), ("berths", "int", "6 pm"), ("berths", "int", "18 Uhr"), ("berths", "int", "18:30"),
    ("floor", "int", "3rd floor"), ("floor", "int", "3. Stock"), ("floor", "int", "3e étage"), ("berths", "int", "6 Mill Lane"),
    ("berths", "int", "6 Harbour Street, Leeds"),
    ("deposit", "float", "49.90 EUR"), ("deposit", "float", "49.90 euros"), ("price", "int", "12 each"), ("price", "float", "about 12"),
    ("berths", "int", "£6"),
    ("berths", "int", "6 kr"), ("berths", "int", "six"), ("berths", "int", "skipper@boats.example 6"),
    ("year", "int", "12 years"), ("year", "int", "c. 1895"), ("year", "int", "not before 1998"), ("year", "int", "1998/99"), ("year", "int", "98 (refitted)"),
    ("year", "int", "1998 km"),
]


@pytest.mark.parametrize("case", EMPTY, ids=lambda c: f"{c[0]}-{c[2]}")
def test_a_text_with_no_single_meaning_stays_empty(case):
    value, why = read(*case)
    assert value is None and why.startswith(f"not a plain {case[1]}")


@pytest.mark.parametrize("field, kind, text, why", [
    ("berths", "int", "4-6 berths", "several numbers"), ("length_cm", "float", "85 kg", "unit"), ("rooms", "int", "40 m²", "unit"),
    ("km", "float", "1,649 km", "thousands"), ("miles", "int", "100 km", "whole"), ("duration", "int", "2 weeks", "unit")])
def test_the_reason_says_what_to_change_and_holds_nothing_of_the_page(field, kind, text, why):
    said = read(field, kind, text)[1]
    assert why in said and not any(c.isdigit() for c in said) and "kg" not in said


def test_a_number_alone_is_read_as_before():
    assert read("length_cm", "float", "49.90")[0] == 49.9 and read("length_cm", "float", "49,90") == (None, "not a plain float")
    assert read("berths", "int", " 6")[0] is None
