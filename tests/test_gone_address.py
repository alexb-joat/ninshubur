# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""One address of a source that has many must not slow down or stop the others (guardrail G43).

Every source and address name here is made up. The fake network is the mock transport; time is the test clock, advanced by
hand, so nothing depends on how fast the machine is.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.logs import read_jsonl
from ninshubur.schedule import RunReport
from tests.conftest import Env, trust, write_config

HOST = "boards-api.greenhouse.io"
SRC = "board-source"
DAY = 86400


class Rig:
    """A source of ``n`` addresses on one host. ``mode[address]`` is what the host answers for it: "ok" (a new page each run),
    "same" (a page that never changes: 304 after the first), a status number,
    "binary" (a 200 holding a binary file: a content finding), or "down" (the connection fails)."""

    def __init__(self, home, n: int = 24, *, names: list[str] | None = None):
        self.home = home
        self.runs = 0
        self.mode: dict[str, object] = {}
        self.start(names or [f"board{i:02d}" for i in range(1, n + 1)])

    def start(self, names: list[str]) -> None:
        """(Re)write the config with these addresses and open a fresh scheduler on the same data folder and clock."""
        self.names = names
        for b in names:
            self.mode.setdefault(b, "ok")
        write_config(self.home, {SRC: {"adapter": "greenhouse", "params": {"boards": names}, "trust": trust(0, "greenhouse_jobs.v1")}})
        routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}}
        for b in names:
            routes[(HOST, f"/v1/boards/{b}/jobs")] = self._answer(b)
        old = getattr(self, "env", None)
        self.env = Env(self.home, routes, clock=old.clock if old else None)

    def _answer(self, board: str):
        def answer(request: httpx.Request) -> httpx.Response:
            how = self.mode[board]
            if how == "stop":  # the person stops all fetching while this run is going: this answer is fine, the next request is refused
                from ninshubur import control
                control.stop_path(self.home).write_text("{}")
                how = "ok"
            if how == "down":
                raise httpx.ConnectError("[Errno 111] Connection refused")
            if how == "binary":  # a 200 whose body starts with a binary magic number: a content finding (``binary_magic``)
                return httpx.Response(200, content=b"%PDF-1.4 not json", headers={"Content-Type": "application/json"})
            if isinstance(how, int):
                return httpx.Response(how, content=b"no", headers={"Content-Type": "text/plain"})
            n = 1 if how == "same" else self.runs
            job = {"id": n, "title": f"Role {n}", "absolute_url": f"https://jobs.example/{board}/{n}",
                   "updated_at": "2026-10-05T10:00:00-04:00", "first_published": "2026-10-01T09:00:00-04:00",
                   "location": {"name": "Remote"}}
            return httpx.Response(200, content=json.dumps({"jobs": [job], "meta": {"total": 1}}).encode(),
                                  headers={"Content-Type": "application/json", "ETag": f'"{board}-{n}"'})
        return answer

    def go(self, advance: float = 2 * DAY + 600):
        """Move the clock on, run the source once (forced, so only the address rules decide), and return the report and
        the addresses that were asked in this run."""
        self.env.clock.advance(advance)
        self.runs += 1
        before = len(self.env.seen.calls)
        report = self.env.run_once(force=True)[0]
        asked = [c[1].split("/")[3] for c in self.env.seen.calls[before:] if c[1].startswith("/v1/boards/")]
        return report, asked

    @property
    def row(self) -> dict:
        return self.env.source(SRC)

    def policy_log(self) -> list[dict]:
        return read_jsonl(self.home / "logs" / "policy.jsonl")


@pytest.fixture
def rig(home):
    return Rig(home)


