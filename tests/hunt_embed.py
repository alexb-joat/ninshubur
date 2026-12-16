# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Shared helpers of the embeddings bug hunt (16 Dec round): run ``fill`` on a fake embedder, put a vector or an anchor in
the cache by hand."""
from __future__ import annotations

import asyncio

from ninshubur.analyze import embed as E
from ninshubur.db import rows
from ninshubur.profiles import Profile
from tests.test_embed import MODEL, PREFIXES

NAN, INF = float("nan"), float("inf")


def _run(conn, embedder, profiles, **kw):
    return asyncio.run(E.fill(conn, embedder, MODEL, profiles, prefixes=PREFIXES, **kw))


def _items(conn):
    return [dict(r) for r in rows(conn, "SELECT id, title, text, attrs FROM items")]


def _put(conn, item_id: int, vec, text: str | None = None) -> None:
    """Store a vector for an item as ``fill`` would, for the text it has now."""
    it = next(i for i in _items(conn) if i["id"] == item_id)
    d = PREFIXES[1] + E.item_text(it)
    with conn:
        conn.execute("INSERT OR REPLACE INTO embeddings(item_id, model, vec, text_sha) VALUES (?, ?, ?, ?)",
                     (item_id, MODEL, E.pack(vec), E.text_sha(d)))


def _put_anchor(conn, text: str, vec) -> None:
    import base64
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (E._anchor_key(MODEL, PREFIXES[0] + text), base64.b64encode(E.pack(vec)).decode("ascii")))


def profile(name: str, examples: list[str]):
    return Profile(name=name, example_texts=examples)
