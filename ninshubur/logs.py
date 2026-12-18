# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Append-only JSONL logs (0600) and atomic private file writes."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


def now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts if ts is not None else time.time()))


class JsonlLog:
    def __init__(self, path: Path):
        self.path = Path(path)

    def write(self, rec: dict) -> None:
        rec = dict(rec)
        rec.setdefault("ts", now_iso())
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass  # logging must never break a run


def read_jsonl(path: Path, limit: int | None = None) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return out[-limit:] if limit else out


def write_private(path: Path, text: str, *, newline: str | None = None) -> None:
    """Write ``text`` to ``path`` through a temp file, mode 0600. ``newline=""`` writes the line endings as given; the default
    lets Windows turn each ``\\n`` into ``\\r\\n``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
        f.write(text)
    os.replace(tmp, path)
