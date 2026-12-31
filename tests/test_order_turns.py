# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Running orders take turns for the places of a run, and a place an order cannot use goes to the next one that can."""
from __future__ import annotations

import asyncio
from collections import Counter

from ninshubur.explorer.cycle import OrderRead, order_batch, run_cycle
from ninshubur.explorer.reach import orders as reach_orders
from tests.conftest import NOW, needs_linux
from tests.test_explorer_cycle_orders import HOW, Asked, mixed
from tests.test_explorer_ladder import Env, site
from tests.test_order_run import make, write_order

DAY = 86400.0


def queue(e: Env, order: str | None, *hosts: str, path: str = "/") -> None:
    for h in hosts:
        e.fr.offer(f"https://{h}.example{path}", order_id=order)


def read(per_day: int = 20, again: int = 0) -> OrderRead:
    return OrderRead(HOW, per_day=per_day, again=again)


def batch(e: Env, limit: int, orders: dict, left: dict) -> list[tuple[str, str | None]]:
    return [(r["url"].split("//")[1].split(".")[0], r["order_id"]) for r in order_batch(e.fr, limit, orders, left)]


def test_a_new_order_with_a_short_queue_gets_places_in_the_first_run(home, policy):
    e = Env(home, policy, {})
    queue(e, "old", *[f"a{i}" for i in range(10)])
    queue(e, "new", "z0", "z1")           # ranked behind every page of the old order
    got = batch(e, 6, {"old": read(), "new": read()}, {"old": 20, "new": 20})
    assert got == [("a0", "old"), ("z0", "new"), ("a1", "old"), ("z1", "new"), ("a2", "old"), ("a3", "old")]


def test_an_order_with_one_page_left_takes_one_place(home, policy):
    e = Env(home, policy, {})
    queue(e, "last", *[f"a{i}" for i in range(10)])
    queue(e, "other", "y0", "y1", "y2")
    queue(e, "third", "z0", "z1", "z2")
    left = {"last": 1, "other": 20, "third": 20}
    got = batch(e, 6, {i: read(n) for i, n in left.items()}, left)
    assert got == [("a0", "last"), ("y0", "other"), ("z0", "third"), ("y1", "other"), ("z1", "third"), ("y2", "other")]
    assert left == {"last": 0, "other": 17, "third": 18}


def test_an_order_whose_only_site_another_one_uses_passes_its_turn(home, policy):
    e = Env(home, policy, {})
    queue(e, "one", "a-shared", "a1", "a2")
    queue(e, "two", "b0", "b1", "b2")
    queue(e, "three", "a-shared", path="/three")     # its only page is on a site the first order's turn takes
    got = batch(e, 5, {i: read() for i in ("one", "two", "three")}, {i: 20 for i in ("one", "two", "three")})
    assert got == [("a-shared", "one"), ("b0", "two"), ("a1", "one"), ("b1", "two"), ("a2", "one")]


def test_the_order_with_the_fewest_pages_today_goes_first_so_a_shared_site_changes_hands(home, policy):
    e = Env(home, policy, {})
    queue(e, "one", "shared", "a1")
    queue(e, "three", "shared", path="/three")
    orders = {"one": read(per_day=5), "three": read(per_day=5)}
    assert batch(e, 5, orders, {"one": 4, "three": 5}) == [("shared", "three"), ("a1", "one")]


def test_a_site_s_url_of_another_order_takes_it_when_the_older_one_has_no_pages_left(home, policy):
    e = Env(home, policy, {})
    queue(e, "one", "a0", "shared")
    queue(e, "two", "shared", path="/two")
    queue(e, "three", "c0")
    left = {"one": 1, "two": 20, "three": 20}
    assert batch(e, 5, {i: read(n) for i, n in left.items()}, left) == [("a0", "one"), ("c0", "three"), ("shared", "two")]


def test_urls_of_no_order_keep_their_places(home, policy):
    e = Env(home, policy, {})
    queue(e, None, "a0")
    queue(e, "old", "b0", "b1", "b2", "b3")
    queue(e, None, "c0")
    queue(e, "new", "z0")
    got = batch(e, 7, {"old": read(), "new": read()}, {"old": 20, "new": 20})
    assert got == [("a0", None), ("b0", "old"), ("z0", "new"), ("b1", "old"), ("b2", "old"), ("c0", None), ("b3", "old")]


def test_with_one_order_running_the_batch_is_the_ranking_as_before(home, policy):
    e = Env(home, policy, {})
    queue(e, None, "a0")
    queue(e, "only", "b0", "b1", "b2")
    queue(e, None, "c0")
    assert batch(e, 4, {"only": read()}, {"only": 2}) == [("a0", None), ("b0", "only"), ("b1", "only")]  # c0 ranks fourth of five


def _was_read(e: Env, order: str, *hosts: str, days: float) -> None:
    queue(e, order, *hosts)
    for h in hosts:
        e.fr.conn.execute("UPDATE explorer_frontier SET status='fetched', gave_at=?, fetched_at=? WHERE url=?",
                          (e.fr.now() - days * DAY, e.fr.now() - days * DAY, f"https://{h}.example/"))


def test_the_quarter_for_re_reads_and_the_pages_left_hold_with_two_orders(home, policy):
    e = Env(home, policy, {})
    _was_read(e, "one", "old1", "old2", days=30)
    queue(e, "one", "a0", "a1", "a2", "a3", "a4")
    queue(e, "two", "b0", "b1", "b2", "b3", "b4")
    left = {"one": 4, "two": 2}
    got = batch(e, 10, {"one": read(again=int(DAY)), "two": read()}, left)
    assert got == [("old1", "one"), ("b0", "two"), ("a0", "one"), ("b1", "two"), ("a1", "one"), ("a2", "one")]
    assert left == {"one": 0, "two": 0}


def test_left_over_places_go_to_due_pages_in_turns(home, policy):
    e = Env(home, policy, {})
    _was_read(e, "one", "old1", "old2", "old3", "old4", days=30)
    _was_read(e, "two", "due1", days=10)
    orders = {"one": read(again=int(20 * DAY)), "two": read(again=int(5 * DAY))}
    queue(e, "two", "b0")
    got = batch(e, 4, orders, {"one": 3, "two": 5})
    assert sorted(o for _, o in got) == ["one", "one", "two", "two"] and ("due1", "two") in got


@needs_linux
def test_explore_run_dry_run_lists_the_urls_the_run_then_reads(home, policy, capsys, monkeypatch):
    from ninshubur.__main__ import main
    from tests.conftest import write_config, write_profiles
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    write_config(home, admit=False)
    write_profiles(home)
    write_order(home, make(id="old"))
    write_order(home, make(id="new"))
    hosts = [f"a{i}" for i in range(8)] + ["z0", "plain"]
    e = Env(home, policy, {(f"{h}.example", "*"): site({"/": mixed()}) for h in hosts})
    queue(e, "old", *hosts[:8])
    queue(e, "new", "z0")
    queue(e, None, "plain")
    assert main(["explore", "run", "--dry-run"]) == 0
    listed = [ln.split()[2] for ln in capsys.readouterr().out.splitlines() if ln.startswith("would fetch ")]
    live = reach_orders.running(home, e.fr.conn, NOW)
    rep = asyncio.run(run_cycle(e.gate, Asked(), 20, orders=live.reads, only_listed_orders=True, order_pages_left=live.left))
    assert [x.url for x in rep.lines] == listed
    counts = Counter(u.split("//")[1][0] for u in listed)
    assert counts == {"a": 5, "z": 1, "p": 1}
    assert listed[1] == "https://z0.example/"
