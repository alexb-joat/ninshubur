# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Five shapes a page writes a value in: a warranty's length or "sold as seen" for a yes or no, "Yes, £1 a charge", ``€46,000`` on an
English page, and a movable feast with its year. A wrong value is worse than an empty one, so each shape has more cells that must stay
empty than cells that fill. The pages are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields

BASE = "https://boats.example/list"


def _order(name: str, kind: str, label: str = "", **spec) -> orders.Order:
    d = {"id": "shapes", "title": "Shapes", "question": "What is said?", "state": "draft",
         "fields": {"name": {"type": "str", "required": True}, name: {"type": kind, **spec}},
         "where": {"sites": ["shapes.example"]}, "much": {"pages_per_day": 1, "budget_share": 0.1}}
    if label:
        d["how"] = {"structured": {"types": ["Thing"], "labels": {name: [label]}}}
    return orders.parse(yaml.safe_dump(d, allow_unicode=True))


def read(name, kind, text, label="", **spec):
    return read_fields(_order(name, kind, label, **spec), {name: text})[0].get(name)


# -- a warranty's length is a yes ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, label, text", [
    ("warranty", "", "3 months"), ("warranty", "", "6 months parts & labour"), ("warranty", "", "12 months"),
    ("has_warranty", "", "1 year"), ("warranty", "", "2 years warranty"), ("guarantee", "", "90 days"), ("cover", "Guarantee", "12-month"),
    ("warranty", "", "6 months parts and labor."), ("garantie", "", "24 Monate"), ("garantie", "", "2 ans"), ("garantia", "", "12 meses"),
    ("garanzia", "", "24 mesi"), ("garantie", "", "6 maanden"), ("garanti", "", "2 år"), ("gwarancja", "", "12 miesięcy"),
    ("garancija", "", "24 meseca"), ("under_warranty", "", "3 months"), ("warranty", "Warranty (parts & labour)", "3 months"),
    ("warranty_included", "", "3 months"), ("warranty", "Manufacturer's warranty", "2 years"),
    ("cover", "Гарантия", "12 месяцев"), ("herstellergarantie", "", "5 Jahre")])
def test_a_warranty_s_length_is_yes(name, label, text):
    assert read(name, "bool", text, label) is True


@pytest.mark.parametrize("name, label, text", [
    ("warranty", "", "0 months"), ("warranty", "", "expired"), ("warranty", "", "Remaining of 3 years"), ("warranty", "", "3 months remaining"),
    ("warranty", "", "remainder of 12 months"), ("warranty", "", "up to 12 months"), ("warranty", "", "3-6 months"), ("warranty", "", "12"),
    ("warranty", "", "months"), ("warranty", "", "12 months extra"), ("warranty", "", "12 months, £199"), ("warranty", "", "12 months optional"),
    ("warranty", "", "expired 3 months ago"), ("warranty", "", "3 months ago"), ("warranty", "", "Ask us"), ("warranty", "", "2027"),
    ("parking", "", "3 months"), ("notice_period", "", "3 months"), ("warranty_expired", "", "3 months"), ("no_warranty", "", "3 months"),
    ("warranty_fee", "", "12 months"), ("extended_warranty", "", "12 months"), ("warranty_void_after", "", "12 months"),
    ("garantie", "Dépôt de garantie", "2 mois"), ("guaranteed_interview", "", "3 months"), ("warranty", "Warranty expires in", "3 months"),
    ("lifetime_warranty", "", "12 months"), ("lifetime_warranty", "Warranty", "12 months"), ("out_of_warranty", "", "3 years"),
    ("paid_warranty", "", "12 months"), ("warranty_extension", "", "12 months"), ("transferable_warranty", "", "12 months"),
    ("warranty_registered", "", "12 months"), ("garantie_a_vie", "", "2 ans"), ("anschlussgarantie", "", "12 Monate"),
    ("garantie", "Lebenslange Garantie", "12 Monate")])
def test_an_unclear_length_stays_empty(name, label, text):
    assert read(name, "bool", text, label) is None


def test_none_under_a_warranty_stays_what_it_was():
    assert read("warranty", "bool", "None") is False