def test_one_dead_address_of_24_leaves_the_source_alone(rig):
    """The live case: one board of 24 answers 404 on every run, the other 23 answer well. The source stays ok on its base
    interval for as long as that goes on, and from the sixth run the dead address is no longer asked."""
    rig.mode["board07"] = 404
    base = None
    for run in range(5):
        report, asked = rig.go()
        base = base or rig.row["base_interval_s"]
        assert "board07" in asked, f"run {run + 1} must still try it (its wait has passed)"
        assert report.errors == 1 and report.changed == 23
        assert rig.row["health"] == "ok", f"run {run + 1}"
        assert rig.row["interval_s"] == base and rig.row["fail_count"] == 0
    report, asked = rig.go()
    assert len(asked) == 23 and "board07" not in asked
    assert report.errors == 0 and rig.row["health"] == "ok" and rig.row["interval_s"] == base
    from ninshubur.schedule import status_summary
    text = status_summary(rig.env.conn, rig.env.clock.now())["sources"][0]["gone"]
    assert text and "board07" in text and text.startswith("1 of 24 addresses gone: ")  # the status text names it


def test_a_gone_address_is_not_asked_again_until_a_person_clears_it(rig):
    rig.mode["board07"] = 404
    for _ in range(5):
        rig.go()
    for _ in range(3):
        _, asked = rig.go(30 * DAY)  # a month on: still gone
        assert "board07" not in asked and len(asked) == 23
    rig.mode["board07"] = "ok"  # the site put the page back, but nobody has looked
    assert "board07" not in rig.go(30 * DAY)[1]
    rig.env.ingestor.clear(SRC)  # `ninshubur sources review board-source --clear`
    report, asked = rig.go()
    assert "board07" in asked and len(asked) == 24 and report.errors == 0


def test_an_address_with_a_streak_waits_by_itself_and_the_wait_doubles(rig):
    """base 6 h: after the first 404 it waits 12 h, then 24 h, then 48 h (the maximum), while its neighbours keep their runs."""
    rig.mode["board07"] = 404
    h = 3600
    steps = [(0, True), (6 * h + 600, False), (6 * h + 600, True),   # 12 h wait passed on the third run
             (12 * h + 600, False), (12 * h + 600, True),            # 24 h wait
             (24 * h + 600, False), (24 * h + 600, True)]            # 48 h wait (the maximum)
    for advance, asked_now in steps:
        report, asked = rig.go(advance)
        assert ("board07" in asked) is asked_now, (advance, asked_now)
        assert len(asked) == (24 if asked_now else 23)
        assert rig.row["health"] == "ok" and rig.row["fail_count"] == 0 and rig.row["interval_s"] == rig.row["base_interval_s"]


def test_a_good_answer_ends_a_streak_but_a_timeout_neither_adds_nor_ends_it(rig):
    rig.mode["board07"] = 404
    for _ in range(3):
        rig.go()
    rig.mode["board07"] = "down"
    for _ in range(3):  # three timeouts between the answers change nothing
        rig.go()
    rig.mode["board07"] = 404
    rig.go()  # the fourth 404
    assert "board07" in rig.go()[1]  # asked again, and that was the fifth 404
    assert "board07" not in rig.go()[1]  # so it is gone now
    rig.env.ingestor.clear(SRC)
    rig.mode["board07"] = 404
    for _ in range(4):
        rig.go()
    rig.mode["board07"] = "ok"
    rig.go()  # a 200 ends the streak at four
    rig.mode["board07"] = 404
    for _ in range(4):
        rig.go()
    assert "board07" in rig.go()[1]  # four 404s since the 200, so it is still asked: the streak began again


def test_a_source_is_broken_only_when_every_address_is_gone(home):
    rig = Rig(home, 2)
    rig.mode["board01"] = 404
    for _ in range(6):
        rig.go()
    assert rig.row["health"] == "ok"  # one of two is gone, the other answers
    rig.mode["board02"] = 410
    for _ in range(4):
        rig.go()
        assert rig.row["health"] == "ok"
    rig.go()
    assert rig.row["health"] == "broken" and rig.row["health_reason"]
    assert rig.env.run_once(force=True) == []  # a broken source is not run (G22)


