# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The forecast of an order (ninshubur/forecast.py, SPEC section 6): pages a day is the smallest of four limits, records a day comes
from the measured yield with a Wilson interval, and under 20 pages there is "no history". Pages and beats are written by hand."""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import yaml

from ninshubur import forecast, heartbeat
from ninshubur.explorer import frontier, store
from ninshubur.explorer.cycle import order_batch
from ninshubur.explorer.ladder import Ladder
from ninshubur.explorer.reach.orders import pages_left
from ninshubur.orders import parse
from ninshubur.policy import Policy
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
    seed_beats(home)                                      # capacity: 20 pages a run x 24 runs = 480
    admit_sites(home)                                     # sites: 2 admitted at 20 a day = 40
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert (limit(f, "quota").pages, limit(f, "budget").pages, limit(f, "capacity").pages) == (40, 100, 480)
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


def test_a_new_order_gets_what_an_older_order_with_a_big_quota_leaves_on_the_same_sites(home):
    """The older order's 12 pages on each site are read first, then the new one's; the older quota is far more than the sites give."""
    seed_pages(home, 5, size=100_000)
    seed_beats(home)
    big, new = running("other-order", [SITE_A, SITE_B], 455), running("new-order", [SITE_A, SITE_B], 40)
    seed_queue(home, big, 12, NOW - 86400, stage="admitted")
    for site in (SITE_A, SITE_B):                             # it has read pages there before: what waits is what it has found
        seed_pages(home, 1, site=site, order_id=big.id, start=900, at=NOW - 90000)
    f = forecast.forecast(new, home, NOW, others=[big])
    seed_queue(home, new, 60, NOW, stage="admitted")
    assert limit(f, "capacity").pages == 480                 # what one order reads is not taken off by its quota
    assert f.pages_per_day == planner_day(home, [big, new], 24)["new-order"] > 0


def test_a_limit_with_no_data_is_left_out_of_the_minimum_and_says_so(home):
    f = forecast.forecast(order(pages_per_day=40), home, NOW)    # no explorer database and no heartbeat at all
    assert (limit(f, "budget").pages, limit(f, "capacity").pages) == (None, None)
    assert limit(f, "budget").basis.startswith("no history") and limit(f, "capacity").basis.startswith("no history")
    assert (f.pages_per_day, f.limited_by) == (10, "sites")      # two sites that are new to it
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
    runs, n = forecast.runs_per_day(home, NOW)[:2]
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
    ladder's first rung: a page, then five a day from its first clean page on, and twenty once it is admitted."""
    seed_pages(home, 5)
    seed_beats(home)
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert (f.pages_per_day, f.limited_by, f.later) == (10, "sites", 40) and "2 candidate at 1 a day" in limit(f, "sites").basis
    admit_sites(home, stage="trial")
    assert limit(forecast.forecast(order(pages_per_day=40), home, NOW), "sites").pages == 10     # trial: 5 a day each
    admit_sites(home, status="stopped")
    f = forecast.forecast(order(pages_per_day=40), home, NOW)
    assert limit(f, "sites").pages == 0 and "2 stopped at 0 a day" in limit(f, "sites").basis


# -- hunt of 25 Dec: a forecast promises no more than the planner gives ------------------------------------------------
def running(oid: str, sites: list[str], pages: int):
    d = yaml.safe_load(COURSES)
    d.update(id=oid, state="running")
    d["where"]["sites"], d["much"]["pages_per_day"] = sites, pages
    return parse(yaml.safe_dump(d, sort_keys=False))


def spread_beats(home: Path, a_day: int, days: int = 7, *, ago_days: int = 0) -> None:
    """``a_day`` explorer runs on each of ``days`` days, the last of them ``ago_days`` ago; the hours between are hours off."""
    for d in range(ago_days, ago_days + days):
        for k in range(a_day):
            heartbeat.explorer_beat(home, now=NOW - 86400 * d - 3600 * k, due=True, worked=True)


def seed_queue(home: Path, o, n: int, at: float, *, stage: str) -> None:
    """``n`` pages of ``o`` waiting on each of its sites, queued from ``at`` on; a site not there yet starts on ``stage``."""
    conn = store.connect(home)
    frontier.ensure_schema(conn)
    with conn:
        for s in forecast.sites_of(o):
            conn.execute("INSERT OR IGNORE INTO explorer_sites(site, first_seen, stage, trial_started) VALUES (?,?,?,?)", (s, NOW, stage, NOW))
            conn.executemany("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, order_id) VALUES (?,?,?,'/',0,?,?)",
                             [(f"https://{s}/{o.id}/{k}", s, s, at + k / 100, o.id) for k in range(n)])
    conn.close()


