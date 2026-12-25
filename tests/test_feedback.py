# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A person's decision is stored whole or not at all, once, and a retry finishes what was interrupted."""
from __future__ import annotations

import sqlite3
import threading

import pytest

from ninshubur.db import connect, one, rows
from ninshubur.feedback import Feedback, FeedbackError
from ninshubur.results import decisions_by_company
from tests.conftest import NOW

KIND = "service_request_lead"
WRITES = ("UPDATE suggestions", "INSERT INTO feedback", "INSERT INTO budget_ledger", "INSERT INTO calibration")


class Cut:
    """A connection that fails once, at the first statement that starts with ``at``, as a locked database or a kill would."""

    def __init__(self, conn: sqlite3.Connection, at: str):
        self.conn, self.at = conn, at

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, sql, *args):
        if self.at and sql.startswith(self.at):
            self.at = ""
            raise sqlite3.OperationalError("database is locked")
        return self.conn.execute(sql, *args)


@pytest.fixture
def conn(home):
    c = connect(home)
    yield c
    c.close()


def suggestion(conn, status: str = "new", kind: str = KIND) -> int:
    n = conn.execute("SELECT COUNT(*) FROM suggestions").fetchone()[0]
    return int(conn.execute(
        """INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value, est_cost,
           expires_at, status, created_at, updated_at) VALUES (?, ?, 'p', 't', '[]', '[]', '[]', 0.5, 10, 5, ?, ?, ?, ?)""",
        (f"fp-{n}", kind, NOW + 30 * 86400, status, NOW, NOW)).lastrowid)


def stored(conn, sid: int) -> tuple:
    """(status, the feedback rows' statuses, the calibration counters, the minutes booked)"""
    cal = one(conn, "SELECT accepted, dismissed, won FROM calibration WHERE kind=?", (KIND,))
    return (one(conn, "SELECT status FROM suggestions WHERE id=?", (sid,))["status"],
            [r["status"] for r in rows(conn, "SELECT status FROM feedback WHERE suggestion_id=? ORDER BY id", (sid,))],
            tuple(cal.values()) if cal else (0, 0, 0),
            one(conn, "SELECT COALESCE(SUM(amount), 0) AS m FROM budget_ledger WHERE kind='human_minutes'")["m"])


DECIDE = {
    "accept": (lambda fb, sid: fb.accept(sid), ("accepted", ["accepted"], (1, 0, 0), 0)),
    "dismiss": (lambda fb, sid: fb.dismiss(sid, "not now"), ("dismissed", ["dismissed"], (0, 1, 0), 0)),
    "done": (lambda fb, sid: fb.done(sid, "won", 30), ("done", ["done"], (0, 0, 1), 30)),
}


@pytest.mark.parametrize("name,at", [(n, w) for n in DECIDE for w in WRITES if n == "done" or "ledger" not in w])
def test_an_interrupted_decision_leaves_nothing_and_a_retry_stores_it(conn, name, at):
    decide, want = DECIDE[name]
    sid = suggestion(conn)
    with pytest.raises(sqlite3.OperationalError):
        decide(Feedback(Cut(conn, at), [], now=lambda: NOW), sid)
    assert stored(conn, sid) == ("new", [], (0, 0, 0), 0)
    decide(Feedback(conn, [], now=lambda: NOW), sid)
    assert stored(conn, sid) == want


@pytest.mark.parametrize("name", DECIDE)
def test_a_decision_an_older_version_half_stored_is_stored_by_a_retry(conn, name):
    decide, want = DECIDE[name]
    sid = suggestion(conn, status=want[0])           # the status was written, the decision was not
    decide(Feedback(conn, [], now=lambda: NOW), sid)
    assert stored(conn, sid) == want


@pytest.mark.parametrize("again", [30, None], ids=["with the minutes", "without them"])
def test_minutes_an_older_version_left_out_are_booked_by_the_same_done_again(conn, again):
    clock = [NOW]
    fb = Feedback(conn, [], now=lambda: clock[0])
    sid = suggestion(conn, status="done")            # stopped after the feedback row: no minutes, no counter
    conn.execute("INSERT INTO feedback(suggestion_id, at, status, outcome, minutes_spent) VALUES (?, ?, 'done', 'won', 30)", (sid, NOW))
    clock[0] += 3 * 86400
    for other in (("lost", 30), ("won", 10)):        # another decision is a correction, and needs `accept` first
        with pytest.raises(FeedbackError, match="accept it first"):
            fb.done(sid, *other)
    fb.done(sid, "won", again)
    assert stored(conn, sid) == ("done", ["done"], (0, 0, 1), 30) and booked(conn) == [(NOW, 30)]
    with pytest.raises(FeedbackError, match="accept it first"):
        fb.done(sid, "won", again)


def test_a_half_stored_change_of_mind_is_stored_by_a_retry(conn):
    fb = Feedback(conn, [], now=lambda: NOW)
    sid = suggestion(conn)
    fb.dismiss(sid)
    conn.execute("UPDATE suggestions SET status='accepted' WHERE id=?", (sid,))
    fb.accept(sid)
    assert stored(conn, sid)[1] == ["dismissed", "accepted"]