def test_a_source_with_one_address_still_turns_broken_at_five(home):
    rig = Rig(home, 1)
    rig.mode["board01"] = 404
    intervals = []
    for run in range(5):
        _, asked = rig.go(2 * DAY)  # forced runs, each after the address's own wait (48 h at most): it is asked every time
        assert asked == ["board01"]
        intervals.append(rig.row["interval_s"])
        assert rig.row["health"] == ("broken" if run == 4 else "ok")
    assert intervals == sorted(intervals) and intervals[-1] > intervals[0]
    assert rig.row["fail_count"] == 5


def test_timeouts_cannot_count_toward_broken_by_themselves(home):
    """Network errors alone never make a source broken, however many runs fail (no 401/403/404/410 in any of them). The
    fifth failing run that has one does, as on ``main`` (the floor, test_gone_address_floor): this replaces the earlier
    expectation that four errors and then one 404 leave the source ok, which asked a site more often than ``main``."""
    rig = Rig(home, 1)
    rig.mode["board01"] = "down"
    for _ in range(6):
        rig.go()
    assert rig.row["health"] == "ok" and rig.row["fail_count"] == 6
    rig.mode["board01"] = 404
    rig.go()
    assert rig.row["health"] == "broken" and "401/403/404/410" in rig.row["health_reason"]


def test_a_run_with_a_good_answer_does_not_back_off_for_another_addresss_refusal(rig):
    """Only a 401/403/404/410 is an address's own business; a timeout and a 5xx back the source off (test_gone_address_politeness)."""
    for how in (404, 401, 403, 410):
        rig.mode["board03"] = how
        report, _ = rig.go()
        assert report.errors == 1 and report.changed == 23
        assert rig.row["fail_count"] == 0 and rig.row["interval_s"] == rig.row["base_interval_s"], how
        rig.env.ingestor.clear(SRC)


def test_a_run_with_no_good_answer_backs_off_as_before(home):
    rig = Rig(home, 3)
    for b in rig.names:
        rig.mode[b] = "down"
    fails, intervals = [], []
    for _ in range(3):
        rig.go()
        fails.append(rig.row["fail_count"])
        intervals.append(rig.row["interval_s"])
    assert fails == [1, 2, 3] and intervals == sorted(intervals) and intervals[0] > rig.row["base_interval_s"]


@pytest.mark.parametrize("status", [429, 503])
def test_when_the_host_asks_for_less_the_whole_source_backs_off(rig, status):
    rig.mode["board03"] = status
    report, _ = rig.go()
    assert report.changed >= 1  # the other addresses answered well, and still:
    assert rig.row["fail_count"] == 1 and rig.row["interval_s"] > rig.row["base_interval_s"]


def test_an_address_that_leaves_the_config_loses_its_record(rig):
    rig.mode["board07"] = 404
    rig.go()
    assert json.loads(rig.row["state"])["addresses"]
    rig.start([b for b in rig.names if b != "board07"])
    rig.go()
    assert not json.loads(rig.row["state"]).get("addresses")
    rig.start(rig.names + ["board07"])  # put back, it starts again at none
    rig.go()
    streaks = json.loads(rig.row["state"])["addresses"]["streaks"]
    assert streaks[f"https://{HOST}/v1/boards/board07/jobs?content=false"]["n"] == 1


def test_a_lookup_or_a_dry_run_leaves_the_record_alone(rig):
    rig.mode["board07"] = 404
    rig.go()
    before = json.loads(rig.row["state"]).get("addresses")
    assert before
    plan = FetchPlan(url=f"https://{HOST}/v1/boards/board07/jobs?content=false", key="x")
    sch = rig.env.scheduler
    src = sch.cfg.sources[SRC]
    adapter = sch.adapter(src.adapter)
    asyncio.run(sch._crawl(src, adapter, adapter.spec, {}, [plan], set(), RunReport(SRC), False, sch.now(), dry_run=True))
    assert json.loads(rig.row["state"]).get("addresses") == before


