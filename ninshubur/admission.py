# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Admission records: proof that a source passed the H1-H8 checklist (`ninshubur sources test NAME`).

A passing `sources test` or `sources add` writes one row to the ``admissions`` table. A configured source is fetched
only while its latest record still matches what the config says about it today: the same adapter, the same trust block
and the same host-naming params. Change any of them and the record no longer fits, so the source waits for a new test.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from . import __version__
from .config import TRUST_FIELDS, SourceConfig
from .db import j, one

# Trust keys that are hashed when a source has them, on top of every TRUST_FIELDS key (tier and legal_basis are in it).
EXTRA_TRUST_FIELDS = ("robots_reviewed_status", "robots_reviewed_paths", "robots_reviewed_terms_url")

# Adapter name -> the params that pick which host is fetched. A change to one of these needs a new test (a feed's
# ``feeds`` URLs are its hosts, so adding or changing one does too). Board lists (``params.boards``) are left out on purpose: they sit on the adapter's
# fixed API host, so adding a board does not change which host is asked.
HOST_PARAMS: dict[str, tuple[str, ...]] = {
    "statuspage": ("host",),
    "provider_docs": ("provider",),
    "feed": ("feeds",),
}


@dataclass(frozen=True)
class Record:
    source: str
    record_hash: str
    adapter: str
    reviewer: str
    admitted_at: float
    checks: list[dict]
    how: str
    version: str


def _canonical(src: SourceConfig) -> dict[str, Any]:
    trust = src.trust or {}
    keys = list(TRUST_FIELDS) + [k for k in EXTRA_TRUST_FIELDS if k in trust]
    return {
        "adapter": src.adapter,
        "trust": {k: trust.get(k) for k in keys},
        "host_params": {k: (src.params or {}).get(k) for k in HOST_PARAMS.get(src.adapter, ())},
    }


def record_hash(src: SourceConfig) -> str:
    """sha256 of the canonical JSON of what an admission covers (see the module doc)."""
    return hashlib.sha256(j(_canonical(src)).encode("utf-8")).hexdigest()


def refusal(name: str) -> str:
    return (f"source {name} has no current admission record (never tested, or its trust block changed since); "
            f"run `ninshubur sources test {name}`")


def write(conn: sqlite3.Connection, src: SourceConfig, checks: Iterable[Any], *, how: str, now: float) -> Record:
    """Record that ``src`` passed. ``checks`` are the H1-H8 ``Check`` rows (criterion, ok, detail)."""
    rows = [{"criterion": c.criterion, "ok": bool(c.ok), "detail": c.detail} for c in checks]
    rec = Record(src.name, record_hash(src), src.adapter, str(src.trust.get("reviewed_by") or ""), float(now), rows, how, __version__)
    with conn:
        conn.execute("INSERT INTO admissions(source, record_hash, adapter, reviewer, admitted_at, checks_json, how, version) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (rec.source, rec.record_hash, rec.adapter, rec.reviewer, rec.admitted_at, j(rows), rec.how, rec.version))
    return rec


def latest(conn: sqlite3.Connection, name: str) -> Record | None:
    try:
        row = one(conn, "SELECT * FROM admissions WHERE source=? ORDER BY admitted_at DESC, rowid DESC LIMIT 1", (name,))
    except sqlite3.OperationalError:  # a database from before this version that nothing has migrated yet (Look reads it read-only)
        return None
    if row is None:
        return None
    return Record(row["source"], row["record_hash"], row["adapter"], row["reviewer"], row["admitted_at"],
                  json.loads(row["checks_json"] or "[]"), row["how"], row["version"])


def current(conn: sqlite3.Connection, src: SourceConfig) -> Record | None:
    """The source's latest record if it still matches the config, else None."""
    rec = latest(conn, src.name)
    return rec if rec is not None and rec.record_hash == record_hash(src) else None