def planner_day(home: Path, orders_: list, runs: int, *, links: int = 0) -> dict[str, int]:
    """What the explorer's own code hands to each order in a day of ``runs`` runs over the queue in ``home``: every page is a clean
    one, moves its site on the trial ladder as a cycle does, and brings ``links`` new pages of its site for its order."""
    conn = store.connect(home)
    fr = frontier.Frontier(conn, Policy.load(home), home, now=lambda: NOW)
    ladder = Ladder(fr)
    got = {o.id: 0 for o in orders_}
    for run in range(runs):
        left = {o.id: pages_left(conn, o, NOW) for o in orders_}
        for row in list(order_batch(fr, 20, got, left)):
            fr.record(row["url"], status=200, useful=True)
            ladder.after_fetch(row["site"], row["url"], code="ok", clean=True, taint=None)
            got[row["order_id"]] += 1
            conn.executemany("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, order_id) VALUES (?,?,?,'/',1,?,?)",
                             [(f"{row['url']}-{k}", row["site"], row["site"], NOW + 60 * (run + 1) + k, row["order_id"]) for k in range(links)])
    conn.close()
    return got


def a_day_of(monkeypatch, runs: int) -> None:
    monkeypatch.setattr(forecast, "runs_per_day", lambda home, now: forecast.Runs(float(runs), runs * 7, 7 * 86400.0, {}))


def test_a_site_gives_no_more_pages_a_day_than_the_explorer_makes_runs(home):
    """Finding 2: a run reads one page a site at most, so two admitted sites give 20 pages in ten runs, not 40."""
    spread_beats(home, 10, days=8)
    admit_sites(home)
    o = order(pages_per_day=40)
    f = forecast.forecast(o, home, NOW)
    seed_queue(home, o, 60, NOW, stage="admitted")
    want = planner_day(home, [o], 10)[o.id]
    assert want == 20 and (f.pages_per_day, f.limited_by) == (want, "sites")
    assert "one page a site in each of 10.1 runs a day" in limit(f, "sites").basis


def test_less_than_a_run_a_day_is_the_mean_of_the_days(home):
    for d in range(0, 34, 2):                                     # a run every second day: a site gives a page every second day
        heartbeat.explorer_beat(home, now=NOW - 86400 * d, due=True, worked=True)
    admit_sites(home)
    assert limit(forecast.forecast(order(), home, NOW), "sites").pages == 1      # 2 sites, a page each on every second day


def test_the_sites_limit_follows_the_limits_of_the_policy_file(home):
    (home / "policy.yaml").write_text("explorer: {pages_per_site_day: 3}\n", encoding="utf-8")
    seed_beats(home)
    admit_sites(home)
    assert limit(forecast.forecast(order(), home, NOW), "sites").pages == 6


