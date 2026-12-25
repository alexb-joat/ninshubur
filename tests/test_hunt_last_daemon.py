# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Last hunt, daemon: a source is never asked sooner than the interval the person set."""
from __future__ import annotations

import asyncio
import sqlite3
import threading

from ninshubur.db import connect
from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, load_sample, write_config
from tests.test_schedule import hn_router

DAY = 86400


ROUTES = {**SAMPLE_ROUTES, ("hn.algolia.com", "/api/v1/search_by_date"):
          hn_router(load_sample("hn/freelancer_stories.json"), load_sample("hn/comments.json"))}


def hn(base):
    return {"hn": {**DEFAULT_SOURCES["hn"], "base_interval_s": base}}


def test_a_longer_interval_set_by_the_person_is_kept(home):
    write_config(home, hn(3600))
    first = Env(home, ROUTES)
    first.run_once()
    write_config(home, hn(DAY))  # above the adapter's longest wait, 12 hours
    env = Env(home, ROUTES, clock=first.clock)
    env.clock.advance(2 * 3600)  # past what was booked under the old interval
    assert env.run_once() == []
    for _ in range(4):  # unchanged answers
        row = env.source("hn")
        env.clock.advance(row["next_due_at"] - env.clock.now() + 1)
        assert env.run_once()
        row = env.source("hn")
        assert row["interval_s"] >= DAY and row["next_due_at"] - env.clock.now() >= DAY - 60


def test_a_site_that_answers_500_is_not_asked_sooner_either(home):
    write_config(home, hn(DAY))
    env = Env(home, {("hn.algolia.com", "/robots.txt"): {"status": 404, "body": ""},
                     ("hn.algolia.com", "*"): {"status": 500, "body": ""}})
    env.run_once()
    row = env.source("hn")
    assert row["fail_count"] == 1 and row["next_due_at"] - env.clock.now() >= DAY - 60


def test_a_source_disabled_during_a_crawl_is_not_asked(home):
    """``run_source`` comes after the crawl read the config; `sources disable` since then is in the row alone."""
    write_config(home, hn(3600))
    env = Env(home, ROUTES)
    env.scheduler.sync_sources()
    env.ingestor.set_enabled("hn", False, "disabled by operator")
    report = asyncio.run(env.scheduler.run_source("hn"))
    assert env.seen.calls == [] and env.source("hn")["enabled"] == 0
    assert report.note == "not fetchable: paused"


def test_two_first_opens_of_a_new_data_folder_at_once_both_work(tmp_path):
    failed = []

    def open_it(home, barrier):
        barrier.wait()
        try:
            connect(home).close()
        except sqlite3.OperationalError as e:
            failed.append(str(e))

    for n in range(60):
        barrier = threading.Barrier(2)
        pair = [threading.Thread(target=open_it, args=(tmp_path / str(n), barrier)) for _ in range(2)]
        for t in pair:
            t.start()
        for t in pair:
            t.join()
    assert failed == []


def test_no_other_program_can_change_the_schema_while_a_first_open_makes_it(tmp_path, monkeypatch):
    """SQLite refuses a CREATE with "database schema has changed" when another program changed the schema under it. That
    takes two openers and bad luck, so here the refusal comes whenever another program could write at that statement."""
    real = sqlite3.connect
    tried = []

    class Rival(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith("CREATE TABLE IF NOT EXISTS meta "):
                tried.append(sql)
                path = super().execute("PRAGMA database_list").fetchone()[2]
                other = real(path, timeout=0, isolation_level=None)
                try:
                    other.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    pass  # this opener holds the write lock: nothing can change under its statement
                else:
                    raise sqlite3.OperationalError("database schema has changed")
                finally:
                    other.close()
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, factory=Rival, **k))
    connect(tmp_path).close()
    assert tried
