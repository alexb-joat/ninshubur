# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings bug hunt: odd, ragged and non-finite vectors, the scale fit and a damaged scale row."""
from __future__ import annotations

import math

import pytest

from ninshubur.analyze import embed as E
from ninshubur.db import connect, rows
from tests.hunt_embed import INF, NAN, _items, _put, _run
from tests.test_embed import MODEL, PREFIXES, Fake, P, Spread, _daemon_app, _many, add_item, fill  # noqa: F401


def test_similarity_of_a_nan_or_zero_or_empty_vector_is_never_nan():
    for bad in ([NAN, 1.0], [0.0, 0.0], [], [INF, 1.0]):
        got = E.similarity(bad, [[1.0, 0.0]]) if len(bad) == 2 else E.similarity(bad, [[]])
        assert got is not None and not math.isnan(got) and 0.0 <= got <= 1.0


def test_a_nan_anchor_does_not_hide_a_good_anchor():
    assert E.similarity([1.0, 0.0], [[NAN, NAN], [1.0, 0.0]]) == pytest.approx(1.0)
    assert E.similarity([1.0, 0.0], [[1.0, 0.0], [NAN, NAN]]) == pytest.approx(1.0)


def test_a_vector_of_another_length_than_the_anchors_is_skipped_not_a_traceback(home):
    conn = connect(home)
    _many(conn, 60)
    p = P(keywords=["alpha"])
    _run(conn, Spread(), {"p": p})
    _put(conn, 3, [1.0, 0.0, 0.0])  # a model change under the same name left one 3-long vector among 2-long ones
    E.fit_scales(conn, MODEL, {"p": p}, prefixes=PREFIXES, force=True)  # does not raise
    items = _items(conn)
    got = E.group_scores(conn, MODEL, p, {"g": items}, prefixes=PREFIXES)
    assert got is not None and "g" in got


def test_similarity_of_vectors_of_different_lengths_is_a_plain_miss():
    assert E.similarity([1.0, 0.0, 0.0], [[1.0, 0.0]]) in (None, 0.0)


def test_nan_vectors_do_not_poison_the_fitted_scale(home):
    conn = connect(home)
    _many(conn, 60)
    p = P(keywords=["alpha"])
    _run(conn, Spread(), {"p": p})
    for i in range(1, 11):
        _put(conn, i, [NAN, NAN])
    E.fit_scales(conn, MODEL, {"p": p}, prefixes=PREFIXES, force=True)
    s = E.scale(conn, MODEL, p, prefix=PREFIXES[0])
    assert s is not None and all(math.isfinite(x) for x in s) and s[0] < s[1]


def test_a_nan_raw_score_rescales_to_nothing_not_to_one():
    assert E.rescale(NAN, (0.2, 0.8)) in (None, 0.0)


def test_fit_scale_edges():
    assert E.fit_scale([]) is None
    assert E.fit_scale([0.5] * E.MIN_SCALE_ITEMS) is None
    assert E.fit_scale([NAN] * E.MIN_SCALE_ITEMS) is None
    xs = [i / 100 for i in range(100)] + [NAN]
    f = E.fit_scale(xs)
    assert f is None or all(math.isfinite(v) for v in f)
    assert E.fit_scale(list(reversed([i / 100 for i in range(100)]))) == E.fit_scale([i / 100 for i in range(100)])


def test_rescale_never_divides_by_zero_or_leaves_zero_to_one():
    for lo, hi in ((0.5, 0.5), (0.7, 0.2)):
        got = E.rescale(0.6, (lo, hi))
        assert got is None or 0.0 <= got <= 1.0


def test_a_corrupt_scale_row_is_refitted_not_a_traceback(home):
    conn = connect(home)
    _many(conn, 60)
    p = P(keywords=["alpha"])
    _run(conn, Spread(), {"p": p})
    key = E._scale_key(MODEL, p)
    for bad in ("not json", "[1, 2]", '{"lo": "x"}', "null", '{"n": "many", "anchors": "x"}'):
        with conn:
            conn.execute("UPDATE meta SET value=? WHERE key=?", (bad, key))
        assert E.scale(conn, MODEL, p, prefix=PREFIXES[0]) is None
        assert E.fit_scales(conn, MODEL, {"p": p}, prefixes=PREFIXES) == 1
        assert E.scale(conn, MODEL, p, prefix=PREFIXES[0]) is not None


def test_a_zero_length_or_nan_vector_from_the_embedder_is_not_stored_as_a_good_one(home):
    conn = connect(home)
    _many(conn, 3)

    async def odd(texts):
        return [[], [NAN, NAN], [1.0, 0.0]][:len(texts)]

    try:
        _run(conn, odd, {})
    except ValueError:
        pass
    stored = {r["item_id"]: E.unpack(r["vec"]) for r in rows(conn, "SELECT item_id, vec FROM embeddings")}
    assert all(v and all(math.isfinite(x) for x in v) for v in stored.values())


def test_vectors_of_different_lengths_in_one_reply_are_refused(home):
    conn = connect(home)
    _many(conn, 2)

    async def ragged(texts):
        return [[1.0, 2.0], [1.0, 2.0, 3.0]][:len(texts)]

    try:
        _run(conn, ragged, {})
    except ValueError:
        pass
    assert len({len(E.unpack(r["vec"])) for r in rows(conn, "SELECT vec FROM embeddings")}) <= 1


def test_fill_counts_the_vectors_it_did_not_store(home):
    conn = connect(home)
    _many(conn, 3)

    async def odd(texts):
        return [[1.0, 0.0], [NAN, 1.0], [2.0, 1.0]][:len(texts)]

    counts = _run(conn, odd, {})
    assert counts["skipped"] == 1 and len(rows(conn, "SELECT * FROM embeddings")) == 2
    assert _run(conn, odd, {}, dry_run=True)["items"] == 1  # the skipped one is asked again next time


def test_a_model_of_another_size_under_the_same_name_remakes_the_anchors_and_then_the_items(home):
    conn = connect(home)
    _many(conn, 60)
    p = {"p": P(keywords=["alpha"])}
    _run(conn, Fake(), p)

    class Longer(Fake):
        async def __call__(self, texts):
            return [[*v, 1.0] for v in await super().__call__(texts)]

    _many(conn, 5, start=61)
    longer = Longer()
    assert _run(conn, longer, p)["anchors"] == 1 and len(longer.sent) == 6   # the five new items and the one anchor
    assert [len(a) for a in E.anchor_vectors(conn, MODEL, p["p"], prefix=PREFIXES[0])] == [3]
    assert _run(conn, longer, p)["items"] == 60   # the other size's vectors are made again, once
    got = E.cached(conn, MODEL, _items(conn), prefix=PREFIXES[1])
    assert [len(got), {len(v) for v in got.values()}] == [65, {3}]
    assert (again := _run(conn, longer, p))["items"] == 0 and again["anchors"] == 0
