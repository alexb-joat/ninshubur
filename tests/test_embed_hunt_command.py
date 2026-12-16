# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings bug hunt: `ninshubur embed` failing plainly, and the qualifier's subject order."""
from __future__ import annotations

import random

from ninshubur.analyze import qualify as Q
from ninshubur.db import connect
from tests.hunt_embed import NAN
from tests.test_embed import MODEL, PREFIXES, Fake, P, Spread, _daemon_app, _many, add_item, fill  # noqa: F401


class _S:
    def __init__(self, key: str) -> None:
        self.key = key


def test_embed_command_says_one_plain_line_when_the_reply_has_the_wrong_count(home, monkeypatch, capsys):
    from ninshubur.__main__ import main
    from ninshubur.llm import LLMClient
    from tests.conftest import write_config

    async def short(self, texts, *, ref=None):
        return []

    write_config(home)
    conn = connect(home)
    add_item(conn, 1, "alpha")
    conn.close()
    monkeypatch.setattr(LLMClient, "embed", short)
    code = main(["embed"])
    err = capsys.readouterr().err
    assert code != 0 and "Traceback" not in err


def test_embed_command_with_an_empty_model_exits_2_with_one_line(home, capsys):
    from ninshubur.__main__ import main
    from tests.conftest import write_config
    write_config(home, extra={"llm": {"local": {"embed_model": ""}}})
    assert main(["embed"]) == 2
    assert capsys.readouterr().err.strip().count("\n") == 0


def test_order_subjects_with_a_nan_score_still_orders_the_rest():
    subs = [_S("c"), _S("a"), _S("b"), _S("d")]
    got = [s.key for s in Q.order_subjects(subs, {"a": NAN, "b": 0.9, "c": 0.5, "d": 0.7})]
    assert got[:1] != ["a"] or got.index("b") < got.index("c")
    assert [k for k in got if k != "a"] == ["b", "d", "c"]


def test_order_subjects_random_loop_keeps_its_invariants():
    rng = random.Random(16)
    for _ in range(200):
        keys = [f"k{rng.randrange(40)}é" for _ in range(rng.randrange(0, 15))]
        subs = [_S(k) for k in keys]
        scores = {k: rng.choice([0.0, -0.0, 0.5, 0.5, 1.0, rng.random()]) for k in keys if rng.random() < 0.6}
        before = list(subs)
        got = Q.order_subjects(subs, scores)
        assert subs == before and sorted(map(id, got)) == sorted(map(id, subs))
        scored = [s for s in got if s.key in scores]
        assert got[:len(scored)] == scored
        for x, y in zip(scored, scored[1:], strict=False):
            assert (-scores[x.key], x.key) <= (-scores[y.key], y.key)
        rest = got[len(scored):]
        assert [s.key for s in rest] == sorted(s.key for s in rest)


def test_embed_command_says_how_many_vectors_it_did_not_keep(home, monkeypatch, capsys):
    from ninshubur.__main__ import main
    from ninshubur.llm import LLMClient
    from tests.conftest import write_config

    async def one_nan(self, texts, *, ref=None):
        return [[1.0, 2.0]] + [[NAN, 1.0]] * (len(texts) - 1)

    write_config(home)
    conn = connect(home)
    add_item(conn, 1, "alpha")
    add_item(conn, 2, "beta")
    conn.close()
    monkeypatch.setattr(LLMClient, "embed", one_nan)
    assert main(["embed"]) == 0
    assert "1 vectors were empty, not finite or of odd length" in capsys.readouterr().out
