# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings bug hunt: refit edges, anchors without text, anchors changing mid-fill, and a seeded random loop over `fill`."""
from __future__ import annotations

import random

from ninshubur.analyze import embed as E
from ninshubur.db import connect
from tests.hunt_embed import _items, _run, profile
from tests.test_embed import MODEL, PREFIXES, Fake, P, Spread, _daemon_app, _many, add_item, fill  # noqa: F401


def test_refit_at_exactly_ten_percent_waits_and_one_more_refits_on_both_sides(home):
    conn = connect(home)
    _many(conn, 100)
    p = P(keywords=["alpha"])
    emb = Spread()
    assert _run(conn, emb, {"p": p})["scales"] == 1
    _many(conn, 10, start=101)  # exactly +10%
    assert _run(conn, emb, {"p": p})["scales"] == 0
    _many(conn, 1, start=111)  # 111 vs 100: more than 10%
    assert _run(conn, emb, {"p": p})["scales"] == 1
    # shrink: the fit holds n=111; 100 left is -9.9%, 99 left is -10.8%
    with conn:
        conn.execute("DELETE FROM embeddings WHERE item_id > 100")
        conn.execute("DELETE FROM items WHERE id > 100")
    assert E.fit_scales(conn, MODEL, {"p": p}, prefixes=PREFIXES) == 0
    with conn:
        conn.execute("DELETE FROM embeddings WHERE item_id > 99")
        conn.execute("DELETE FROM items WHERE id > 99")
    assert E.fit_scales(conn, MODEL, {"p": p}, prefixes=PREFIXES) == 1


def test_a_profile_whose_scale_can_never_be_fitted_does_not_read_every_vector_each_tick(home):
    conn = connect(home)
    _many(conn, 20)  # fewer than MIN_SCALE_ITEMS
    p = P(keywords=["alpha"])
    emb = Spread()
    _run(conn, emb, {"p": p})
    seen = []
    orig = E.cached
    E.cached = lambda *a, **k: (seen.append(1), orig(*a, **k))[1]
    try:
        for _ in range(3):
            _run(conn, emb, {"p": p})
    finally:
        E.cached = orig
    # fill itself reads the cache once per call; the refit must not add a second full read each time
    assert len(seen) <= 3


def test_a_scale_is_stored_for_the_anchors_the_fill_started_with(home):
    conn = connect(home)
    _many(conn, 60)
    p = P(keywords=["alpha"])

    class Edits(Spread):
        async def __call__(self, texts):
            p.keywords = ["beta"]  # the profile file changes while the daemon is embedding
            return await super().__call__(texts)

    _run(conn, Edits(), {"p": p})
    s = E.scale(conn, MODEL, p, prefix=PREFIXES[0])
    if s is not None:  # whatever is stored must have come from the anchors it claims
        assert E.anchor_vectors(conn, MODEL, p, prefix=PREFIXES[0]), "scale stored without vectors for its anchors"


def test_a_profile_without_anchor_text_embeds_nothing_and_fits_nothing(home):
    conn = connect(home)
    _many(conn, 60)
    emb = Spread()
    empty = P()
    blank = P(example_texts=["", "   "], titles=[], keywords=[])
    counts = _run(conn, emb, {"e": empty, "b": blank})
    assert counts["anchors"] == 0 and counts["scales"] == 0
    assert all(t.strip() not in ("q:", "") for t in emb.sent)
    assert E.group_scores(conn, MODEL, empty, {"g": _items(conn)}, prefixes=PREFIXES) is None
    assert E.scale(conn, MODEL, empty, prefix=PREFIXES[0]) is None


def test_two_profiles_with_one_anchor_embed_it_once_and_each_gets_a_scale(home):
    conn = connect(home)
    _many(conn, 60)
    emb = Spread()
    a, b = profile("a", ["same anchor"]), profile("b", ["same anchor"])
    counts = _run(conn, emb, {"a": a, "b": b})
    assert counts["anchors"] == 1 and counts["scales"] == 2
    assert emb.sent.count("q: same anchor") == 1


def test_fill_random_loop_keeps_scores_in_range_and_never_raises(home):
    rng = random.Random(1216)
    conn = connect(home)
    nxt = 1
    profiles = {"p": P(keywords=["alpha"])}

    class Rand(Fake):
        async def __call__(self, texts):
            return [[rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)] for _ in texts]

    emb = Rand()
    for _ in range(12):
        k = rng.randrange(0, 40)
        _many(conn, k, start=nxt)
        nxt += k
        if rng.random() < 0.3:
            profiles["p"] = P(keywords=[rng.choice(["alpha", "beta", "gamma"])], example_texts=rng.choice([[], ["x"]]))
        _run(conn, emb, profiles, limit=rng.choice([None, 0, 5, 30]))
        s = E.scale(conn, MODEL, profiles["p"], prefix=PREFIXES[0])
        anc = E.anchor_vectors(conn, MODEL, profiles["p"], prefix=PREFIXES[0])
        if s:
            assert s[0] < s[1]
            vecs = E.cached(conn, MODEL, _items(conn), prefix=PREFIXES[1])
            for v in vecs.values():
                r = E.rescale(E.similarity(v, anc), s)
                assert r is not None and 0.0 <= r <= 1.0


def test_a_try_that_found_no_scale_is_remembered_until_the_vectors_move_or_the_anchors_change(home):
    conn = connect(home)
    _many(conn, 20)
    p = P(keywords=["alpha"])
    emb = Spread()
    assert _run(conn, emb, {"p": p})["scales"] == 0
    assert E.scale(conn, MODEL, p, prefix=PREFIXES[0]) is None
    assert E.fit_scales(conn, MODEL, {"p": p}, prefixes=PREFIXES) == 0
    _many(conn, 40, start=21)  # now enough items: the vectors moved by far more than 10%
    assert _run(conn, emb, {"p": p})["scales"] == 1
    assert E.scale(conn, MODEL, p, prefix=PREFIXES[0]) is not None


def test_a_profile_without_anchor_text_is_not_looked_at_again_each_tick(home):
    conn = connect(home)
    _many(conn, 60)
    _run(conn, Spread(), {"e": P()})
    seen = []
    orig = E.cached
    E.cached = lambda *a, **k: (seen.append(1), orig(*a, **k))[1]
    try:
        _run(conn, Spread(), {"e": P()})
    finally:
        E.cached = orig
    assert len(seen) == 1  # fill's own read only