# -- rule 6: a gone address is never silent -------------------------------------------------------------------------------
GONE_LINE = f"1 of 24 addresses gone: {HOST}/v1/boards/board07/jobs?content=false, 404 since 14 Oct"  # the first answer: NOW + 2 d


@pytest.fixture
def gone_rig(home):
    """The live case: one of 24 addresses answered 404 five times and is gone; the clock stands at the sixth run."""
    rig = Rig(home)
    rig.mode["board07"] = 404
    for _ in range(6):
        rig.go()
    rig.env.conn.commit()
    return rig


def event_lines(rig: Rig) -> list[dict]:
    return [r for r in rig.policy_log() if r["event"] == "address_gone"]


def test_the_status_text_names_the_gone_address(gone_rig, capsys):
    from ninshubur.__main__ import main
    from ninshubur.schedule import status_summary
    assert status_summary(gone_rig.env.conn, gone_rig.env.clock.now())["sources"][0]["gone"] == GONE_LINE
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert GONE_LINE in out and f"sources review {SRC} --clear" in out
    assert gone_rig.row["health"] == "ok"  # the source is not broken: 23 of its addresses answer


def test_the_page_row_says_which_address_is_gone(gone_rig):
    from ninshubur.config import load_config
    from ninshubur.db import connect_readonly
    from ninshubur.policy import Policy
    from ninshubur.webstate import build_state
    policy = Policy.load(gone_rig.home)
    cfg = load_config(gone_rig.home, policy=policy, quiet_overlay=True)
    d = build_state(gone_rig.home, policy, cfg, connect_readonly(gone_rig.home), gone_rig.env.clock.now())
    row = next(r for r in d["sources"] if r["name"] == SRC)
    assert row["gone"] == GONE_LINE and row["health"] == "ok"


def test_health_is_degraded_with_the_same_line_while_an_address_is_gone(gone_rig):
    from ninshubur import health
    now = gone_rig.env.clock.now()
    h = health.check(gone_rig.home, now)
    assert h.state == "degraded" and [r.code for r in h.why] == ["address_gone"]
    assert h.why[0].text == f"Source {SRC}: {GONE_LINE}"
    gone_rig.env.ingestor.clear(SRC)
    gone_rig.env.conn.commit()
    assert health.check(gone_rig.home, now).state == "ok"


def test_the_policy_log_says_when_an_address_goes_and_when_it_is_cleared(gone_rig):
    address = f"https://{HOST}/v1/boards/board07/jobs?content=false"
    [line] = event_lines(gone_rig)
    assert (line["change"], line["source"], line["address"], line["status"]) == ("gone", SRC, address, 404)
    gone_rig.go()
    assert len(event_lines(gone_rig)) == 1  # said once, not on every run
    gone_rig.env.ingestor.clear(SRC)
    first, second = event_lines(gone_rig)
    assert (second["change"], second["source"], second["address"], second["status"]) == ("cleared", SRC, address, 404)


def test_an_address_that_leaves_the_config_is_logged_as_leaving(gone_rig):
    gone_rig.start([b for b in gone_rig.names if b != "board07"])
    gone_rig.go()
    assert [r["change"] for r in event_lines(gone_rig)] == ["gone", "left_config"]
    assert gone_text_of(gone_rig) is None


def gone_text_of(rig: Rig):
    from ninshubur.schedule import gone_text
    return gone_text(json.loads(rig.row["state"]))


def test_several_gone_addresses_are_named_up_to_three(home):
    rig = Rig(home, 6)
    for b in rig.names[:5]:
        rig.mode[b] = 410
    for _ in range(5):
        rig.go()
    text = gone_text_of(rig)
    assert text.startswith("5 of 6 addresses gone: ") and text.endswith("; and 2 more") and text.count(", 410 since ") == 3
