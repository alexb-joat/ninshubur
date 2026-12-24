# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Append-only JSONL logs (0600) and atomic private file writes."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path


def now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts if ts is not None else time.time()))


def append_line(path: Path, line: str) -> None:
    """Append ``line`` (ends in a newline) to a file (created 0600). A file whose last line was cut off (no newline) gets one
    first, so the new line stands alone. Raises OSError."""
    data = line.encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)  # binary: Windows adds no \r
    with os.fdopen(fd, "ab") as f:
        size = os.fstat(fd).st_size
        if size:
            os.lseek(fd, size - 1, os.SEEK_SET)  # not os.pread, which Windows lacks; the append still lands at the end
            if os.read(fd, 1) != b"\n":
                data = b"\n" + data
        f.write(data)


class JsonlLog:
    def __init__(self, path: Path):
        self.path = Path(path)

    def write(self, rec: dict) -> None:
        rec = dict(rec)
        rec.setdefault("ts", now_iso())
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            append_line(self.path, line)
        except OSError:
            pass  # logging must never break a run


def read_jsonl(path: Path, limit: int | None = None) -> list[dict]:
    """The lines that read as JSON. A line that is cut off or is not UTF-8 text is skipped, not a failure."""
    out: list[dict] = []
    try:
        with open(path, "rb") as f:
            for raw in f:
                try:
                    line = raw.decode("utf-8").strip()
                    if line:
                        out.append(json.loads(line))
                except ValueError:  # includes UnicodeDecodeError
                    continue
    except OSError:
        return []
    return out[-limit:] if limit else out


def output_file(path: Path) -> Path:
    """``path`` as a file to write, or a ValueError in plain words when a folder is there."""
    path = Path(path)
    if path.is_dir():
        raise ValueError(f"--output {path} is a folder: name a file in it")
    return path


def write_private(path: Path, text: str, *, newline: str | None = None) -> None:
    """Write ``text`` to ``path`` through a temp file of its own beside it, mode 0600: two writers never share one, and a write that
    fails leaves the file that was there and removes the temp file. ``newline=""`` writes the line endings as given; the default
    lets Windows turn each ``\\n`` into ``\\r\\n``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name[:40] + ".", suffix=".tmp")   # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _print_of(path: Path) -> str:
    """A fingerprint of the file as it stands, "" when it can't be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


class CannotJudge(OSError):
    """An export that is there may hold notes, and the list that would tell can't be written: nothing was changed."""


def _move_aside(path: Path) -> Path | None:
    """Move the file to the first free ``<name>-kept-N``, or None when another program has moved it already. The name is taken by
    making an empty file, which only one program can do, on every system and also where a disk has no links."""
    n = 1
    while True:
        aside = path.with_name(f"{path.stem}-kept-{n}{path.suffix}")
        try:
            os.close(os.open(aside, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            break
        except FileExistsError:
            n += 1
    try:
        os.replace(path, aside)
    except BaseException as e:
        aside.unlink(missing_ok=True)
        if isinstance(e, FileNotFoundError):
            return None
        raise
    return aside


def write_keeping_notes(home: Path, name: str, text: str, kept: list[Path] | None = None) -> Path:
    """Write an export to ``<home>/feeds/<name>`` and give its path. A file there that is not as an export left it holds someone's
    notes: it is renamed to ``<name>-kept-N`` first, and that path is added to ``kept``. ``<home>/exports.json`` remembers the
    fingerprint of each file written; a file and not the database, which ``export run-report`` opens to read only."""
    path, store = Path(home) / "feeds" / name, Path(home) / "exports.json"

    def known() -> dict:
        try:
            d = json.loads(store.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
        return {k: v for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}

    def remember(prints: dict) -> None:
        write_private(store, json.dumps(prints, indent=1, sort_keys=True) + "\n")
    aside = None
    if path.is_file() and _print_of(path) != (prints := known()).get(name):
        try:
            remember(prints)   # when the list can't be written, every export would look changed and leave another copy
        except OSError as e:
            raise CannotJudge(e.errno, f"{store} can't be written ({e.strerror or e}), so nobody can tell whether {name} holds "
                                       "your notes; it is left as it is") from e
        aside = _move_aside(path)
    try:
        write_private(path, text)
    except BaseException:
        if aside and not path.exists():   # there again: another program's export, and the notes stay under the kept name
            aside.rename(path)
        raise
    prints = {k: v for k, v in known().items() if os.path.exists(path.parent / k)} | {name: _print_of(path)}
    with contextlib.suppress(OSError):   # the export is written; the next one says that the list can't be
        remember(prints)
    if aside and kept is not None:
        kept.append(aside)
    return path
