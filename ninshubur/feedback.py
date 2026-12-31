# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Human decisions on suggestions. The only way a suggestion changes status besides expiry.

A decision is up to four writes: the status, its ``feedback`` row, the minutes and the counter. They are one transaction, so
it is stored whole or not at all, and the status is read under the same lock, so two sessions can't store it twice. The
sinks come after it: a failed push loses no decision, and ``accept`` again pushes again."""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

from .analyze.suggest import _hydrate
from .db import ledger_add, one, transaction
from .sinks.base import dispatch

OUTCOMES = ("won", "lost", "meeting", "reply", "none")


class FeedbackError(Exception):
    pass


class Feedback:
    def __init__(self, conn: sqlite3.Connection, sinks: list, now: Callable[[], float] = time.time):
        self.conn = conn
        self.sinks = sinks
        self.now = now

    def _get(self, sid: int) -> dict:
        r = one(self.conn, "SELECT * FROM suggestions WHERE id=?", (sid,))
        if r is None:
            raise FeedbackError(f"no suggestion {sid}")
        return _hydrate(r)

    def _set(self, sid: int, status: str, reason: str | None = None, outcome: str | None = None, minutes: int | None = None) -> dict:
        now = self.now()
        self.conn.execute("UPDATE suggestions SET status=?, updated_at=? WHERE id=?", (status, now, sid))
        self.conn.execute("INSERT INTO feedback(suggestion_id, at, status, reason, outcome, minutes_spent) VALUES (?,?,?,?,?,?)",
                          (sid, now, status, reason, outcome, minutes))
        if minutes is not None:
            self._book(sid, minutes, now)
        return self._get(sid)

    def _book(self, sid: int, minutes: int, now: float) -> None:
        """One booking per suggestion: a corrected ``done`` replaces it, on the day the minutes were first booked. A second
        booking would count both, and the difference booked today would take minutes off a day they were never on."""
        mine = ("human_minutes", f"suggestion:{sid}")
        first = one(self.conn, "SELECT MIN(ts) AS ts FROM budget_ledger WHERE kind=? AND ref=?", mine)["ts"]
        self.conn.execute("DELETE FROM budget_ledger WHERE kind=? AND ref=?", mine)
        if minutes:
            ledger_add(self.conn, mine[0], minutes, mine[1], now if first is None else first)

    def _calibrate(self, kind: str, col: str) -> None:
        self.conn.execute(f"INSERT INTO calibration(kind, multiplier, {col}, updated_at) VALUES (?, 1.0, 1, ?) "  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                          f"ON CONFLICT(kind) DO UPDATE SET {col}={col}+1, updated_at=excluded.updated_at", (kind, self.now()))

    def _counted(self, sid: int) -> str | None:
        """"accepted" or "dismissed", whichever this suggestion was last: the counter that holds it. Read before ``_set``."""
        return (one(self.conn, "SELECT status FROM feedback WHERE suggestion_id=? AND status IN ('accepted','dismissed') ORDER BY id DESC LIMIT 1",
                    (sid,)) or {}).get("status")

    def _move(self, kind: str, before: str | None, col: str) -> None:
        """Count one suggestion once: under ``col``, and no longer under what it was counted before."""
        if before == col:
            return
        self._calibrate(kind, col)
        if before:
            self.conn.execute(f"UPDATE calibration SET {before}=MAX({before}-1, 0) WHERE kind=?", (kind,))  # noqa: S608 — 'accepted' or 'dismissed'

    def _last(self, sid: int) -> dict:
        return one(self.conn, "SELECT at, status, reason, outcome, minutes_spent FROM feedback WHERE suggestion_id=? ORDER BY id DESC LIMIT 1", (sid,)) or {}

    def _stored(self, s: dict, status: str) -> bool:
        """True when ``status`` is the suggestion's status and its last decision. Older versions wrote the status first and
        on its own, so a stop in between left it without its decision: that one is stored when the person decides again."""
        return s["status"] == status and self._last(s["id"]).get("status") == status

    def _unbooked(self, s: dict, outcome: str, minutes: int | None) -> bool:
        """True when this is the ``done`` stored last, given again, and its minutes were never booked: an older version was
        stopped between the two. The counter comes after the minutes, so it is missing too."""
        last = self._last(s["id"])
        return (self._stored(s, "done") and bool(last["minutes_spent"]) and outcome == last["outcome"]
                and minutes in (None, last["minutes_spent"])
                and one(self.conn, "SELECT 1 AS x FROM budget_ledger WHERE kind='human_minutes' AND ref=?", (f"suggestion:{s['id']}",)) is None)

    def accept(self, sid: int) -> tuple[dict, list[tuple[str, str]]]:
        with transaction(self.conn):
            s = self._get(sid)
            if s["status"] == "held":
                raise FeedbackError(f"suggestion {sid} is held ({s['held_reason']}); review the source first")
            if s["status"] in ("expired", "redacted"):
                raise FeedbackError(f"suggestion {sid} is {s['status']}")
            if not self._stored(s, "accepted"):
                before = self._counted(sid)
                s = self._set(sid, "accepted")
                self._move(s["kind"], before, "accepted")
        return s, dispatch(self.conn, self.sinks, s, "accept", self.now())  # idempotent

    def dismiss(self, sid: int, reason: str | None = None) -> dict:
        with transaction(self.conn):
            s = self._get(sid)
            if s["status"] in ("done", "redacted"):
                raise FeedbackError(f"suggestion {sid} is {s['status']}")
            stored = self._stored(s, "dismissed")
            if stored and (reason is None or reason == self._last(sid)["reason"]):
                return s
            before = self._counted(sid)
            s = self._set(sid, "dismissed", reason=reason)
            self._move(s["kind"], before, "dismissed")  # a new reason for the same dismissal is kept, and counts no second time
        return s

    def done(self, sid: int, outcome: str, minutes: int | None = None) -> tuple[dict, list[tuple[str, str]]]:
        if outcome not in OUTCOMES:
            raise FeedbackError(f"outcome must be one of {OUTCOMES}")
        with transaction(self.conn):
            s = self._get(sid)
            if self._unbooked(s, outcome, minutes):
                last = self._last(sid)
                self._book(sid, last["minutes_spent"], last["at"])
            elif s["status"] not in ("accepted", "new") and (s["status"] != "done" or self._stored(s, "done")):
                raise FeedbackError(f"suggestion {sid} is {s['status']}; accept it first")
            else:
                s = self._set(sid, "done", outcome=outcome, minutes=minutes)
            if outcome in ("won", "meeting", "reply"):
                self._calibrate(s["kind"], "won")
        return s, dispatch(self.conn, self.sinks, s, "done", self.now())
