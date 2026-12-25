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


def write_keeping_notes(home: Path, name: str, text: str, kept: list[Path] | None = None) -> Path:
    """Write an export to ``<home>/feeds/<name>`` and give its path. A file there that is not as an export left it holds someone's
    notes: it is renamed to ``<name>-kept-N`` first, and that path is added to ``kept``. ``<home>/exports.json`` remembers the
    fingerprint of each file written; a file and not the database, which ``export run-report`` opens to read only."""
    path, store = Path(home) / "feeds" / name, Path(home) / "exports.json"

    def known() -> dict:
        try:
            d = json.loads(store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}
    aside = None
    if path.is_file() and _print_of(path) != known().get(name):
        n = 1
        while (aside := path.with_name(f"{path.stem}-kept-{n}{path.suffix}")).exists():
            n += 1
        path.rename(aside)
    try:
        write_private(path, text)
    except BaseException:
        if aside:
            aside.rename(path)
        raise
    prints = {k: v for k, v in known().items() if (path.parent / k).exists()} | {name: _print_of(path)}
    with contextlib.suppress(OSError):   # the export is written; without its fingerprint the next one only keeps a copy too many
        write_private(store, json.dumps(prints, indent=1, sort_keys=True) + "\n")
    if aside and kept is not None:
        kept.append(aside)
    return path
