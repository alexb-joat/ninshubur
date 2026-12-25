# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An HTML page "changed" when its reader would see something else, not when a token in it did."""
from __future__ import annotations

import hashlib

import pytest

from ninshubur.adapters.base import AdapterSpec, FetchPlan
from ninshubur.config import SourceConfig
from ninshubur.db import one, rows
from ninshubur.policy import Policy
from tests.conftest import NOW, SAMPLE_ROUTES, SAMPLES, Env, page, write_config, write_profiles
from tests.test_fetch import HOST, make, run


def spec(name: str) -> AdapterSpec:
    return AdapterSpec(name=name, kind="events", hosts=frozenset({HOST}), schema="confs_tech.v1", schemas=("confs_tech.v1",),
                       expected_content_type="text/html", base_interval_s=60, max_interval_s=600, default_tier=1,
                       legal_basis="public_business_info", questions=("q?",))


SRC = SourceConfig(name="t-src", adapter="t", trust={"expected_content_type": "text/html"})
PLAN = FetchPlan(url=f"https://{HOST}/p", key="k")


def html(nonce="a1", price="40", date="3 March 2027", title="PyData", link="/speakers", ld="Ada Lovelace", when="2027-03-03",
         alt="Acme", order=("10", "20")) -> bytes:
    return f"""<!doctype html><html><head><meta name="csrf-token" content="{nonce}"><meta name="request-id" content="{nonce}">
<script nonce="{nonce}">var t="{nonce}";</script><style>.x{{}}</style>
<script type="application/ld+json">{{"@type": "Person", "name": "{ld}"}}</script></head><body><!-- {nonce} -->
<h1>{title}</h1><p data-request="{nonce}">Ticket {price} EUR</p><p>{date}</p><time datetime="{when}">soon</time>
<a href="{link}">Speakers</a><img alt="{alt}" src="/l.png?v={nonce}"><input type="hidden" value="{nonce}">
<ul><li>A {order[0]}</li><li>B {order[1]}</li></ul></body></html>""".encode()


def routes_for(now: dict) -> dict:
    return {(HOST, "/robots.txt"): {"status": 404, "body": "", "headers": {}}, (HOST, "/p"): lambda req: page_response(now)}


def twice(home, first: bytes, second: bytes, name: str = "event_sites", status: int = 200):
    now = {"body": first, "status": 200}
    f, conn, _, clock = make(home, Policy.load(home), routes_for(now))
    one_ = run(f.fetch(PLAN, SRC, spec(name)))
    conn.execute("UPDATE fetch_state SET read_by='v1'")
    now.update(body=second, status=status)
    clock.t += 3600
    two = run(f.fetch(PLAN, SRC, spec(name)))
    assert one_.changed
    return two, conn, one_


def page_response(now):
    import httpx
    return httpx.Response(now["status"], content=now["body"], headers={"content-type": "text/html; charset=utf-8"})


def test_a_new_token_is_no_change(home):
    two, conn, first = twice(home, html(), html(nonce="b2"))
    assert two.status == 200 and not two.changed
    st = one(conn, "SELECT read_by, last_changed_at, last_fetched_at FROM fetch_state")
    assert st["read_by"] == "v1" and st["last_changed_at"] == first.fetched_at < st["last_fetched_at"]


@pytest.mark.parametrize("change", [{"price": "41"}, {"date": "4 March 2027"}, {"title": "PyData 2"}, {"link": "/speakers-2"},
                                    {"ld": "Grace Hopper"}, {"when": "2027-03-04"}, {"alt": "Orbit"}, {"order": ("20", "10")}])
def test_one_changed_field_is_a_change(home, change):
    two, conn, _ = twice(home, html(), html(nonce="b2", **change))
    assert two.changed
    assert one(conn, "SELECT read_by FROM fetch_state")["read_by"] is None


def test_other_adapters_still_compare_bytes(home):
    two, _, _ = twice(home, html(), html(nonce="b2"), name="t")
    assert two.changed


def test_a_cut_off_page_compares_bytes(home):
    deep = b"<div>" * 500  # past the parser's depth cap: what it dropped is not known to be the same
    two, _, _ = twice(home, deep + b"one", deep + b"two")
    assert two.changed


def careers(title="Software Engineer", nonce="a1") -> bytes:
    page_ = (SAMPLES / "google_careers" / "results.html").read_text()
    assert "Software Engineer" in page_
    return page_.replace("Software Engineer", title, 1).replace("</body>", f"<!-- {nonce} --></body>").encode()


def test_job_rows_inside_a_script_are_read(home):
    from ninshubur.pageview import view_of
    assert view_of("google_careers", careers()) is not None
    assert view_of("google_careers", careers()) == view_of("google_careers", careers(nonce="b2"))
    two, _, _ = twice(home, careers(), careers(title="Manager"), name="google_careers")
    assert two.changed


@pytest.mark.parametrize(("second", "changed"), [(html(), False), (html(nonce="b2"), True)])
def test_a_row_from_before_is_compared_by_bytes_once(home, second, changed):
    """An existing database holds the hash of the bytes: the same bytes are not read again, and nothing is assumed of others."""
    now = {"body": html(), "status": 200}
    f, conn, _, _ = make(home, Policy.load(home), routes_for(now))
    run(f.fetch(PLAN, SRC, spec("event_sites")))
    conn.execute("UPDATE fetch_state SET content_hash=?, read_by='v1'", (hashlib.sha256(html()).hexdigest(),))
    now["body"] = second
    assert run(f.fetch(PLAN, SRC, spec("event_sites"))).changed is changed
    st = one(conn, "SELECT content_hash, read_by FROM fetch_state")
    assert st["content_hash"].startswith("view:") and st["read_by"] == (None if changed else "v1")
    now["body"] = html(nonce="c3")
    assert not run(f.fetch(PLAN, SRC, spec("event_sites"))).changed  # from here on, by what is read


@pytest.mark.parametrize("status", [401, 403, 404, 410, 503])
def test_a_refused_page_is_an_error_and_leaves_what_was_read(home, status):
    two, conn, first = twice(home, html(), b"<p>no</p>", status=status)
    assert two.status == status and not two.changed
    st = one(conn, "SELECT read_by, last_fetched_at FROM fetch_state")
    assert st["read_by"] == "v1" and st["last_fetched_at"] == first.fetched_at
    assert [r["status"] for r in rows(conn, "SELECT status FROM fetches ORDER BY ts")] == [200, status]


def test_subpages_are_still_visited_when_the_homepage_is_the_same(home):
    write_config(home)
    write_profiles(home)
    routes = dict(SAMPLE_ROUTES)
    env = Env(home, routes)
    env.run_once()
    asked = len([c for c in env.seen.calls if c[0] == "pycon.pt"])
    routes[("pycon.pt", "/speakers/")] = {**page("cards_linkedin.html"),
                                          "body": page("cards_linkedin.html")["body"].replace(b"Jane Doe", b"Joan Clarke")}
    env.clock.advance(8 * 86400)
    report = {r.source: r for r in env.run_once(force=True)}["event-sites"]
    assert len([c for c in env.seen.calls if c[0] == "pycon.pt"]) > asked + 1
    assert report.changed and one(env.conn, "SELECT 1 AS x FROM entities WHERE name='Joan Clarke'")