def test_the_same_decision_again_is_stored_once_and_a_new_reason_is_kept(conn):
    fb = Feedback(conn, [], now=lambda: NOW)
    a, d = suggestion(conn), suggestion(conn)
    for _ in range(2):
        fb.accept(a)
        fb.dismiss(d, "not now")
    fb.dismiss(d)
    assert stored(conn, a)[1:3] == (["accepted"], (1, 1, 0)) and stored(conn, d)[1] == ["dismissed"]
    fb.dismiss(d, "wrong market")                    # a reason given later is kept; the decision still counts once
    assert [r["reason"] for r in rows(conn, "SELECT reason FROM feedback WHERE status='dismissed' ORDER BY id")] == ["not now", "wrong market"]
    assert stored(conn, d)[2] == (1, 1, 0)


def test_a_finished_suggestion_is_still_not_done_twice(conn):
    fb = Feedback(conn, [], now=lambda: NOW)
    sid = suggestion(conn)
    fb.done(sid, "won", 30)
    with pytest.raises(FeedbackError, match="accept it first"):
        fb.done(sid, "won", 30)
    assert stored(conn, sid) == ("done", ["done"], (0, 0, 1), 30)


@pytest.mark.parametrize("name", DECIDE)
def test_two_sessions_deciding_at_once_store_it_once(home, conn, name):
    decide, want = DECIDE[name]
    sid = suggestion(conn)
    both = threading.Barrier(2, timeout=10)
    met, errors = threading.local(), []

    class Meet(Cut):
        """Both sessions reach their first write, or the lock in front of it, before either goes on."""

        def execute(self, sql, *args):
            if not getattr(met, "yes", False) and sql.startswith(("BEGIN", "UPDATE")):
                met.yes = True
                both.wait()
            return self.conn.execute(sql, *args)

    def session():
        c = connect(home)
        try:
            decide(Feedback(Meet(c, ""), [], now=lambda: NOW), sid)
        except FeedbackError:
            pass                                     # the second `done` is told that it is done
        except Exception as e:
            errors.append(e)
        finally:
            c.close()

    threads = [threading.Thread(target=session) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not errors and stored(conn, sid) == want


def test_a_company_shows_the_decision_made_last_after_the_clock_was_set_back(conn):
    clock = [NOW]
    fb = Feedback(conn, [], now=lambda: clock[0])
    sid = suggestion(conn)
    conn.execute("UPDATE suggestions SET entity_keys='[\"company:quillfeather.example\"]' WHERE id=?", (sid,))
    fb.accept(sid)
    clock[0] -= 3600
    fb.dismiss(sid)
    assert decisions_by_company(conn, "p") == {"company:quillfeather.example": "dismissed"}


def booked(conn) -> list[tuple]:
    return [(r["ts"], r["amount"]) for r in rows(conn, "SELECT ts, amount FROM budget_ledger WHERE kind='human_minutes' ORDER BY id")]


def test_corrected_minutes_replace_the_ones_booked_on_the_day_they_were_booked(conn):
    clock = [NOW]
    fb = Feedback(conn, [], now=lambda: clock[0])
    sid, other = suggestion(conn), suggestion(conn)
    fb.done(other, "none", 7)
    fb.done(sid, "won", 100)
    clock[0] += 3 * 86400
    for minutes, want in ((10, 10), (None, 10), (25, 25), (0, 0)):
        fb.accept(sid)
        fb.done(sid, "won", minutes)                 # without --minutes, the minutes booked stay
        assert booked(conn) == [(NOW, 7)] + ([(NOW, want)] if want else [])


def test_minutes_an_older_version_booked_twice_are_put_right_by_the_next_correction(conn):
    clock = [NOW]
    fb = Feedback(conn, [], now=lambda: clock[0])
    sid = suggestion(conn)
    fb.done(sid, "won", 100)
    conn.execute("INSERT INTO budget_ledger(ts, kind, amount, ref) VALUES (?, 'human_minutes', 10, ?)", (NOW + 60, f"suggestion:{sid}"))
    clock[0] += 120
    fb.accept(sid)
    assert len(booked(conn)) == 2                    # only new minutes change what is booked
    fb.done(sid, "won", 10)
    assert booked(conn) == [(NOW, 10)]


def test_a_changed_decision_moves_the_calibration_counter_and_does_not_add_one(conn):
    """Dismiss, dismiss, accept, dismiss, accept on one suggestion counted 2 accepted and 3 dismissed."""
    sid, fb = suggestion(conn), Feedback(conn, [], lambda: NOW)
    for decide in (fb.dismiss, fb.accept, fb.dismiss, fb.accept):
        decide(sid)
    assert stored(conn, sid)[2] == (1, 0, 0)
    fb.done(sid, "lost")
    fb.accept(sid)
    assert stored(conn, sid)[2] == (1, 0, 0)
    fb.dismiss(suggestion(conn))
    assert stored(conn, sid)[2] == (1, 1, 0)
