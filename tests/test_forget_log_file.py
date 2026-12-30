# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``forget`` and SQLite's write-ahead log: deleted rows stay readable in ``ninshubur.db-wal`` until the log is emptied, which
a reader in another program holds up. ``forget`` then says it isn't finished, and the crawler or ``sweep`` finishes it."""
from __future__ import annotations

import sqlite3

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.db import one
from tests.conftest import NOW, SAMPLE_ROUTES, Env, write_config, write_profiles

DAY = 86400.0


@pytest.fixture
def env(home, monkeypatch):
    monkeypatch.setattr(erase, "FLUSH_WAIT_S", 0.1, raising=False)
    write_config(home)
    write_profiles(home)
    e = Env(home, dict(SAMPLE_ROUTES))
    e.run_once()
    return e


@pytest.fixture
def reader(home, env):
    """Another program in the middle of a read, as the page or the explorer is while it builds an answer."""
    conn = sqlite3.connect(home / "ninshubur.db", isolation_level=None)
    conn.execute("BEGIN")
    conn.execute("SELECT COUNT(*) FROM entities").fetchone()
    yield conn
    conn.close()


def _on_disk(home, name=b"Jane Doe"):
    return [p.name for p in sorted(home.glob("ninshubur.db*")) if name in p.read_bytes()]


def _pending(conn):
    return one(conn, "SELECT value FROM meta WHERE key='wal_pending'")


def _forget(env, now=NOW):
    return erase.forget(env.conn, erase.find(env.conn, "person", "Jane Doe"), now, env.ingestor.policy_log)


def test_with_no_other_reader_the_name_is_gone_at_once(env, home):
    assert _on_disk(home)
    done = _forget(env)
    assert done["entities"] == 1 and "log_busy" not in done and _on_disk(home) == [] and _pending(env.conn) is None


def test_with_a_reader_forget_says_so_and_the_crawler_finishes_it(env, home, reader):
    erase.sweep(env.conn, env.policy, NOW)      # so no hourly sweep is due below
    done = _forget(env)
    assert done["entities"] == 1 and "ninshubur.db-wal" in _on_disk(home)       # the fault: the row is deleted, its bytes are not
    assert done["log_busy"] == 1 and _pending(env.conn)
    assert erase.sweep_if_due(env.conn, env.policy, NOW + erase.SWEEP_BUSY_RETRY_S) is None     # the reader is still there
    assert _pending(env.conn) and _on_disk(home)
    reader.execute("COMMIT")
    assert erase.sweep_if_due(env.conn, env.policy, NOW + erase.SWEEP_BUSY_RETRY_S + 60) is None    # tried a minute ago: not yet
    assert _pending(env.conn) and _on_disk(home)
    assert erase.sweep_if_due(env.conn, env.policy, NOW + 2 * erase.SWEEP_BUSY_RETRY_S) is None
    assert _on_disk(home) == [] and _pending(env.conn) is None


def test_the_same_forget_again_finishes_it(env, home, reader):
    assert _forget(env)["log_busy"] == 1
    reader.close()
    assert "log_busy" not in _forget(env) and _on_disk(home) == [] and _pending(env.conn) is None


def test_the_command_exits_1_and_names_the_file_and_sweep_finishes_it(env, home, reader, capsys):
    assert main(["forget", "person", "Jane Doe", "--yes"]) == 1
    err = capsys.readouterr().err
    assert "NOT FINISHED" in err and str(home / "ninshubur.db-wal") in err and "ninshubur sweep" in err
    assert main(["sweep", "--yes"]) == 1        # still held, although there is nothing left to delete
    assert "NOT FINISHED" in capsys.readouterr().err and _on_disk(home)
    reader.close()
    assert main(["sweep", "--yes"]) == 0
    assert "NOT FINISHED" not in capsys.readouterr().err and _on_disk(home) == []


def test_a_sweep_that_deletes_beside_a_reader_is_finished_later_too(env, home, reader):
    env.conn.execute("UPDATE entities SET retention_until=? WHERE name='Jane Doe'", (NOW - DAY,))
    assert erase.sweep(env.conn, env.policy, NOW)["persons"] == 1
    assert _pending(env.conn) and _on_disk(home)
    reader.close()
    erase.sweep_if_due(env.conn, env.policy, NOW + erase.SWEEP_BUSY_RETRY_S)
    assert _on_disk(home) == [] and _pending(env.conn) is None


def test_a_forget_killed_before_the_log_is_emptied_leaves_the_note(env, home, monkeypatch):
    def killed(conn):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(erase, "_flush", killed)
        with pytest.raises(KeyboardInterrupt):
            _forget(env)
    assert one(env.conn, "SELECT 1 AS x FROM entities WHERE name='Jane Doe'") is None and _pending(env.conn)
    erase.sweep_if_due(env.conn, env.policy, NOW + erase.SWEEP_BUSY_RETRY_S)
    assert _on_disk(home) == [] and _pending(env.conn) is None


def test_the_wait_leaves_the_connections_own_patience_as_it_was(env, reader):
    before = env.conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert erase._flush(env.conn) is False and env.conn.execute("PRAGMA busy_timeout").fetchone()[0] == before