# -- sold as seen is a no ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, text", [
    ("warranty", "No - sold as seen"), ("warranty", "No – sold as seen."), ("warranty", "No, sold as seen"), ("guarantee", "No (sold as seen)"),
    ("warranty", "None - sold as seen"), ("garantie", "Nein, gekauft wie gesehen"), ("garantie", "Non - vendu en l'état"),
    ("garantie", "Nee, verkocht in de huidige staat"), ("garanzia", "No, visto e piaciuto"), ("garantia", "No, vendido tal cual"),
    ("gwarancja", "Nie - stan jak widać")])
def test_sold_as_seen_is_no(name, text):
    assert read(name, "bool", text) is False


@pytest.mark.parametrize("name, text", [
    ("warranty", "Sold as seen"), ("warranty", "Yes - sold as seen"), ("warranty", "No - sold as seen, but 3 months on the engine"),
    ("warranty", "No - sold as seen unless agreed"), ("warranty", "Not sold as seen"), ("warranty", "No, not sold as seen"),
    ("warranty", "Some items sold as seen"), ("warranty", "No - sold as described"), ("warranty", "Ask - sold as seen"),
    ("returns_as_is", "No - sold as seen"), ("delivery", "No - sold as seen"), ("warranty_expired", "No - sold as seen"),
    ("no_warranty", "No - sold as seen")])
def test_anything_beside_sold_as_seen_is_not_read_as_no(name, text):
    assert read(name, "bool", text) is not False


# -- "Yes, <price> a <thing>" --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, text", [
    ("charging", "Yes, £1 a charge"), ("charging", "Yes - £1.50 per charge"), ("lockers", "Yes, €2 a day."), ("lockers", "Ja, 2 € pro Tag"),
    ("vestiaire", "Oui, 2 € par jour"), ("parking", "Yes, $5 per visit"), ("parking", "Tak, 5 zł za godzinę"), ("dogs_allowed", "Yes, £3 a dog")])
def test_yes_with_a_price_for_a_thing_is_yes(name, text):
    assert read(name, "bool", text) is True


@pytest.mark.parametrize("name, label, text", [
    ("free_parking", "", "Yes, £1 a day"), ("parking", "Free parking", "Yes, £1 a day"), ("breakfast_included", "", "Yes, £8 a head"),
    ("charging", "Included", "Yes, £1 a charge"), ("parking", "No extra cost", "Yes, £1 a day"), ("parking", "Parking without charge", "Yes, £1 a day"),
    ("parking_kostenlos", "", "Ja, 2 € pro Tag"), ("parking_gratuit", "", "Oui, 2 € par jour"), ("fee_free", "", "Yes, £5 a visit"),
    ("complimentary_towels", "", "Yes, £2 a towel"), ("parking", "", "Yes, £1"), ("parking", "", "Yes, £1 a day, members only"),
    ("parking", "", "Yes, £1 a day or free after 6"), ("parking", "", "Yes, £1 extra"), ("parking", "", "Yes, from £1 a day"),
    ("parking", "", "Yes, £1 a discount"), ("parking", "", "Yes, 1 a day"), ("parking", "", "£1 a day"), ("parking", "", "No, £1 a day"),
    ("parking", "", "Yes, £1-£3 a day"), ("parking", "", "Yes, £1 a day?"), ("breakfast", "W cenie", "Tak, 5 zł za dzień"),
    ("breakfast", "U ceni", "Da, 1 € za dan"), ("breakfast", "Uračunato u cenu", "Da, 1 € za dan"), ("breakfast", "In omaggio", "Sì, 1 € al giorno"),
    ("breakfast", "Offert", "Oui, 1 € par jour"), ("breakfast", "Im Preis", "Ja, 1 € pro Tag"), ("breakfast", "В цене", "Да, 1 € за день"),
    ("in_the_price", "", "Yes, £1 a charge"), ("fee_waived", "", "Yes, £1 a charge")])
def test_a_price_that_may_change_the_answer_stays_empty(name, label, text):
    assert read(name, "bool", text, label) is not True