def test_forecast_and_planner_agree_over_many_invented_set_ups(home, monkeypatch):
    """Each order of each set-up, on its own page with the others running, is forecast at exactly what the planner reads for it on the
    first day: alone or beside up to 13 others, on shared sites or its own, older, newer or started the same day. The newest order is
    asked before its pages are queued in half of the set-ups, as a preview does."""
    rnd = random.Random(1225)
    asked = shared = zero = 0
    for case in range(24):
        h = home / f"case-{case}"
        runs, n = rnd.choice([1, 4, 10, 24]), rnd.choice([1, 2, 2, 3, 5, 13])
        own = rnd.random() < 0.3                                                 # sites of its own, or from one small pool
        pool = [f"site{i}.example" for i in range(rnd.choice([2, 4, 8]))]
        same_day = rnd.random() < 0.3
        orders_ = [running(f"order-{i}", [f"own{i}.example"] if own else rnd.sample(pool, rnd.randint(1, len(pool))), rnd.choice([3, 10, 40, 120]))
                   for i in range(n)]
        stages = {s: rnd.choice(["candidate", "trial", "admitted", "admitted"]) for o in orders_ for s in forecast.sites_of(o)}
        a_day_of(monkeypatch, runs)
        said = {}
        for i, o in enumerate(orders_):
            if i == n - 1 and case % 2:
                said[o.id] = forecast.forecast(o, h, NOW, others=orders_[:-1])
            for s in forecast.sites_of(o):
                seed_queue(h, running(o.id, [s], 1), 60, NOW - (60 * (n - i) if same_day else 86400 * (n - i)), stage=stages[s])
            if i == n - 2 and case % 2:                                          # a preview knows the rung of a site already seen only
                stages = {s: stages[s] if any(s in forecast.sites_of(x) for x in orders_[:-1]) else "candidate" for s in stages}
        if n == 1 and case % 2:
            said.clear()                                                         # its sites had no rung yet when it was asked
        for o in orders_:
            said.setdefault(o.id, forecast.forecast(o, h, NOW, others=orders_))
        gives = planner_day(h, orders_, runs)
        for o in orders_:
            assert said[o.id].pages_per_day == gives[o.id], (case, o.id, gives, forecast.lines(said[o.id]))
            asked, shared, zero = asked + 1, shared + (n > 1 and not own), zero + (gives[o.id] == 0)
    assert asked > 50 and shared > 25 and 0 < zero < asked / 2


def test_thirteen_orders_on_a_site_each_all_read(home, monkeypatch):
    """Their quotas together are more than the explorer's capacity, their sites give far less: none of them is at 0."""
    a_day_of(monkeypatch, 24)
    orders_ = [running(f"order-{i:02}", [f"own{i}.example"], 40) for i in range(13)]
    for o in orders_:
        seed_queue(home, o, 60, NOW - 86400, stage="admitted")
    said = {o.id: forecast.forecast(o, home, NOW, others=orders_).pages_per_day for o in orders_}
    assert said == planner_day(home, orders_, 24) == dict.fromkeys(said, 20)


def test_a_site_that_another_order_reads_makes_the_number_a_guess_in_both_directions(home, monkeypatch):
    """Second look at the review: who goes first depends on the links each order finds, so the number can be too low or too high."""
    a_day_of(monkeypatch, 24)
    old, new = running("old-order", [SITE_A], 40), running("new-order", [SITE_A], 40)
    why = "another order reads the same site, and who goes first depends on the links each finds"
    for case, read, side in (("just-started", 0, 1), ("has-read-a-page", 1, -1)):
        h = home / case
        seed_queue(h, old, 1 if not read else 3, NOW - 3600, stage="admitted")
        if read:                                                 # yesterday: its front page, which brought the three that wait
            seed_pages(h, 1, order_id=old.id, at=NOW - 90000)
        f = forecast.forecast(new, h, NOW, others=[old])
        seed_queue(h, new, 1, NOW, stage="admitted")
        gives = planner_day(h, [old, new], 24, links=3)[new.id]
        assert (gives - f.pages_per_day) * side > 3, (case, gives, f.pages_per_day)
        assert f.guess == why and forecast.lines(f)[0].endswith(f"a guess: {why}")
        for beside in ([], [running("far-order", ["elm.example"], 40)]):               # alone, or beside an order on its own site
            assert forecast.forecast(new, h, NOW, others=beside).guess == ""


def test_pages_queued_for_no_order_and_for_a_paused_order_on_the_same_site(home, monkeypatch):
    """The first come before a newer order's, the second are not read at all."""
    a_day_of(monkeypatch, 24)
    paused, new = running("paused-one", [SITE_A], 40), running("new-order", [SITE_A], 40)
    seed_queue(home, paused, 60, NOW - 86400, stage="admitted")
    assert forecast.forecast(new, home, NOW).pages_per_day == 20
    conn = store.connect(home)
    with conn:
        conn.execute("UPDATE explorer_frontier SET order_id=NULL WHERE url LIKE '%/_' ESCAPE '!'")          # the oldest 10
    conn.close()
    assert forecast.forecast(new, home, NOW).pages_per_day == 10


def test_a_policy_that_never_stops_a_site_for_no_yield_gets_a_forecast(home):
    (home / "policy.yaml").write_text("explorer: {no_yield_pages: 0}\n", encoding="utf-8")
    seed_beats(home)
    admit_sites(home)
    assert forecast.forecast(order(pages_per_day=40), home, NOW).pages_per_day == 40


