# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings bug hunt: the daemon's per-tick step: its setting, big backlogs and every way the embedder can fail."""
from __future__ import annotations

import asyncio
import json

import pytest

from ninshubur.db import connect, rows
from tests.hunt_embed import _run
from tests.test_embed import MODEL, PREFIXES, Fake, P, Spread, _daemon_app, _many, add_item, fill  # noqa: F401


def test_more_than_256_new_items_take_two_ticks_newest_first(home):
    conn = connect(home)
    _many(conn, 300)
    emb = Fake()
    assert _run(conn, emb, {}, limit=256)["items"] == 256
    assert len(rows(conn, "SELECT * FROM embeddings")) == 256
    assert _run(conn, emb, {}, limit=256)["items"] == 44
    assert len(rows(conn, "SELECT * FROM embeddings")) == 300


@pytest.mark.parametrize("value", [0, -5, "3", "abc", None, 2.7, True, [], ""])
def test_a_bad_per_tick_never_skips_the_suggestion_rebuild(home, monkeypatch, value):
    async def fake_embed(self, texts, *, ref=None):
        return [[1.0, float(len(t))] for t in texts]

    app = _daemon_app(home, monkeypatch, True, fake_embed, per_tick=value)
    asyncio.run(app.scheduler.before_suggest())  # a bad setting is a logged line, not an exception out of the step


@pytest.mark.parametrize("exc", [OSError("x"), TypeError("x"), KeyError("x"), OverflowError("x"), RuntimeError("x")])
def test_any_failure_of_the_embedder_is_logged_and_the_step_returns(home, monkeypatch, exc):
    async def broken(self, texts, *, ref=None):
        raise exc

    app = _daemon_app(home, monkeypatch, True, broken)
    asyncio.run(app.scheduler.before_suggest())
    log = [json.loads(line) for line in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert any(e.get("event") == "embed_error" for e in log)


def test_a_wrong_count_in_a_later_batch_keeps_the_earlier_batches_and_no_anchor(home):
    conn = connect(home)
    _many(conn, 5)
    calls = []

    async def second_short(texts):
        calls.append(len(texts))
        return [[1.0, 2.0]] * (len(texts) if len(calls) == 1 else len(texts) - 1)

    with pytest.raises(ValueError):
        _run(conn, second_short, {"p": P(keywords=["a"])}, batch=2)
    assert len(rows(conn, "SELECT * FROM embeddings")) == 2
    assert rows(conn, "SELECT * FROM meta WHERE key LIKE 'embed_anchor:%'") == []


@pytest.mark.parametrize(("value", "want"), [(0, 0), (-5, 0), ("3", 3), (" 7 ", 7), ("abc", 256), (None, 256), (2.7, 2), (True, 256),
                                              ([], 256), ("", 256), ("nan", 256), ("inf", 256), (float("inf"), 256), (10**30, 10**30)])
def test_per_tick_is_a_count_or_the_default(value, want):
    from ninshubur.__main__ import per_tick_limit
    assert per_tick_limit(value) == want


def test_a_bad_per_tick_still_embeds_with_the_default_and_the_tick_goes_on(home, monkeypatch):
    async def fake_embed(self, texts, *, ref=None):
        return [[1.0, float(len(t))] for t in texts]

    app = _daemon_app(home, monkeypatch, True, fake_embed, per_tick="abc")
    asyncio.run(app.scheduler.before_suggest())
    assert len(rows(app.conn, "SELECT * FROM embeddings")) == 2
