# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A database that was emptied, removed or swapped must not read as a new folder: ``health`` says so."""
from __future__ import annotations

import pytest

from ninshubur import db, health

NOW = 1_800_000_000.0


def codes(home):
    return [r.code for r in health.check(home, NOW).why]


def remove(home):
    for suffix in ("", "-wal", "-shm"):
        p = home / (db.DB_NAME + suffix)
        if p.exists():
            p.unlink()


@pytest.fixture
def used(home):
    db.connect(home).close()
    assert codes(home) == []
    return home


def test_a_database_replaced_by_an_empty_file_is_named_before_and_after_it_is_opened(used):
    remove(used)
    (used / db.DB_NAME).write_bytes(b"")
    assert codes(used) == ["database_replaced"]
    db.connect(used).close()  # the daemon makes a fresh database without a word
    assert codes(used) == ["database_replaced"]


def test_a_removed_database_is_named(used):
    remove(used)
    assert codes(used) == ["database_replaced"]


def test_another_installations_database_is_named(used, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    db.connect(other).close()
    remove(used)
    (used / db.DB_NAME).write_bytes((other / db.DB_NAME).read_bytes())
    assert codes(used) == ["database_replaced"]


def test_the_old_database_put_back_clears_it(used):
    kept = (used / db.DB_NAME).read_bytes()
    remove(used)
    db.connect(used).close()
    assert codes(used) == ["database_replaced"]
    remove(used)
    (used / db.DB_NAME).write_bytes(kept)
    assert codes(used) == []


def test_removing_the_id_file_accepts_the_new_database(used):
    remove(used)
    db.connect(used).close()
    (used / db.ID_NAME).unlink()
    assert codes(used) == []
    db.connect(used).close()
    assert codes(used) == []
    assert (used / db.ID_NAME).exists()


def test_an_empty_id_file_is_written_again(used):
    (used / db.ID_NAME).write_text("")
    assert codes(used) == []
    db.connect(used).close()
    assert (used / db.ID_NAME).read_text().strip()


def test_an_id_file_that_cannot_be_written_does_not_stop_the_database(home):
    (home / db.ID_NAME).mkdir()
    db.connect(home).close()
    assert codes(home) == []
