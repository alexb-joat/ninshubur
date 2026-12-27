# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur health`` says that a source's items are held, and that a live daemon's ticks fail."""
from __future__ import annotations

import pytest

from ninshubur import cutpage, health, heartbeat
from ninshubur.adapters.base import get_adapter
from ninshubur.db import j
from tests.conftest import DEFAULT_SOURCES, Env, write_config

NOW = 1_800_000_000.0
H = 3600.0


def said(home, code, now=NOW):
    return [r.text for r in health.check(home, now).why if r.code == code]


@pytest.fixture
def conn(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, {})
    env.ingestor.ensure_source(env.cfg.sources["confs"], get_adapter("confs_tech").spec)
    return env.conn


def suspect(conn, reason, cut=None):
    conn.execute("UPDATE sources SET health='suspect', health_reason=?", (reason,))
    if cut:
        conn.execute("INSERT INTO meta(key, value) VALUES ('cut:confs', ?)", (j(cut),))


def hold(conn, n):
    for i in range(n):
        conn.execute("INSERT INTO items(uid, source, kind, title, text, attrs, attrs_hash, legal_basis, person_data, tainted, "
                     "held, first_seen_at, last_seen_at, fetched_at) VALUES (?, 'confs', 'event', 't', '', '{}', 'h', 'x', 0, 0, 1, "
                     "?, ?, ?)", (f"u{i}", NOW, NOW, NOW))


def test_a_suspect_source_is_said_with_what_to_type(home, conn):
    assert said(home, "source_suspect") == []
    suspect(conn, "high-taint item")
    (text,) = said(home, "source_suspect")
    assert "confs" in text and "held" in text and "`ninshubur sources review NAME`" in text


def test_a_cut_page_is_said_when_items_wait_or_it_has_lasted_a_day(home, conn):
    suspect(conn, cutpage.REASON, {"since": NOW - H, "cuts": [NOW - H], "spent": 0.1, "pages": {}})
    assert said(home, "source_suspect") == []
    assert said(home, "source_suspect", NOW + 30 * H)
    hold(conn, 2)
    (text,) = said(home, "source_suspect")
    assert "cut off" in text and "2 new items wait" in text and "by itself" in text


def beats(home, why, *, every=60.0, n=20, worked=False, end=NOW):
    for i in range(n):
        heartbeat.beat(home, "daemon", now=end - (n - 1 - i) * every, due=bool(why), worked=worked, why=why, period_s=30.0,
                       online=True)


@pytest.mark.parametrize("why", ["disk_full", "tick_error:OperationalError"])
def test_ticks_that_fail_for_ten_minutes_are_said(home, conn, why):
    beats(home, why)
    (text,) = said(home, "ticks_failing")
    assert "`logs/policy.jsonl`" in text and ("full" in text) == (why == "disk_full")


@pytest.mark.parametrize("kw", [{"n": 2, "every": 600.0}, {"n": 5, "every": 30.0}, {"end": NOW - 3 * H}])
def test_a_short_or_old_run_of_failed_ticks_is_not(home, conn, kw):
    beats(home, "disk_full", **kw)
    assert said(home, "ticks_failing") == []


@pytest.mark.parametrize("why", ["", "offline", "stop_file", "crawl_busy"])
def test_other_ticks_are_not(home, conn, why):
    beats(home, why)
    assert said(home, "ticks_failing") == []


def test_a_tick_that_worked_ends_it_and_idle_ticks_between_do_not(home, conn):
    beats(home, "tick_error:TypeError", end=NOW - 600, every=120.0, n=6)
    beats(home, "", end=NOW - 300, n=3)
    assert said(home, "ticks_failing")
    beats(home, "", end=NOW, n=1, worked=True)
    assert said(home, "ticks_failing") == []
