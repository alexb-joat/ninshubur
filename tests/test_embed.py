# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings for relevance: vectors pack and compare right, a cached vector is used only for the text it was made
from, the fill step embeds only what is missing, and suggestions use embeddings only when switched on.
Every test runs on a fake embedder; nothing here needs a model."""
from __future__ import annotations

import asyncio
import json
import math

import pytest

from ninshubur.analyze import embed as E
from ninshubur.analyze.suggest import Suggester
from ninshubur.config import load_config
from ninshubur.db import connect, rows
from ninshubur.policy import Policy
from ninshubur.profiles import Profile
from tests.conftest import NOW, write_config

MODEL = "nomic-embed-text"
PREFIXES = ("q: ", "d: ")


def P(**kw) -> Profile:
    return Profile(name="p", **kw)


def add_item(conn, iid: int, title: str, text: str = "", kind: str = "service_request", tainted: int = 0) -> None:
    conn.execute("INSERT INTO items(id, uid, source, kind, title, text, first_seen_at, last_seen_at, legal_basis, tainted) "
                 "VALUES (?, ?, 's', ?, ?, ?, ?, ?, 'test', ?)", (iid, f"u{iid}", kind, title, text, NOW, NOW, tainted))


class Fake:
    """An embedder that records what it was sent and answers [len(text), 1]."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(len(t)), 1.0] for t in texts]

    @property
    def sent(self) -> list[str]:
        return [t for c in self.calls for t in c]


def fill(conn, fake, profiles, prefixes=PREFIXES, **kw):
    return asyncio.run(E.fill(conn, fake, MODEL, profiles, prefixes=prefixes, **kw))


# -- vectors --------------------------------------------------------------------------------------
def test_pack_round_trip_and_cosine():
    v = [0.5, -1.25, 3.0]
    assert E.unpack(E.pack(v)) == pytest.approx(v)
    assert E.cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert E.cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert E.cosine([1, 0], [0, 0]) == 0.0  # a zero vector has no direction, so no similarity


def test_similarity_is_the_best_anchor_clamped_at_zero():
    assert E.similarity([1, 0], [[0, 1], [1, 1]]) == pytest.approx(1 / math.sqrt(2))
    assert E.similarity([1, 0], [[-1, 0]]) == 0.0
    assert E.similarity([1, 0], []) is None
    assert E.similarity(None, [[1, 0]]) is None


# -- texts ----------------------------------------------------------------------------------------
def test_anchors_are_example_texts_then_one_line_of_roles_and_keywords():
    p = P(titles=["AI Engineer", "Data Engineer"], keywords=["python", "remote"], example_texts=["Remote: build LLM workflows"])
    assert E.anchors(p) == ["Remote: build LLM workflows", "Roles: AI Engineer, Data Engineer. Keywords: python, remote"]
    assert E.anchors(P(keywords=["python"])) == ["Keywords: python"]
    assert E.anchors(P()) == []


def test_item_text_is_title_text_and_string_attributes_capped():
    it = {"title": "Need help", "text": "with outbound", "attrs": json.dumps({"city": "Lisbon", "n": 3})}
    assert E.item_text(it) == "Need help with outbound Lisbon"
    assert len(E.item_text({"title": "x" * 10_000, "text": "", "attrs": "{}"})) == E.MAX_CHARS


# -- cache and fill -------------------------------------------------------------------------------
def test_fill_embeds_items_and_anchors_once_with_their_prefixes(home):
    conn = connect(home)
    add_item(conn, 1, "alpha")
    add_item(conn, 2, "beta", "body")
    add_item(conn, 3, "tainted", tainted=1)
    fake = Fake()
    out = fill(conn, fake, {"p": P(titles=["AI Engineer"])}, batch=1)
    assert out == {"items": 2, "items_cached": 0, "anchors": 1, "anchors_cached": 0}
    assert sorted(fake.sent) == ["d: alpha", "d: beta body", "q: Roles: AI Engineer"]
    assert all(len(c) == 1 for c in fake.calls)  # batch size held
    fake.calls.clear()
    assert fill(conn, fake, {"p": P(titles=["AI Engineer"])}) == {"items": 0, "items_cached": 2, "anchors": 0, "anchors_cached": 1}
    assert fake.calls == []


