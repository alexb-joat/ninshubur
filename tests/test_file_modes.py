# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What Ninshubur writes is for your account only: 0600 files and 0700 folders, whatever the umask."""
from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from ninshubur.__main__ import main
from ninshubur.db import connect

pytestmark = pytest.mark.skipif(os.name != "posix", reason="modes are a POSIX matter")

UMASKS = [0o022, 0o002]


@pytest.fixture(params=UMASKS, ids=["umask022", "umask002"])
def umask(request):
    old = os.umask(request.param)
    yield request.param
    os.umask(old)


def mode(p: Path) -> int:
    return stat.S_IMODE(os.lstat(p).st_mode)


def open_to_others(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix() or ".": oct(mode(p)) for p in [root, *sorted(root.rglob("*"))]
            if not p.is_symlink() and mode(p) & 0o077}


def put(p: Path, m: int = 0o644, text: str = "x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    p.chmod(m)
    return p


def test_everything_a_command_writes_is_private_from_the_start(umask, home, monkeypatch):
    born: dict[str, int] = {}
    real_open = os.open

    def watch(path, flags, m=0o777, **kw):
        new = flags & os.O_CREAT and not os.path.lexists(path)
        fd = real_open(path, flags, m, **kw)
        if new:
            born[str(path)] = stat.S_IMODE(os.fstat(fd).st_mode)
        return fd

    monkeypatch.setattr(os, "open", watch)
    for argv in (["export", "provider-facts"], ["export", "items", "--format", "csv"], ["export", "suggestions"],
                 ["export", "run-report"], ["score"], ["explore", "status"], ["stop"], ["resume"]):
        main(argv)
    (home / "feeds" / "provider-facts.json").write_text("my notes")  # the next export keeps this one under another name
    main(["export", "provider-facts"])
    assert (home / "feeds" / "provider-facts-kept-1.json").is_file() and (home / "exports.json").is_file()
    assert (home / "ninshubur.db").is_file() and (home / "feeds" / "provider-facts.json").is_file()
    assert open_to_others(home) == {}
    assert {p: oct(m) for p, m in born.items() if m & 0o077} == {}
    now = os.umask(umask)
    assert now == umask, "main left its own umask behind"


def test_an_export_stays_private_wherever_it_goes(umask, home, tmp_path):
    out = tmp_path / "new" / "items.csv"
    put(tmp_path / "facts.json", 0o644)  # a file that is there already, open to others
    assert main(["export", "items", "--format", "csv", "-o", str(out)]) == 0
    facts = tmp_path / "facts.json"
    assert main(["export", "provider-facts", "-o", str(facts)]) == 0
    assert mode(out) == mode(facts) == 0o600
    assert mode(out.parent) == 0o700  # also a folder the export had to make


def test_files_from_before_are_made_private_once_and_no_link_is_followed(umask, home, tmp_path, capsys):
    (home / ".modes-tightened").unlink(missing_ok=True)  # a folder from an earlier version has no such mark
    outside = put(tmp_path / "outside" / "theirs.txt")
    outside.parent.chmod(0o755)
    old = [put(home / "hand-copy.db"), put(home / "backups" / "before" / "ninshubur.db-wal", 0o664),
           put(home / "config.yaml", 0o664, "{}\n"), put(home / "logs" / "fetch.jsonl", 0o644, "")]
    (home / "backups").chmod(0o775)
    (home / "link-to-file").symlink_to(outside)
    (home / "link-to-folder").symlink_to(outside.parent, target_is_directory=True)
    os.link(outside, home / "second-name")
    assert main(["export", "provider-facts"]) == 0
    assert [mode(p) for p in old] == [0o600] * 4
    assert mode(home / "backups") == mode(home / "backups" / "before") == 0o700
    assert mode(outside) == 0o644 and mode(outside.parent) == 0o755
    said = [line for line in capsys.readouterr().err.splitlines() if "only your account" in line]
    assert len(said) == 1 and str(home) in said[0]
    later = put(home / "feeds" / "shared-by-me.txt")
    assert main(["export", "provider-facts"]) == 0
    assert mode(later) == 0o644 and "only your account" not in capsys.readouterr().err


def test_a_data_folder_that_holds_your_home_is_left_alone(umask, tmp_path, monkeypatch):
    mine = put(tmp_path / "me" / "notes.txt")
    monkeypatch.setenv("HOME", str(tmp_path / "me"))
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "me"))
    assert main(["export", "provider-facts"]) == 0
    assert mode(mine) == 0o644


def test_the_database_and_its_side_files(umask, home, monkeypatch):
    def files() -> list[int]:
        return [mode(home / f"ninshubur.db{s}") for s in ("", "-wal", "-shm")]

    conn = connect(home)
    assert files() == [0o600] * 3
    conn.close()
    (home / "ninshubur.db").chmod(0o644)  # loosened by hand: SQLite makes -wal and -shm with this file's mode
    opened, real = [], sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda p, *a, **kw: opened.append(mode(Path(p))) or real(p, *a, **kw))
    conn = connect(home)
    assert opened == [0o600]  # private before SQLite reads it, not only afterwards
    assert files() == [0o600] * 3
    conn.close()
