# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``forget company`` finds the same company written with a compound legal form, and no other company."""
from __future__ import annotations

import json

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.companies import Resolver
from ninshubur.db import connect

NOW = 1_800_000_000.0


def _posting(conn, company: str) -> None:
    conn.execute("""INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, attrs, legal_basis)
                    VALUES ('q:1', 'hn', 'hiring', 'Welder', ?, ?, ?, 'b')""", (NOW, NOW, json.dumps({"company": company})))


@pytest.mark.parametrize(("typed", "written"), [
    ("Vellmar", "Vellmar GmbH & Co. KG"), ("Vellmar GmbH & Co. KG", "Vellmar"), ("Vellmar Ltd", "Vellmar GmbH & Co. KG"),
    ("Vellmar", "Vellmar GmbH & Co. KGaA"), ("Vellmar", "Vellmar AG & Co. KG"), ("Vellmar", "Vellmar SE & Co. KG"),
    ("Vellmar", "Vellmar KGaA"), ("Vellmar", "Vellmar mbH"), ("Vellmar", "Vellmar OHG"), ("Vellmar", "Vellmar GbR"),
    ("Vellmar", "Vellmar Co., Ltd."), ("Vellmar", "Vellmar GmbH & Co KG"),
])
def test_the_same_company_with_its_legal_form_is_found_kept_out_and_lifted(home, typed, written):
    conn = connect(home)
    _posting(conn, written)
    t = erase.find(conn, "company", typed, Resolver())
    assert len(t.item_ids) == 1
    erase.forget(conn, t, NOW, home=home)
    assert erase.Forgotten(conn).has("company", name=written)
    erase.lift(conn, "company", typed)
    assert not erase.Forgotten(conn).has("company", name=written)


@pytest.mark.parametrize(("typed", "other"), [
    ("Vellmar", "Vellmar Bank GmbH & Co. KG"), ("Vellmar", "Vellmar & Co"), ("Vellmar", "Vellmar Co"),
    ("Sam", "Sam & Co. KG"), ("Vellmar", "Vellmar Holding GmbH"), ("Vell", "Vellmar GmbH & Co. KG"),
])
def test_another_company_is_not_taken(home, typed, other):
    conn = connect(home)
    _posting(conn, other)
    assert not erase.find(conn, "company", typed, Resolver()).item_ids


# A trailing word such as "Spa", "AS" or "GBR" may be part of the name, so such a company is only listed.
UNSURE = [
    ("Nordic", "Nordic Spa Ltd"), ("Day", "Day Spa GmbH"), ("Team", "Team GBR"), ("Acme", "Acme & Co GmbH"),
    ("Johnson", "Johnson & Co Ltd"), ("Hair", "Hair & Spa Ltd"), ("Cloud", "Cloud SE Inc"), ("Marine", "Marine AS Ltd"),
    ("Ab", "Ab Co Ltd"),
]


@pytest.mark.parametrize(("typed", "other"), UNSURE + [(b, a) for a, b in UNSURE])
def test_an_unsure_match_is_listed_and_nothing_of_it_is_deleted_or_kept_out(home, typed, other):
    conn = connect(home)
    _posting(conn, other)
    t = erase.find(conn, "company", typed, Resolver())
    assert not t.item_ids and not t.entities
    assert t.near == [other]
    erase.forget(conn, t, NOW, home=home)
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    assert not erase.Forgotten(conn).has("company", name=other)


def test_the_command_lists_an_unsure_company_and_leaves_it(home, capsys):
    conn = connect(home)
    _posting(conn, "Nordic Spa Ltd")
    conn.commit()
    conn.close()
    assert main(["forget", "company", "Nordic", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "not deleted" in out and "'Nordic Spa Ltd'" in out and 'forget company "<that name>"' in out
    assert connect(home).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
