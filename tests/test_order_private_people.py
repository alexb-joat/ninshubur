# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an order never reads of private people: a day of birth, the town of a person's home, a name where a town or a role is asked, and a list
whose rows are people. All names are invented."""
from __future__ import annotations

import json

import pytest
import yaml

from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields
from ninshubur.explorer.shown import for_a_person, matches, refused
from ninshubur.orders import OrderError, parse

PAGE = "https://walks.example/list"
WALK = {"@type": "Event", "name": "Night walk", "url": PAGE}


def order(fields, types=("Event",), mapped=None, **structured):
    asked = {"types": list(types), "map": {"name": "name", "url": "url", **(mapped or {})}, **structured}
    how = {"structured": asked, "recipes": "off", "person_fields": "off"}
    fields = {"name": {"type": "str"}, "url": {"type": "url"}, **{n: dict(f) for n, f in fields.items()}}
    return parse(yaml.safe_dump({
        "id": "walks", "title": "Walks", "question": "Which?", "fields": fields,
        "where": {"sites": ["walks.example"], "search": [], "sources": []}, "how": how, "much": {"pages_per_day": 5, "budget_share": 0.1}},
        sort_keys=False, allow_unicode=True))


def read(o, body="", thing=None, lang="en"):
    ld = f'<script type="application/ld+json">{json.dumps(thing)}</script>' if thing else ""
    page = f'<html lang="{lang}"><body>{ld}{body}</body></html>'
    out = extract.extract(page.encode(), PAGE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    return [{k: v for k, v in read_fields(o, rec)[0].items() if k != "url"} for rec in out]


# --- days of birth ------------------------------------------------------------------------------------------------------------------
BIRTH = ["Born", "Date of birth", "Birth date", "Birthdate", "D.O.B.", "DOB", "Place of birth", "Birthday", "Geboren", "Geboren am", "Geburtsdatum",
         "Geburtstag", "geb. am", "Geboortedatum", "Né le", "Née le", "Date de naissance", "Nacido", "Nacida el", "Fecha de nacimiento", "Nato il",
         "Data di nascita", "Data urodzenia", "Urodzony", "Rođen", "Datum rođenja", "Рођен", "Датум рођења", "Родился", "Родилась", "Дата рождения",
         "Född", "Födelsedatum", "Født", "Fødselsdato",
         "Geb.-Datum", "Geb.datum", "Geb. Datum", "B'day", "B’day", "Д.р.", "Д. р.", "Syntymäaika"]
NOT_BIRTH = ["NATO stock number", "Birthing pool", "Date", "Day", "Datum", "Starts",
             "Newborn sizes", "Natal chart", "Gebäude", "Gebiet", "Gebühr", "Gebot", "D-Day", "Др", "Nation", "Finish"]


@pytest.mark.parametrize("label", BIRTH)
def test_a_label_for_a_day_of_birth_is_refused_and_fills_nothing(label):
    with pytest.raises(OrderError, match="birth"):
        order({"day": {"type": "date"}}, labels={"day": [label]})
    assert refused(label) and not matches("day", label) and not matches(label.casefold().replace(" ", "_"), label)


@pytest.mark.parametrize("label", NOT_BIRTH)
def test_a_label_that_only_looks_like_one_is_not(label):
    assert not refused(label)


@pytest.mark.parametrize("field", ["born", "date_of_birth", "geboren", "geburtsdatum", "birth_date"])
def test_a_field_for_a_day_of_birth_is_refused_and_gets_nothing(field):
    for block in ({"labels": {field: ["Day"]}}, {"mapped": {field: "startDate"}}):
        with pytest.raises(OrderError, match="birth"):
            order({field: {"type": "date"}}, **block)
    page = f"<h1>Night walk</h1><dl><dt>{field.replace('_', ' ')}</dt><dd>07.03.1984</dd></dl>"
    assert read(order({field: {"type": "date"}}), page, WALK, "de") == [{"name": "Night walk"}]


def test_a_path_to_a_day_of_birth_is_refused():
    with pytest.raises(OrderError, match="birth"):
        order({"day": {"type": "date"}}, mapped={"day": "about.birthDate"})
    assert for_a_person("birthDate")


# --- the town of a home -------------------------------------------------------------------------------------------------------------
def at(town="Lipa", **more):
    return {"@type": "Place", "address": {"@type": "PostalAddress", "addressLocality": town, "streetAddress": "5 Mill Lane"}, **more}


def town(thing):
    [rec] = read(order({"town": {"type": "str"}}), "", thing)
    assert "Mill Lane" not in json.dumps(rec)
    return rec.get("town")


ANA = {"@type": "Person", "name": "Ana Novak"}


@pytest.mark.parametrize("more", [
    {}, {"organizer": {"@type": "Organization", "name": "Ana Novak Walks"}}, {"organizer": "The Fen walking club"},
    {"performer": {"@type": "MusicGroup", "name": "Tern"}},
])
def test_a_thing_s_own_town_is_read(more):
    assert town({**WALK, "location": at(), **more}) == "Lipa"


@pytest.mark.parametrize("more", [
    {"organizer": ANA}, {"performer": ANA}, {"seller": ANA}, {"hiringOrganization": ANA}, {"employer": [ANA]}, {"offers": {"@type": "Offer", "seller": ANA}},
    {"offers": [{"@type": "Offer"}, {"@type": "Offer", "offeredBy": ANA}]}, {"organizer": "Ana Novak"}, {"organizer": {"@id": "#ana"}},
    {"organizer": {"@type": "Organization", "name": "Family Novak"}}, {"organizer": {"@type": "Organization", "name": "The Novak household"}},
    {"organizer": "Jan de Vries"}, {"organizer": {"name": "Ana Novak"}}, {"organizer": {"name": "Jan de Vries"}},
    {"author": ANA}, {"host": ANA},
])
def test_no_town_when_a_private_person_is_behind_the_thing(more):
    assert town({**WALK, "location": at(), **more}) is None


@pytest.mark.parametrize("place", ["At Ana Novak's home", "Ana Novak’s house", "Ana Novak", "Chez Ana", "bei Familie Novak", "c/o Novak", "Private home",
                                   "Novak residence"])
def test_no_town_when_the_place_is_named_after_a_person(place):
    assert town({**WALK, "location": at(name=place)}) is None


@pytest.mark.parametrize("name", ["Village hall", "Great Barn", "St Mary's Church", "The Fen Museum"])
def test_a_place_with_a_name_of_its_own_keeps_its_town(name):
    assert town({**WALK, "location": at(name=name)}) == "Lipa"


@pytest.mark.parametrize("said", ["Ana Novak", "Анна Соколова", "Chez Mme Lefèvre", "Mill Lane", "5 Mill Lane", "Elm Street", "Lindenstraße", "Rue des Lilas",
                                  "ул. Лесная", "Ana's house"])
def test_a_person_s_name_or_a_street_is_no_town(said):
    assert town({**WALK, "location": at(said)}) is None


@pytest.mark.parametrize("said", ["Lipa", "Old Marsh", "Frankfurt am Main", "New York", "Нови парк", "Stoke-on-Trent"])
def test_a_town_s_name_is_kept(said):
    assert town({**WALK, "location": at(said)}) == said


# --- labels -------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("label", ["To", "On", "In", "By"])
def test_a_small_word_alone_is_no_label(label):
    with pytest.raises(OrderError, match="no word that tells it"):
        order({"goal": {"type": "str"}}, labels={"goal": [label]})


LEADS = ["Led by", "Guide", "Run by", "Kursleitung", "Docente", "Opened by", "Signed", "Signed by", "Geleitet von", "Animé par", "Dirigida por", "Condotto da",
         "Prowadzący", "Predavač", "Преподаватель", "Vodič", "Гид", "Begeleider", "Leitung", "Kursledare"]


@pytest.mark.parametrize("label", LEADS)
def test_a_label_for_who_leads_a_thing_is_for_a_person(label):
    assert for_a_person(label.replace(" ", "_")) and refused(label)


@pytest.mark.parametrize("label", ["Guide price", "Guide dogs", "Size guide", "Run", "Opened", "Signed copies", "Lead time", "Führung"])
def test_a_label_near_one_of_these_is_not(label):
    assert not for_a_person(label.replace(" ", "_")) and not refused(label)


@pytest.mark.parametrize("field, label", [("guide", "Guide"), ("led_by", "Led by"), ("signed", "Signed"), ("docente", "Docente")])
def test_a_field_for_who_leads_a_thing_gets_no_name(field, label):
    page = f"<h1>Night walk</h1><dl><dt>{label}</dt><dd>Ana Novak</dd></dl>"
    assert read(order({field: {"type": "str"}}), page, WALK) == [{"name": "Night walk"}]
    assert read(order({field: {"type": "str"}}, mapped={field: "organizer.name"}), "", {**WALK, "organizer": {"@type": "Thing", "name": "Ana Novak"}}) == [
        {"name": "Night walk"}]


# --- lists of people ----------------------------------------------------------------------------------------------------------------
PEOPLE = [("Anna Kowalski", "Lipa"), ("Tom Reed", "Elsbeck")]


def table(label, value, rows, close):
    td, th, tr = ("</td>", "</th>", "</tr>") if close else ("", "", "")
    return f"<table><tr><th>Name{th}<th>{label}{th}<th>Town{th}{tr}" + "".join(
        f"<tr><td>{n}{td}<td>{value}{td}<td>{t}{td}{tr}" for n, t in rows) + "</table>"


def cards(label, value, rows, close):
    li = "</li>" if close else ""
    return "".join(f"<div><h2>{n}</h2><ul><li>{label}: {value}{li}<li>Town: {t}{li}</ul></div>" for n, t in rows)


@pytest.mark.parametrize("close", [True, False])
@pytest.mark.parametrize("shape", [table, cards])
@pytest.mark.parametrize("label, value", [("Born", "1984"), ("Geboren", "1984"), ("Occupation", "baker"), ("Captain", "Uwe Brandt"), ("Kapitän", "Uwe Brandt"),
                                          ("Coach", "Tom Reed"), ("Age", "9"), ("Имя", "Анна"), ("Beruf", "Bäcker")])
def test_a_list_of_people_gives_no_rows(label, value, shape, close):
    assert read(order({"town": {"type": "str"}}), shape(label, value, PEOPLE, close)) == []


@pytest.mark.parametrize("close", [True, False])
@pytest.mark.parametrize("shape", [table, cards])
def test_a_list_of_things_with_such_a_label_keeps_its_rows(shape, close):
    things = [("Tern", "Lipa"), ("Grey Heron", "Elsbeck")]
    assert read(order({"town": {"type": "str"}}), shape("Captain", "nobody yet", things, close)) == [{"name": n, "town": t} for n, t in things]
