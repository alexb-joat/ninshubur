# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings for relevance: vectors pack and compare right, a cached vector is used only for the text it was made
from, the fill step embeds only what is missing, and suggestions use embeddings only when switched on.
Every test runs on a fake embedder; nothing here needs a model."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math

import pytest

from ninshubur.analyze import embed as E
from ninshubur.analyze.suggest import Suggester
from ninshubur.config import load_config
from ninshubur.db import connect, rows
from ninshubur.llm import LLMError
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
    assert out == {"items": 2, "items_cached": 0, "anchors": 1, "anchors_cached": 0, "scales": 0}  # 2 items fit no scale
    assert sorted(fake.sent) == ["d: alpha", "d: beta body", "q: Roles: AI Engineer"]
    assert all(len(c) == 1 for c in fake.calls)  # batch size held
    fake.calls.clear()
    assert fill(conn, fake, {"p": P(titles=["AI Engineer"])}) == {"items": 0, "items_cached": 2, "anchors": 0, "anchors_cached": 1, "scales": 0}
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


def test_suggestions_use_the_rescaled_embedding_when_switched_on(home):
    sug, profile = _suggester(home, enabled=True)
    query, document = E.prefixes(sug.cfg)
    item = dict(rows(sug.conn, "SELECT * FROM items WHERE id=1")[0])
    raw = E.similarity(E.cached(sug.conn, MODEL, [item], prefix=document)[1], E.anchor_vectors(sug.conn, MODEL, profile, prefix=query))
    E.store_scale(sug.conn, MODEL, profile, (raw - 0.1, raw + 0.1), n=100, prefix=query)
    [(_, r)] = sug._profile_items("service_request", profile, None)
    assert r.embedding == pytest.approx(0.5)  # the profile's own spread, not the raw cosine


def test_suggestions_fall_back_to_keywords_while_the_profile_has_no_scale(home):
    """A raw cosine sits in a narrow band (nomic: about 0.5-0.75 for everything), so it never enters the formula."""
    sug, profile = _suggester(home, enabled=True)
    [(_, r)] = sug._profile_items("service_request", profile, None)
    assert r.embedding is None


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


