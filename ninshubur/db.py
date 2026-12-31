# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""SQLite store: schema, ordered migrations, 0600 file, WAL, parameterised access only."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .home import data_home

DB_NAME = "ninshubur.db"
ID_NAME = "database.id"  # beside it: which database this folder has had, so an emptied or swapped one is seen

SCHEMA: list[str] = [
    """CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sources (
        name TEXT PRIMARY KEY, adapter TEXT NOT NULL, kind TEXT NOT NULL, params TEXT NOT NULL DEFAULT '{}',
        enabled INTEGER NOT NULL DEFAULT 1,
        tier INTEGER NOT NULL, owner TEXT, owner_url TEXT, terms_url TEXT, licence TEXT, legal_basis TEXT,
        rate_limit TEXT, expected_content_type TEXT, schema_id TEXT, reviewed_by TEXT, reviewed_at REAL,
        review_every_days INTEGER, reputation REAL NOT NULL,
        interval_s INTEGER NOT NULL, base_interval_s INTEGER NOT NULL, max_interval_s INTEGER NOT NULL,
        next_due_at REAL NOT NULL DEFAULT 0, last_run_at REAL, last_change_at REAL, fail_count INTEGER NOT NULL DEFAULT 0,
        health TEXT NOT NULL DEFAULT 'ok', health_reason TEXT, state TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS fetch_state (
        key TEXT PRIMARY KEY, url TEXT NOT NULL, etag TEXT, last_modified TEXT, content_hash TEXT,
        last_fetched_at REAL, last_changed_at REAL, size INTEGER)""",
    """CREATE TABLE IF NOT EXISTS fetches (
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL, url TEXT NOT NULL, status INTEGER,
        bytes INTEGER NOT NULL DEFAULT 0, changed INTEGER NOT NULL DEFAULT 0, duration_ms INTEGER,
        conditional INTEGER NOT NULL DEFAULT 0, boosted INTEGER NOT NULL DEFAULT 0, error TEXT)""",
    """CREATE INDEX IF NOT EXISTS fetches_source_ts ON fetches(source, ts)""",
    """CREATE TABLE IF NOT EXISTS snapshots (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, taken_at REAL NOT NULL, items_json TEXT NOT NULL,
        good INTEGER NOT NULL DEFAULT 1)""",
    """CREATE INDEX IF NOT EXISTS snapshots_source ON snapshots(source, taken_at)""",
    """CREATE TABLE IF NOT EXISTS quarantine (
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL, url_hash TEXT, detector_codes TEXT NOT NULL,
        severity TEXT NOT NULL, excerpt_hash TEXT, action TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS candidates (
        id INTEGER PRIMARY KEY, host TEXT NOT NULL, example_url TEXT, found_in_source TEXT NOT NULL, reason TEXT,
        count INTEGER NOT NULL DEFAULT 1, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'new', UNIQUE(host, found_in_source))""",
    """CREATE TABLE IF NOT EXISTS board_candidates (
        id INTEGER PRIMARY KEY, platform TEXT NOT NULL, board TEXT NOT NULL, company TEXT, example_url TEXT,
        found_in_source TEXT NOT NULL, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'new', status_at REAL, UNIQUE(platform, board COLLATE NOCASE))""",
    """CREATE TABLE IF NOT EXISTS board_mentions (
        platform TEXT NOT NULL, board TEXT NOT NULL, url TEXT NOT NULL, seen_at REAL NOT NULL,
        UNIQUE(platform, board COLLATE NOCASE, url))""",
    """CREATE TABLE IF NOT EXISTS items (
        id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL,
        title TEXT NOT NULL, url TEXT, text TEXT NOT NULL DEFAULT '', published_at REAL,
        first_seen_at REAL NOT NULL, last_seen_at REAL NOT NULL, attrs TEXT NOT NULL DEFAULT '{}', attrs_hash TEXT,
        legal_basis TEXT NOT NULL, person_data INTEGER NOT NULL DEFAULT 0,
        tainted INTEGER NOT NULL DEFAULT 0, taint_codes TEXT NOT NULL DEFAULT '', held INTEGER NOT NULL DEFAULT 0,
        relevance REAL, relevance_parts TEXT, profile TEXT, tier_b TEXT, fetched_at REAL, source_url TEXT)""",
    """CREATE INDEX IF NOT EXISTS items_source_kind ON items(source, kind)""",
    """CREATE INDEX IF NOT EXISTS items_published ON items(published_at)""",
    """CREATE TABLE IF NOT EXISTS item_dates (
        item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE, kind TEXT NOT NULL, at REAL NOT NULL, end_at REAL,
        UNIQUE(item_id, kind, at))""",
    """CREATE TABLE IF NOT EXISTS item_changes (
        id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, at REAL NOT NULL, field TEXT NOT NULL, old TEXT, new TEXT)""",
    """CREATE TABLE IF NOT EXISTS entities (
        id INTEGER PRIMARY KEY, type TEXT NOT NULL, key TEXT UNIQUE NOT NULL, name TEXT NOT NULL, title TEXT,
        company_id INTEGER, domain TEXT, office_city TEXT, country TEXT, tz TEXT, source TEXT NOT NULL, source_ref TEXT,
        source_url TEXT, legal_basis TEXT NOT NULL, fetched_at REAL NOT NULL, retention_until REAL, forgotten_at REAL,
        attrs TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS item_entities (
        item_id INTEGER NOT NULL, entity_id INTEGER NOT NULL, role TEXT NOT NULL DEFAULT 'subject',
        UNIQUE(item_id, entity_id, role))""",
    """CREATE TABLE IF NOT EXISTS signals (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, entity_key TEXT NOT NULL, at REAL NOT NULL,
        window_start REAL, window_end REAL, item_id INTEGER, source TEXT NOT NULL, confidence REAL NOT NULL,
        UNIQUE(kind, entity_key, at, source))""",
    # Derived by companies.rollup(): alias ("name:<slug>", "board:<adapter>:<token>") -> canonical company key.
    # origin is the merge step that decided it: domain, config, profile, manual or name.
    """CREATE TABLE IF NOT EXISTS company_aliases (
        alias TEXT PRIMARY KEY, company_key TEXT NOT NULL, origin TEXT NOT NULL, created_at REAL NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS company_aliases_key ON company_aliases(company_key)""",
    """CREATE TABLE IF NOT EXISTS suggestions (
        id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, profile TEXT, title TEXT NOT NULL,
        steps TEXT NOT NULL, reasons TEXT NOT NULL, evidence TEXT NOT NULL, confidence REAL NOT NULL,
        est_value REAL NOT NULL, est_cost REAL NOT NULL, cost_parts TEXT NOT NULL DEFAULT '{}',
        deadline REAL, best_window_start REAL, best_window_end REAL, expires_at REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'new', held_reason TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
        entity_keys TEXT NOT NULL DEFAULT '[]', item_ids TEXT NOT NULL DEFAULT '[]')""",
    """CREATE INDEX IF NOT EXISTS suggestions_status ON suggestions(status, expires_at)""",
    """CREATE TABLE IF NOT EXISTS feedback (
        id INTEGER PRIMARY KEY, suggestion_id INTEGER NOT NULL, at REAL NOT NULL, status TEXT NOT NULL, reason TEXT,
        outcome TEXT, minutes_spent INTEGER)""",
    """CREATE TABLE IF NOT EXISTS sink_refs (
        suggestion_id INTEGER NOT NULL, sink TEXT NOT NULL, external_id TEXT NOT NULL, pushed_at REAL NOT NULL,
        PRIMARY KEY(suggestion_id, sink))""",
    """CREATE TABLE IF NOT EXISTS budget_ledger (
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, amount REAL NOT NULL, ref TEXT)""",
    """CREATE INDEX IF NOT EXISTS budget_kind_ts ON budget_ledger(kind, ts)""",
    """CREATE TABLE IF NOT EXISTS source_stats (
        source TEXT PRIMARY KEY, alpha REAL NOT NULL, beta REAL NOT NULL, prior_alpha REAL NOT NULL, prior_beta REAL NOT NULL,
        items_total INTEGER NOT NULL DEFAULT 0, items_relevant INTEGER NOT NULL DEFAULT 0,
        accepted INTEGER NOT NULL DEFAULT 0, dismissed INTEGER NOT NULL DEFAULT 0, ignored INTEGER NOT NULL DEFAULT 0,
        parse_ok INTEGER NOT NULL DEFAULT 0, parse_fail INTEGER NOT NULL DEFAULT 0, taint_events INTEGER NOT NULL DEFAULT 0,
        last_reward_at REAL, last_decay_at REAL)""",
    """CREATE TABLE IF NOT EXISTS boosts (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, reason TEXT NOT NULL, requested_at REAL NOT NULL,
        run_after REAL NOT NULL, done_at REAL, trigger_item INTEGER)""",
    """CREATE TABLE IF NOT EXISTS robots (
        host TEXT PRIMARY KEY, body TEXT NOT NULL DEFAULT '', fetched_at REAL NOT NULL, status INTEGER, crawl_delay REAL)""",
    """CREATE TABLE IF NOT EXISTS geocache (q TEXT PRIMARY KEY, lat REAL, lon REAL, display TEXT, fetched_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS embeddings (item_id INTEGER NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL,
        PRIMARY KEY(item_id, model))""",
    """CREATE TABLE IF NOT EXISTS calibration (kind TEXT PRIMARY KEY, multiplier REAL NOT NULL DEFAULT 1.0,
        accepted INTEGER NOT NULL DEFAULT 0, dismissed INTEGER NOT NULL DEFAULT 0, won INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS taint_events (id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL,
        severity TEXT NOT NULL, codes TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS taint_events_source_ts ON taint_events(source, ts)""",
    # One row per model run (task 'qualify'). No prompt or reply text: what was asked of which model, how many
    # subjects, what it cost, how it ended ('done', or 'stopped:<cause>').
    """CREATE TABLE IF NOT EXISTS llm_runs (
        id INTEGER PRIMARY KEY, task TEXT NOT NULL, profile TEXT NOT NULL, slot TEXT NOT NULL, model TEXT NOT NULL,
        prompt_hash TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL, status TEXT NOT NULL DEFAULT 'running',
        subjects INTEGER NOT NULL DEFAULT 0, answered INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
        unchanged INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0, usd REAL NOT NULL DEFAULT 0, max_usd REAL)""",
    # One row per subject and run. status 'ok' carries a label that passed the grounding check; 'failed' carries
    # the cause in error. cited: the evidence line numbers the model named; item_ids: the item behind each line
    # shown, in line order. evidence_hash and prompt_hash say what exactly was asked.
    """CREATE TABLE IF NOT EXISTS qualifications (
        id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES llm_runs(id), profile TEXT NOT NULL,
        subject_key TEXT NOT NULL, subject_name TEXT NOT NULL, model TEXT NOT NULL, prompt_hash TEXT NOT NULL,
        evidence_hash TEXT NOT NULL, status TEXT NOT NULL, label TEXT, cited TEXT NOT NULL DEFAULT '[]',
        item_ids TEXT NOT NULL DEFAULT '[]', reason TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 1,
        input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0, usd REAL NOT NULL DEFAULT 0,
        latency_ms INTEGER, created_at REAL NOT NULL, UNIQUE(run_id, subject_key))""",
    """CREATE INDEX IF NOT EXISTS qualifications_asked
        ON qualifications(profile, model, prompt_hash, subject_key, evidence_hash)""",
    # The do-not-collect list written by ``ninshubur forget``: salted hashes of forgotten names, domains and keys
    # (erase.py). No name is stored; ingest skips an entity whose hash is here.
    """CREATE TABLE IF NOT EXISTS forgotten (mark TEXT PRIMARY KEY, type TEXT NOT NULL, at REAL NOT NULL)""",
    # One row per passing admission checklist (admission.py): which source, a hash of what it was admitted on (adapter,
    # trust block, host-naming params), who reviewed, the H1-H8 rows, and how ('sources test', 'sources add', 'demo').
    """CREATE TABLE IF NOT EXISTS admissions (
        source TEXT NOT NULL, record_hash TEXT NOT NULL, adapter TEXT NOT NULL, reviewer TEXT NOT NULL DEFAULT '',
        admitted_at REAL NOT NULL, checks_json TEXT NOT NULL DEFAULT '[]', how TEXT NOT NULL, version TEXT NOT NULL DEFAULT '')""",
    """CREATE INDEX IF NOT EXISTS admissions_source_at ON admissions(source, admitted_at)""",
    # What each entry of a feed showed when it last changed (resultfeed.py): a hash, no text.
    """CREATE TABLE IF NOT EXISTS feed_entries (feed TEXT NOT NULL, id TEXT NOT NULL, hash TEXT NOT NULL, updated REAL NOT NULL,
        PRIMARY KEY (feed, id))""",
]

