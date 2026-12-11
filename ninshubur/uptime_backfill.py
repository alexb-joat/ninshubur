# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""A one-off reader that rebuilds the explorer's uptime history from ``explorer_frontier.fetched_at``, for the days before
the first real heartbeat (``heartbeat.py``). ``ninshubur uptime-backfill --write`` runs it once.

What it makes: one pseudo-beat per whole UTC hour, from the hour of the first page ever read up to the first real
explorer heartbeat (or, with none yet, up to now). The beat sits on the hour and has the real beat's fields plus
``"reconstructed": true``:

* an hour with at least one ``fetched_at`` is a cycle that worked;
* an hour with none, while at least one URL was waiting (queued, not yet fetched, not dropped), is a due cycle that did
  not work (``why`` is ``no_fetch``): a lost cycle by the same rules ``uptime.compute`` applies to real beats;
* an hour with none and nothing waiting is a beat with nothing due, in neither count.

What it cannot know: whether the machine was awake. Every reconstructed beat says ``awake: true``, so an hour in which
the laptop slept or was off with URLs waiting counts as lost. The reconstructed lost count is an upper bound, and
``ninshubur uptime`` says so beside it. Dropped rows have no waiting time and are left out. Only the explorer has a
frontier, so there is no reconstructed daemon stream.

Where it lives: its own folder, ``logs/beats-reconstructed/explorer.jsonl`` (mode 0600, one JSON line per hour, replaced as
a whole by a re-run). It never touches ``logs/beats/``, and ``ninshubur uptime`` reads it but never opens the database.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from . import heartbeat

DIR = "logs/beats-reconstructed"
FILE = "explorer.jsonl"
HOUR = 3600.0
SOURCE = "explorer_frontier.fetched_at"
WHY_LOST = "no_fetch"


def path(home: Path) -> Path:
    return Path(home) / DIR / FILE


def reconstruct(conn: sqlite3.Connection, cutoff: float) -> list[dict]:
    """The pseudo-beats for every whole hour from the first page read up to ``cutoff``, oldest first.
    ``conn`` is only read."""
    first = conn.execute("SELECT MIN(fetched_at) FROM explorer_frontier WHERE fetched_at IS NOT NULL").fetchone()[0]
    if first is None:
        return []
    h0 = int(first // HOUR)
    h_end = int(cutoff // HOUR)   # the hour that holds the cutoff has not finished
    if h_end <= h0:
        return []
    fetched = {int(r[0] // HOUR) for r in conn.execute("SELECT fetched_at FROM explorer_frontier WHERE fetched_at IS NOT NULL")}
    # a URL waits from added_at to fetched_at (a row still queued: until the cutoff); a dropped row has no waiting time
    diff: dict[int, int] = {}
    for added, got, status in conn.execute("SELECT added_at, fetched_at, status FROM explorer_frontier "
                                           "WHERE status IN ('queued', 'fetched', 'failed') AND added_at IS NOT NULL"):
        if got is None and status != "queued":
            continue
        a = int(added // HOUR)
        z = h_end if got is None else int(got // HOUR) + 1
        if z <= a:
            continue
        diff[a] = diff.get(a, 0) + 1
        diff[z] = diff.get(z, 0) - 1
    waiting_at: dict[int, bool] = {}
    level = 0
    for h in range(min(diff, default=h0), h_end):
        level += diff.get(h, 0)
        waiting_at[h] = level > 0
    out = []
    for h in range(h0, h_end):
        if h in fetched:
            due, worked, why = True, True, ""
        elif waiting_at.get(h):
            due, worked, why = True, False, WHY_LOST
        else:
            due, worked, why = False, False, ""
        out.append({"at": float(h * HOUR), "who": "explorer", "awake": True, "online": None, "due": due, "worked": worked,
                    "why": why, "period_s": heartbeat.EXPLORER_PERIOD_S, "slept_s": 0.0, "boot": None,
                    "reconstructed": True})
    return out


def first_real_explorer_beat(home: Path, now: float) -> float | None:
    """When the first real explorer heartbeat still on disk was written (None: there is none)."""
    for b in heartbeat.read(home, now - heartbeat.KEEP_DAYS * 86400, now):
        if b["who"] == "explorer":
            return float(b["at"])
    return None


def cutoff(home: Path, now: float) -> float:
    """Where the reconstruction stops: the first real explorer beat, or ``now`` when there is none."""
    real = first_real_explorer_beat(home, now)
    return now if real is None else min(real, now)


def write(home: Path, beats: list[dict]) -> Path:
    """Replace the reconstructed file with ``beats``, whole and in one step. Never writes under ``logs/beats/``."""
    target = path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.is_symlink():  # a linked folder could point the write at logs/beats/ or anywhere else
        raise OSError(f"{target.parent} is a symlink; nothing was written")
    tmp = target.with_name(target.name + ".tmp")
    tmp.unlink(missing_ok=True)  # a stray or planted .tmp (a symlink included) is removed, never written through
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for b in beats:
                f.write(json.dumps(b, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def load(home: Path) -> list[dict]:
    """The reconstructed beats on disk, oldest first. A line that is not whole, or not marked reconstructed, is skipped."""
    out: list[dict] = []
    try:
        with open(path(home), encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if heartbeat._valid(rec) and rec.get("reconstructed") is True:
                    out.append(rec)
    except OSError:
        pass
    return sorted(out, key=lambda r: r["at"])


def open_frontier(home: Path) -> sqlite3.Connection:
    """The explorer's database, read only. Raises FileNotFoundError when there is none; creates nothing."""
    from .db import connect_readonly
    return connect_readonly(path=Path(home) / "explorer" / "explorer.db")