# -- €46,000 on an English page ----------------------------------------------------------------------------------------------------
def money(cell, around="", lang="en", field="price"):
    o = orders.parse(yaml.safe_dump({
        "id": "boats", "title": "Boats", "question": "What does it cost?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url"}, field: {"type": "money"}},
        "where": {"sites": ["boats.example"]},
        "how": {"recipes": "off", "person_fields": "off",
                "structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}, "labels": {field: ["Cost"]}}},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False))
    table = f'<table><tr><th>Name</th><th>Cost</th></tr><tr><td><a href="/1">Tern</a></td><td>{cell}</td></tr></table>'
    page = f'<html{f" lang={lang}" if lang else ""}><head></head><body><h1>Tern</h1>{table}<p>{around}</p></body></html>'
    [rec] = extract.extract(page.encode(), BASE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    return read_fields(o, rec)[0].get(field)


@pytest.mark.parametrize("cell, amount, lang, around", [
    ("€46,000", "46000", "en", ""), ("€ 46,000", "46000", "en-GB", ""), ("46,000 €", "46000", "en-IE", ""), ("€4,500", "4500", "en-US", ""),
    ("€46,000", "46000", "en", "Mooring €1,250,000. Length 12.5 m"), ("€46,000 ono", "46000", "en", "")])
def test_a_comma_in_a_euro_price_of_an_english_page_is_thousands(cell, amount, lang, around):
    assert money(cell, around, lang) == {"amount": amount, "currency": "EUR"}


@pytest.mark.parametrize("cell, around, lang", [
    ("€46,000", "", ""), ("€46,000", "", "de"), ("€46,000", "", "fr-IE"), ("€46,000", "", "en-ZA"),
    ("€46,000", "Delivery 12,50 €", "en"), ("€46,000", "Delivery €12,50", "en"), ("€46,000", "Length 12,5 m", "en"),
    ("€46,000", "Delivery €12,-", "en"), ("€46,000", "Berth €1.250.000", "en"), ("€46,000", "Berth €12.500", "en"),
    ("€46,000", "Fuel per litre", "en"), ("€1,649", "", "en"), ("$46,000", "", "en"), ("46,000", "", "en"),
    ("46,000 kr", "", "en"), ("€46,000/t", "", "en")])
def test_a_comma_that_may_be_a_decimal_one_stays_empty(cell, around, lang):
    assert money(cell, around, lang) is None


def test_a_price_per_small_unit_stays_empty():
    assert money("€46,000", field="price_per_kg") is None
    assert money("€4,125", field="price_per_kilogram") is None


# -- a movable feast with its year ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, text, day", [
    ("opens", "Good Friday 2027", "2027-03-26"), ("opens", "Easter Monday 2027", "2027-03-29"), ("opens", "Whit Monday 2027", "2027-05-17"),
    ("date", "Easter Sunday 2026", "2026-04-05"), ("opens", "from Good Friday 2027", "2027-03-26"), ("closes", "until Easter Monday, 2025", "2025-04-21"),
    ("date", "Karfreitag 2027", "2027-03-26"), ("date", "Ostermontag 2027", "2027-03-29"), ("date", "Pfingstmontag 2027", "2027-05-17"),
    ("date", "Lundi de Pâques 2027", "2027-03-29"), ("date", "Viernes Santo 2027", "2027-03-26"), ("date", "Goede Vrijdag 2027", "2027-03-26")])
def test_a_movable_feast_with_its_year_is_a_day(name, text, day):
    assert read(name, "date", text) == day


@pytest.mark.parametrize("name, text", [
    ("opens", "Good Friday"), ("opens", "Easter Monday"), ("opens", "Easter 2027"), ("opens", "Orthodox Good Friday 2027"),
    ("opens", "Good Friday 2027 to 3 April"), ("opens", "the week after Easter Monday 2027"), ("opens", "Thursday before Good Friday 2027"),
    ("opens", "Easter Monday 2027 (tbc)"), ("opens", "Good Friday to Easter Monday 2027"), ("opens", "2027 Good Friday or later"),
    ("opens", "Black Friday 2027"), ("opens", "Good Friday 27"), ("opens", "Good Friday 2027 and 2028"), ("closes", "from Good Friday 2027")])
def test_a_feast_that_names_no_one_day_stays_empty(name, text):
    assert read(name, "date", text) is None