# (table, statement) pairs applied once each, in order, after SCHEMA. Add to the end only.
MIGRATIONS: list[tuple[str, str]] = [
    ("entities", "ALTER TABLE entities ADD COLUMN handle TEXT"),
    ("entities", "ALTER TABLE entities ADD COLUMN seen_events INTEGER NOT NULL DEFAULT 0"),
    ("entities", "ALTER TABLE entities ADD COLUMN company TEXT"),
    ("entities", "ALTER TABLE entities ADD COLUMN role TEXT"),
    # 7: the 0-100 score of `qualify --rank` (NULL for answers asked without it, and for failed ones)
    ("qualifications", "ALTER TABLE qualifications ADD COLUMN fit INTEGER"),
    ("embeddings", "ALTER TABLE embeddings ADD COLUMN text_sha TEXT"),
    # 9: the version of the code that last read this answer to the end (NULL: nobody has)
    ("fetch_state", "ALTER TABLE fetch_state ADD COLUMN read_by TEXT"),
    # 10: when a complete reading of its board first came without this job (NULL: still listed, or not known)
    ("items", "ALTER TABLE items ADD COLUMN gone_at REAL"),
    # 11: what of a model call's cost is this program's own estimate, because the real figure is not known
    ("budget_ledger", "ALTER TABLE budget_ledger ADD COLUMN estimated INTEGER NOT NULL DEFAULT 0"),
    ("llm_runs", "ALTER TABLE llm_runs ADD COLUMN usd_estimated REAL NOT NULL DEFAULT 0"),
    ("qualifications", "ALTER TABLE qualifications ADD COLUMN usd_estimated REAL NOT NULL DEFAULT 0"),
]

