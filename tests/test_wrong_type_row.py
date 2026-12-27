# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One wrong-typed value in a source's row costs that source, not every source; the row is named once and kept."""
from __future__ import annotations

import asyncio
import json

import pytest

from ninshubur.__main__ import main
from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, write_config

# every kind of column of ``sources``: a time (REAL), a count (INTEGER), a fraction, and JSON held as TEXT
BAD = {"next_due_at": "soon", "last_run_at": "yesterday", "last_change_at": b"\x00", "reviewed_at": "May",
       "interval_s": "often", "base_interval_s": "often", "max_interval_s": "often", "fail_count": "none",
       "review_every_days": "monthly", "reputation": "good", "tier": "first", "enabled": "yes",
       "state": b"\x00", "params": b"\x00"}


def two_sources(home) -> Env:
    one = DEFAULT_SOURCES["confs"]
    write_config(home, {"confs": one, "other": one})
    env = Env(home, SAMPLE_ROUTES)
    env.scheduler.sync_sources()
    return env


@pytest.mark.parametrize("column", sorted(BAD))
def test_a_wrong_typed_value_costs_only_its_source(home, capsys, column):
    env = two_sources(home)
    env.conn.execute(f"UPDATE sources SET {column}=? WHERE name='confs'", (BAD[column],))
    asyncio.run(env.scheduler.run_once())
    asyncio.run(env.scheduler.run_once())
    assert env.source("other")["last_run_at"] is not None, "the good source was not asked"
    said = [json.loads(x) for x in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert len([e for e in said if e["event"] == "source_row_unreadable"]) == 1, "named once, not once per run"
    for command in ("status", "health"):
        main([command])
    out = capsys.readouterr().out
    assert "other" in out and f"wrong type in {column}" in out
    kept = env.conn.execute(f"SELECT {column} FROM sources WHERE name='confs'").fetchone()
    assert kept[0] == BAD[column], "the value was changed"
