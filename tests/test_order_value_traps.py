# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Cells that look readable and are not, each of which must leave its field empty, and the near ones that are read. Pages and texts are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields

BASE = "https://things.example/list"


def read(field, kind, cell, lang="", around="", **beside):
    """What a table row gives ``field`` on a page in ``lang`` with ``around`` in its text; ``beside`` are its other cells."""
    labels = {field: ["Info"], **{n: [f"Col {n}"] for n in beside}}
    told = {"types": ["Thing"], "map": {"name": "name", "url": "url"}, "labels": labels}
    how = {"recipes": "off", "person_fields": "off", "structured": told}
    o = orders.parse(yaml.safe_dump({
        "id": "things", "title": "Things", "question": "Which things?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url"}, field: {"type": kind}, **{n: {"type": "str"} for n in beside}},
        "where": {"sites": ["things.example"]}, "how": how,
        "much": {"pages_per_day": 5, "budget_share": 0.1}},
        sort_keys=False))
    heads, cells = "".join(f"<th>{ls[0]}</th>" for ls in labels.values()), "".join(f"<td>{c}</td>" for c in (cell, *beside.values()))
    page = (f'<html{f" lang={lang}" if lang else ""}><body><h1>Things</h1><table><tr><th>Name</th>{heads}</tr>'
            f'<tr><td><a href="/1">Horn</a></td>{cells}</tr></table><p>{around}</p></body></html>')
    [rec] = extract.extract(page.encode(), BASE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    assert all(rec.get(n) == v for n, v in beside.items())
    got = read_fields(o, rec)[0].get(field)
    return f"{got['amount']} {got['currency']}" if isinstance(got, dict) else got


# Written before the repair they test.
MONEY = ["£40 (with service £46)", "£40 (with insurance £52)", "40 € (con IVA: 48 €)", "40 € (avec taxes : 48 €)", "£30 senior lunch included",
         "30 € Gruppe Getränke inklusive", "£30 trial materials included", "£30 per ticket (with parking £38)", "£30 including cancellation",
         "30 € inkl. Frühstück für Kinder", "£30 including lunch for members"]
NUMBERS = [("guest_rooms", "12 guests"), ("crew_cabins", "8 crew"), ("team_size", "5 teams"), ("shower_rooms", "5 showers"), ("floor_area", "3 floors"),
           ("boat_length", "2 boats"), ("room_size", "3 rooms"), ("cabin_beds", "Cabin: 3"),
           ("net_weight_kg", "85 kg gross"), ("weight_kg", "85 kg gross"), ("gross_weight_kg", "85 kg net"), ("weight_kg", "85 kg net, 92 kg gross"),
           ("weight_kg", "85 kg net of packaging"),
           ("bedrooms", "4 bedrooms (one more planned)"), ("berths", "6 berths (two unusable)"), ("bedrooms", "4 bedrooms (five with the attic)"),
           ("bedrooms", "4 bedrooms (one for staff)"), ("bedrooms", "4 bedrooms (none on the ground floor yet)"), ("year_built", "1998 in Betrieb")]
MARKS = [("weight_kg", "float", "1.750 kg", "de", "Breite 12,5 cm"), ("volume_l", "float", "1.500 l", "de", "Flasche 0,5 l"),
         ("weight_g", "float", "1.250 g", "it", "Lunghezza 12,5 cm"), ("volume_ml", "int", "1.250 ml", "de", "Höhe 12,5 cm"),
         ("length_m", "float", "2.135 m", "it", ""), ("length_m", "float", "2.135 m", "de", "Preis: 4,50 €"),
         ("distance_km", "int", "2,350 km", "da", ""), ("height_m", "int", "2,350 m", "", "The path is 12,5 km long."),
         ("distance_miles", "int", "2,350 miles", "pl", "Bilet 4,50 zł")]
DAYS = [("12. März 2027 in Kürze", {}), ("12. März 2027 in Arbeit", {}), ("12 mars 2027 à Définir", {}), ("12 mars 2027 en Attente", {}),
        ("12 marzo 2027 in Forse", {}), ("12. August 2027 in Aussicht", {}),
        ("12. März 2027, Entfällt", {"town": "Kassel"}), ("12. März 2027, Entfällt", {"town": "Kassel", "status": "Entfällt"}),
        ("12. März 2027, Entfällt", {"venue": "Entfällt"}), ("12 March 2027 (Interviews)", {"town": "Leeds"}),
        ("12 March 2027, Leeds cancelled", {"town": "Leeds"}),
        ("12 March 2027, Leeds", {"town": "York"}), ("12 March 2027, not Leeds", {"town": "Leeds"})]


@pytest.mark.parametrize("text", MONEY)
def test_a_price_with_words_not_known_to_be_harmless(text):
    assert read("price", "money", text) is None


@pytest.mark.parametrize("field,text", NUMBERS)
def test_a_number_that_is_another_thing_s_or_not_settled(field, text):
    assert read(field, "int", text) is None


@pytest.mark.parametrize("field,kind,text,lang,around", MARKS)
def test_a_mark_the_page_does_not_settle(field, kind, text, lang, around):
    assert read(field, kind, text, lang, around) is None


@pytest.mark.parametrize("text,beside", DAYS)
def test_a_day_with_a_word_that_only_looks_like_a_place(text, beside):
    assert read("date", "date", text, **beside) is None


@pytest.mark.parametrize("text,beside", [
    ("12 March 2027, Leeds", {"town": "Leeds"}), ("12. März 2027 in Kassel", {"town": "Kassel"}), ("12 March 2027, Suspended", {"venue": "Suspended"}),
    ("12 maart 2027, Vervalt", {"locatie": "Vervalt"}), ("12. mart 2027 (Otkazan)", {"mesto": "Otkazan"})])
def test_a_day_with_a_word_the_place_cell_has_too(text, beside):
    """A cancelled row may say so in both cells, and nothing tells that word from a town."""
    assert read("date", "date", text, **beside) is None


def test_a_year_with_a_place():
    assert read("year_built", "int", "1998 in Kiel", town="Kiel") is None


@pytest.mark.parametrize("field,kind,text,lang,around", [
    ("max_weight_kg", "int", "1,250–1,500 kg", "de", "Weg 12,5 km"), ("min_volume_l", "int", "1,250 - 2,500 l", "fr", ""),
    ("max_height_m", "int", "1,200–1,500 m", "", "Preis 4,50 €"), ("max_height_m", "int", "800–1,500 m", "de", ""),
    ("max_height_m", "float", "1.200–1.500 m", "de", "Weg 12,5 km"), ("volume_m3", "float", "1.250 m³", "de", "Weg 12,5 km"),
    ("volume_m3", "float", "1.250 m3", "de", "Weg 12,5 km"), ("volume_m3", "int", "1,250 m³", "de", ""),
    ("area_m2", "float", "1.250 m²", "de", "Weg 12,5 km"),
    ("area_ha", "float", "1.250 ha", "de", "Weg 12,5 km"), ("volume_m3", "float", "1.250 cbm", "de", "Weg 12,5 km")])
def test_spans_areas_and_volumes_on_a_page_with_decimal_commas(field, kind, text, lang, around):
    assert read(field, kind, text, lang, around) is None


def test_a_span_on_an_english_page_keeps_its_thousands():
    assert read("max_weight_kg", "int", "1,250–1,500 kg", "en-GB") == 1500


@pytest.mark.parametrize("field,text", [
    ("students_in_class", "3 classes"), ("seats_at_table", "4 tables"), ("camere_hotel", "2 hotel"), ("berths_in_cabins", "3 cabins"),
    ("camp_count", "12 Camper"),
    ("places_tentes", "12 tentes"), ("tables_for_people", "6 people"), ("nombre_de_places_par_table", "4 tables"), ("camp_count", "12 campen")])
def test_a_number_of_a_word_that_is_not_the_field_s_noun(field, text):
    assert read(field, "int", text) is None


# The near ones that are read.
@pytest.mark.parametrize("field,text,want", [
    ("guest_rooms", "12 rooms", 12), ("guest_rooms", "12 guest rooms", 12), ("max_guests", "max. 12 guests", 12), ("guests_max", "12 guests", 12),
    ("berth_count", "6 berths", 6), ("class_size", "Class size: 12", 12), ("rooms_total", "5 rooms in total", 5),
    ("students_in_class", "24 students", 24), ("number_of_rooms", "5 rooms", 5), ("camp_count", "3 camps", 3), ("camere_hotel", "12", 12)])
def test_a_number_with_the_noun_its_field_counts(field, text, want):
    assert read(field, "int", text) == want


@pytest.mark.parametrize("field,text,want", [
    ("weight_kg", "85 kg net", 85), ("weight_kg", "85 kg netto", 85), ("net_weight_kg", "85 kg (net)", 85), ("gross_weight_kg", "92 kg gross", 92),
    ("gewicht_kg", "92 kg brutto", None), ("load_kg", "85 kg net", None), ("total_weight_kg", "85 kg net", None), ("weight_kg", "85 kg, net price", None),
    ("weight_kg", "85 kg net net", None), ("height_cm", "85 cm net", None)])
def test_a_weight_that_says_net_or_gross(field, text, want):
    assert read(field, "int", text) == want


@pytest.mark.parametrize("text,want", [
    ("4 bedrooms (one on the ground floor)", 4), ("4 bedrooms (two en suite)", 4), ("4 Schlafzimmer (eins im Erdgeschoss)", 4),
    ("4 bedrooms (four en suite)", None), ("4 bedrooms (one on the ground floor soon)", None), ("4 bedrooms (one not on the ground floor)", None),
    ("4 bedrooms (one)", None), ("4 bedrooms (plus one on the top floor)", None), ("4 bedrooms (another on the top floor)", None),
    ("4 beds (one double)", None), ("4 (2 en suite)", None), ("4 bedrooms (one on the first floor) sold", None)])
def test_a_bracket_about_some_of_the_rooms(text, want):
    field = "schlafzimmer" if "Schlaf" in text else "bedrooms"
    assert read(field, "int", text) == want


def test_a_time_in_minutes_and_seconds_and_a_polish_ticket():
    assert read("duration_min", "float", "3 min 30 s") == 3.5
    assert read("duration_min", "float", "3 min 75 s") is None
    assert read("price", "money", "80 zł za bilet") == "80 PLN"