SCHEMA_VERSION = 11  # 3: company_aliases; 4: llm_runs, qualifications; 5: forgotten; 6: board_candidates, board_mentions;
#                     7: qualifications.fit; 8: embeddings.text_sha; 9: fetch_state.read_by; 10: items.gone_at;
#                     11: budget_ledger.estimated, usd_estimated in llm_runs and qualifications


def db_path(home: Path | None = None) -> Path:
    return (home or data_home()) / DB_NAME


def _private(path: Path) -> None:
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _write_ahead(conn: sqlite3.Connection) -> None:
    """``journal_mode=WAL``, tried for up to 30 s: while another program makes the same new database, SQLite refuses this
    one change at once, whatever the connection's timeout."""
    until = time.monotonic() + 30
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() > until:
                raise
            time.sleep(0.02)


def connect(home: Path | None = None, path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    if not existed:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
    else:  # before SQLite opens it: -wal and -shm are made with this file's mode. The owner's own bits stay as they are
        with contextlib.suppress(OSError):
            if os.name == "posix" and (held := path.stat().st_mode) & 0o077:
                os.chmod(path, held & 0o700)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        _write_ahead(conn)
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA secure_delete=ON")  # a deleted row is overwritten with zeros, not left in a free page
        migrate(conn)
        if path.name == DB_NAME:
            _note_id(conn, path.with_name(ID_NAME))
    except BaseException:
        conn.close()  # Windows neither moves nor deletes a file that is still open, and moving a damaged one away is the way out
        raise
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            _private(p)
    return conn


def _note_id(conn: sqlite3.Connection, beside: Path) -> None:
    """Give the database an id and, where the folder has none on file, write it there. An id already on file is never
    replaced: a fresh database made where the old one was emptied or removed must not look like the old one."""
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('database_id', lower(hex(randomblob(16))))")
    try:
        if beside.is_file() and beside.read_bytes().strip():
            return
        part = beside.with_name(f"{beside.name}.{os.getpid()}.part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            row = conn.execute("SELECT value FROM meta WHERE key='database_id'").fetchone()
            fh.write(f"{row[0]}\n")
        os.replace(part, beside)  # whole or not at all
    except OSError:
        pass  # a full or read-only folder has its own health line; the database still opens


def connect_readonly(home: Path | None = None, path: Path | None = None) -> sqlite3.Connection:
    """Open an existing database to read it and nothing else: the file is never created, migrated, chmodded or written.

    Raises ``FileNotFoundError`` when there is no file. The connection is ``mode=ro`` with ``query_only`` on, so a
    write through it raises. Beside a live WAL database (a ``-wal`` or ``-shm`` file exists: some process has it
    open) it reads under SQLite's own locking, and sees only what that process has committed. With no such file no
    process has it open in WAL mode, and opening it ``mode=ro`` would still make a ``-wal`` and a ``-shm`` that this
    read-only connection cannot clean up; so it is opened ``immutable``, which takes no locks and creates nothing.
    If a writer opens the file in the instant between the check and the end of a read, that read may fail or see a mix
    of states; it never writes.
    """
    path = path or db_path(home)
    if not path.is_file():
        raise FileNotFoundError(path)
    live = any(Path(str(path) + s).exists() for s in ("-wal", "-shm", "-journal"))
    uri = path.resolve().as_uri() + ("?mode=ro" if live else "?mode=ro&immutable=1")
    conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=30000")
    except BaseException:
        conn.close()
        raise
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """The write lock is held from the first statement: two programs at the first start each made the tables, and SQLite
    refused one of them with "database schema has changed"."""
    with transaction(conn):
        for stmt in SCHEMA:
            conn.execute(stmt)
        done = {r["value"] for r in conn.execute("SELECT value FROM meta WHERE key LIKE 'migration:%'")}
        for i, (table, stmt) in enumerate(MIGRATIONS):
            tag = f"{i}:{table}"
            if tag in done:
                continue
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (f"migration:{i}", tag))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))


