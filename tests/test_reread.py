# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An answer is skipped as unchanged only when the reader in use has read it: not after the reader's code changed, and
not after a run that died between saving the answer's hash and storing its records."""

from __future__ import annotations

import pytest

from ninshubur.adapters import base
from ninshubur.adapters.greenhouse import Greenhouse
from ninshubur.db import one, rows
from ninshubur.logs import read_jsonl
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, Env, write_config

JOBS = {"acme-jobs": DEFAULT_SOURCES["acme-jobs"]}


@pytest.fixture
def env(home):
    write_config(home, {k: dict(v) for k, v in JOBS.items()})
    return Env(home, SAMPLE_ROUTES)


def statuses(env) -> list:
    return [r["status"] for r in rows(env.conn, "SELECT status FROM fetches ORDER BY id")]


def test_a_changed_reader_reads_an_unchanged_answer_again_once(env):
    env.run_once()
    env.conn.execute("UPDATE items SET title='what the old reader stored'")
    env.scheduler.readers["greenhouse"] = "the next version"
    first_due = env.source("acme-jobs")["interval_s"]
    env.clock.advance(5 * 86400)
    r = env.run_once()[0]
    assert (r.changed, r.unchanged, r.reread, r.errors) == (0, 1, 1, 0)
    assert one(env.conn, "SELECT COUNT(*) AS n FROM items WHERE title='what the old reader stored'")["n"] == 0
    assert env.source("acme-jobs")["interval_s"] > first_due  # the site did not change, so it is not asked more often
    assert env.source("acme-jobs")["last_change_at"] < NOW + 86400
    env.clock.advance(5 * 86400)
    r = env.run_once()[0]
    assert (r.unchanged, r.reread) == (1, 0)
    assert len(statuses(env)) == 3


def test_an_answer_whose_reading_failed_is_read_at_the_next_visit(env, monkeypatch):
    real = Greenhouse.parse

    def broken(self, src, f, now):
        raise ValueError("a line of the page, which must not reach a log")

    monkeypatch.setattr(Greenhouse, "parse", broken)
    r = env.run_once()[0]
    assert (r.changed, r.errors, r.stored) == (1, 1, 0)
    row = env.source("acme-jobs")
    assert row["fail_count"] == 1 and row["next_due_at"] > NOW + 60  # backed off, not asked again at every tick
    log = [p for p in read_jsonl(env.home / "logs" / "policy.jsonl") if p["event"] == "read_error"]
    assert len(log) == 1 and log[0]["source"] == "acme-jobs" and log[0]["error"] == "ValueError"
    assert "test_reread.py" in log[0]["where"] and "a line of the page" not in str(log)
    monkeypatch.setattr(Greenhouse, "parse", real)
    env.clock.advance(5 * 86400)
    r = env.run_once()[0]
    assert (r.reread, r.errors) == (1, 0) and r.stored == 3


def test_an_unread_answer_is_asked_for_without_a_condition(env):
    env.run_once()
    env.conn.execute("UPDATE fetch_state SET etag='\"v1\"', read_by=NULL")  # as in a database from before this column
    env.clock.advance(5 * 86400)
    assert env.run_once()[0].reread == 1
    assert one(env.conn, "SELECT conditional FROM fetches ORDER BY id DESC LIMIT 1")["conditional"] == 0


def test_the_reader_version_follows_the_code_and_not_its_comments():
    a = base.source_version("def f():\n    return 1\n")
    assert a == base.source_version("# why\ndef f():\n    # how\n    return   1\n")
    assert a != base.source_version("def f():\n    return 2\n")
    adapters = base.all_adapters()
    assert len({base.reader_version(n) for n in adapters}) == len({cls.__module__ for cls in adapters.values()})
    assert base.reader_version("greenhouse") == base.reader_version("greenhouse")
