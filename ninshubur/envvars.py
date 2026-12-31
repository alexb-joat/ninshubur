# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Environment helpers. Secrets live only in env vars named by config."""
from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path

from .config import ConfigError
from .home import not_utf8

FOLDER_VARS = frozenset({"NINSHUBUR_HOME", "NINSHUBUR_CONFIG", "NINSHUBUR_PROFILES"})  # which files are used; none of them is a secret


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


_EXPORT = re.compile(r"^export\s+(?=[^\s=])")
_QUOTED = re.compile(r"""\s*(["'])(.*?)\1\s*(?:\s#.*)?$""")


def _value(raw: str) -> str:
    """What stands after the ``=``: the text inside its quotes, or the text before a `` #`` comment."""
    if m := _QUOTED.match(raw):
        return m[2]
    return re.split(r"\s#", raw, maxsplit=1)[0].strip().strip('"').strip("'")


def _full(path: Path) -> Path:
    """The path from the root on, or as it is: macOS can't name the working folder when that can't be searched."""
    try:
        return path.absolute()
    except OSError:
        return path


def load_dotenv(path: Path = Path(".env"), only: frozenset[str] | None = None) -> int:
    """Load KEY=VALUE lines; never override variables already set. Returns count loaded. ``only``: leave every other name
    in the file. Raises ConfigError, which never quotes a line, for a file that is there and cannot be read, also when
    the folder can't be searched, so nobody can tell whether it is there."""
    try:
        mode = path.stat().st_mode
        if not stat.S_ISREG(mode):
            return 0
        if os.name == "posix" and mode & (stat.S_IRGRP | stat.S_IROTH):
            print(f"warning: {path} is readable by others; run: chmod 600 {path}", file=sys.stderr)
        text = path.read_text(encoding="utf-8-sig")
    except (FileNotFoundError, NotADirectoryError):
        return 0
    except UnicodeDecodeError as e:
        raise ConfigError(f"cannot read {_full(path)}: {not_utf8(e)}") from None  # the cause holds the file's own bytes
    except OSError as e:
        raise ConfigError(f"cannot read {_full(path)}: {e.strerror or type(e).__name__}; make the file readable for you, or run "
                          "ninshubur from another folder") from None
    if "\0" in text:  # no variable can hold one; UTF-16 without its mark reads like this
        raise ConfigError(f"cannot read {_full(path)}: it holds a NUL byte; save the file again as UTF-8 text")
    n = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = _EXPORT.sub("", key, count=1).strip(), _value(value)
        if key and key not in os.environ and (only is None or key in only):
            os.environ[key] = value
            n += 1
    return n
