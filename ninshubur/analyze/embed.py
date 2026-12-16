# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings for relevance: how close an item reads to what a profile wants, by meaning rather than by shared words.

The score is the best cosine, clamped at 0, between the item and the profile's anchors: each of its
``example_texts`` and one line of its titles and keywords. Nothing in it is fitted to labels.

Vectors are made by ``LLMClient.embed`` (the local slot only) in ``fill``, which ``ninshubur embed`` runs, and kept
in the ``embeddings`` table with a hash of the exact text they came from; a changed item is embedded again, and
until then it gets no embedding rather than an old one. Anchor vectors are kept in ``meta`` the same way.
Suggestions read the cache and never call a model, so a missing vector only means the lexical formula is used.

Defaults suit nomic-embed-text, which expects a task prefix: ``search_query: `` for anchors and
``search_document: `` for items (``llm.local.embed_query_prefix`` and ``embed_document_prefix``).
"""
from __future__ import annotations

import base64
import hashlib
import math
import sqlite3
from array import array
from collections.abc import Awaitable, Callable, Sequence

from ..config import Config
from ..db import rows, uj
from ..profiles import Profile

MAX_CHARS = 2000  # about 500 tokens: a title, the attributes and the start of the text
BATCH = 32
ANCHOR_KEY = "embed_anchor:"

Embedder = Callable[[list[str]], Awaitable[list[list[float]]]]


# -- vectors ----------------------------------------------------------------------------------------
def pack(vec: Sequence[float]) -> bytes:
    return array("f", vec).tobytes()


def unpack(blob: bytes) -> list[float]:
    out = array("f")
    out.frombytes(blob)
    return out.tolist()


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if not na or not nb:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def similarity(vec: Sequence[float] | None, anchors: Sequence[Sequence[float]]) -> float | None:
    """The best cosine to any anchor, clamped at 0; None without a vector or without anchors."""
    if vec is None or not anchors:
        return None
    return max(0.0, max(cosine(vec, a) for a in anchors))


# -- texts ------------------------------------------------------------------------------------------
def prefixes(cfg: Config) -> tuple[str, str]:
    """(query prefix for anchors, document prefix for items)."""
    return (str(cfg.get("llm", "local", "embed_query_prefix", default="") or ""),
            str(cfg.get("llm", "local", "embed_document_prefix", default="") or ""))


def anchors(profile: Profile) -> list[str]:
    out = [t.strip() for t in profile.example_texts if t and t.strip()]
    parts = []
    if profile.titles:
        parts.append("Roles: " + ", ".join(profile.titles))
    if profile.keywords:
        parts.append("Keywords: " + ", ".join(profile.keywords))
    if parts:
        out.append(". ".join(parts))
    return out


def item_text(item: dict) -> str:
    """The text relevance reads: title, text and the attributes that are strings, capped at ``MAX_CHARS``."""
    attrs = " ".join(str(v) for v in uj(item.get("attrs")).values() if isinstance(v, str))
    return " ".join(p for p in (item.get("title") or "", item.get("text") or "", attrs) if p)[:MAX_CHARS]


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


# -- cache ------------------------------------------------------------------------------------------
def cached(conn: sqlite3.Connection, model: str, items: list[dict], *, prefix: str) -> dict[int, list[float]]:
    """Vectors for the items whose stored hash matches their text now; a changed item is left out."""
    want = {int(it["id"]): text_sha(prefix + item_text(it)) for it in items}
    out: dict[int, list[float]] = {}
    ids = list(want)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = f"SELECT item_id, text_sha, vec FROM embeddings WHERE model=? AND item_id IN ({','.join('?' * len(chunk))})"  # noqa: S608 - only ? placeholders are joined in
        for r in conn.execute(q, [model, *chunk]):
            if r["text_sha"] == want[r["item_id"]]:
                out[r["item_id"]] = unpack(r["vec"])
    return out


def anchor_vectors(conn: sqlite3.Connection, model: str, profile: Profile, *, prefix: str) -> list[list[float]]:
    """The profile's anchor vectors that are cached; an anchor not yet embedded is left out."""
    out = []
    for text in anchors(profile):
        r = conn.execute("SELECT value FROM meta WHERE key=?", (_anchor_key(model, prefix + text),)).fetchone()
        if r:
            out.append(unpack(base64.b64decode(r["value"])))
    return out


def _anchor_key(model: str, text: str) -> str:
    return f"{ANCHOR_KEY}{model}:{text_sha(text)}"


async def _embed(embedder: Embedder, texts: list[str], batch: int) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        chunk = texts[i:i + batch]
        vecs = await embedder(chunk)
        if len(vecs) != len(chunk):
            raise ValueError(f"the embedder was sent {len(chunk)} texts, {len(vecs)} vectors came back")
        out.extend(vecs)
    return out


async def fill(conn: sqlite3.Connection, embedder: Embedder, model: str, profiles: dict[str, Profile], *,
               prefixes: tuple[str, str], batch: int = BATCH, dry_run: bool = False) -> dict[str, int]:
    """Embed every untainted item and every profile anchor that has no vector for its current text.

    Writes each batch as it comes back, so an interrupted run keeps what it finished. ``dry_run`` counts only."""
    query, document = prefixes
    items = [dict(r) for r in rows(conn, "SELECT id, title, text, attrs FROM items WHERE tainted=0 ORDER BY id")]
    have = cached(conn, model, items, prefix=document)
    todo = [it for it in items if int(it["id"]) not in have]
    texts = sorted({query + a for p in profiles.values() for a in anchors(p)})
    new_anchors = [t for t in texts if not conn.execute("SELECT 1 FROM meta WHERE key=?", (_anchor_key(model, t),)).fetchone()]
    counts = {"items": len(todo), "items_cached": len(have), "anchors": len(new_anchors),
              "anchors_cached": len(texts) - len(new_anchors)}
    if dry_run:
        return counts
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        docs = [document + item_text(it) for it in chunk]
        vecs = await _embed(embedder, docs, batch)
        with conn:
            conn.executemany("INSERT OR REPLACE INTO embeddings(item_id, model, vec, text_sha) VALUES (?, ?, ?, ?)",
                             [(int(it["id"]), model, pack(v), text_sha(d)) for it, d, v in zip(chunk, docs, vecs, strict=True)])
    if new_anchors:
        vecs = await _embed(embedder, new_anchors, batch)
        with conn:
            conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                             [(_anchor_key(model, t), base64.b64encode(pack(v)).decode("ascii")) for t, v in zip(new_anchors, vecs, strict=True)])
    return counts
