# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``forget person``: a title or form of address makes no second person; a looser likeness is listed and never deleted.
Every name here is invented."""
from __future__ import annotations

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.db import connect, rows
from tests.conftest import write_config, write_profiles

NOW = 1_800_000_000.0


@pytest.fixture
def people(home):
    write_config(home)
    write_profiles(home)
    conn = connect(home)

    def add(*names):
        with conn:
            for n in names:
                conn.execute("INSERT INTO entities(type, key, name, source, legal_basis, fetched_at)"
                             " VALUES ('person', ?, ?, 'test', 'public_business_info', ?)",
                             (f"person:{n}", n, NOW))

    return conn, add


def _stored(conn):
    return sorted(r["name"] for r in rows(conn, "SELECT name FROM entities WHERE type='person'"))


@pytest.mark.parametrize("typed,stored", [
    ("Max Weberling", "Dr. Max Weberling"),
    ("Dr. Max Weberling", "Max Weberling"),
    ("Max Weberling", "Prof. Dr. Max Weberling"),
    ("Max Weberling", "Herr Max Weberling"),
    ("Jana Novaková", "Mme Jana Novaková"),
    ("Jana Novaková", "г-жа Jana Novaková"),
    ("Jana Novaková", "Jana Novaková, PhD"),
    ("Jana Novaková", "Dr.Jana Novaková"),
])
def test_a_title_is_the_same_person(people, typed, stored):
    conn, add = people
    add(stored, "Petra Quill")
    t = erase.find(conn, "person", typed)
    assert [e["name"] for e in t.entities] == [stored]
    assert t.near == []
    erase.forget(conn, t, NOW)
    assert _stored(conn) == ["Petra Quill"]


@pytest.mark.parametrize("typed,stored", [
    ("Max Weberling", "Max Q. Weberling"),
    ("Max Weberling", "M. Weberling"),
    ("Max Weberling", "Weberling, Max"),
    ("Max Weberling", "Max Quentin Weberling"),
    ("Max Weberling", "Max Weberling Jr."),
    ("Zoe Muller", "Zoë Müller"),
    ("Zoe Mueller", "Zoë Müller"),
    ("Mr Alex Quill", "Mrs Alex Quill"),
    ("Dr. Weberling", "Max Weberling"),
    ("Weberling", "Frau Weberling"),
    ("Wei Ming", "Pan Wei Ming"),
])
def test_a_likeness_is_listed_and_not_deleted(people, typed, stored):
    conn, add = people
    add(stored)
    t = erase.find(conn, "person", typed)
    assert t.entities == [] and t.near == [stored]
    erase.forget(conn, t, NOW)
    assert _stored(conn) == [stored]


@pytest.mark.parametrize("other", ["Maxine Weberling", "Max Weber", "Petra Quill", "R. Weberling", "Jack Weberling"])
def test_another_person_is_neither(people, other):
    conn, add = people
    add(other)
    t = erase.find(conn, "person", "Max Weberling")
    assert t.entities == [] and t.near == []


def test_a_surname_that_reads_as_a_degree_is_kept(people):
    conn, add = people
    add("Jack Ma", "Jack")
    assert [e["name"] for e in erase.find(conn, "person", "Jack Ma").entities] == ["Jack Ma"]
    assert [e["name"] for e in erase.find(conn, "person", "Jack").entities] == ["Jack"]


def test_the_block_covers_titles_and_lifts_again(people):
    conn, _ = people
    erase.forget(conn, erase.find(conn, "person", "Max Weberling"), NOW)
    fg = erase.Forgotten(conn)
    assert fg.has("person", name="Dr. Max Weberling") and not fg.has("person", name="Max Q. Weberling")
    assert erase.lift(conn, "person", "Prof. Max Weberling")
    assert not fg.has("person", name="Max Weberling")


def test_output_never_says_nothing_matches_beside_a_near_match(people, capsys):
    conn, add = people
    add("Max Q. Weberling")
    assert main(["forget", "person", "Max Weberling", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "nothing stored matches" not in out
    assert "Max Q. Weberling" in out and "not deleted" in out
    assert _stored(conn) == ["Max Q. Weberling"]


def test_output_names_the_spelling_a_title_matched(people, capsys):
    _, add = people
    add("Dr. Max Weberling")
    assert main(["forget", "person", "Max Weberling", "--dry-run"]) == 0
    assert "Dr. Max Weberling" in capsys.readouterr().out
