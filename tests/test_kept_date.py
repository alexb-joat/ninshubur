# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The day a posting went up stays known when its source stops telling it."""
from __future__ import annotations

from ninshubur.db import one, rows
from tests.conftest import NOW, SAMPLE_ROUTES, Env, trust, write_config

HOST = "acme.wd5.myworkdayjobs.com"
DAY = 86400
TODAY = NOW - NOW % DAY


def workday(home):
    write_config(home, {"acme-careers": {"adapter": "workday", "params": {"boards": [{"host": HOST, "site": "Careers"}]},
                                         "trust": trust(1, "workday_postings.v1", hosts=[HOST])}})
    answer = {"body": None}
    return Env(home, {**SAMPLE_ROUTES, (HOST, "/robots.txt"): {"status": 404, "body": ""},
                      (HOST, "/wday/cxs/acme/Careers/jobs"): answer}), answer


def read(env, answer, posted: str | None, bullet: str) -> tuple:
    """One visit: the job's own date, and its dates in the calendar table. ``bullet`` makes each answer a new one."""
    row = {"title": "Nurse", "externalPath": "/job/Porto/Nurse_JR-100001", "bulletFields": [bullet]}
    answer["body"] = {"total": 1, "jobPostings": [row | ({"postedOn": posted} if posted else {})]}
    env.run_once()
    it = one(env.conn, "SELECT id, published_at FROM items WHERE kind='hiring'")
    return it["published_at"], [r["at"] for r in rows(env.conn, "SELECT at FROM item_dates WHERE item_id=? AND kind='posted'", (it["id"],))]


def test_a_job_keeps_its_day_when_the_board_says_only_30_plus(home):
    env, answer = workday(home)
    assert read(env, answer, "Posted Today", "JR-100001") == (TODAY, [TODAY])
    env.clock.advance(31 * DAY)
    assert read(env, answer, "Posted 30+ Days Ago", "JR-100002") == (TODAY, [TODAY])
    env.clock.advance(8 * DAY)
    assert read(env, answer, None, "JR-100003") == (TODAY, [TODAY])


def test_a_new_day_the_board_gives_replaces_the_old_one(home):
    env, answer = workday(home)
    read(env, answer, "Posted Today", "JR-100001")
    env.clock.advance(40 * DAY)
    assert read(env, answer, "Posted Yesterday", "JR-100002") == (TODAY + 39 * DAY, [TODAY + 39 * DAY])


def test_a_job_that_never_had_a_day_gets_none(home):
    env, answer = workday(home)
    assert read(env, answer, "Posted 30+ Days Ago", "JR-100001") == (None, [])
