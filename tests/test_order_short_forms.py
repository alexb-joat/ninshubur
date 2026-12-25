# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Values with a short form or a word beside them: a count of people or places, ``✓`` and ``✗``, a price whose currency stands in the column
head, and short words for a unit. A wrong value is worse than an empty one, so each shape has at least as many cells that must stay empty as
cells that fill. The pages are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer.reach.orders import read_fields


def _order(name: str, kind: str, labels: tuple[str, ...] = (), **spec) -> orders.Order:
    d = {"id": "short", "title": "Short", "question": "What is said?", "state": "draft",
         "fields": {"name": {"type": "str", "required": True}, name: {"type": kind, **spec}},
         "where": {"sites": ["short.example"]}, "much": {"pages_per_day": 1, "budget_share": 0.1}}
    if labels:
        d["how"] = {"structured": {"types": ["Thing"], "labels": {name: list(labels)}}}
    return orders.parse(yaml.safe_dump(d, allow_unicode=True))


def read(name, kind, text, *labels, **spec):
    return read_fields(_order(name, kind, labels, **spec), {name: text})[0].get(name)


# -- a number with the word for what it counts -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, label, text", [
    ("group_size", "Max riders", "12 riders"), ("capacity", "Number of riders", "12 riders"), ("max_riders", "", "12 people"),
    ("max_riders", "", "12 persons"), ("max_participants", "", "12 places"), ("max_participants", "", "12 seats"), ("participants", "", "12 people"),
    ("group_size", "", "12 people"), ("max_group_size", "", "12 people"), ("class_size", "", "12 students"), ("group_size", "", "12 riders"),
    ("capacity", "", "12 seats"), ("capacity", "", "12 places"), ("capacity", "", "12 passengers"), ("places", "", "12 seats"), ("seats", "", "12 places"),
    ("limit", "Max. participants", "12 people"), ("max_teilnehmer", "", "12 Personen"), ("max_teilnehmer", "", "12 Plätze"),
    ("max_participants", "", "12 personnes"), ("max_participantes", "", "12 plazas"), ("max_partecipanti", "", "12 posti"),
    ("max_deelnemers", "", "12 plaatsen"), ("max_deltagare", "", "12 platser"), ("max_deltagere", "", "12 pladser"), ("max_deltakere", "", "12 plasser"),
    ("max_uczestnikow", "", "12 miejsc"), ("max_ucesnika", "", "12 mesta"), ("capacity", "Участники", "12 человек")])
def test_a_count_with_a_word_for_people_or_places_is_read(name, label, text):
    assert read(name, "int", text, *filter(None, [label])) == 12


@pytest.mark.parametrize("name, label, text", [
    ("max_riders", "", "12 boats"), ("max_riders", "", "12 horses"), ("group_size", "", "12 groups"), ("group_size", "", "12 boats"),
    ("group_size", "", "12 guides"), ("cabins", "", "12 people"), ("cabins", "", "12 places"), ("guest_rooms", "", "12 people"),
    ("guest_rooms", "Guest rooms", "12 guests"), ("tables", "", "12 seats"), ("riders", "", "12 places"), ("members", "", "12 places"),
    ("female_riders", "", "12 people"), ("max_riders", "", "12 people waiting"), ("max_riders", "", "12 places left"),
    ("participants", "", "10-12 people"), ("max_riders", "", "12 people, 3 boats"), ("max_riders", "", "12 riders (2 per boat)"),
    ("max_riders", "", "12 people per boat"), ("group_size", "", "about 12 people"), ("group_size", "", "min 12 people"), ("max_riders", "", "over 12 people"),
    ("team_size", "", "5 teams"), ("size", "", "12 people"), ("shoe_size", "", "12 people"), ("price", "", "12 people"), ("max_age", "", "12 people"),
    ("riders", "", "12 seats"), ("max_boats", "", "12 people"), ("max_boats", "", "12 places"), ("limit", "Max boats", "12 riders"),
    ("spaces", "", "12 seats"), ("places", "", "12 people")])
def test_a_number_of_something_else_stays_empty(name, label, text):
    assert read(name, "int", text, *filter(None, [label])) is None


# -- ✓ and ✗ for a yes and a no ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, text, said", [
    ("parking", "✓", True), ("parking", "✔", True), ("parking", "✔\ufe0f", True), ("parking", " ✓ ", True), ("parking", "•", True),
    ("dogs_allowed", "✓", True), ("permit_required", "✗", False), ("parking", "✗", False), ("parking", "✘", False), ("parking", "×", False),
    ("parking", "✓ Yes", True), ("parking", "✗ No", False), ("parkplatz", "✔ Ja", True), ("parkplatz", "✘ Nein", False)])
def test_a_tick_is_a_yes_and_a_cross_is_a_no(name, text, said):
    assert read(name, "bool", text) is said


