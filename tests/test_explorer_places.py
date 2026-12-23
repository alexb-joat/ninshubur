# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Where a page's event or job is (22 Dec 2026): 20-odd conferences held in a venue stood as "online", because a hybrid event
lists its virtual location first and only the first entry was read; and a venue's name came without its city."""
from __future__ import annotations

import pytest

from ninshubur.explorer.caps import RECORD_CAPS
from ninshubur.explorer.extract import records

VIRTUAL = {"@type": "VirtualLocation", "url": "https://conf.example/watch"}
HYATT = {"@type": "Place", "name": "Hyatt Regency La Jolla", "address": {
    "@type": "PostalAddress", "streetAddress": "3777 La Jolla Village Dr", "addressLocality": "San Diego", "addressRegion": "CA",
    "postalCode": "92122", "addressCountry": "United States"}}


def place(location) -> str:
    page = {"@type": "Event", "name": "Conf", "startDate": "2027-05-24", "location": location}
    return records([page], "https://conf.example/")[0]["place"]


@pytest.mark.parametrize("location", [[VIRTUAL, HYATT], [HYATT, VIRTUAL], [VIRTUAL, VIRTUAL, HYATT], HYATT])
def test_a_hybrid_event_is_where_its_venue_is(location):
    assert place(location) == "Hyatt Regency La Jolla, San Diego, United States"


@pytest.mark.parametrize("location", [VIRTUAL, [VIRTUAL], [VIRTUAL, {"@type": "Place"}], [VIRTUAL, ""]])
def test_an_event_with_no_venue_is_online(location):
    assert place(location) == "online"


@pytest.mark.parametrize(("name", "city", "country", "want"), [
    ("Smart Village München", "München", "Germany", "Smart Village München, Germany"),       # the name says the city already
    ("Amsterdam & Online", "Amsterdam", "Netherlands", "Amsterdam & Online, Netherlands"),
    ("Tour & Taxis", "Brussels", None, "Tour & Taxis, Brussels"),
    ("Tour & Taxis", None, {"@type": "Country", "name": "Belgium"}, "Tour & Taxis, Belgium"),
    ("", "Lisbon", "Portugal", "Lisbon, Portugal"),
    ("Campus Hall", "Austin", "US", "Campus Hall, Austin, US"),                                # "us" inside a word is no country
    ("Lisbon, Portugal", "Lisbon", "Portugal", "Lisbon, Portugal"),
])
def test_a_venue_comes_with_the_city_and_country_its_name_leaves_out(name, city, country, want):
    assert place({"@type": "Place", "name": name, "address": {"addressLocality": city, "addressCountry": country}}) == want


def test_the_street_never_comes_along():
    assert "3777" not in place(HYATT)
    assert place({"@type": "Place", "name": "Hall 4", "address": "12 Home Street, Leeds"}) == "Hall 4"


def test_a_long_venue_name_stays_under_the_cap():
    long = dict(HYATT, name="V" * 400)
    assert len(place(long)) <= RECORD_CAPS["place"]


def test_other_shapes_read_as_before():
    assert place("Berlin") == "Berlin" and place(["Berlin", "Paris"]) == "Berlin"
    assert place([]) == "" and place(None) == "" and place({"@type": "Place", "address": "Leeds"}) == "Leeds"


# -- a venue the page describes once and points to (23 Dec 2026): 12 of the 17 stored events without a place ---------------
VENUE = dict(HYATT, **{"@id": "https://conf.example/#venue"})
REF = {"@id": "https://conf.example/#venue"}


def places(*blobs) -> dict[str, str]:
    return {r["name"]: r["place"] for r in records(list(blobs), "https://conf.example/")}


def day(name: str, location) -> dict:
    return {"@type": "Event", "name": name, "startDate": "2027-05-24", "location": location}


def test_a_talk_that_points_to_the_conferences_venue_is_held_there():
    got = places({**day("Conf", VENUE), "subEvent": [day("Day 1", REF), day("Day 2", [REF])]})
    assert got == dict.fromkeys(("Conf", "Day 1", "Day 2"), "Hyatt Regency La Jolla, San Diego, United States")


def test_the_venue_may_stand_in_another_block_or_after_the_event():
    want = {"Conf": "Hyatt Regency La Jolla, San Diego, United States"}
    assert places(day("Conf", REF), VENUE) == want
    assert places({"@graph": [day("Conf", dict(REF, **{"@type": "Place"})), VENUE]}) == want


def test_a_pointer_to_a_virtual_location_is_online_and_a_venue_beside_it_wins():
    online = dict(VIRTUAL, **{"@id": "#watch"})
    assert places(day("A", {"@id": "#watch"}), day("B", [{"@id": "#watch"}, REF]), online, VENUE) == {
        "A": "online", "B": "Hyatt Regency La Jolla, San Diego, United States"}


def test_a_job_that_points_to_its_office_is_there():
    job = {"@type": "JobPosting", "title": "Engineer", "jobLocation": REF}
    assert places(job, VENUE) == {"Engineer": "Hyatt Regency La Jolla, San Diego, United States"}


def test_a_pointer_never_brings_in_a_person():
    home = {"@type": "Person", "@id": "#p", "name": "Ana Petrova", "homeLocation": {"@type": "Place", "@id": "#home", "name": "12 Home St"}}
    assert places(day("A", {"@id": "#p"}), day("B", {"@id": "#home"}), home) == {"A": "", "B": ""}


@pytest.mark.parametrize("ref", [{"@id": "#none"}, {"@id": ["#venue"]}, {"@id": {}}, {"@id": None}, {}])
def test_a_pointer_to_nothing_gives_no_place(ref):
    assert places(day("A", ref), VENUE) == {"A": ""}


def test_a_location_with_a_name_of_its_own_keeps_it():
    assert places(day("A", dict(REF, name="Room 5")), VENUE) == {"A": "Room 5"}
