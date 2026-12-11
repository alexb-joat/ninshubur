# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""A record of a source's address streaks that is not in the shape the crawler writes must never raise (G43, point D).

The bad entry alone is dropped, the rest of the record stands, one ``address_record_bad`` line names the source (and nothing of
the bad entry), and ``status``, ``health`` and the page keep working. Names are made up.
"""
from __future__ import annotations

import json

import pytest

from ninshubur.logs import read_jsonl
from tests.test_gone_address import HOST, SRC, Rig

GOOD = f"https://{HOST}/v1/boards/board02/jobs?content=false"
BAD_KEY = "https://marker-host.invalid/never-print-this"
STREAK = {"n": 2, "status": 404, "since": 1791806400.0, "at": 1791806400.0}


def bad_states() -> dict[str, dict]:
    return {
        "a list instead of a dict": {"addresses": [1, 2, 3]},
        "a string instead of a dict": {"addresses": "five"},
        "streaks as a list": {"addresses": {"planned": 3, "streaks": [STREAK]}},
        "an entry that is a list": {"addresses": {"planned": 3, "streaks": {GOOD: STREAK, BAD_KEY: [1, 2]}}},
        "an entry without at": {"addresses": {"planned": 3, "streaks": {GOOD: STREAK, BAD_KEY: {"n": 4, "status": 404, "since": 1.0}}}},
        "a string where a number belongs": {"addresses": {"planned": 3, "streaks": {GOOD: STREAK, BAD_KEY: {**STREAK, "n": "5"}}}},
        "a number that is not finite": {"addresses": {"planned": 3, "streaks": {GOOD: STREAK, BAD_KEY: {**STREAK, "at": float("inf")}}}},
        "a time nobody can show": {"addresses": {"planned": 3, "streaks": {GOOD: STREAK, BAD_KEY: {**STREAK, "since": 1e300}}}},
        "a bool where a number belongs": {"addresses": {"planned": 3, "streaks": {GOOD: STREAK, BAD_KEY: {**STREAK, "n": True}}}},
        "planned that is a string": {"addresses": {"planned": "many", "streaks": {GOOD: STREAK}}},
        "followups that is a list": {"followups": ["x"], "addresses": {"planned": 3, "streaks": {GOOD: STREAK}}},
        "followups without n": {"followups": {"status": 403, "since": 1.0, "at": 1.0}, "addresses": {"planned": 3, "streaks": {GOOD: STREAK}}},
    }


@pytest.fixture
def rig(home):
    return Rig(home, 3)


def put_state(rig: Rig, state: dict) -> None:
    if rig.row is None:
        rig.go()  # the source exists, with a state of its own
    rig.env.conn.execute("UPDATE sources SET state=? WHERE name=?", (json.dumps(state), SRC))
    rig.env.conn.commit()


def lines(rig: Rig) -> list[dict]:
    return [r for r in read_jsonl(rig.home / "logs" / "policy.jsonl") if r["event"] == "address_record_bad"]


@pytest.mark.parametrize("name", list(bad_states()))
def test_status_health_and_the_page_run_on_a_bad_record(rig, name, capsys):
    from ninshubur import health
    from ninshubur.__main__ import main
    from ninshubur.config import load_config
    from ninshubur.db import connect_readonly
    from ninshubur.policy import Policy
    from ninshubur.schedule import gone_text, status_summary
    from ninshubur.webstate import build_state
    put_state(rig, bad_states()[name])
    now = rig.env.clock.now()
    assert gone_text(json.loads(rig.row["state"])) is None  # nothing in these records is gone
    assert status_summary(rig.env.conn, now)["sources"][0]["name"] == SRC
    assert main(["status"]) == 0
    assert SRC in capsys.readouterr().out
    assert health.check(rig.home, now).state in ("ok", "degraded")
    cfg = load_config(rig.home, policy=Policy.load(rig.home), quiet_overlay=True)
    page = build_state(rig.home, Policy.load(rig.home), cfg, connect_readonly(rig.home), now)
    assert next(r for r in page["sources"] if r["name"] == SRC)["gone"] is None


@pytest.mark.parametrize("name", list(bad_states()))
def test_a_run_on_a_bad_record_drops_only_the_bad_entry_and_says_so_once(rig, name):
    put_state(rig, bad_states()[name])
    rig.mode["board02"] = "ok"
    report, asked = rig.go()
    assert report.errors == 0 and len(asked) >= 2  # the run went on
    [line] = lines(rig)
    assert line["source"] == SRC and line["dropped"] >= 1
    assert BAD_KEY not in json.dumps(line) and set(line) <= {"ts", "event", "source", "dropped"}
    state = json.loads(rig.row["state"])
    assert BAD_KEY not in json.dumps(state)
    rig.go()
    assert len(lines(rig)) == 1  # said once: the record is whole again


def test_the_good_entries_of_a_partly_bad_record_stand(rig):
    """board02 waits after two answers of 404 (its own record, whole); the bad entry next to it is dropped; the run asks
    board02 only when its wait is over."""
    rig.go()
    put_state(rig, {"addresses": {"planned": 3, "streaks": {GOOD: {**STREAK, "at": rig.env.clock.now()},
                                                           BAD_KEY: {"n": "5"}}}})
    rig.mode["board02"] = 404
    _, asked = rig.go(60)  # a minute on: board02 (wait 24 h) is still waiting
    assert "board02" not in asked and len(asked) == 2
    streaks = json.loads(rig.row["state"])["addresses"]["streaks"]
    assert list(streaks) == [GOOD] and streaks[GOOD]["n"] == 2


def test_a_gone_address_next_to_a_bad_entry_is_still_gone(rig):
    from ninshubur.schedule import gone_text
    put_state(rig, {"addresses": {"planned": 3, "streaks": {GOOD: {**STREAK, "n": 5}, BAD_KEY: {"n": 5}}}})
    assert gone_text(json.loads(rig.row["state"])).startswith("1 of 3 address")
    _, asked = rig.go()
    assert "board02" not in asked
