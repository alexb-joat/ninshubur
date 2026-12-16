# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Embeddings for relevance: how close an item reads to what a profile wants, by meaning rather than by shared words.

The score is the best cosine, clamped at 0, between the item and the profile's anchors: each of its
``example_texts`` and one line of its titles and keywords. Nothing in it is fitted to labels.

Vectors are made by ``LLMClient.embed`` (the local slot only) in ``fill``, which ``ninshubur embed`` runs, and kept
in the ``embeddings`` table with a hash of the exact text they came from; a changed item is embedded again, and
until then it gets no embedding rather than an old one. Anchor vectors are kept in ``meta`` the same way.
Suggestions read the cache and never call a model, so a missing vector only means the lexical formula is used.

A raw cosine says little on its own: nomic-embed-text puts almost every item between about 0.5 and 0.75 of any anchor,
so fed straight into the formula it lifts everything past the threshold. Each profile's score is therefore rescaled
against that profile's own spread over the stored items: its median maps to 0 and its 99th percentile to 1, clamped.
``fill`` fits the scale (``fit_scale``) and keeps it in ``meta`` with a hash of the anchors it came from; it fits again
when the anchors change or the stored vectors grew by more than ``REFIT_GROWTH`` since. A profile without a scale gets
no embedding, so the lexical formula applies. The scale is fitted on unlabelled items only, never on a person's labels.

Defaults suit nomic-embed-text, which expects a task prefix: ``search_query: `` for anchors and
``search_document: `` for items (``llm.local.embed_query_prefix`` and ``embed_document_prefix``).
"""
from __future__ import annotations

import base64
import hashlib
import json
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
SCALE_KEY = "embed_scale:"
MIN_SCALE_ITEMS = 50  # fewer stored vectors than this fit no scale
SCALE_LOW, SCALE_HIGH = 0.50, 0.99  # the quantiles that map to 0 and 1
REFIT_GROWTH = 0.10  # refit once the stored vectors grew (or shrank) by more than this share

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


def _quantile(xs: Sequence[float], q: float) -> float:
    """Nearest-rank quantile of sorted ``xs``."""
    return xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))]


def fit_scale(raws: Sequence[float]) -> tuple[float, float] | None:
    """(low, high): the median and 99th percentile of a profile's raw similarities; None for too few or no spread."""
    if len(raws) < MIN_SCALE_ITEMS:
        return None
    xs = sorted(raws)
    lo, hi = _quantile(xs, SCALE_LOW), _quantile(xs, SCALE_HIGH)
    return (lo, hi) if hi - lo > 1e-6 else None


def rescale(raw: float | None, scale: tuple[float, float] | None) -> float | None:
    """``raw`` placed on the profile's own spread: low and below 0, high and above 1. None without either."""
    if raw is None or scale is None:
        return None
    lo, hi = scale
    return max(0.0, min(1.0, (raw - lo) / (hi - lo)))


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


def _scale_key(model: str, profile: Profile) -> str:
    return f"{SCALE_KEY}{model}:{profile.name}"


def _anchors_sha(profile: Profile, prefix: str) -> str:
    return text_sha("\n".join(prefix + a for a in anchors(profile)))


def _scale_row(conn: sqlite3.Connection, model: str, profile: Profile) -> dict | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (_scale_key(model, profile),)).fetchone()
    return json.loads(r["value"]) if r else None


def scale(conn: sqlite3.Connection, model: str, profile: Profile, *, prefix: str) -> tuple[float, float] | None:
    """The profile's stored (low, high), or None when there is none or it came from other anchors."""
    row = _scale_row(conn, model, profile)
    if not row or row.get("anchors") != _anchors_sha(profile, prefix):
        return None
    return float(row["lo"]), float(row["hi"])


def store_scale(conn: sqlite3.Connection, model: str, profile: Profile, fitted: tuple[float, float], *, n: int,
                prefix: str) -> None:
    value = json.dumps({"lo": fitted[0], "hi": fitted[1], "n": n, "anchors": _anchors_sha(profile, prefix)})
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (_scale_key(model, profile), value))


def _stored_count(conn: sqlite3.Connection, model: str) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM embeddings WHERE model=?", (model,)).fetchone()[0])


def fit_scales(conn: sqlite3.Connection, model: str, profiles: dict[str, Profile], *, prefixes: tuple[str, str],
               force: bool = False) -> int:
    """Fit the scale of each profile whose scale is missing, from other anchors, or older than ``REFIT_GROWTH``
    worth of stored vectors. Returns how many were (re)fitted."""
    query, document = prefixes
    n_now = _stored_count(conn, model)
    due = []
    for p in profiles.values():
        row = _scale_row(conn, model, p)
        stale = (not row or row.get("anchors") != _anchors_sha(p, query)
                 or abs(n_now - int(row.get("n") or 0)) > REFIT_GROWTH * max(1, int(row.get("n") or 0)))
        if force or stale:
            due.append(p)
    if not due:
        return 0
    items = [dict(r) for r in rows(conn, "SELECT id, title, text, attrs FROM items WHERE tainted=0")]
    vecs = list(cached(conn, model, items, prefix=document).values())
    unit = [_unit(v) for v in vecs]
    fitted = 0
    for p in due:
        anc = [_unit(a) for a in anchor_vectors(conn, model, p, prefix=query)]
        if not anc:
            continue
        raws = [max(0.0, max(sum(x * y for x, y in zip(v, a, strict=True)) for a in anc)) for v in unit if v]
        f = fit_scale(raws)
        if f is not None:
            store_scale(conn, model, p, f, n=n_now, prefix=query)
            fitted += 1
    return fitted


def group_scores(conn: sqlite3.Connection, model: str, profile: Profile, groups: dict[str, list[dict]], *,
                 prefixes: tuple[str, str]) -> dict[str, float] | None:
    """Each group's best raw cosine to the profile's anchors over its items with a current vector, for ordering
    groups (the qualifier's subjects); a group with no such item is left out. None while no anchor has a vector.
    Raw, not rescaled: the order is the same, and the rescale's clamps would only add ties."""
    query, document = prefixes
    anc = [_unit(a) for a in anchor_vectors(conn, model, profile, prefix=query)]
    if not anc:
        return None
    vecs = cached(conn, model, [it for g in groups.values() for it in g], prefix=document)
    out: dict[str, float] = {}
    for key, g in groups.items():
        sims = [max(0.0, max(sum(x * y for x, y in zip(u, a, strict=True)) for a in anc))
                for it in g if int(it["id"]) in vecs and (u := _unit(vecs[int(it["id"])]))]
        if sims:
            out[key] = max(sims)
    return out


def _unit(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else []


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
               prefixes: tuple[str, str], batch: int = BATCH, dry_run: bool = False,
               limit: int | None = None) -> dict[str, int]:
    """Embed every untainted item and every profile anchor that has no vector for its current text, then fit the
    profiles' scales that are due (``fit_scales``).

    ``limit`` embeds at most that many items, newest first; the rest wait for the next fill. Writes each batch as it
    comes back, so an interrupted run keeps what it finished. ``dry_run`` counts only and fits nothing (no ``scales``)."""
    query, document = prefixes
    items = [dict(r) for r in rows(conn, "SELECT id, title, text, attrs FROM items WHERE tainted=0 ORDER BY id DESC")]
    have = cached(conn, model, items, prefix=document)
    todo = [it for it in items if int(it["id"]) not in have]
    if limit is not None:
        todo = todo[:max(0, limit)]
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
    counts["scales"] = fit_scales(conn, model, profiles, prefixes=prefixes)
    return counts
