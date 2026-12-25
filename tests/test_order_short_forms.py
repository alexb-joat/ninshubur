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