# -- per-profile scale ----------------------------------------------------------------------------
class Spread(Fake):
    """An embedder whose unit vectors point in directions spread by the text's hash, so cosines to an anchor vary."""

    async def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        out = []
        for t in texts:
            a = int(hashlib.sha256(t.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF * math.pi / 2
            out.append([math.cos(a), math.sin(a)])
        return out


def _many(conn, n: int, start: int = 1) -> None:
    for i in range(start, start + n):
        add_item(conn, i, f"item number {i}")


def test_the_scale_maps_the_profiles_median_to_0_and_its_99th_percentile_to_1():
    raws = [i / 100 for i in range(100)]
    lo, hi = E.fit_scale(raws)
    assert (lo, hi) == (0.5, 0.98)
    assert E.rescale(0.2, (lo, hi)) == 0.0 and E.rescale(0.99, (lo, hi)) == 1.0
    assert E.rescale(0.74, (lo, hi)) == pytest.approx(0.5)
    assert E.rescale(None, (lo, hi)) is None and E.rescale(0.7, None) is None


def test_too_few_items_or_no_spread_fit_no_scale():
    assert E.fit_scale([0.6] * 500) is None
    n = E.MIN_SCALE_ITEMS - 1
    assert E.fit_scale([i / n for i in range(n)]) is None


def test_fill_fits_one_scale_per_profile_and_refits_only_when_anchors_change_or_items_grow(home):
    conn = connect(home)
    _many(conn, 60)
    p = P(keywords=["alpha"])
    emb = Spread()
    assert fill(conn, emb, {"p": p})["scales"] == 1
    s = E.scale(conn, MODEL, p, prefix="q: ")
    assert s is not None and s[0] < s[1]
    assert fill(conn, emb, {"p": p})["scales"] == 0  # nothing changed
    _many(conn, 3, start=61)  # 5% more items than at the fit: the scale stands
    assert fill(conn, emb, {"p": p})["scales"] == 0
    _many(conn, 7, start=64)  # 17% more: refit
    assert fill(conn, emb, {"p": p})["scales"] == 1
    p2 = P(keywords=["beta"])  # other anchors: the old scale no longer applies
    assert E.scale(conn, MODEL, p2, prefix="q: ") is None
    assert fill(conn, emb, {"p": p2})["scales"] == 1 and E.scale(conn, MODEL, p2, prefix="q: ") is not None


def test_a_limit_embeds_the_newest_items_first_and_leaves_the_rest_for_the_next_fill(home):
    conn = connect(home)
    _many(conn, 5)
    fake = Fake()
    assert fill(conn, fake, {}, limit=2)["items"] == 2
    assert fake.sent == ["d: item number 5", "d: item number 4"]
    assert fill(conn, fake, {})["items"] == 3


# -- the daemon -----------------------------------------------------------------------------------
def _daemon_app(home, monkeypatch, enabled: bool, embed_fn=None, **extra):
    from ninshubur.__main__ import App, prepare_daemon
    from ninshubur.llm import LLMClient
    write_config(home, extra={"relevance": {"embeddings": {"enabled": enabled, **extra}}})
    if embed_fn:
        monkeypatch.setattr(LLMClient, "embed", embed_fn)
    app = App()
    app.conn.execute("DELETE FROM items")
    add_item(app.conn, 1, "alpha")
    add_item(app.conn, 2, "beta")
    prepare_daemon(app)
    return app


def test_the_daemon_embeds_new_items_each_tick_only_when_switched_on(home, monkeypatch):
    async def fake_embed(self, texts, *, ref=None):
        return [[1.0, float(len(t))] for t in texts]

    assert _daemon_app(home, monkeypatch, False).scheduler.before_suggest is None
    app = _daemon_app(home, monkeypatch, True, fake_embed, per_tick=1)
    asyncio.run(app.scheduler.before_suggest())
    assert len(rows(app.conn, "SELECT * FROM embeddings")) == 1  # per_tick caps one tick's work


def test_a_failed_embedding_step_is_logged_and_does_not_stop_the_tick(home, monkeypatch):
    from ninshubur.llm import LLMError

    async def down(self, texts, *, ref=None):
        raise LLMError("unreachable", "the local model is not running")

    app = _daemon_app(home, monkeypatch, True, down)
    asyncio.run(app.scheduler.before_suggest())  # does not raise
    log = [json.loads(line) for line in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert any(e.get("event") == "embed_error" and e.get("error") == "unreachable" for e in log)


def test_the_daemon_awaits_the_embedding_step_before_it_rebuilds_suggestions(home):
    from tests.conftest import Env
    write_config(home)
    env = Env(home, {})
    env.scheduler.reachable = lambda host: False
    order: list[str] = []

    async def go():
        stop = asyncio.Event()

        async def before():
            order.append("embed")

        env.scheduler.before_suggest = before
        env.scheduler.after_tick = lambda: (order.append("suggest"), stop.set())
        await env.scheduler.daemon(stop=stop, tick_s=0.01)

    asyncio.run(go())
    assert order[:2] == ["embed", "suggest"]


# -- subjects by meaning --------------------------------------------------------------------------
def test_group_scores_are_each_groups_best_cosine_and_leave_out_groups_without_a_vector(home):
    conn = connect(home)
    add_item(conn, 1, "aa")
    add_item(conn, 2, "aaaaaaaaaa")
    add_item(conn, 3, "bbb")
    p = P(keywords=["x"])

    async def two_d(texts):
        return [[1.0, 0.0] if t.startswith("q: ") else ([1.0, 1.0] if "aaaaaaaaaa" in t else [0.0, 1.0]) for t in texts]

    asyncio.run(E.fill(conn, two_d, MODEL, {"p": p}, prefixes=PREFIXES))
    items = {int(r["id"]): dict(r) for r in rows(conn, "SELECT * FROM items")}
    groups = {"g1": [items[1], items[2]], "g2": [items[3]], "g3": [{"id": 99, "title": "never embedded", "text": "", "attrs": None}]}
    got = E.group_scores(conn, MODEL, p, groups, prefixes=PREFIXES)
    assert set(got) == {"g1", "g2"}
    assert got["g1"] == pytest.approx(1 / math.sqrt(2)) and got["g2"] == 0.0


def test_group_scores_are_none_while_the_profile_has_no_anchor_vectors(home):
    conn = connect(home)
    add_item(conn, 1, "aa")
    assert E.group_scores(conn, MODEL, P(keywords=["x"]), {"g": [dict(rows(conn, "SELECT * FROM items")[0])]}, prefixes=PREFIXES) is None


class Refusing(Fake):
    """An embedder that refuses, with ``status``, every request holding a text with ``word`` in it."""

    def __init__(self, status: int, word: str = "") -> None:
        super().__init__()
        self.status, self.word = status, word

    async def __call__(self, texts: list[str]) -> list[list[float]]:
        vecs = await super().__call__(texts)
        if any(self.word in t for t in texts):
            raise LLMError(f"http_{self.status}", "input length exceeds the context length", status=self.status,
                           fatal=self.status < 500)
        return vecs


@pytest.mark.parametrize("status", [400, 413, 500])
def test_one_refused_item_does_not_stop_the_others(home, status):
    conn = connect(home)
    for i in range(1, 6):
        add_item(conn, i, f"Request {i}", text="enormous page" if i == 5 else "")
    fake = Refusing(status, "enormous")
    counts = fill(conn, fake, {"p": P(keywords=["automation"])}, batch=2)
    assert [r["item_id"] for r in rows(conn, "SELECT item_id FROM embeddings ORDER BY item_id")] == [1, 2, 3, 4]
    assert counts["skipped"] == 1 and counts["anchors"] >= 1
    assert rows(conn, "SELECT key FROM meta WHERE key LIKE ?", (E.ANCHOR_KEY + "%",))


def test_a_server_that_refuses_everything_still_stops_the_fill(home):
    conn = connect(home)
    for i in range(1, 41):
        add_item(conn, i, f"Request {i}")
    fake = Refusing(400)
    with pytest.raises(LLMError, match="context length"):
        fill(conn, fake, {})
    assert len(fake.calls) == 2  # the batch, then one short text to tell a bad server from a bad text


def test_refused_texts_step_aside_so_that_others_get_their_turn(home):
    conn = connect(home)
    for i in range(1, 13):
        add_item(conn, i, f"Request {i}", text="enormous page" if i > 8 else "")  # the four newest are refused
    fake = Refusing(400, "enormous")
    for _ in range(3):
        fill(conn, fake, {}, limit=4, batch=4)
    assert [r["item_id"] for r in rows(conn, "SELECT item_id FROM embeddings ORDER BY item_id")] == list(range(1, 9))
    conn.execute("UPDATE meta SET value='0' WHERE key LIKE 'embed_refused:%'")  # a day later they are tried again
    fake.word = "no such word"
    fill(conn, fake, {}, limit=4)
    assert len(rows(conn, "SELECT item_id FROM embeddings")) == 12
    assert not rows(conn, "SELECT 1 FROM meta WHERE key LIKE 'embed_refused:%'")
