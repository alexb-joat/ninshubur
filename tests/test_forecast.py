# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The forecast of an order (ninshubur/forecast.py, SPEC section 6): pages a day is the smallest of three limits, records a day comes
from the measured yield with a Wilson interval, and under 20 pages there is "no history". Pages and beats are written by hand."""
from __future__ import annotations

import json
import time
from pathlib import Path

import yaml

from ninshubur import forecast, heartbeat
from ninshubur.explorer import frontier, store
from ninshubur.orders import parse
from ninshubur.stats import wilson
from tests.conftest import NOW
from tests.test_orders import COURSES

SITE_A = "alder.example"
SITE_B = "other.example"


def order(**much):
    d = yaml.safe_load(COURSES)
    d["much"].update(much)
    return parse(yaml.safe_dump(d, sort_keys=False))


def seed_pages(home: Path, n: int, *, order_id: str | None = "courses-ml", size: int = 100_000, site: str = SITE_A,
               start: int = 0, at: float = NOW - 3600) -> list[str]:
    """``n`` fetched pages of ``site`` (for ``order_id``), each with its row in the fetch ledger."""
    conn = store.connect(home)
    frontier.ensure_schema(conn)
    urls = [f"https://learn.{site}/c/{i}" for i in range(start, start + n)]
    with conn:
        for u in urls:
            conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at, outcome, order_id) "
                         "VALUES (?,?,?,?,0,?,'fetched',?,'ok',?)", (u, site, f"learn.{site}", "/c/#", at - 60, at, order_id))
            conn.execute("INSERT INTO fetches(ts, source, url, status, bytes) VALUES (?,?,?,200,?)", (at, "explorer", u, size))
    conn.close()
    return urls


def seed_records(home: Path, pages: list[str], *, per_page: int = 1, order_id: str = "courses-ml") -> None:
    folder = home / "explorer" / "out"
    folder.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%d", time.gmtime(NOW))
    with open(folder / f"{day}.jsonl", "a", encoding="utf-8") as f:
        for p in pages:
            for _ in range(per_page):
                f.write(json.dumps({"v": 2, "order": order_id, "page": p, "fields": {}}) + "\n")


def seed_beats(home: Path, n: int = 72) -> None:
    """``n`` explorer beats an hour apart, ending now: a machine awake the whole time, running every hour."""
    for k in range(n):
        heartbeat.explorer_beat(home, now=NOW - 3600 * k, due=True, worked=True)


def admit_sites(home: Path, stage: str = "admitted", status: str = "open") -> None:
    """Put every site the order names on ``stage`` of the trial ladder, so the ladder's limit (20 a day each, admitted) is not
    the smallest unless a test makes it so."""
    conn = store.connect(home)
    frontier.ensure_schema(conn)
    with conn:
        for site in forecast.sites_of(order()):
            conn.execute("INSERT OR REPLACE INTO explorer_sites(site, first_seen, stage, status) VALUES (?,?,?,?)",
                         (site, NOW - 86400, stage, status))
    conn.close()


def limit(f, name):
    return next(x for x in f.limits if x.name == name)


def test_pages_a_day_is_the_order_s_quota_when_it_is_the_smallest_of_the_three(home):
    seed_pages(home, 5, size=100_000)                     # budget: 10,000,000 bytes / 100,000 = 100 pages
    seed_beats(home)                                      # capacity: 10 pages a run x 24 runs = 240
    admit_sites(home)                                     # sites: 2 admitted at 20 a day = 40
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert (limit(f, "quota").pages, limit(f, "budget").pages, limit(f, "capacity").pages) == (40, 100, 240)
    assert (f.pages_per_day, f.limited_by) == (40, "quota")


def test_pages_a_day_is_the_budget_share_over_the_median_page_size_when_that_is_the_smallest(home):
    seed_pages(home, 3, size=500_000)
    seed_pages(home, 1, size=2_000_000, start=10)          # median of 500k, 500k, 500k, 2M is 500k: 10,000,000 / 500,000 = 20
    seed_beats(home)
    admit_sites(home)
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert limit(f, "budget").pages == 20
    assert (f.pages_per_day, f.limited_by) == (20, "budget")
    assert "median of 4 pages" in limit(f, "budget").basis


def test_pages_a_day_is_the_capacity_left_after_the_other_running_orders_when_that_is_the_smallest(home):
    seed_pages(home, 5, size=100_000)
    seed_beats(home)
    admit_sites(home)
    other = parse(yaml.safe_dump({**yaml.safe_load(COURSES), "id": "other-order", "state": "running",
                                  "much": {**yaml.safe_load(COURSES)["much"], "pages_per_day": 215}}, sort_keys=False))
    f = forecast.forecast(order(pages_per_day=40), home, NOW, others=[other])
    assert limit(f, "capacity").pages == 25                # 240 - 215
    assert (f.pages_per_day, f.limited_by) == (25, "capacity")
    # the order itself, if it is in the list of running orders, takes nothing from its own capacity
    mine = order(pages_per_day=40)
    assert limit(forecast.forecast(mine, home, NOW, others=[mine]), "capacity").pages == 240


def test_a_limit_with_no_data_is_left_out_of_the_minimum_and_says_so(home):
    f = forecast.forecast(order(pages_per_day=40), home, NOW)    # no explorer database and no heartbeat at all
    assert (limit(f, "budget").pages, limit(f, "capacity").pages) == (None, None)
    assert limit(f, "budget").basis.startswith("no history") and limit(f, "capacity").basis.startswith("no history")
    assert (f.pages_per_day, f.limited_by) == (40, "quota")
    assert not (home / "explorer").exists()                      # reading made nothing


def test_page_sizes_come_from_the_orders_sites_and_fall_back_to_every_page(home):
    seed_pages(home, 3, size=100_000, site=SITE_B)
    f = forecast.forecast(order(), home, NOW)                    # the order names alder.example and birchwood.example
    assert "all explorer pages" in limit(f, "budget").basis
    seed_pages(home, 2, size=1_000_000, site=SITE_A)
    f = forecast.forecast(order(), home, NOW)
    assert limit(f, "budget").pages == 10 and "this order's sites" in limit(f, "budget").basis


def test_runs_a_day_follow_the_beats_and_count_the_hours_the_machine_slept(home):
    """Review finding 5: runs were counted per 24 awake hours, so a laptop awake 8 hours a day was forecast 24 runs a day
    against a quota that is per calendar day."""
    for k in range(12):                                          # 12 runs in 12 hours, then 12 hours asleep, then awake again
        heartbeat.explorer_beat(home, now=NOW - 3600 * (36 - k), due=True, worked=True)
    heartbeat.beat(home, "explorer", now=NOW - 3600 * 12, due=True, worked=True, period_s=3600.0, slept_s=12 * 3600.0)
    for k in range(1, 13):
        heartbeat.explorer_beat(home, now=NOW - 3600 * (12 - k), due=True, worked=True)
    runs, n = forecast.runs_per_day(home, NOW)
    assert n == 25 and runs == 25 * 24 / 37                      # 25 runs in the 37 hours since the first, asleep or not


def test_runs_a_day_are_unknown_under_three_hours_of_awake_time(home):
    heartbeat.explorer_beat(home, now=NOW, due=True, worked=True)
    assert forecast.runs_per_day(home, NOW)[0] is None


def test_the_interval_is_the_wilson_interval_of_the_pages_that_gave_records(home):
    urls = seed_pages(home, 25)
    seed_records(home, urls[:10], per_page=2)                    # 10 of 25 pages gave records, 2 each
    seed_beats(home)
    admit_sites(home)
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    lo, hi = wilson(10, 25)
    assert (f.pages_read, f.pages_with_records, f.records) == (25, 10, 20)
    assert f.yield_share == {"share": 0.4, "lo": lo, "hi": hi}
    assert f.per_productive_page == 2.0
    assert f.records_per_day == {"value": 40 * 0.4 * 2, "lo": 40 * lo * 2, "hi": 40 * hi * 2}


def test_no_history_at_19_pages_and_a_number_at_20(home):
    urls = seed_pages(home, 19)
    seed_records(home, urls[:5])
    f = forecast.forecast(order(), home, NOW)
    assert f.records_per_day is None and f.yield_share is None
    assert any("the first 20 pages measure it" in x for x in forecast.lines(f))
    seed_pages(home, 1, start=19)
    f = forecast.forecast(order(), home, NOW)
    assert f.pages_read == 20 and f.records_per_day is not None and f.yield_share["share"] == 0.25
    assert not any("no history" in x and "records" in x for x in forecast.lines(f))


def test_pages_of_other_orders_and_records_of_other_orders_are_not_this_orders_yield(home):
    urls = seed_pages(home, 20)
    seed_pages(home, 30, order_id="another-one", start=100)
    seed_pages(home, 10, order_id=None, start=200)
    seed_records(home, urls[:4], order_id="courses-ml")
    seed_records(home, [f"https://learn.{SITE_A}/c/{i}" for i in range(100, 130)], order_id="another-one")
    f = forecast.forecast(order(), home, NOW)
    assert (f.pages_read, f.pages_with_records, f.records) == (20, 4, 4)


def test_a_page_that_gave_no_record_over_many_pages_is_a_yield_of_zero_with_an_interval(home):
    seed_pages(home, 40)
    seed_beats(home)
    admit_sites(home)
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    lo, hi = wilson(0, 40)
    assert f.yield_share == {"share": 0.0, "lo": lo, "hi": hi} and f.records_per_day["value"] == 0.0
    assert f.records_per_day["hi"] > 0.0                         # zero found is not "will find nothing"


def test_the_json_and_the_lines_say_the_same_as_the_forecast(home):
    seed_pages(home, 5)
    seed_beats(home)
    admit_sites(home)
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    j = f.as_json()
    assert j["pages_per_day"] == 40 and j["limited_by"] == "quota" and j["records_per_day"] is None
    assert [x["name"] for x in j["limits"]] == ["quota", "budget", "capacity", "sites"]
    assert json.dumps(j)                                          # plain data
    assert forecast.lines(f)[0] == "pages a day: 40 (limited by quota)"


def test_new_sites_on_the_trial_ladder_limit_pages_a_day_to_what_their_rungs_give(home):
    """Review finding 5: an order naming two sites the explorer has not seen was forecast at its quota, but each starts on the
    ladder's first rung at one page a day."""
    seed_pages(home, 5)
    seed_beats(home)
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert (f.pages_per_day, f.limited_by) == (2, "sites") and "2 candidate at 1 a day" in limit(f, "sites").basis
    admit_sites(home, stage="trial")
    assert limit(forecast.forecast(order(pages_per_day=40), home, NOW), "sites").pages == 10     # trial: 5 a day each
    admit_sites(home, status="stopped")
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert limit(f, "sites").pages == 0 and "2 stopped at 0 a day" in limit(f, "sites").basis
