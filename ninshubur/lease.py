# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Who may crawl a source now: one row per claimable name in one small SQLite file, shared by every crawler on one data folder.

This is the lease table of ``docs/design/fleet/SPEC.md`` (sections 2 to 4). A crawler claims a name (``source:<name>``, or
``lead``) in one write, renews the claim while it works, and releases it at the end. Nothing calls this module yet.

The four operations are one SQL statement each. SQLite puts two writers in order, so of two statements that race for one row
exactly one changes it:

* ``claim`` takes a free name (the first claim of a name is the INSERT), or takes a held name whose claim ran out (not renewed
  for ``EXPIRES_S``, or renewed more than an hour ahead of now) or whose holder's process is gone (``lockfile.alive``). The
  take-over succeeds only if the row is unchanged since it was read (token and ``renewed_at``).
* ``renew`` and ``release`` change a row only for the holder of its token, which is random per claim. A renew that changes
  nothing says the claim is gone.
* ``may_send`` is the question a crawler asks right before each request: the claim was renewed within ``SEND_WITHIN_S`` (a
  renewal in the future counts as old) and the take-over pause, ``quiet_until``, has passed.

A take-over sets ``quiet_until`` to now plus the request deadline the caller passes in, so a request the old holder had in
flight when the machine slept has ended before the new holder sends. The crash count is in the row: up by one in a take-over
(unless the stretch from ``renewed_at`` to now is excused) and in a release with ``crash``, 0 after a release with ``ok``
and after ``clear``; the ``lead`` row is never counted (nothing stops the lead at 3). Time never resets it. Every write
that changes it hands the new count back.

The clock is the wall clock, passed in as ``now`` (the one ``lockfile`` and ``pace`` use): it counts through a suspend and is
one clock for every process on the machine. A file that cannot be opened or written raises ``LeaseUnavailable``; no
operation ever answers "claimed" or "may send" without having read or written the file.

The file lives in the explorer's folder (``<data folder>/explorer/lease.db``) beside ``pace.db``, made the same way: the
folder 0700 and the file 0600 before SQLite opens it."""
from __future__ import annotations

import contextlib
import math
import os
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from . import heartbeat, lockfile
from .pace import FUTURE_MAX_S

FILE = "lease.db"
LEAD = "lead"                       # the row of the crawler that runs the once-only jobs (SPEC section 3)
BUSY_S = 2.0                        # a lease write holds the lock for well under a millisecond; this long means something is wrong
EXPIRES_S = float(lockfile.STALE_S)  # a claim not renewed for this long is taken (600 s, as crawl.lock)
SEND_WITHIN_S = 30.0                # a request is sent only if the claim was renewed this recently
MAX_DEADLINE_S = 60.0               # the longest request deadline a claim may name (the note's own is 20 s)
CRASH_LIMIT = 3                    # a source whose count reaches this is stopped by the caller (SPEC section 4)
EXCUSE_GRACE_S = 60.0               # awake time on each side of a suspend that still counts as excused: one renewal period
ENDS = ("ok", "crash", "skip", "stopped")
MIN_SQLITE = (3, 35, 0)             # RETURNING

_COLUMNS = """(
  name        TEXT PRIMARY KEY,
  holder      TEXT,
  token       TEXT,
  pid         INTEGER,
  taken_at    REAL, renewed_at REAL,
  quiet_until REAL NOT NULL DEFAULT 0,
  crashes     INTEGER NOT NULL DEFAULT 0,
  last_end    TEXT
)"""
SCHEMA = "CREATE TABLE IF NOT EXISTS lease " + _COLUMNS

_CLAIM = """INSERT INTO lease (name, holder, token, pid, taken_at, renewed_at, quiet_until)
VALUES (:name, :me, :tok, :pid, :now, :now, :now)
ON CONFLICT(name) DO UPDATE SET holder = :me, token = :tok, pid = :pid, taken_at = :now, renewed_at = :now
WHERE lease.holder IS NULL
RETURNING crashes"""

_TAKE = """UPDATE lease SET holder = :me, token = :tok, pid = :pid, taken_at = :now, renewed_at = :now,
  quiet_until = :now + :deadline, crashes = crashes + :crash, last_end = 'expired'
WHERE name = :name AND token = :seen_tok AND renewed_at = :seen_renewed
RETURNING crashes"""

_RENEW = "UPDATE lease SET renewed_at = :now WHERE name = :name AND token = :tok"

_RELEASE = """UPDATE lease SET holder = NULL, token = NULL, pid = NULL, last_end = :end,
  crashes = CASE :end WHEN 'ok' THEN 0 WHEN 'crash' THEN crashes + :crash ELSE crashes END
