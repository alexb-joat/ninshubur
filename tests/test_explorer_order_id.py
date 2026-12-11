# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The nullable ``order_id`` column on the explorer's frontier and candidates tables: a database made before it keeps every
row and gets null; an offer or candidate for an order stores its id; an id that is no short string fails loudly."""
from __future__ import annotations

import sqlite3

import pytest

from ninshubur.explorer import store
from ninshubur.explorer.frontier import Frontier
from ninshubur.explorer.store import Candidate, connect
from tests.conftest import NOW

# The tables as they were before the column, written out here so the tests stay true when the code's DDL moves on.
OLD_FRONTIER = """CREATE TABLE explorer_frontier (
        url TEXT PRIMARY KEY, site TEXT NOT NULL, host TEXT NOT NULL, shape TEXT NOT NULL, depth INTEGER NOT NULL,
        found_from TEXT, candidate_id INTEGER, added_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
        fetched_at REAL, outcome TEXT)"""
OLD_CANDIDATES = """CREATE TABLE explorer_candidates (
        id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, host TEXT NOT NULL, kind TEXT NOT NULL, via TEXT NOT NULL,
        profile TEXT, query TEXT, reason TEXT NOT NULL DEFAULT '', count INTEGER NOT NULL DEFAULT 1,
        first_seen REAL NOT NULL, last_seen REAL NOT NULL, status TEXT NOT NULL DEFAULT 'candidate',
        status_reason TEXT, status_at REAL)"""


def columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def make(home, policy):
    return Frontier(connect(home), policy, home, now=lambda: NOW)


# -- frontier ---------------------------------------------------------------------------------------------------------

def test_a_frontier_made_before_orders_keeps_every_row_and_gains_a_null_order_id(home, policy):
    conn = connect(home)
    conn.execute(OLD_FRONTIER)  # the frontier's tables are made by Frontier, not by store.connect
    old = [("https://one.example/a", "one.example", "one.example", "a", 0, None, None, NOW - 50, "queued", None, None),
           ("https://one.example/b", "one.example", "one.example", "b", 1, "https://one.example/a", 7, NOW - 40, "fetched", NOW - 30, "ok"),
           ("https://two.example/", "two.example", "two.example", "", 0, None, 3, NOW - 20, "dropped", None, "site_stopped")]
    conn.executemany("INSERT INTO explorer_frontier VALUES (?,?,?,?,?,?,?,?,?,?,?)", old)
    conn.commit()
    assert "order_id" not in columns(conn, "explorer_frontier")
    before = [tuple(r) for r in conn.execute("SELECT * FROM explorer_frontier ORDER BY url")]
    f = Frontier(conn, policy, home, now=lambda: NOW)  # opening it migrates
    after = [tuple(r) for r in f.conn.execute("SELECT * FROM explorer_frontier ORDER BY url")]
    assert "order_id" in columns(conn, "explorer_frontier")
    assert [row[:-1] for row in after] == before == sorted(old) and {row[-1] for row in after} == {None}
    Frontier(conn, policy, home, now=lambda: NOW)  # a second open changes nothing
    assert [tuple(r) for r in conn.execute("SELECT * FROM explorer_frontier ORDER BY url")] == after


def test_a_new_database_has_the_column_from_the_start(home, policy):
    f = make(home, policy)
    assert "order_id" in columns(f.conn, "explorer_frontier")
    assert "order_id" in columns(f.conn, "explorer_candidates")


def test_an_offer_for_an_order_stores_its_id_and_next_batch_returns_it(home, policy):
    f = make(home, policy)
    assert f.offer("https://one.example/a", order_id="courses-ml").queued
    assert f.offer("https://two.example/b").queued
    got = {r["url"]: r["order_id"] for r in f.next_batch(10)}
    assert got == {"https://one.example/a": "courses-ml", "https://two.example/b": None}


@pytest.mark.parametrize("bad", ["", "x" * 41, 7, b"abc"])
def test_an_order_id_that_is_not_a_short_string_is_refused_loudly(home, policy, bad):
    f = make(home, policy)
    with pytest.raises(ValueError, match="order id"):
        f.offer("https://one.example/a", order_id=bad)
    assert f.next_batch(10) == []


def test_an_offer_without_an_order_behaves_as_before(home, policy):
    f = make(home, policy)
    assert f.offer("https://one.example/a").queued and f.next_batch(1)[0]["order_id"] is None


# -- candidates -------------------------------------------------------------------------------------------------------

def test_a_candidates_table_made_before_orders_keeps_every_row_and_gains_a_null_order_id(home):
    path = store.explorer_home(home) / store.DB_NAME
    old = sqlite3.connect(path)
    old.execute(OLD_CANDIDATES)
    rows = [(1, "https://one.example/a", "one.example", "hn", "hn-search", "p", "q", "why", 3, 10.0, 20.0, "trial", "ok", 21.0),
            (2, "https://two.example/", "two.example", "board", "probe", None, None, "", 1, 11.0, 11.0, "candidate", None, None)]
    old.executemany("INSERT INTO explorer_candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    old.commit()
    old.close()
    conn = connect(home)  # opening it migrates
    got = [tuple(r) for r in conn.execute("SELECT * FROM explorer_candidates ORDER BY id")]
    assert [r[:-1] for r in got] == rows and {r[-1] for r in got} == {None}
    connect(home)  # a second open changes nothing
    assert [tuple(r) for r in conn.execute("SELECT * FROM explorer_candidates ORDER BY id")] == got


def test_a_candidate_for_an_order_keeps_the_order_it_first_came_with(home, now):
    conn = connect(home)
    store.add_candidates(conn, [Candidate("https://one.example/", "hn", "search", order_id="courses-ml")], now)
    store.add_candidates(conn, [Candidate("https://one.example/", "hn", "search", order_id="other-order")], now + 1)
    store.add_candidates(conn, [Candidate("https://two.example/", "hn", "search")], now)
    got = {r["url"]: r["order_id"] for r in conn.execute("SELECT url, order_id FROM explorer_candidates")}
    assert got == {"https://one.example/": "courses-ml", "https://two.example/": None}


def test_a_candidate_with_a_bad_order_id_fails_loudly(home, now):
    conn = connect(home)
    with pytest.raises(ValueError, match="order id"):
        store.add_candidates(conn, [Candidate("https://one.example/", "hn", "search", order_id="x" * 41)], now)
    assert conn.execute("SELECT COUNT(*) FROM explorer_candidates").fetchone()[0] == 0
