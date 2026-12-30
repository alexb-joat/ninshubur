# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A redirect to a host name that is no name (``xn--``) fails the one page, not the run of its source: ``httpx`` raises
``IDNAError`` for it, a ``UnicodeError``, which ``fetch`` did not expect (30 Dec 2026)."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from tests.test_fetch import HOST, SPEC, SRC, make, run
from tests.test_hunt_fetching import BAD, GOOD, news, rss, served, stored

BAD_HOSTS = ["https://xn--/x", "https://xn--a/x", f"https://xn--.{HOST}/x", "//xn--/x", "https://\u200d.example/x", "https://" + "a" * 64 + ".example/x"]


def moved(to: str) -> dict:
    return {"status": 302, "headers": {"Location": to}}


@pytest.mark.parametrize("to", BAD_HOSTS)
def test_a_page_that_redirects_to_no_host_fails_alone(home, policy, to):
    f, *_ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404}, (HOST, "/a"): moved(to), (HOST, "/b"): {"body": "{}"}})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="a"), SRC, SPEC))
    assert r.error or r.findings
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/b", key="b"), SRC, SPEC)).status == 200


@pytest.mark.parametrize("to", BAD_HOSTS)
def test_a_robots_txt_that_redirects_to_no_host_is_unreachable(home, policy, to):
    f, _, seen, _ = make(home, policy, {(HOST, "/robots.txt"): moved(to), (HOST, "/a"): {"body": "{}"}})
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="a"), SRC, SPEC)).error.startswith("refused:robots")
    assert [c[1] for c in seen.calls] == ["/robots.txt"]


def test_the_other_feeds_of_the_source_are_read(home):
    env = news(home, [BAD, GOOD], {("blog.example", "/bad.xml"): moved("https://xn--/x"), ("blog.example", "/good.xml"): served(rss(2))})
    env.run_once()
    assert len(stored(env)) == 1 and env.source("news")["health"] == "ok"