@pytest.mark.parametrize("text", [
    "-", "–", "—", "·", "○", "?", "*", "+", "Y", "N", "J", "T", "x", "X", "y", "n", "A", "✓✗", "✓ / ✗", "✓✓", "✓ No", "✗ Yes", "✓ on request", "✓ (weekends)",
    "✓ 2", "✓ £5", "2 × 4", "× 2", "• Parking", "• No", "✗ Dogs", "✓ Yes, on request"])
def test_a_mark_with_more_beside_it_a_letter_and_a_dash_stay_empty(text):
    assert read("parking", "bool", text) is None


def test_an_order_can_name_the_letters_itself():
    assert read("parking", "bool", "Y", means_yes=["Y"], means_no=["N"]) is True
    assert read("parking", "bool", "N", means_yes=["Y"], means_no=["N"]) is False


def test_a_tick_fills_no_field_of_another_type():
    assert read("parking", "int", "✓") is None and read("fee", "money", "✓") is None


# -- units in their short forms --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, label, text, n", [
    ("duration_weeks", "", "9 wks", 9), ("age_years", "", "2 yrs", 2), ("duration_hours", "", "3 hrs", 3),
    ("duration_minutes", "", "45 mins", 45),   # read before
    ("duration_months", "", "6 mths", 6), ("duration_months", "", "6 mth", 6), ("duration_months", "", "6 mos.", 6), ("duration_months", "", "6 mo", 6),
    ("duration_months", "", "6 mnd", 6), ("duration_months", "", "6 mdr.", 6), ("duration_months", "", "6 mån", 6), ("duration_months", "", "6 mies.", 6),
    ("duration_months", "", "6 мес.", 6), ("duration_weeks", "", "9 uker", 9), ("duration_weeks", "", "9 tyg.", 9), ("duration_weeks", "", "9 нед.", 9),
    ("duration_hours", "", "3 tim", 3), ("duration_hours", "", "3 godz.", 3),
    ("course_length", "Weeks", "9 wks", 9), ("course_length", "Length in weeks", "9 wks", 9), ("course_length", "Number of weeks", "9 wks", 9),
    ("course_length", "Weeks", "14 days", 2),
    ("distance_km", "", "10 k", 10), ("distance_km", "", "10K", 10), ("distance", "", "5k", 5), ("route", "Distance (km)", "10 k", 10),
    ("distanz_km", "", "10 k", 10), ("distance_m", "", "10 k", 10000)])
def test_a_short_word_for_a_unit_is_read(name, label, text, n):
    assert read(name, "int", text, *filter(None, [label])) == n


@pytest.mark.parametrize("name, label, text", [
    ("duration", "", "9 wks"), ("sessions", "", "9 wks"), ("sessions", "Sessions", "9 mths"), ("duration_weeks", "", "9 mos"), ("duration_months", "", "9 wks"),
    ("duration_weeks", "", "9 w"), ("duration_months", "", "9 m"), ("age_years", "", "2 y"), ("duration_weeks", "", "9-10 wks"),
    ("duration_weeks", "", "9 wks per year"),
    ("duration_weeks", "", "about 9 wks"), ("course_length", "Weeks", "9 sessions"), ("course_length", "Weeks off", "9 wks"),
    ("course_length", "Two weeks", "9 wks"),
    ("mileage", "", "45 k"), ("mileage", "Mileage", "45k"), ("range_km", "", "45 k"), ("length_km", "", "10 k"), ("visitors", "", "10 k"),
    ("price", "", "10 k"),
    ("distance_driven", "", "45 k"), ("distance_km", "Distance driven", "45 k"), ("distance", "", "120 k"), ("distance_miles", "", "10 k"),
    ("distance", "Distance (miles)", "10 k"), ("distance_km", "", "10 kr"), ("distance_km", "", "10 k steps"), ("distance_km", "", "5 k / 10 k"),
    ("distance_km", "", "10 k run"), ("route", "Route", "10 k")])
def test_a_short_word_that_may_mean_something_else_stays_empty(name, label, text):
    assert read(name, "int", text, *filter(None, [label])) is None


@pytest.mark.parametrize("text, said", [
    ("8 wks", True), ("6 mos", True), ("6 mths", True), ("0 wks", None), ("up to 8 wks", None), ("8 wks left", None)])
def test_a_warranty_in_short_weeks_is_a_yes(text, said):
    assert read("warranty", "bool", text) is said


def test_a_price_per_short_month_fits_only_a_field_for_a_month():
    assert read("price_per_month", "money", "£30 per mth") == {"amount": "30", "currency": "£"}
    assert read("price_per_hour", "money", "200 SEK/tim") == {"amount": "200", "currency": "SEK"}
    assert read("price", "money", "£30 per mth") is None and read("price_per_week", "money", "£30 per mth") is None
