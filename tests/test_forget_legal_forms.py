# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``forget company`` finds the same company written with a compound legal form, and no other company."""
from __future__ import annotations

import json

import pytest

from ninshubur import erase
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
    ("Vellmar", "Vellmar Co., Ltd."),
])
def test_the_same_company_with_its_legal_form_is_found_kept_out_and_lifted(home, typed, written):
    conn = connect(home)
    _posting(conn, written)
    t = erase.find(conn, "company", typed, Resolver())
    assert [i["uid"] for i in t.items] == ["q:1"]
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
    assert not erase.find(conn, "company", typed, Resolver()).items
