# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An amount with words around it: the first amount is the price only where those words can't make it another thing's price or another sum.
The texts are invented."""
from __future__ import annotations

import pytest

from ninshubur.explorer.amounts import amount

READ = [
    # per the one thing a visitor buys
    ("price", "€40 per seat", "40 EUR"), ("price", "£12 per ticket", "12 £"), ("price", "12 € pro Platz", "12 EUR"), ("price", "12 € par place", "12 EUR"),
    ("fee", "£30 per participant", "30 £"), ("fee", "30 € pro Teilnehmer", "30 EUR"), ("price", "12 € por entrada", "12 EUR"),
    ("entry_fee", "£12 per person", "12 £"), ("admission", "£12 pp", "12 £"), ("course_fee", "£40 per head", "40 £"),
    ("rent", "£950 pcm", "950 £"), ("rent", "950 € pro Monat", "950 EUR"),
    # what the sum holds already
    ("price", "£40 including breakfast", "40 £"), ("price", "£40 (incl. all materials)", "40 £"), ("price", "£40 including tea and cake", "40 £"),
    ("price", "40 € inkl. Material", "40 EUR"),
    ("price", "40 € petit déjeuner compris", "40 EUR"), ("price", "40 €, desayuno incluido", "40 EUR"), ("price", "£40, lunch included", "40 £"),
    # how it is paid
    ("price", "£40, payable on arrival", "40 £"), ("price", "£40 cash or card", "40 £"), ("price", "40 € einmalig", "40 EUR"), ("price", "£40 one-off", "40 £"),
    ("price_per_month", "40 € a month, 12 payments", "40 EUR"), ("monthly_fee", "£40 per month for 12 months", "40 £"),
    ("price_per_month", "40 € pro Monat, 12 Raten", "40 EUR"),
    # a second sum in brackets, for something more or for other people
    ("price", "25 € (with lunch: 40 €)", "25 EUR"), ("price", "25 € (mit Mittagessen 40 €)", "25 EUR"), ("price", "£25 (£40 with lunch)", "25 £"),
    ("price", "£12 (members £8)", "12 £"), ("price", "£12 (£8 concessions)", "12 £"), ("price", "12 € (ermäßigt 8 €)", "12 EUR"),
    ("price", "£12 (children: 6)", "12 £"), ("price", "£40 (was £60)", "40 £"), ("price", "12 € (tarif réduit 8 €)", "12 EUR"),
]


@pytest.mark.parametrize("field,text,value", READ)
def test_the_first_amount_is_the_price_where_no_word_makes_it_another_sum(field, text, value):
    got = amount(field, text)
    assert got and f"{got['amount']} {got['currency']}" == value


EMPTY = [
    # a time, a person of a group or a piece of a set: the sum to pay may be another one
    ("price", "£12 per person"), ("price", "£5 each"), ("price", "£45 per night"), ("price", "40 € a month, 12 payments"), ("rent", "£220 per week"),
    ("entry_fee", "£12 per person per day"), ("price_per_night", "£12 per seat"), ("price_per_person", "£12 per ticket"),
    # a sum that grows
    ("price", "£40 plus materials"), ("price", "£40 (plus £5 booking fee)"), ("price", "£40 (with VAT: £48)"), ("price", "£40 (with fees £44)"),
    ("price", "£40, breakfast not included"), ("price", "£40 excluding breakfast"), ("price", "40 €, Frühstück nicht inbegriffen"),
    ("price", "40 € (mit Steuer: 48 €)"), ("price", "40 € (con impuestos: 48 €)"), ("price", "40 € (con tasse: 49 €)"), ("price", "40 zł (z podatkiem: 49 zł)"),
    ("price", "£25 children lunch included"), ("price", "25 € Kinder Frühstück inklusive"), ("price", "£8 concession programme included"),
    ("price", "£40 (with card £41)"), ("price", "£40 including £5 deposit"), ("price", "£40 including discount"), ("price", "£40 incl. member discount"),
    ("price", "£40 (£45 incl. delivery)"),
    ("price", "£40 (£5 booking fee)"), ("price", "£40 + lunch included"), ("price", "£40 no lunch included"),
    # a sum that is no longer the price, or was never one
    ("price", "£60 (now £40)"), ("price", "£60 (sale £40)"), ("price", "£60 (reduced to £40)"), ("price", "£60 (£40 until Friday)"), ("price", "£60 (or £40)"),
    ("price", "£40 deposit including towels"), ("price", "£40 (deposit £10)"),
    # two sums of equal standing
    ("price", "£12, £8 children"), ("price", "£12 adults, £8 children"), ("price", "£12 / £8 concessions"), ("price", "25 €, 40 € with lunch"),
    ("price", "£12 (£8 members, £6 children)"),
    # the first sum is not what the field asks for
    ("member_price", "£12 (members £8)"), ("child_price", "£12 (children £6)"), ("price_with_lunch", "25 € (with lunch: 40 €)"),
    ("max_price", "£25 (with lunch: £40)"), ("price", "£12 (£30 family)"),
    # a guess or a bound, and no currency
    ("price", "from 30 €"), ("price", "from 30 € (with lunch: 40 €)"), ("price", "about £40 including lunch"), ("price", "No charge"),
]


@pytest.mark.parametrize("field,text", EMPTY)
def test_a_word_that_may_make_it_another_sum_leaves_the_price_empty(field, text):
    assert amount(field, text) is None


def test_a_label_that_asks_for_the_second_sum_does_not_get_the_first():
    assert amount("price", "£12 (members £8)", ("Price for members",)) is None
    assert amount("price", "£12 (members £8)", ("Price",))["amount"] == "12"
