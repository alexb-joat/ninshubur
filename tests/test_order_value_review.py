# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Remarks beside a day or a number that make it another thing's, or no longer true: each leaves the field empty. The texts are invented."""
from __future__ import annotations

import pytest

from ninshubur.explorer import days, values

MOVED = """
fällt aus|entfällt|Entfällt|ausgefallen|(ruht)|suspendido|sospeso|(SOSPESO)|suspendu|supprimé|vervalt|przesunięty|przeniesiony|pomereno|померено|deferred
delayed|suspended|withdrawn|unconfirmed|called off|on hold|under review|in Prüfung|в стадии согласования|sin confirmar
da confermare|niet bevestigd|ikke bekreftet
Zawieszone|приостановлено|skjuts upp|flyttes
""".strip().replace("\n", "|").split("|")


@pytest.mark.parametrize("remark", MOVED)
@pytest.mark.parametrize("field", ["date", "deadline"])
def test_a_day_with_a_remark_it_does_not_know_is_no_sure_day(field, remark):
    assert days.day(field, f"12 March 2027 {remark}")[0] is None
    assert days.day(field, f"12 March 2027, {remark}")[0] is None


@pytest.mark.parametrize("remark", ["(results announced)", "(early bird)", "– interviews", "(shortlist)", "Ergebnisse", "(second round)"])
def test_a_deadline_is_not_the_day_of_something_else(remark):
    assert days.day("deadline", f"12 March 2027 {remark}")[0] is None


@pytest.mark.parametrize("field,text", [
    ("cabins", "6 berths"), ("bedrooms", "1 bath"), ("places", "12 places left"), ("stock", "12 expected"), ("duration_min", "30 min break"),
    ("engine_hours", "500 h since overhaul"), ("places", "12 places remaining"), ("plaetze", "12 Plätze frei"), ("seats", "4 seats reserved"),
    ("berths", "6 cabines"), ("cabins", "2 bagni"), ("length_cm", "640 cm wide"), ("width_cm", "210 cm high"), ("weight_kg", "85 kg payload"),
    ("rooms", "3 floors"), ("pages", "12 plates"), ("length_cm", "640 cm (Mast)"), ("seats", "4, folding"),
    # the label of one thing, not how many there are
    ("module_count", "Module 7"), ("room_count", "Room 12"), ("lots", "Lot 4"), ("zimmer", "Zimmer 3"), ("level_count", "Level 2")])
def test_the_number_of_another_thing_fills_nothing(field, text):
    for kind in ("int", "float"):
        assert values.number(kind, field, text)[0] is None


@pytest.mark.parametrize("remark", ["refit", "restored", "(refitted)", "rebuilt", "renoviert", "rénové", "reformado", "ristrutturato", "gerenoveerd", "ombyggd",
                                    "odnowiony", "после ремонта", "registered", "umgebaut"])
def test_the_year_of_a_refit_is_not_the_year_built(remark):
    assert values.number("int", "year_built", f"2015 {remark}")[0] is None


@pytest.mark.parametrize("text", ["Yes, closed", "Ja, defekt", "Yes (broken)", "Oui, hors service"])
def test_a_yes_that_is_of_no_use_is_no_yes(text):
    assert values.answer(text)[0] is None
