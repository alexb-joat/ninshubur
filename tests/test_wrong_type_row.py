# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One wrong-typed value in a source's row costs that source, not every source; the row is named once and kept."""
from __future__ import annotations

import asyncio
import json

import pytest

from ninshubur import web
from ninshubur.__main__ import main
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, Env, write_config, write_profiles
from tests.test_web import Page

# every kind of column of ``sources``: a time (REAL), a count (INTEGER), a fraction, and JSON held as TEXT
BAD = {"next_due_at": "soon", "last_run_at": "yesterday", "last_change_at": b"\x00", "reviewed_at": "May",
       "interval_s": "often", "base_interval_s": "often", "max_interval_s": "often", "fail_count": "none",
       "review_every_days": "monthly", "reputation": "good", "tier": "first", "enabled": "yes",
       "state": b"\x00", "params": b"\x00", "health": b"\x00", "health_reason": b"\x00", "adapter": b"\x00"}


def two_sources(home) -> Env:
    one = DEFAULT_SOURCES["confs"]
    write_config(home, {"confs": one, "other": one})
    env = Env(home, SAMPLE_ROUTES)
    env.scheduler.sync_sources()
    return env


@pytest.mark.parametrize("column", sorted(BAD))
def test_a_wrong_typed_value_costs_only_its_source(home, capsys, column):
    env = two_sources(home)
    env.conn.execute(f"UPDATE sources SET {column}=? WHERE name='confs'", (BAD[column],))  # noqa: S608 — fixed SQL fragments, values go as parameters
    asyncio.run(env.scheduler.run_once())
    asyncio.run(env.scheduler.run_once())
    assert env.source("other")["last_run_at"] is not None, "the good source was not asked"
    said = [json.loads(x) for x in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert len([e for e in said if e["event"] == "source_row_unreadable"]) == 1, "named once, not once per run"
    for command in ("status", "health"):
        main([command])
    out = capsys.readouterr().out
    assert "other" in out and f"wrong type in {column}" in out
    kept = env.conn.execute(f"SELECT {column} FROM sources WHERE name='confs'").fetchone()  # noqa: S608 — fixed SQL fragments, values go as parameters
    assert kept[0] == BAD[column], "the value was changed"


@pytest.mark.parametrize("column", sorted(BAD))
def test_the_readers_skip_and_name_a_wrong_typed_row(home, capsys, monkeypatch, column):
    env = two_sources(home)
    asyncio.run(env.scheduler.run_once())  # both have items before the row goes wrong
    write_profiles(home)
    env.conn.execute(f"UPDATE sources SET {column}=? WHERE name='confs'", (BAD[column],))  # noqa: S608 — fixed SQL fragments, values go as parameters
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    why = f"wrong type in {column}"
    for command in (["sources", "list"], ["sources", "review", "confs"]):
        assert main(command) == 0, command
        assert why in capsys.readouterr().out, command
    assert main(["sources", "review", "confs", "--clear"]) == 1, "cleared a row it can't read"
    for command in (["suggest"], ["companies"]):
        assert main(command) == 0, command
    assert env.conn.execute(f"SELECT {column} FROM sources WHERE name='confs'").fetchone()[0] == BAD[column]  # noqa: S608
    page = Page(home, web.DEFAULT_FRAME_ANCESTORS)
    try:
        for path in ("/api/state", "/api/results"):
            status, _, body = page.get(path, headers={web.TOKEN_HEADER: page.site.token})
            assert status == 200 and why in body.decode(), (path, status, body[:200])
    finally:
        page.close()