# --- small helpers used across modules ------------------------------------------------------
def j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=_default)


def _default(o: Any) -> Any:
    if isinstance(o, (set, frozenset, tuple)):
        return sorted(o) if isinstance(o, (set, frozenset)) else list(o)
    if hasattr(o, "__dict__"):
        return o.__dict__
    return str(o)


def uj(s: str | None, default: Any = None) -> Any:
    if not s:
        return default if default is not None else {}
    try:
        return json.loads(s)
    except ValueError:
        return default if default is not None else {}


@contextlib.contextmanager
def write_lock(conn: sqlite3.Connection) -> Iterator[None]:
    """One transaction that no other program can write into the middle of. Inside a transaction that is already open it adds
    nothing: that one has its own end."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def ledger_add(conn: sqlite3.Connection, kind: str, amount: float, ref: str | None = None, ts: float | None = None,
               *, estimated: bool = False) -> int:
    cur = conn.execute("INSERT INTO budget_ledger(ts, kind, amount, ref) VALUES (?,?,?,?)",
                       (ts if ts is not None else time.time(), kind, float(amount), ref))
    if estimated:
        conn.execute("UPDATE budget_ledger SET estimated=1 WHERE id=?", (cur.lastrowid,))
    return int(cur.lastrowid or 0)


def ledger_sum(conn: sqlite3.Connection, kind: str, since: float) -> float:
    row = conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM budget_ledger WHERE kind=? AND ts>=?", (kind, since)).fetchone()
    return float(row["s"]) if row else 0.0


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """All the writes inside, or none. The write lock is taken first, so what is read inside is still true when it is
    written. Inside a caller's transaction it joins that one."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:  # SQLite ends some failed transactions itself (a full disk)
            conn.execute("ROLLBACK")
        raise


