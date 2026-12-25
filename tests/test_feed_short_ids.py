# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Feeds of one source that number their entries 1, 2, 3: every entry keeps its own record, and an entry has only one."""
from __future__ import annotations

from ninshubur.db import rows
from ninshubur.items import item_uid
from tests.conftest import Env, trust, write_config

ONE, TWO = "https://one.example/feed.xml", "https://two.example/feed.xml"
RSS = {"Content-Type": "application/rss+xml"}


def rss(*entries: tuple[str, str, str]) -> bytes:
    items = "".join(f"<item><title>{t}</title><link>{link}</link><guid isPermaLink='false'>{g}</guid>"
                    "<pubDate>Mon, 12 Oct 2026 08:00:00 GMT</pubDate></item>" for g, t, link in entries)
    return f"<?xml version='1.0'?><rss version='2.0'><channel><title>f</title>{items}</channel></rss>".encode()


def posts(site: str, n: int = 3) -> list[tuple[str, str, str]]:
    return [(str(i), f"{site} post {i}", f"https://{site}.example/{i}") for i in range(1, n + 1)]


def config(home, feeds: list[str]) -> None:
    write_config(home, {"news": {"adapter": "feed", "params": {"feeds": feeds},
                                 "trust": trust(2, "feed_entry.v1", "application/rss+xml|application/atom+xml")}})


def start(home, feeds: list[str], one: bytes, two: bytes):
    config(home, feeds)
    routes = {}
    for host, body in (("one.example", one), ("two.example", two)):
        routes[(host, "/robots.txt")] = {"status": 404, "body": ""}
        routes[(host, "/feed.xml")] = {"body": body, "headers": RSS}
        routes[(host, "/moved.xml")] = {"body": body, "headers": RSS}
    return Env(home, routes), routes


def again(env, home, feeds: list[str], routes):
    """The same data folder a day later, with this list of feeds."""
    config(home, feeds)
    env.clock.advance(2 * 86400)
    nxt = Env(home, routes, clock=env.clock)
    nxt.run_once()
    return nxt


def titles(env) -> list[str]:
    return sorted(r["title"] for r in rows(env.conn, "SELECT title FROM items WHERE kind='news'"))


BOTH = sorted(t for s in ("one", "two") for _, t, _ in posts(s))


def test_two_feeds_with_the_same_short_ids_keep_every_entry(home):
    env, routes = start(home, [ONE, TWO], rss(*posts("one")), rss(*posts("two")))
    assert env.run_once()[0].stored == 6
    assert titles(env) == BOTH
    routes["one.example", "/feed.xml"]["body"] = rss(*posts("one", 4))
    env = again(env, home, [ONE, TWO], routes)
    assert titles(env) == sorted([*BOTH, "one post 4"])


def test_entries_stored_by_an_earlier_version_do_not_come_twice(home):
    env, routes = start(home, [ONE, TWO], rss(*posts("one")), rss(*posts("two")))
    env.run_once()
    # as an earlier version left it: the first feed's entries overwritten by the second's, under the id alone
    env.conn.execute("DELETE FROM item_dates")
    env.conn.execute("DELETE FROM items WHERE title LIKE 'one %'")
    env.conn.execute("UPDATE fetch_state SET read_by=NULL")
    old = {}
    for g, t, _ in posts("two"):
        old[t] = item_uid("news", g)
        env.conn.execute("UPDATE items SET uid=?, first_seen_at=1, attrs=json_remove(attrs, '$.entry') WHERE title=?", (old[t], t))
    env = again(env, home, [ONE, TWO], routes)
    assert titles(env) == BOTH  # the three that had been lost are back, the other three are the same rows
    kept = rows(env.conn, "SELECT title, uid, first_seen_at FROM items WHERE title LIKE 'two %'")
    assert {r["title"]: r["uid"] for r in kept} == old and {r["first_seen_at"] for r in kept} == {1}


def test_one_entry_listed_by_two_feeds_is_one_record(home):
    env, routes = start(home, [ONE, TWO], rss(*posts("one")), rss(*posts("one")))
    env.run_once()
    assert titles(env) == [t for _, t, _ in posts("one")]
    assert titles(again(env, home, [ONE, TWO], routes)) == [t for _, t, _ in posts("one")]


def test_adding_dropping_or_moving_a_feed_brings_nothing_back_as_new(home):
    env, routes = start(home, [ONE], rss(*posts("one")), rss(*posts("two")))
    env.run_once()
    first = {r["uid"] for r in rows(env.conn, "SELECT uid FROM items")}
    assert first == {item_uid("news", g) for g, _, _ in posts("one")}  # one feed: the ids stay what they were
    for feeds in ([ONE, TWO], [ONE.replace("feed", "moved"), TWO], [TWO], [ONE]):
        env = again(env, home, feeds, routes)
        assert titles(env) == BOTH, feeds


def test_an_entry_whose_link_changes_stays_one_record(home):
    env, routes = start(home, [ONE, TWO], rss(*posts("one")), rss(*posts("two")))
    env.run_once()
    routes["one.example", "/feed.xml"]["body"] = rss(("1", "one post 1", "https://one.example/new-address"), *posts("one")[1:])
    assert titles(again(env, home, [ONE, TWO], routes)) == BOTH


def test_entries_that_share_one_link_stay_apart(home):
    env, _ = start(home, [ONE, TWO], rss(*[(g, t, "https://one.example/log") for g, t, _ in posts("one")]), rss(*posts("two")))
    env.run_once()
    assert titles(env) == BOTH


def test_two_feeds_whose_entries_all_link_to_one_page_keep_every_entry(home):
    page = "https://one.example/changelog"
    one, two = ([(g, f"{tool} {g}", page) for g in ("1.0", "1.1")] for tool in ("Drill", "Saw"))
    env, routes = start(home, [ONE, TWO], rss(*one), rss(*two))
    env.run_once()
    want = ["Drill 1.0", "Drill 1.1", "Saw 1.0", "Saw 1.1"]
    assert titles(env) == want
    assert titles(again(env, home, [ONE, TWO], routes)) == want
