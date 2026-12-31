# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One clock per host, shared by every process on one data folder.

Each process already spaces its own requests to a host (``fetch.HostGate``). This file is what makes the spacing hold
across processes: the daemon, a manual ``run``, ``look``, ``lookup`` and the explorer each book their next request to a
host here before they send it, so a host gets one request per gap from all of them together, not one per gap from each.

A booking is one short SQLite write transaction (``BEGIN IMMEDIATE``): read the host's last booked start, book the first
free start at least ``gap`` seconds after it, write it, commit. Two processes booking at once are put in order by SQLite's
write lock, so each one gets its own slot. A booking that isn't used (the request was refused, or STOP came) only makes
the next request wait a little longer.

The file lives in the explorer's folder (``<data folder>/explorer/pace.db``) because that is the one folder every process
can write: the explorer's systemd unit may only write there, and the crawler may write anywhere in the data folder.

Each booking also keeps the wall-clock time it was made (``made_at``). A booking made more than ``FUTURE_MAX_S`` ahead of
the clock now was made before the clock went back, and is ignored; how far ahead its start lies does not matter, so a
queue of bookings for a long gap (a Crawl-delay of ten minutes, several processes waiting) is kept whole. A file from
before ``made_at`` existed gets the column on first use; its old rows are judged by their start, as they were.

A booking spaces the starts only; an answer slower than the gap would still be open when the next process sends. So each
process also holds the host's *turn* from before its booking until its request is done (``turn``): an exclusive SQLite lock
on a small file per name (and per address, for the explorer) in ``explorer/turns/``. The operating system drops that lock
when a process ends, however it ends, so a killed run leaves nothing behind, and no clock is read to decide who holds it.

What is shared is the start of each request and the time a host's Retry-After asked to be left alone until (table
``holds``, so it outlasts a restart). The error breaker stays with the process that saw the errors.
When a file can't be used (a read-only folder, a lock held past its timeout), nothing is sent (``NoTurn``), and the
error is reported once.

A stored wait is the exception: when the file is there but the wait in it can't be read, the host is not asked. A wait
stored further ahead than ``HOLD_MAX_S`` (a damaged value, or a clock that has gone back) is waited for ``HOLD_MAX_S``
from the first time it is read; the stored time stays, so it is followed again when the clock is right."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import math
import os
import sqlite3
import stat
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path

FILE = "pace.db"
BUSY_S = 2.0            # a booking holds the write lock for well under a millisecond; this long means something is wrong
FORGET_S = 86400.0      # a host not asked for a day needs no booking: its row goes
HOLD_MAX_S = 30 * 86400.0  # the longest a Retry-After wait is followed
FUTURE_MAX_S = 3600.0   # a booking made further ahead of the clock than this was made before it went back: it is ignored
TURN_WAIT_S = 120.0     # another process's turn is waited for this long, then nothing is sent
TURN_POLL_S = 0.05


class NoTurn(Exception):
    """The request must not be sent: another process has the site, or the shared files can't be used. Not an httpx error,
    so no handler for a site that failed takes it for one."""


def pace_path(data_home: Path) -> Path:
    return Path(data_home) / "explorer" / FILE


def waits_problem(path: Path) -> str | None:
    """Why the stored waits in ``path`` can't be read, or None when they can or none were ever stored. Reads only."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        return type(e).__name__
    try:
        with contextlib.closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=BUSY_S)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='holds'").fetchone():
                for (until,) in conn.execute("SELECT until FROM holds"):
                    float(until)
    except (sqlite3.Error, ValueError, TypeError) as e:
        return type(e).__name__
    return None


def unwritable(path: Path) -> bool:
    """True when the pace file, its folder or the turns folder is there and this user can't write it: nothing is sent then
    (``NoTurn``). Reads only."""
    return any(p.exists() and not os.access(p, os.W_OK) for p in (path, path.parent, path.parent / "turns"))


def stored_waits(path: Path) -> dict[str, float]:
    """The stored waits, host by host, read without changing the file; none when there is no file or it can't be read
    (``waits_problem`` says so)."""
    if not path.is_file():
        return {}
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=BUSY_S)) as conn:
            return {h: float(t) for h, t in conn.execute("SELECT host, until FROM holds")}
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {}


def unreadable_remedy(name: str) -> str:
    """What to do about stored waits that can't be read; ``name`` is the file as the reader should see it."""
    return (f"A site whose stored wait can't be read is not asked until {name} can be read. If its permissions are wrong or another program holds it, "
            f"put that right, and nothing is lost. If it is damaged, let no Ninshubur command run and rename it (and {FILE}-journal, if "
            f"there is one) to {FILE}.damaged: a new one is made, and the stored waits are forgotten, so a site that asked to "
            f"be left alone may be asked again before its time.")