def ledger_estimated(conn: sqlite3.Connection, kind: str, since: float) -> float:
    """The part of ``ledger_sum`` that is this program's own estimate. 0 on a database without that column, opened read-only."""
    try:
        row = conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM budget_ledger WHERE kind=? AND ts>=? AND estimated=1",
                           (kind, since)).fetchone()
    except sqlite3.OperationalError:
        return 0.0
    return float(row["s"]) if row else 0.0


# SQLite keeps a value of the wrong type as it is given (text in a column of numbers), and the code that reads it then fails
# for every source. These are the columns of ``sources`` the code counts or parses, by what may stand in them.
_SOURCE_TYPES = (
    (("enabled", "tier", "reputation", "interval_s", "base_interval_s", "max_interval_s", "next_due_at", "fail_count",
      "created_at", "updated_at"), "'integer','real'"),
    (("review_every_days", "reviewed_at", "last_run_at", "last_change_at"), "'integer','real','null'"),
    (("params", "state", "health", "adapter"), "'text'"),
    (("health_reason",), "'text','null'"),
)
_SOURCE_COLUMNS = [(c, f"typeof({c}) IN ({kinds})") for columns, kinds in _SOURCE_TYPES for c in columns]
# Put ``name NOT IN (UNREADABLE_SOURCES)`` in a query that reads those columns. The rows stay in the database as they are.
UNREADABLE_SOURCES = "SELECT name FROM sources WHERE NOT (" + " AND ".join(ok for _, ok in _SOURCE_COLUMNS) + ")"  # noqa: S608


def unreadable_sources(conn: sqlite3.Connection) -> dict[str, str]:
    """``{source: column}`` for every source whose row holds a value of the wrong type."""
    case = " ".join(f"WHEN NOT {ok} THEN '{c}'" for c, ok in _SOURCE_COLUMNS)
    found = conn.execute(f"SELECT name, CASE {case} END FROM sources ORDER BY name").fetchall()  # noqa: S608 — fixed SQL fragments, values go as parameters
    return {r[0]: r[1] for r in found if r[1] is not None}


def unreadable_text(name: str, column: str) -> str:
    return (f"source {name}: its row in the database has a value of the wrong type in {column}, so it is left out until "
            "that is put right. Nothing was deleted; the other sources go on.")


def rows(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def one(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> dict | None:
    r = conn.execute(sql, tuple(params)).fetchone()
    return dict(r) if r else None