def test_a_changed_item_is_not_served_its_old_vector_and_is_embedded_again(home):
    conn = connect(home)
    add_item(conn, 1, "alpha")
    fake = Fake()
    fill(conn, fake, {})
    item = dict(rows(conn, "SELECT * FROM items WHERE id=1")[0])
    assert E.cached(conn, MODEL, [item], prefix="d: ") == {1: [len("d: alpha"), 1.0]}
    conn.execute("UPDATE items SET title='alphabet' WHERE id=1")
    item = dict(rows(conn, "SELECT * FROM items WHERE id=1")[0])
    assert E.cached(conn, MODEL, [item], prefix="d: ") == {}
    fake.calls.clear()
    assert fill(conn, fake, {})["items"] == 1 and fake.sent == ["d: alphabet"]
    assert E.cached(conn, MODEL, [item], prefix="d: ") == {1: [len("d: alphabet"), 1.0]}


def test_dry_run_counts_and_sends_nothing(home):
    conn = connect(home)
    add_item(conn, 1, "alpha")
    fake = Fake()
    assert fill(conn, fake, {"p": P(keywords=["x"])}, dry_run=True) == {"items": 1, "items_cached": 0, "anchors": 1, "anchors_cached": 0}
    assert fake.calls == []
    assert rows(conn, "SELECT * FROM embeddings") == []


def test_a_reply_of_the_wrong_length_stores_nothing(home):
    conn = connect(home)
    add_item(conn, 1, "alpha")

    async def short(texts):
        return []

    with pytest.raises(ValueError, match="1 texts, 0 vectors"):
        asyncio.run(E.fill(conn, short, MODEL, {}, prefixes=PREFIXES))
    assert rows(conn, "SELECT * FROM embeddings") == []


# -- suggestions ----------------------------------------------------------------------------------
def _suggester(home, enabled: bool):
    write_config(home, extra={"relevance": {"embeddings": {"enabled": enabled}}})
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = connect(home)
    add_item(conn, 1, "outbound help wanted")
    profile = P(keywords=["outbound"], titles=["SDR"], thresholds={"relevance": 0.0, "tier_b": 0.7})
    fill(conn, Fake(), {"p": profile}, prefixes=E.prefixes(cfg))
    return Suggester(conn, policy, cfg, {"p": profile}, now=lambda: NOW), profile


def test_suggestions_use_the_cached_embedding_when_switched_on(home):
    sug, profile = _suggester(home, enabled=True)
    [(_, r)] = sug._profile_items("service_request", profile, None)
    assert r.embedding is not None and 0.0 < r.embedding <= 1.0


def test_suggestions_ignore_embeddings_when_switched_off(home):
    sug, profile = _suggester(home, enabled=False)
    [(_, r)] = sug._profile_items("service_request", profile, None)
    assert r.embedding is None


def test_embeddings_are_off_by_default_and_use_nomic_prefixes(home):
    write_config(home)
    cfg = load_config(home, policy=Policy.load(home))
    assert cfg.get("relevance", "embeddings", "enabled") is False
    assert E.prefixes(cfg) == ("search_query: ", "search_document: ")


def test_embed_command_dry_run_counts_and_writes_nothing(home, capsys):
    from ninshubur.__main__ import main
    write_config(home)
    conn = connect(home)
    add_item(conn, 1, "alpha")
    conn.close()
    assert main(["embed", "--dry-run", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True and out["items"] == 1 and out["model"] == "nomic-embed-text"
    assert rows(connect(home), "SELECT * FROM embeddings") == []


def test_an_old_database_gains_the_text_hash_column(home):
    conn = connect(home)
    conn.execute("DROP TABLE embeddings")
    conn.execute("CREATE TABLE embeddings (item_id INTEGER NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL, PRIMARY KEY(item_id, model))")
    conn.execute("DELETE FROM meta WHERE value LIKE '%:embeddings'")
    conn.close()
    conn = connect(home)
    assert "text_sha" in [r["name"] for r in conn.execute("PRAGMA table_info(embeddings)")]
