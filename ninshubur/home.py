# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Where Ninshubur keeps its state: $NINSHUBUR_HOME, else ~/.ninshubur."""
from __future__ import annotations

import contextlib
import os
import stat
import sys
from pathlib import Path

SUBDIRS = ("logs", "feeds")
TIGHTENED = ".modes-tightened"  # in the data home: what was there before has been made private


@contextlib.contextmanager
def private_files():
    """Everything made inside is for this account only from the moment it exists: 0700 folders and 0600 files, SQLite's
    own -wal and -shm among them. Windows reads only the write bit of a umask, so nothing changes there."""
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)


def _tighten_once(home: Path) -> None:
    """Take group and other access from what earlier versions, or a copy made by hand, left in the data home. Links are
    not followed and a file with a second name elsewhere is left alone. A data home that holds the person's own home folder
    is not walked: not all of that is Ninshubur's. Done once; a pass that could not finish is made again."""
    if os.name != "posix" or os.path.lexists(home / TIGHTENED):
        return
    top = home.resolve()
    if Path.home().resolve().is_relative_to(top):
        return
    changed, failed = 0, []
    for folder, dirs, files in os.walk(top, onerror=failed.append):
        for name in (*dirs, *files):
            path = os.path.join(folder, name)
            try:
                st = os.lstat(path)
                ours = stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
                if ours and st.st_mode & 0o077:
                    os.chmod(path, stat.S_IMODE(st.st_mode) & 0o700)
                    changed += 1
            except OSError as e:
                failed.append(e)
    if changed:
        print(f"tightened {changed} files and folders in {home}: now only your account can read them", file=sys.stderr)
    if not failed:
        with contextlib.suppress(OSError):
            os.close(os.open(home / TIGHTENED, os.O_WRONLY | os.O_CREAT, 0o600))


def data_home() -> Path:
    raw = os.environ.get("NINSHUBUR_HOME")
    return Path(raw).expanduser() if raw else default_home()


def default_home() -> Path:
    """The data folder of a shell, a ``.env`` and a service that name none."""
    return Path.home() / ".ninshubur"


def ensure_home(home: Path | None = None) -> Path:
    home = home or data_home()
    for d in (home, *(home / s for s in SUBDIRS)):
        d.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass
    _tighten_once(home)
    return home


def not_utf8(e: UnicodeDecodeError) -> str:
    """What to say of a file a person wrote in another character set (an older Windows editor does): where, and the way out."""
    line = e.object.count(b"\n", 0, e.start) + 1
    return (f"it is not saved as UTF-8 (line {line} holds a character in another encoding). "
            "Save the file again as UTF-8")


def not_a_mapping(value: object) -> str | None:
    """What to say when a list or a line of text stands where names with settings belong; None when ``value`` is right or
    empty (``sources: []`` is how some people write "none yet")."""
    if not value or isinstance(value, dict):
        return None
    got = "a list" if isinstance(value, list) else "a line of text" if isinstance(value, str) else repr(value)[:40]
    return f"must be a mapping (names with their settings under them), not {got}"
