# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Last hunt, sources: refused board names are named, relative feed links are read, empty job titles are left out."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import Fetched, FetchPlan, get_adapter
from ninshubur.config import SourceConfig

NOW = 1_798_000_000.0


@pytest.mark.parametrize("name,refused", [("greenhouse", "Acme"), ("ashby", "acme "), ("lever", "acme,beta")])
def test_a_refused_board_name_is_named(name, refused):
    src = SourceConfig(name="jobs", adapter=name, params={"boards": ["globex", refused]})
    problems = get_adapter(name).plan_problems(src)
    assert len(problems) == 1 and repr(refused) in problems[0]
    assert all("globex" in p.url for p in get_adapter(name).plan(src, {}, NOW))


def read(body: str, url: str = "https://blog.example.com/news/feed.xml"):
    plan = FetchPlan(url=url, key="feed:x", max_bytes=1_000_000)
    src = SourceConfig(name="feed", adapter="feed", params={})
    return get_adapter("feed").parse(src, Fetched(plan=plan, status=200, body=body.encode()), NOW).items


@pytest.mark.parametrize("item,url", [
    ("<link>/posts/1</link>", "https://blog.example.com/posts/1"),
    ("<link>posts/2</link>", "https://blog.example.com/news/posts/2"),
    ("<guid>https://blog.example.com/p4</guid>", "https://blog.example.com/p4"),
    ('<guid isPermaLink="true">https://blog.example.com/p5</guid>', "https://blog.example.com/p5"),
])
def test_an_rss_entry_with_a_relative_link_or_only_a_permalink_is_read(item, url):
    assert [i.url for i in read(f"<rss><channel><item><title>T</title>{item}</item></channel></rss>")] == [url]


@pytest.mark.parametrize("item", ['<guid isPermaLink="false">https://blog.example.com/p6</guid>', "<guid>p7</guid>", "<link> </link>"])
def test_an_rss_entry_with_no_address_is_still_left_out(item):
    assert read(f"<rss><channel><item><title>T</title>{item}</item></channel></rss>") == []


@pytest.mark.parametrize("feed,url", [
    ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id><title>T</title><link href="/a/1"/></entry></feed>',
     "https://blog.example.com/a/1"),
    ('<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://www.example.com/b/"><entry><id>1</id><title>T</title>'
     '<link href="a/1"/></entry></feed>', "https://www.example.com/b/a/1"),
])
def test_an_atom_entry_with_a_relative_link_is_read(feed, url):
    assert [i.url for i in read(feed)] == [url]


def test_relative_links_are_read_against_the_address_that_answered():
    plan = FetchPlan(url="https://blog.example.com/feed", key="feed:x", max_bytes=1_000_000)
    body = b"<rss><channel><item><title>T</title><link>p/1</link></item></channel></rss>"
    fetched = Fetched(plan=plan, status=200, body=body, final_url="https://blog.example.com/news/en/rss.xml")
    items = get_adapter("feed").parse(SourceConfig(name="feed", adapter="feed", params={}), fetched, NOW).items
    assert [i.url for i in items] == ["https://blog.example.com/news/en/p/1"]
