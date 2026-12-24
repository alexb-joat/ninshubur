# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``money`` field reads a price with a remark that leaves it what it was, or that says what the field's name says; a remark that changes
what the amount is for leaves the field empty. The texts are invented. What ``money.read`` alone takes is in test_money.py, and stays."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import money
from ninshubur.explorer.reach.orders import read_fields
from ninshubur.orders import parse


def read(field, text, labels=None):
    how = {"types": ["Product"], "map": {"name": "name"}, **({"labels": {field: labels}} if labels else {})}
    order = parse(yaml.safe_dump({
        "id": "amounts", "title": "Amounts", "question": "How much?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, field: {"type": "money"}},
        "where": {"sites": ["amounts.example"], "search": [], "sources": []},
        "how": {"structured": how, "recipes": "off", "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    fields, left = read_fields(order, {"name": "x", field: text})
    value = fields.get(field)
    return value and f"{value['amount']} {value['currency']}", left.get(field, "")


READ = [
    # the currency in words
    ("price", "25 euro", "25 EUR"), ("price", "25 Euros", "25 EUR"), ("price", "25 eur", "25 EUR"), ("price", "25 евро", "25 EUR"),
    ("price", "49,90 Euro", "49.90 EUR"), ("price", "120 złotych", "120 PLN"), ("price", "80 Franken", "80 CHF"), ("price", "25 dollars", "25 $"),
    ("price", "25,- €", "25 EUR"), ("price", "CHF 25.–", "25 CHF"), ("price", "€ 25,-", "25 EUR"),
    # a remark that leaves the amount what it was
    ("price", "£13,650 cash", "13650 £"), ("price", "nur 25 €", "25 EUR"), ("price", "only £40", "40 £"), ("price", "£40 (cash only)", "40 £"),
    ("price", "£5 incl. VAT", "5 £"), ("price", "119,00 € inkl. MwSt.", "119 EUR"), ("price", "60 € TTC", "60 EUR"), ("price", "60 € IVA incluido", "60 EUR"),
    ("price", "120 zł z VAT", "120 PLN"), ("price", "450 € VB", "450 EUR"), ("price", "450 € (VB)", "450 EUR"), ("price", "450 EUR Festpreis", "450 EUR"),
    ("price", "300 € à débattre", "300 EUR"), ("price", "£500, negotiable", "500 £"), ("price", "£45 total", "45 £"), ("price", "Price: £45", "45 £"),
    ("fee", "Fee: £45", "45 £"), ("price", "€25!", "25 EUR"),
    # the remark is what the field asks for
    ("price_per_night", "£45 per night", "45 £"), ("price_per_night", "45 € / Nacht", "45 EUR"), ("price_per_night", "45 € pro Nacht", "45 EUR"),
    ("price_per_night", "45 € la nuit", "45 EUR"), ("price_per_night", "45 € por noche", "45 EUR"), ("nightly_rate", "£45/night", "45 £"),
    ("rent_per_month", "£950 pcm", "950 £"), ("monthly_rent", "950 € monatlich", "950 EUR"), ("price_per_kg", "3,20 €/kg", "3.20 EUR"),
    ("price_per_person", "£12 pp", "12 £"), ("price_per_person", "12 € par personne", "12 EUR"), ("price_per_hour", "£20 an hour", "20 £"),
    ("deposit", "£200 deposit", "200 £"), ("deposit", "Deposit: £200", "200 £"), ("member_price", "£12 members", "12 £"),
    ("price_ex_vat", "£40 ex VAT", "40 £"),
    ("price_from", "from £45", "45 £"), ("min_price", "ab 45 €", "45 EUR"), ("price_from", "£45+", "45 £"), ("min_price", "min. £45", "45 £"),
    ("max_price", "up to £60", "60 £"),
    ("price_min", "£45–£60", "45 £"), ("price_max", "£45–£60", "60 £"), ("price_max", "45 - 60 €", "60 EUR"), ("price_min", "von 45 bis 60 €", "45 EUR"),
    ("price_to", "$45 to $60", "60 $"),
]


@pytest.mark.parametrize("field,text,value", READ)
def test_a_remark_that_leaves_the_amount_what_it_was_is_taken_off(field, text, value):
    assert read(field, text) == (value, "")


def test_the_label_the_order_names_may_stand_before_the_price():
    assert read("price", "Hire fee: £40")[0] is None
    assert read("price", "Hire fee: £40", ["Hire fee"])[0] == "40 £"


def test_a_label_can_say_what_the_price_is_per():
    assert read("price", "£45 per night", ["Price per night"])[0] == "45 £"


EMPTY = [
    # per something
    ("price", "£45 per night"), ("price", "45 € / Nacht"), ("price", "45 € par nuit"), ("price", "£45 pcm"), ("price", "£5 each"), ("price", "3,20 €/kg"),
    ("price", "£12 pp"), ("price", "12 € p. P."), ("price", "45 € за ночь"), ("price", "£20 an hour"), ("price", "20 zł za osobę"),
    ("price_per_night", "£300 per week"), ("price_per_night", "£45 per person per night"), ("price_per_person", "£45 per night"),
    ("price_per_person_per_night", "£45 per person"), ("price_per_night", "£450 total"), ("rent", "£950 monthly"),
    # tax that is not in it
    ("price", "£40 plus VAT"), ("price", "£40 + VAT"), ("price", "£40 ex VAT"), ("price", "40 € zzgl. MwSt."), ("price", "40 € HT"), ("price", "£40 excl. VAT"),
    ("price", "£40 (VAT not included)"), ("price", "40 € senza IVA"), ("price", "40 € netto"), ("price_ex_vat", "£40 incl. VAT"),
    ("price_ex_vat", "£8 VAT"), ("price", "VAT incl. £8"),
    ("net_price", "£40 inc VAT"),
    # not the price
    ("price", "£200 deposit"), ("price", "200 € Kaution"), ("price", "£12 members"), ("price", "£12 (members only)"), ("price", "£8 concessions"),
    ("non_member_price", "£12 members"), ("adult_price", "£6 child"), ("price", "£5 off"), ("price", "£5 postage"), ("price", "was £50"),
    ("price", "£50 sold"), ("price", "£50 reduced"), ("deposit", "£200 rent"), ("price", "save £20"), ("price", "£3 booking fee"),
    # a bound or a guess
    ("price", "from £45"), ("price", "ab 45 €"), ("price", "à partir de 45 €"), ("price", "up to £45"), ("price", "£45+"), ("price", "£45 and up"),
    ("price", "£45–"), ("price", "-£45"),
    ("price", "approx. £45"), ("price", "ca. 45 €"), ("max_price", "from £45"), ("price_from", "up to £45"), ("price", "£45 or more"),
    # a range
    ("price", "£45–£60"), ("price", "45 - 60 €"), ("price", "£45 to £60"), ("price_from_to", "£45–£60"), ("price_min", "£60–£45"),
    ("price_min", "£45–€60"), ("price_max", "£45 – 2026"), ("price_max", "£45 – 60k"),
    # two amounts
    ("price", "£45 (£40 cash)"), ("price", "£45 + £5 postage"), ("price", "£45 / €50"), ("price_min", "£45, £50, £60"),
    # no currency, or one that several countries have
    ("price", "45 cash"), ("price", "nur 45"), ("price", "25 Franc"), ("price", "500 рублей"), ("price", "500 dinara"),
    # two readings
    ("price", "1.250 € VB"), ("price", "1,250 euro"), ("price", "1,649 € inkl. MwSt."), ("price_per_kg", "1,649 €/kg"),
    # no amount
    ("price", "Free"), ("price", "No charge"), ("price", "kostenlos"), ("price", "£45k"), ("price", "£45 million"), ("price", "0161 496 0000 cash"),
    ("price", "£45 call 0161 496 0000"), ("price", "£45 in 2027"), ("price", "£45 swap for a van"),
]


@pytest.mark.parametrize("field,text", EMPTY)
def test_a_remark_that_changes_what_the_amount_is_for_leaves_the_field_empty(field, text):
    value, why = read(field, text)
    assert value is None and why


@pytest.mark.parametrize("text", ["25 euro", "£5 incl. VAT", "450 € VB", "from £45", "25,- €"])
def test_the_strict_reading_stays_as_it_was(text):
    assert money.read(text)[0] is None
