# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``bool`` field reads a leading yes or no in the languages the labels are checked in, and nothing beyond that. The texts are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur.explorer.reach.orders import read_fields
from ninshubur.orders import parse


def read(text):
    order = parse(yaml.safe_dump({
        "id": "answers", "title": "Answers", "question": "Is there parking?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "parking": {"type": "bool"}},
        "where": {"sites": ["answers.example"], "search": [], "sources": []},
        "how": {"structured": {"types": ["Place"], "map": {"name": "name"}}, "recipes": "off", "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    fields, left = read_fields(order, {"name": "x", "parking": text})
    return fields.get("parking"), left.get("parking", "")


YES = ["Yes", "yes", "YES", "Yes.", "Yes!", "Ja", "Oui", "Sí", "Sì", "Tak", "Da", "Да", "Yes, on the ground floor", "Yes (level access)",
    "Yes – behind the house",
       "Ja, im Hof", "Oui, derrière la maison", "Sí, en el patio", "Tak, na podwórku", "Да, во дворе", "Ja, i gården",
    "Yes, 2 spaces", "available"]   # a count of places, and a word of meaning that fits a thing (tests/yes_no_cells.py)
NO = ["No", "no", "NO", "No.", "Nein", "Non", "Nee", "Nej", "Nei", "Nie", "Ne", "Нет", "No, sorry", "No (street parking nearby)", "Nein, leider",
    "Нет, к сожалению", "None"]
EMPTY = [
    # a word that goes on is no answer
    "No charge", "No smoking", "No-smoking", "No problem", "No parking fee", "Non-smoking", "Non fumeur", "No entry", "No. 12", "No 4", "Yes please",
    "Yesterday",
    "Not yet", "Nothing", "Nord", "Jazz", "Dachboden", "Ne pas utiliser", "Nie wieder", "Da Marco", "Notes",
    # both, or neither
    "Yes/No", "yes / no", "Yes or no", "Yes, no", "No, yes", "yes?", "No?", "?", "n/a", "Y", "N", "maybe", "unknown", "☑ Parking", "x", "1", "0", "",
    # a condition, or a remark that takes it back
    "Yes, but only on weekdays", "Yes, on request", "Yes (by arrangement)", "Yes, if booked", "Yes, for a fee", "Yes – limited", "Yes, small dogs",
    "Yes, in summer",
    "Yes, not included", "Yes, £5", "No, but there is a car park", "No, only on request", "No, not yet", "No longer", "No, except guide dogs",
    "Yes (planned)", "Yes, until 2026", "Yes*", "Ja, aber nur im Sommer", "Ja, auf Anfrage", "Ja, gegen Gebühr", "Oui, sur demande", "Oui, mais payant",
    "Sí, bajo petición", "Sì, su richiesta", "Ja, op aanvraag", "Ja, mot avgift", "Tak, na życzenie", "Tak, ale tylko latem", "Da, uz doplatu",
    "Да, по запросу",
    "Да, но платно", "Нет, но рядом есть",
    # said later in the text
    "Parking: yes", "We say yes", "Smoking no",
]


@pytest.mark.parametrize("text", YES)
def test_a_leading_yes_is_true(text):
    assert read(text) == (True, "")


@pytest.mark.parametrize("text", NO)
def test_a_leading_no_is_false(text):
    assert read(text) == (False, "")


@pytest.mark.parametrize("text", EMPTY)
def test_any_other_text_leaves_the_field_empty(text):
    value, why = read(text)
    assert value is None and why.startswith("not a plain bool")


def test_the_reason_says_that_there_is_a_condition():
    assert read("Yes, on request")[1].endswith("(a yes or no with a condition, or with more than it says)")
    assert read("No charge")[1] == "not a plain bool"
