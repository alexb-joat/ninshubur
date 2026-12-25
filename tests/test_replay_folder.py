# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``run --replay DIR`` reads saved answers: a DIR that isn't there is refused, and the replay leaves the live crawl as it was."""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from ninshubur.__main__ import main

SAMPLES = Path(__file__).parent / "samples"
ROOT = SAMPLES.parents[1]


@pytest.fixture
def cli(home, capsys):
    shutil.copy(ROOT / "config.example.yaml", home / "config.yaml")
    shutil.copy(ROOT / "profiles.example.yaml", home / "profiles.yaml")

    def run(*argv):
        code = main(list(argv))
        got = capsys.readouterr()
        return code, got.out, got.err
    return run


def table(home, sql):
    conn = sqlite3.connect(home / "ninshubur.db")
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("command", [("run",), ("run", "--daemon"), ("look", "confs")])
@pytest.mark.parametrize("what", ["missing", "a file"])
def test_a_replay_folder_that_is_none_is_refused(cli, home, tmp_path, monkeypatch, command, what):
    async def daemon(self):
        print("the daemon started")  # it would run until it is killed
    monkeypatch.setattr("ninshubur.schedule.Scheduler.daemon", daemon)
    where = tmp_path / "samples"
    if what == "a file":
        where.write_text("{}", encoding="utf-8")
    code, out, err = cli(*command, "--replay", str(where))
    assert (code, out) == (2, "")
    assert err == f"refused: --replay {where} is not a folder; name the folder that holds the saved answers\n"
    if command[0] == "run":
        assert table(home, "SELECT count(*) FROM fetches") == [(0,)]
