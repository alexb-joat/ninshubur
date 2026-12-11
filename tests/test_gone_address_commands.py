# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""G43 beside the other ways of asking: a run that is stopped half way, ``look`` and ``lookup``. Names are made up."""
from __future__ import annotations

import json

from ninshubur import control
from ninshubur.logs import read_jsonl
from tests.test_gone_address import HOST, SRC, Rig

ADDRESS = f"https://{HOST}/v1/boards/board01/jobs?content=false"


def gone_lines(rig: Rig) -> list[dict]:
    return [r for r in read_jsonl(rig.home / "logs" / "policy.jsonl") if r["event"] == "address_gone"]


def test_a_run_stopped_after_the_fifth_answer_says_gone_once_not_twice(home):
    """L4a. board01 has answered 404 four times. In the fifth run it answers 404 again, and then the person stops all
    fetching. Nothing of that run is saved (it is asked again after the resume), so the line must not be written for it."""
    rig = Rig(home, 3)
    rig.mode["board01"] = 404
    for _ in range(4):
        rig.go()
    assert gone_lines(rig) == []
    rig.mode["board02"] = "stop"
    report, _ = rig.go()
    assert report.stopped and control.stop_path(home).exists()
    assert gone_lines(rig) == [], "the run was stopped: its answers are not kept, so they are not announced"
    control.resume(home)
    rig.mode["board02"] = "ok"
    rig.go()
    assert [r["change"] for r in gone_lines(rig)] == ["gone"]  # the fifth answer, once
    rig.go()
    assert [r["change"] for r in gone_lines(rig)] == ["gone"]


def test_a_run_stopped_after_an_address_left_the_config_says_so_once(home):
    rig = Rig(home, 3)
    rig.mode["board01"] = 404
    for _ in range(5):
        rig.go()
    assert [r["change"] for r in gone_lines(rig)] == ["gone"]
    rig.start(["board02", "board03"])  # board01 leaves the config
    rig.mode["board02"] = "stop"
    report, _ = rig.go()
    assert report.stopped
    assert [r["change"] for r in gone_lines(rig)] == ["gone"]  # "left_config" waits for a run that is saved
    control.resume(home)
    rig.mode["board02"] = "ok"
    rig.go()
    assert [r["change"] for r in gone_lines(rig)] == ["gone", "left_config"]


def test_look_never_asks_an_address_that_is_gone(home):
    """L4b. ``look`` fetches the first address a source plans. With board01 gone it takes the next one."""
    from ninshubur.config import load_config
    from ninshubur.look import preflight
    from ninshubur.policy import Policy
    rig = Rig(home, 3)
    rig.mode["board01"] = 404
    for _ in range(6):
        rig.go()
    rig.env.conn.commit()
    cfg = load_config(home, policy=Policy.load(home), quiet_overlay=True)
    pf = preflight(home, cfg, rig.env.conn, SRC, rig.env.clock.now())
    assert pf.refusal is None and pf.url == f"https://{HOST}/v1/boards/board02/jobs?content=false"


def test_look_refuses_with_the_gone_line_when_every_address_is_gone(home):
    from ninshubur.config import load_config
    from ninshubur.look import preflight
    from ninshubur.policy import Policy
    rig = Rig(home, 2)
    rig.go()
    streaks = {f"https://{HOST}/v1/boards/{b}/jobs?content=false": {"n": 5, "status": 404, "since": 1791806400.0, "at": 1791806400.0}
               for b in rig.names}
    rig.env.conn.execute("UPDATE sources SET state=? WHERE name=?", (json.dumps({"addresses": {"planned": 2, "streaks": streaks}}), SRC))
    rig.env.conn.commit()
    cfg = load_config(home, policy=Policy.load(home), quiet_overlay=True)
    pf = preflight(home, cfg, rig.env.conn, SRC, rig.env.clock.now())
    assert pf.code == "address_gone" and "2 of 2 addresses gone" in pf.refusal


def test_lookup_of_an_event_whose_page_is_gone_asks_nothing(home):
    """L4b. ``lookup`` crawls one event's home page: when that address is gone for the source, it is not asked."""
    rig = Rig(home, 1)
    rig.go()
    url = "https://events.example/gone-conf"
    rig.env.conn.execute("UPDATE sources SET state=? WHERE name=?", (json.dumps({"addresses": {"planned": 4, "streaks": {
        url: {"n": 5, "status": 404, "since": 1791806400.0, "at": 1791806400.0}}}}), SRC))
    before = len(rig.env.seen.calls)
    import asyncio
    report, collected = asyncio.run(rig.env.scheduler.crawl_event(SRC, {"url": url, "uid": "e1", "title": "Gone Conf"}))
    assert collected == [] and report.fetched == 0 and len(rig.env.seen.calls) == before
    assert "events.example/gone-conf, 404" in report.note and f"sources review {SRC} --clear" in report.note
