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