class SharedPace:
    """Books request starts per host in ``path``. ``claim`` returns the start time to wait for, or None when the file
    can't be used (``error`` then says why, and ``on_error`` was called with it the first time)."""

    def __init__(self, path: Path, now: Callable[[], float], on_error: Callable[[str], None] | None = None):
        self.path = Path(path)
        self.now = now
        self.unsaved: dict[str, float] = {}  # waits the file has not taken yet
        self.on_error = on_error
        self.error: str | None = None
        self._pruned = False
        self._upgraded = False

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):  # made 0600 before SQLite opens it, so it is never readable by others
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        conn = sqlite3.connect(self.path, timeout=BUSY_S, isolation_level=None)
        conn.execute("CREATE TABLE IF NOT EXISTS pace (host TEXT PRIMARY KEY, last_at REAL NOT NULL, made_at REAL)")
        conn.execute("CREATE TABLE IF NOT EXISTS holds (host TEXT PRIMARY KEY, until REAL NOT NULL, seen REAL)")
        if not self._upgraded:
            for table, column in (("pace", "made_at"), ("holds", "seen")):
                if column not in [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]:
                    try:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} REAL")
                    except sqlite3.OperationalError as e:  # another process added it between our look and our change
                        if "duplicate column" not in str(e):
                            conn.close()
                            raise
            self._upgraded = True
        return conn

    def hold(self, host: str, until: float) -> None:
        """Keep the time ``host`` asked (Retry-After) to be left alone until. The later of two answers is kept."""
        self.unsaved[host] = max(until, self.unsaved.get(host, 0.0))
        self.save_unsaved()

    def save_unsaved(self) -> None:
        """Write the waits the file could not take before (locked, full disk), so that the other processes learn of them."""
        if not self.unsaved:
            return
        try:
            with contextlib.closing(self._connect()) as conn:
                now = self.now()  # gone: a wait that has passed, or an absurd one that was waited for long enough
                conn.execute("DELETE FROM holds WHERE until <= ? OR (until > ? AND seen <= ? AND seen > -9e999)",
                             (now, now + HOLD_MAX_S, now - HOLD_MAX_S))
                for host, until in list(self.unsaved.items()):
                    conn.execute("INSERT INTO holds(host, until) VALUES (?,?) ON CONFLICT(host) DO UPDATE SET "
                                 "until=max(holds.until, excluded.until)", (host, until))
                    del self.unsaved[host]
        except (sqlite3.Error, OSError) as e:
            self._failed(e)

    def held_until(self, *hosts: str) -> float | None:
        """The latest time one of ``hosts`` is held until, 0.0 when no wait is stored, None when the file is there and can't be read."""
        self.save_unsaved()
        holds = self._holds(hosts)
        return None if holds is None else max((holds.get(h, 0.0) for h in hosts), default=0.0)

    def holds_past(self, until: float) -> set[str]:
        """The hosts held beyond ``until``; none when the file can't be read (``held_until`` then holds each one)."""
        return {h for h, t in (self._holds() or {}).items() if t > until}

    def _holds(self, hosts: tuple[str, ...] = ()) -> dict[str, float] | None:
        try:
            if not stat.S_ISREG(os.stat(self.path).st_mode):
                return {}  # not a file (a folder in its place): no wait can have been stored in it
        except (FileNotFoundError, NotADirectoryError):
            return {}  # nothing was ever stored
        except OSError as e:
            return self._failed(e)
        try:
            with contextlib.closing(self._connect()) as conn:
                rows = conn.execute("SELECT host, until, seen FROM holds").fetchall()
                rows = [r for r in rows if not hosts or r[0] in hosts]
                return {h: self._followed(conn, h, float(until), seen) for h, until, seen in rows}
        except (sqlite3.Error, OSError, ValueError, TypeError) as e:
            return self._failed(e)

    def _followed(self, conn: sqlite3.Connection, host: str, until: float, seen: float | None) -> float:
        """The stored time, cut to ``HOLD_MAX_S`` after it was first found further ahead than that."""
        now = self.now()
        if until - now <= HOLD_MAX_S:
            if seen is not None:
                conn.execute("UPDATE holds SET seen = NULL WHERE host = ?", (host,))
            return until
        if not isinstance(seen, float) or not math.isfinite(seen) or seen > now:  # first found so, damaged, or the clock went back
            conn.execute("UPDATE holds SET seen = ? WHERE host = ?", (now, host))
            seen = now
        ends = min(until, float(seen) + HOLD_MAX_S)
        if ends <= now:  # waited as long as any wait is followed: forgotten, or it would hold the host again once it is near
            conn.execute("DELETE FROM holds WHERE host = ? AND until = ?", (host, until))  # not one saved meanwhile
        return ends

    def _turn_file(self, key: str) -> sqlite3.Connection:
        folder = self.path.parent / "turns"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / hashlib.sha256(key.encode()).hexdigest()[:32]
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return sqlite3.connect(path, timeout=0, isolation_level=None)

    @contextlib.asynccontextmanager
    async def turn(self, keys: Iterable[str]) -> AsyncIterator[None]:
        """Hold every key's lock, taken in the order given, against every other holder in any process. Raises ``NoTurn``.
        The wait is counted in polls, so a clock that jumps changes nothing."""
        held: list[sqlite3.Connection] = []
        polls = int(TURN_WAIT_S / TURN_POLL_S)
        try:
            for key in keys:
                try:
                    conn = self._turn_file(key)
                    held.append(conn)
                    while True:
                        try:
                            conn.execute("BEGIN EXCLUSIVE")
                            break
                        except sqlite3.OperationalError as e:
                            if "locked" not in str(e):
                                raise
                            if polls <= 0:
                                raise NoTurn(f"another run has been asking {key} for {int(TURN_WAIT_S)} s") from None
                            polls -= 1
                            await asyncio.sleep(TURN_POLL_S)
                except (sqlite3.Error, OSError) as e:
                    self._failed(e)
                    raise NoTurn(f"the shared pace files can't be used: {self.error}") from None
            try:  # a request that can't be booked for the other runs is not sent: a real write, so a read-only folder shows
                with contextlib.closing(self._connect()) as pace:
                    pace.execute("PRAGMA user_version = 1")
            except (sqlite3.Error, OSError) as e:
                self._failed(e)
                raise NoTurn(f"the shared pace file can't be written: {self.error}") from None
            yield
        finally:
            for conn in reversed(held):
                conn.close()  # closing ends the transaction, and with it the lock

    def claim(self, host: str, gap: float, not_before: float) -> float | None:
        """Book the first start for ``host`` that is no sooner than ``not_before`` and at least ``gap`` seconds after the
        last start any process booked. Returns that start (epoch seconds)."""
        try:
            conn = self._connect()
        except (sqlite3.Error, OSError) as e:
            return self._failed(e)
        try:
            now = self.now()
            conn.execute("BEGIN IMMEDIATE")
            if not self._pruned:
                conn.execute("DELETE FROM pace WHERE last_at < ? OR COALESCE(made_at, last_at) > ?",
                             (now - FORGET_S, now + FUTURE_MAX_S))
                self._pruned = True
            row = conn.execute("SELECT last_at, COALESCE(made_at, last_at) FROM pace WHERE host = ?", (host,)).fetchone()
            last = row[0] if row and row[1] <= now + FUTURE_MAX_S else None
            start = max(now, not_before, (last + gap) if last is not None else now)
            conn.execute("INSERT INTO pace (host, last_at, made_at) VALUES (?, ?, ?) ON CONFLICT(host) DO UPDATE SET "
                         "last_at = excluded.last_at, made_at = excluded.made_at", (host, start, now))
            conn.execute("COMMIT")
            return start
        except sqlite3.Error as e:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            return self._failed(e)
        finally:
            conn.close()

    def _failed(self, e: Exception) -> None:
        first = self.error is None
        self.error = f"{type(e).__name__}: {e}"[:200]
        if first and self.on_error:
            with contextlib.suppress(OSError):  # the log may sit in the folder that can't be written
                self.on_error(self.error)
        return None