def test_an_order_says_what_its_number_leaves_out(home):
    f = forecast.forecast(order(pages_per_day=40), home, NOW)            # before the explorer's first run: no database, no heartbeat
    assert forecast.lines(f)[0] == ("pages a day: 10 at first, up to 40 once its sites are admitted (limited by sites), "
                                    "a guess: no runs a day measured yet")
    assert f.as_json()["pages_per_day_later"] == 40
    assert sum("pages no order asked for" in x for x in forecast.lines(f)) == 1
    d = yaml.safe_load(COURSES)
    d["where"]["sites"] = []
    assert "a guess: its sites are not known" in forecast.lines(forecast.forecast(parse(yaml.safe_dump(d)), home, NOW))[0]


def test_a_week_of_refused_runs_then_a_few_good_ones_is_a_guess(home):
    for k in range(168):
        heartbeat.explorer_beat(home, now=NOW - 3600 * k, due=True, worked=k < 12, why="" if k < 12 else "sandbox")
    admit_sites(home)
    first = forecast.lines(forecast.forecast(order(), home, NOW))[0]
    assert first.endswith("a guess: most runs in these days were refused or failed (sandbox 156)")


def test_refused_runs_are_no_capacity(home):
    """Finding 3: a week of runs that the STOP file or a missing sandbox refused was counted as 24 runs a day."""
    for k in range(168):
        heartbeat.explorer_beat(home, now=NOW - 3600 * k, due=True, worked=False, why="sandbox")
    admit_sites(home)
    f = forecast.forecast(order(), home, NOW)
    assert (f.pages_per_day, limit(f, "capacity").pages) == (0, 0)
    assert "runs refused or failed, left out: sandbox 168" in limit(f, "capacity").basis


def test_a_run_with_nothing_due_is_capacity_and_a_refused_one_beside_it_is_not(home):
    for k in range(48):
        heartbeat.explorer_beat(home, now=NOW - 3600 * k, due=k % 2 == 0, worked=False, why="stop_file" if k % 2 == 0 else "")
    assert forecast.runs_per_day(home, NOW)[:2] == (12.0, 24)


def test_a_forecast_says_when_fetching_is_stopped(home):
    seed_beats(home)
    assert not any("STOP" in x for x in forecast.lines(forecast.forecast(order(), home, NOW)))
    for where in (home / "STOP", home / "explorer" / "STOP"):     # all fetching, and the explorer alone
        where.parent.mkdir(exist_ok=True)
        where.write_text("{}", encoding="utf-8")
        f = forecast.forecast(order(), home, NOW)
        assert sum("fetching is stopped" in x and "STOP file" in x for x in forecast.lines(f)) == 1
        assert any("fetching is stopped" in x for x in f.as_json()["notes"])
        where.unlink()


def test_four_beats_after_ten_days_off_count_with_the_older_ones(home):
    """Finding 4: ten runs a day, ten days off, then four hours on was forecast as 24.0 runs a day."""
    spread_beats(home, 10, days=20, ago_days=10)
    for k in range(4):
        heartbeat.explorer_beat(home, now=NOW - 3600 * k, due=True, worked=True)
    r = forecast.runs_per_day(home, NOW)
    assert r.beats == 204 and 6.5 < r.per_day < 7.0               # 204 runs in some 29 days, the days off included
    f = forecast.forecast(order(), home, NOW)
    assert "from 204 explorer runs in 29." in limit(f, "capacity").basis and "a guess" not in forecast.lines(f)[0]


def test_enough_beats_this_week_are_divided_by_the_whole_week_when_there_are_older_ones(home):
    seed_beats(home, 24)
    heartbeat.explorer_beat(home, now=NOW - 86400 * 9, due=True, worked=True)
    assert forecast.runs_per_day(home, NOW)[:2] == (24 / 7, 24)


def test_runs_counted_over_less_than_a_day_are_called_a_guess(home):
    seed_beats(home, 4)
    admit_sites(home)
    f = forecast.forecast(order(pages_per_day=10), home, NOW)
    assert forecast.lines(f)[0] == "pages a day: 10 (limited by quota), a guess: runs a day are counted over 4 hours only"
    assert any("a guess" in x for x in f.as_json()["notes"])
    seed_beats(home, 24)
    assert "a guess" not in forecast.lines(forecast.forecast(order(pages_per_day=10), home, NOW))[0]
