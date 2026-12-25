# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A column added to an explorer database while another process adds it too."""
import sqlite3
import threading

from ninshubur.explorer.store import add_columns


def test_a_column_another_process_adds_at_the_same_time_is_not_added_twice(tmp_path):
    path = str(tmp_path / "x.db")
    first = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    first.execute("CREATE TABLE t(a)")
    second = sqlite3.connect(path, isolation_level=None, timeout=30)
    first.execute("BEGIN IMMEDIATE")
    first.execute("ALTER TABLE t ADD COLUMN b TEXT")
    later = threading.Timer(0.3, lambda: first.execute("COMMIT"))
    later.start()
    add_columns(second, "t", {"b": "TEXT"})
    later.join()
    assert [r[1] for r in second.execute("PRAGMA table_info(t)")] == ["a", "b"]
    first.close()
    second.close()
