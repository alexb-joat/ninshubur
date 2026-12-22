# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the explorer's pages bring: a record counts once, however many pages repeat it."""
from __future__ import annotations

from ninshubur.explorer.frontier import Frontier
from ninshubur.explorer.handoff import Writer
from ninshubur.explorer.store import connect
from ninshubur.logs import JsonlLog
from tests.conftest import NOW
from tests.test_explorer_cli import cli, no_network  # noqa: F401 — fixtures
from tests.test_explorer_frontier import Clock

DAY = 86400


def rec(name: str, page: str, site: str = "conf.example") -> dict:
    return {"type": "event", "name": name, "url": f"https://{site}/", "start": "2027-03-04", "end": "", "place": "", "org": "",
            "site": site, "page": page, "stage": "trial", "taint": []}


def read(f: Frontier, url: str, useful: bool = False, **kw) -> str | None:
    assert f.offer(url).queued
    return f.record(url, status=200, body=b"<p>x</p>", useful=useful, **kw)


def test_the_report_counts_a_repeated_record_once_and_pages_on_sites_that_never_gave_one(cli, home, policy):  # noqa: F811
    clock = Clock(NOW - DAY)
    f = Frontier(connect(home), policy, home, now=clock)
    w = Writer(home, JsonlLog(home / "x.jsonl"), now=clock)
    for i in range(3):  # yesterday: one event on three pages, and a page of a site with nothing
        read(f, f"https://conf.example/p{i}x", useful=True)
        w.write([rec("Tide Conf", f"https://conf.example/p{i}x")])
    read(f, "https://empty.example/a")
    clock.t = NOW       # today: the same event again, and a new one
    read(f, "https://conf.example/again", useful=True)
    w.write([rec("Tide Conf", "https://conf.example/again"), rec("Reef Conf", "https://conf.example/again")])
    f.conn.close()
    code, out = cli("explore", "yield", "--days", "2")
    table = [ln.split() for ln in out.splitlines()[1:4]]
    assert code == 0
    assert [r[1:] for r in table] == [["4", "1", "25.0", "25%"], ["1", "1", "100.0", "0%"], ["5", "2", "40.0", "20%"]]


def test_the_report_makes_no_database_and_refuses_no_days(cli, home):  # noqa: F811
    assert cli("explore", "yield") == (0, "the explorer has read nothing yet\n")
    assert not (home / "explorer" / "explorer.db").exists()
    assert cli("explore", "yield", "--days", "0")[0] == 2