WHERE name = :name AND token = :tok
RETURNING crashes"""


class LeaseUnavailable(Exception):
    """The lease file cannot be opened or written (full disk, read-only, locked too long, not a database). The caller
    decides what a crawler does without a lease; this module never answers "claimed" in that case."""


class SqliteTooOld(LeaseUnavailable):
    """The SQLite library is older than the ``RETURNING`` clause needs; the message names the version found and the one needed."""


def lease_path(data_home: Path) -> Path:
    return Path(data_home) / "explorer" / FILE


def source_row(name: str) -> str:
    """The lease row of a source."""
    return f"source:{name}"


@dataclass(frozen=True)
class Claim:
    """A claim this process holds. ``token`` is the proof of ownership. ``crashes`` is the source's count right after the
    claim (a take-over may have raised it). ``took_over`` is True when the row was held and was taken from its holder."""
    name: str
    token: str
    crashes: int
    took_over: bool


class Released(NamedTuple):
    """``done`` is False when the claim was gone (nothing changed, ``crashes`` is None); else ``crashes`` is the count now."""
    done: bool
    crashes: int | None


def machine_excuses(beats: list[dict], start: float, end: float) -> bool:
    """The one rule for "this take-over is not the holder's fault" (SPEC section 4). Only what the machine did excuses:

    * it was suspended, and every awake stretch of ``start`` to ``end`` between the sleeps is at most ``EXCUSE_GRACE_S``
      (one renewal period). The stretch before the first sleep and the one after the last have each their own bound; they
      are not added. A healthy holder renews within one period of waking, so a longer silence is a crash.
    * it was off: the daemon's boot time changed after ``start``, by ``end``. No bound on the taker's delay: the holder's
      process no longer exists, and crawlers start late after a boot.

    Being offline excuses nothing, whatever stream says it: a renewal is a local write. A stretch no beat explains is not
    excused."""
    clean = [{**b, "online": None, "awake": True} for b in beats]
    off = heartbeat.excused([{**b, "slept_s": 0} for b in clean], end)
    if any(start < z <= end for _, z in off):
        return True
    sleeps = heartbeat.excused([{**b, "boot": None} for b in clean], end)
    where, napped = start, False
    for a, z in sleeps:
        a, z = max(a, start), min(z, end)
        if z <= a:
            continue
        if a - where > EXCUSE_GRACE_S:
            return False
        where, napped = z, True
    return napped and end - where <= EXCUSE_GRACE_S


def default_excused(home: Path) -> Callable[[float, float], bool]:
    """Whether the heartbeats of the data folder ``home`` excuse the stretch ``start`` to ``end`` by ``machine_excuses``.
    Beats that cannot be read excuse nothing."""
    def excused(start: float, end: float) -> bool:
        try:
            return machine_excuses(heartbeat.read(home, start - 3600.0, end), start, end)
        except (OSError, ValueError, KeyError, TypeError):
            return False
    return excused


class Lease:
    """The claims of one crawler on the lease file at ``path``. ``holder`` names the crawler (``ninshubur@2``). ``now`` is the
    wall clock. ``excused(start, end)`` says whether the stretch is not the holder's fault; by default the heartbeats of the
    data folder above ``path`` decide, and a test passes its own. ``alive`` is ``lockfile.alive``; ``pid`` is this process."""

    def __init__(self, path: Path, holder: str, now: Callable[[], float] = time.time, *,
                 excused: Callable[[float, float], bool] | None = None, alive: Callable[[int], bool] = lockfile.alive,
                 pid: int | None = None):
        self.path = Path(path)
        self.holder = holder
        self.now = now
        self.alive = alive
        self._pid = pid
        self.excused = excused if excused is not None else default_excused(self.path.parent.parent)

    @property
    def pid(self) -> int:
        """The process id a claim records: read at each claim (a forked child must not record its parent's), unless a
        test gave one."""
        return os.getpid() if self._pid is None else self._pid

    def _connect(self) -> sqlite3.Connection:
        if sqlite3.sqlite_version_info < MIN_SQLITE:
            need = ".".join(map(str, MIN_SQLITE))
            raise SqliteTooOld(f"SQLite {sqlite3.sqlite_version} is too old for the lease file: version {need} or later is needed")
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with contextlib.suppress(FileExistsError):  # made 0600 before SQLite opens it
                os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            conn = sqlite3.connect(self.path, timeout=BUSY_S, isolation_level=None)
        except (sqlite3.Error, OSError) as e:
            raise _unavailable(e) from e
        try:
            conn.execute(SCHEMA)
        except sqlite3.Error as e:
            conn.close()
            raise _unavailable(e) from e
        return conn

    def claim(self, name: str, deadline_s: float) -> Claim | None:
        """Claim ``name``. None when another crawler holds it and its claim is still good, or when another taker won.
        ``deadline_s`` is the request deadline: after a take-over nothing is sent for that long. Raises LeaseUnavailable,
        and ValueError (before the file is touched) for a deadline that is not a finite number above 0 and at most 60."""
        if isinstance(deadline_s, bool) or not isinstance(deadline_s, (int, float)) \
                or not math.isfinite(deadline_s) or not 0 < deadline_s <= MAX_DEADLINE_S:
            raise ValueError(f"deadline_s must be a finite number above 0 and at most {MAX_DEADLINE_S:g} seconds, got {deadline_s!r}")
        conn = self._connect()
        try:
            now, tok = self.now(), secrets.token_hex(16)
            args = {"name": name, "me": self.holder, "tok": tok, "pid": self.pid, "now": now}
            for _ in range(3):  # the row may be freed, or taken, between the statements; three looks are plenty
                got = _one(conn, _CLAIM, args)
                if got is not None:
                    return Claim(name, tok, int(got[0]), False)
                row = _one(conn, "SELECT holder, token, pid, renewed_at FROM lease WHERE name = ?", (name,))
                if row is None or row[0] is None:
                    continue  # freed in between: the claim statement gets its turn again
                _, seen_tok, seen_pid, seen_renewed = row
                if not self._takeable(now, seen_pid, seen_renewed):
                    return None
                crash = 0 if name == LEAD or self._excused(seen_renewed, now) else 1  # nothing stops the lead at 3
                took = _one(conn, _TAKE, {**args, "deadline": float(deadline_s), "crash": crash, "seen_tok": seen_tok,
                                          "seen_renewed": seen_renewed})
                return Claim(name, tok, int(took[0]), True) if took is not None else None
            return None
        finally:
            conn.close()

    def _takeable(self, now: float, pid: int | None, renewed_at: float | None) -> bool:
        if renewed_at is None or now - renewed_at > EXPIRES_S or renewed_at - now > FUTURE_MAX_S:
            return True
        return pid is not None and not self.alive(int(pid))

    def _excused(self, renewed_at: float | None, now: float) -> bool:
        """A stretch that starts after now (the clock went back) is never excused: when unsure the crash is counted."""
        if renewed_at is None or renewed_at > now:
            return False
        try:
            return bool(self.excused(float(renewed_at), now))
        except Exception:  # noqa: BLE001 - whatever a replacement raises, the stretch is not excused
            return False

    def renew(self, claim: Claim) -> bool:
        """Renew the claim. False when it is gone (taken, or released): the caller stops working under it. Raises LeaseUnavailable."""
        return _write(self._connect(), _RENEW, {"now": self.now(), "name": claim.name, "tok": claim.token}) > 0

    def release(self, claim: Claim, end: str) -> Released:
        """Give the claim up with ``end``: ok, crash, skip or stopped. Changes nothing when the claim is gone. Raises
        LeaseUnavailable, and ValueError for another ``end``."""
        if end not in ENDS:
            raise ValueError(f"end must be one of {ENDS}")
        conn = self._connect()
        try:
            got = _one(conn, _RELEASE, {"end": end, "name": claim.name, "tok": claim.token,
                                        "crash": 0 if claim.name == LEAD else 1})
        finally:
            conn.close()
        return Released(got is not None, None if got is None else int(got[0]))

    def clear(self, name: str) -> None:
        """Set the crash count of ``name`` to 0 (``ninshubur sources review NAME --clear``). A held claim stays."""
        _write(self._connect(), "UPDATE lease SET crashes = 0 WHERE name = ?", (name,))

    def may_send(self, claim: Claim) -> bool:
        """Right before a request: True only if the claim is still this one's, was renewed within ``SEND_WITHIN_S`` (a
        negative age counts as old) and ``quiet_until`` has passed (one further ahead than ``MAX_DEADLINE_S`` is no pause
        any claim could have set, so it counts as passed). Raises LeaseUnavailable."""
        conn = self._connect()
        try:
            now = self.now()
            row = _one(conn, "SELECT renewed_at, quiet_until FROM lease WHERE name = ? AND token = ?", (claim.name, claim.token))
        finally:
            conn.close()
        if row is None or row[0] is None:
            return False
        paused = now < row[1] <= now + MAX_DEADLINE_S  # further ahead than any deadline: a clock stepped back, not a pause
        return 0 <= now - row[0] <= SEND_WITHIN_S and not paused

    def crashes(self, name: str) -> int:
        """The crash count now (0 for a name never claimed). Raises LeaseUnavailable."""
        conn = self._connect()
        try:
            row = _one(conn, "SELECT crashes FROM lease WHERE name = ?", (name,))
        finally:
            conn.close()
        return 0 if row is None else int(row[0])


def _unavailable(e: Exception) -> LeaseUnavailable:
    return LeaseUnavailable(f"{type(e).__name__}: {e}"[:200])


def _one(conn: sqlite3.Connection, sql: str, args) -> tuple | None:
    """Run one statement, read all it returns (a statement with RETURNING is finished only then), and give its first row."""
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error as e:
        raise _unavailable(e) from e
    return rows[0] if rows else None


def _write(conn: sqlite3.Connection, sql: str, args) -> int:
    """Run one statement and close the connection; the number of rows it changed."""
    try:
        return conn.execute(sql, args).rowcount
    except sqlite3.Error as e:
        raise _unavailable(e) from e
    finally:
        conn.close()
