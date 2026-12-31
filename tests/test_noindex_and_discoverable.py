# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The privacy page's promise: people are not stored from a page marked noindex, and a Mastodon post's link is not
followed when its account asks not to be indexed or has not turned discoverable on. The three settings that said so
were read by nothing."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan, get_adapter
from ninshubur.explorer import store
from ninshubur.explorer.reach.run import reach
from ninshubur.policy import merge_tightening
from tests.conftest import NOW
from tests.test_event_sites import SRC, fetched
from tests.test_explorer_reach_search import NO_ROBOTS, PROFILES, ctx

SPEAKER = ('<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Event", "name": "E", '
           '"performer": [{"@type": "Person", "name": "Ada Lovelace"}, {"@type": "Person", "name": "Alan Turing"}], '
           '"sponsor": {"@type": "Organization", "name": "Acme Inc", "url": "https://acme.example/"}}</script>')


def kinds(meta: str = "", header: str | None = None) -> list[str]:
    plan = FetchPlan(url="https://ev0.example/speakers", key="event_sites:ev0:home")
    f = fetched(plan, f"<html><head>{meta}</head><body>{SPEAKER}</body></html>".encode())
    if header:
        f.headers["x-robots-tag"] = header
    res = get_adapter("event_sites").parse(SRC, f, NOW)
    return sorted({e.type for item in res.items for e in item.entities})


@pytest.mark.parametrize("meta,header", [
    ('<meta name="robots" content="noindex, follow">', None),
    ('<meta name="ROBOTS" content="NONE">', None),
    ('<meta name="ninshubur" content="noindex">', None),
    ("", "noindex"),
    ("", "noarchive, none"),
    ("", "ninshubur: noindex"),
])
def test_no_person_is_kept_from_a_page_marked_noindex(meta, header):
    assert kinds(meta, header) == ["company"]


@pytest.mark.parametrize("meta,header", [
    ("", None),
    ('<meta name="robots" content="nofollow, max-image-preview:none">', None),
    ('<meta name="googlebot" content="noindex">', None),
    ("", "otherbot: noindex"),
    ("", "max-image-preview: none"),
])
def test_other_pages_keep_their_people(meta, header):
    assert kinds(meta, header) == ["company", "person"]


def post(n: int, **account) -> dict:
    return {"id": str(n), "created_at": "2026-11-01T00:00:00Z", "card": {"url": f"https://s{n}.example.com/"},
            "account": account}


def test_a_mastodon_link_is_followed_only_from_an_account_that_lets_itself_be_found(home):
    body = [post(1, discoverable=True, noindex=False), post(2, discoverable=True), post(3, discoverable=True, noindex=True),
            post(4, discoverable=False), post(5, discoverable=None), post(6)]
    routes = {("mastodon.social", "/robots.txt"): NO_ROBOTS, ("mastodon.social", "*"): {"body": body}}
    reach(ctx(home, routes=routes, profiles=PROFILES, max_queries=1), only="mastodon")
    got = {r["url"] for r in store.connect(home).execute("SELECT url FROM explorer_candidates")}
    assert got == {"https://s1.example.com/", "https://s2.example.com/"}


@pytest.mark.parametrize("key", ["skip_noindex", "skip_undiscoverable", "skip_no_unauthenticated_label"])
def test_a_removed_setting_says_what_replaced_it(key):
    merged, notes = merge_tightening({"person_data": {}}, {"person_data": {"social": {key: True}}})
    assert notes == [n for n in notes if n.startswith(f"ignored person_data.social.{key}: removed") and "PRIVACY.md" in n]
    assert len(notes) == 1 and "social" not in merged["person_data"]
