# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Hunt of 25 Dec, fetching: one feed's encoding or size is its own, validators belong to one address, a robots.txt in
UTF-16 is read, and a source under a new name reads its page once."""
from __future__ import annotations

import json
import re
from dataclasses import replace

import httpx
import pytest

from ninshubur.db import rows
from ninshubur.health import check as health
from ninshubur.schedule import unread_feeds_text
from tests.conftest import Env, trust, write_config

GOOD = "https://blog.example/good.xml"
BAD = "https://blog.example/bad.xml"
RSS = ('<?xml version="1.0" encoding="{enc}"?><rss version="2.0"><channel><title>Blog</title><item><title>{title}</title>'
       '<link>https://blog.example/{n}</link><guid>https://blog.example/{n}</guid></item></channel></rss>')


def rss(n: int, enc: str = "utf-8", title: str = "Café opening notes", codec: str | None = None) -> bytes:
    return RSS.format(enc=enc, n=n, title=title).encode(codec or enc)


def served(body: bytes) -> dict:
    return {"body": body, "headers": {"Content-Type": "application/rss+xml"}}


def news(home, feeds: list[str], routes: dict, name: str = "news", clock=None) -> Env:
    write_config(home, {name: {"adapter": "feed", "params": {"feeds": feeds},
                               "trust": trust(2, "feed_entry.v1", "application/rss+xml")}})
    env = Env(home, {("blog.example", "/robots.txt"): {"status": 404}, **routes}, clock=clock)
    env.scheduler.sync_sources()
    return env


def stored(env: Env) -> list[tuple[str, str]]:
    return sorted((r["source"], r["title"]) for r in rows(env.conn, "SELECT source, title FROM items"))


@pytest.mark.parametrize("codec", ["ISO-8859-1", "latin-1", "latin1"])
def test_a_feed_that_declares_latin_1_is_read(home, codec):
    env = news(home, [BAD], {("blog.example", "/bad.xml"): served(rss(1, codec))})
    env.run_once()
    assert stored(env) == [("news", "Café opening notes")]
    assert env.source("news")["health"] == "ok"


@pytest.mark.parametrize("body, code", [
    (rss(1, "utf-8", codec="latin-1"), "invalid_utf8"),       # a stray Latin-1 byte that says UTF-8
    (rss(1, "UTF-16", codec="utf-16"), "invalid_utf8"),
    (rss(1, title="x" * 1_100_000), "body_too_large"),
], ids=["stray-byte", "utf-16", "oversize"])
def test_one_unreadable_feed_is_flagged_alone_and_the_others_are_read(home, body, code):
    env = news(home, [BAD, GOOD], {("blog.example", "/bad.xml"): served(body), ("blog.example", "/good.xml"): served(rss(2))})
    [report] = env.run_once()
    assert stored(env) == [("news", "Café opening notes")]
    assert env.source("news")["health"] == "ok" and env.source("news")["fail_count"] == 0
    assert "blog.example/bad.xml" in report.failed[0][1] and code in report.failed[0][1]
    for _ in range(4):  # it stays one address's matter: no reputation lost, one quarantine line, no backing off
        env.clock.advance(2 * 86400)
        env.run_once(force=True)
    row = env.source("news")
    assert row["health"] == "ok" and row["reputation"] >= 0.5 and row["fail_count"] == 0
    assert [r["detector_codes"] for r in rows(env.conn, "SELECT detector_codes FROM quarantine")] == [code]
    said = [r.text for r in health(home, now=env.clock.now()).why if r.code == "feed_unread"]
    assert len(said) == 1 and "blog.example [" in said[0] and "bad.xml" not in said[0] and "news" in said[0]


def test_a_flagged_feed_that_is_well_again_or_gone_from_the_config_is_no_longer_reported(home):
    routes = {("blog.example", "/bad.xml"): served(rss(1, codec="latin-1")), ("blog.example", "/good.xml"): served(rss(2))}
    env = news(home, [BAD, GOOD], routes)
    env.run_once()
    again = news(home, [BAD, GOOD], {**routes, ("blog.example", "/bad.xml"): served(rss(1))}, clock=env.clock)
    again.clock.advance(86400)
    again.run_once(force=True)
    assert [r.code for r in health(home, now=again.clock.now()).why if r.code == "feed_unread"] == []
    env = news(home, [BAD, GOOD], routes, clock=env.clock)
    env.clock.advance(86400)
    env.run_once(force=True)
    env = news(home, [GOOD], routes, clock=env.clock)
    env.clock.advance(86400)
    env.run_once(force=True)
    assert [r.code for r in health(home, now=env.clock.now()).why if r.code == "feed_unread"] == []


def test_a_feed_answer_of_another_kind_still_quarantines_the_source(home):
    env = news(home, [BAD, GOOD], {("blog.example", "/bad.xml"): {"body": b"<html>", "headers": {"Content-Type": "text/html"}},
                                   ("blog.example", "/good.xml"): served(rss(2))})
    env.run_once()
    assert env.source("news")["health"] == "quarantined"


def test_a_source_quarantined_before_stays_so_and_the_run_says_how_to_release_it(home):
    env = news(home, [GOOD], {("blog.example", "/good.xml"): served(rss(2))})
    env.ingestor.set_health("news", "quarantined", "transport integrity failure")
    [report] = env.run_once(only="news")
    assert env.source("news")["health"] == "quarantined" and stored(env) == []
    assert "`ninshubur sources review news --clear`" in report.note


def test_validators_are_sent_only_to_the_address_that_gave_them(home):
    since = "Mon, 21 Dec 2026 10:00:00 GMT"
    asked: list[tuple[str, str | None]] = []

    def answer(request):
        asked.append((request.url.path, request.headers.get("if-modified-since")))
        return httpx.Response(200, content=rss(len(asked)), headers={"Content-Type": "application/rss+xml", "Last-Modified": since})

    env = news(home, [GOOD], {("blog.example", "/good.xml"): answer, ("blog.example", "/other.xml"): answer})
    env.run_once()
    env.clock.advance(86400)
    env.run_once(force=True)
    # the same key now stands for another address (event_sites keys a page by its link's rank)
    env.conn.execute("UPDATE fetch_state SET url='https://blog.example/other.xml'")
    env.clock.advance(86400)
    env.run_once(force=True)
    env.conn.execute("UPDATE fetch_state SET url=''")  # a row that records no address keeps working
    env.clock.advance(86400)
    env.run_once(force=True)
    assert [s for _, s in asked] == [None, since, None, since]


@pytest.mark.parametrize("codec", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_a_robots_txt_in_utf_16_or_32_is_not_read_as_no_rules(home, codec):
    env = news(home, [GOOD], {("blog.example", "/robots.txt"): {"body": "User-agent: *\nDisallow: /\n".encode(codec)},
                              ("blog.example", "/good.xml"): served(rss(2))})
    env.run_once()
    assert stored(env) == [] and [c[1] for c in env.seen.calls] == ["/robots.txt"]


def renamed(env: Env, new: str) -> None:
    [(old, src)] = env.cfg.sources.items()
    from ninshubur import admission
    env.cfg.sources = {new: replace(src, name=new)}
    admission.write(env.conn, env.cfg.sources[new], [], how="test fixture", now=env.clock.now())


def test_a_renamed_source_reads_its_unchanged_page_once(home):
    env = news(home, [GOOD], {("blog.example", "/good.xml"): {**served(rss(2)), "etag": '"v1"'}}, name="old-name")
    env.run_once()
    renamed(env, "new-name")
    reports = []
    for _ in range(3):
        env.clock.advance(86400)
        reports += env.run_once(force=True)
    assert [s for s, _ in stored(env)] == ["new-name", "old-name"]
    assert [r.reread for r in reports] == [1, 0, 0]


def test_two_sources_of_one_address_do_not_read_it_again_on_every_run(home):
    env = news(home, [GOOD], {("blog.example", "/good.xml"): {**served(rss(2)), "etag": '"v1"'}}, name="one")
    from ninshubur import admission
    two = replace(env.cfg.sources["one"], name="two")
    env.cfg.sources = {**env.cfg.sources, "two": two}
    admission.write(env.conn, two, [], how="test fixture", now=env.clock.now())
    env.run_once()
    reports = []
    for _ in range(3):
        env.clock.advance(86400)
        reports += env.run_once(force=True)
    assert sum(r.reread for r in reports) == 0
    assert [s for s, _ in stored(env)] == ["one", "two"]


def test_a_read_mark_from_an_older_version_is_not_read_again_and_then_follows_a_rename(home):
    env = news(home, [GOOD], {("blog.example", "/good.xml"): {**served(rss(2)), "etag": '"v1"'}}, name="old-name")
    env.run_once()
    mark = env.scheduler._reader(env.scheduler.adapter("feed"), env.cfg.sources["old-name"])
    env.conn.execute("UPDATE fetch_state SET read_by=?", (mark,))  # as 0.3.x wrote it: no source in it
    env.clock.advance(86400)
    [report] = env.run_once(force=True)
    assert report.reread == 0
    renamed(env, "new-name")
    env.clock.advance(86400)
    [report] = env.run_once(force=True)
    assert report.reread == 1


def test_a_feed_left_out_is_named_without_the_key_in_its_query(home):
    env = news(home, [BAD + "?key=sesame"], {("blog.example", "/bad.xml"): served(rss(1, codec="latin-1"))})
    [report] = env.run_once()
    said = " ".join(r.text for r in health(home, now=env.clock.now()).why)
    assert "blog.example" in said and "sesame" not in said + report.failed[0][1]


def test_health_names_a_left_out_feed_by_host_and_a_mark_and_review_by_its_path(home):
    feeds = ["https://blog.example/private/sesame/one.xml", "https://blog.example/private/sesame/two.xml"]
    env = news(home, feeds, {("blog.example", "*"): served(rss(1, codec="latin-1"))})
    env.run_once()
    [said] = [r.text for r in health(home, now=env.clock.now()).why if r.code == "feed_unread"]
    assert "sesame" not in said and ".xml" not in said
    marks = re.findall(r"blog\.example \[([0-9a-f]{8})\]", said)
    assert len(set(marks)) == 2
    full = unread_feeds_text("news", json.loads(env.source("news")["state"]), full=True)
    assert "blog.example/private/sesame/one.xml" in full and all(m in full for m in marks)


@pytest.mark.parametrize("magic", [b"\x89PNG\r\n\x1a\n\x00\xff", b"\x7fELF\x02\x01\x01\x00\xff", b"\x1f\x8b\x08\x00\xff\xfe"],
                         ids=["png", "program", "gzip"])
def test_a_program_or_an_image_served_as_a_feed_holds_the_source_at_once(home, magic):
    env = news(home, [BAD, GOOD], {("blog.example", "/bad.xml"): served(magic), ("blog.example", "/good.xml"): served(rss(2))})
    env.run_once()
    assert env.source("news")["health"] == "quarantined" and stored(env) == []


@pytest.mark.parametrize("mark", [b"\xfe\xff\n", b"\xff\xfe\n", b"\xfe\xff", b"\xff\xfe"])
def test_a_stray_byte_order_mark_before_plain_rules_does_not_turn_them_off(home, mark):
    env = news(home, [GOOD], {("blog.example", "/robots.txt"): {"body": mark + b"User-agent: *\nDisallow: /\n"},
                              ("blog.example", "/good.xml"): served(rss(2))})
    env.run_once()
    assert stored(env) == [] and [c[1] for c in env.seen.calls] == ["/robots.txt"]
