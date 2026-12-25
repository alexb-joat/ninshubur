# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Several sites asked at the same time (``explorer.sites_at_once``): the rows are those of asking one at a time, and no site is
asked faster, or twice at once. Time is the loop's own and jumps over the waits, so nothing here sleeps."""
from __future__ import annotations

import asyncio
import itertools
import selectors

import httpx
import pytest

from ninshubur.config import load_config
from ninshubur.explorer.cycle import run_cycle
from ninshubur.explorer.extract import extract
from ninshubur.explorer.gate import ExplorerGate
from ninshubur.explorer.store import connect
from tests.conftest import NOW, streamed

SITES = [f"site{i}.example" for i in range(9)]


class _Skip(selectors.DefaultSelector):
    """Nothing real is waited for: the wait asked for is added to the clock."""
    t = 0.0

    def select(self, timeout=None):
        self.t += timeout or 0.0
        return super().select(0)


class _Web(httpx.AsyncBaseTransport):
    """Each site: no robots.txt, a random path that is missing, one page with a job and a link. Keeps when each request was open."""

    def __init__(self, clock, slow=()):
        self.clock, self.slow, self.log, self.on = clock, slow, [], {}

    async def handle_async_request(self, request):
        host, path = request.extensions.get("sni_hostname") or request.url.host, request.url.path
        began = self.clock()
        if (host, path) in self.on:
            self.on[host, path]()
        await asyncio.sleep(3.0 if host in self.slow else 0.5)
        self.log.append((host, path, request.url.host, began, self.clock()))
        if path != "/":
            return streamed(httpx.Response(404, text="no"))
        body = (f"<html><body><p>{host} is about {host[4]} things</p><a href='/more'>m</a><a href='https://next-{host}/'>n</a><script "
                f"type='application/ld+json'>{{\"@type\":\"JobPosting\",\"title\":\"Baker {host}\",\"url\":\"https://{host}/job\"}}</script>")
        return streamed(httpx.Response(200, headers={"Content-Type": "text/html"}, text=body))


class _Plain:
    """The extractor without its process: what it says is tested elsewhere."""
    def parse(self, body, url, content_type, how=None):
        return extract(body, url, content_type)


def _own_address(host):
    return [f"93.184.216.{sum(host.encode()) % 200 + 1}"]


def _cycle(home, policy, at_once, *, resolve=_own_address, slow=(), before=None, sites=SITES, daily=None):
    loop = asyncio.SelectorEventLoop(time_ := _Skip())
    loop.time = lambda: time_.t
    web = _Web(lambda: time_.t, slow)
    gate = ExplorerGate(connect(home), policy, load_config(home, policy=policy), home, transport=web, resolve=resolve,
                        now=lambda: NOW + time_.t)
    for s in sites:
        assert gate.frontier.offer(f"https://{s}/").queued
    if daily is not None:
        gate.fetcher.daily_bytes = daily
    if before:
        before(gate, web)
    try:
        rep = loop.run_until_complete(run_cycle(gate, _Plain(), 20, sites_at_once=at_once))
    finally:
        loop.close()
    rows = [tuple(r) for r in gate.frontier.conn.execute("SELECT url, site, status, outcome, depth, found_from FROM explorer_frontier ORDER BY rowid")]
    return rep, web, rows, time_.t


def _most_open(log, key):
    """The most requests open at one moment for one value of ``key``."""
    most = 0
    for _, group in itertools.groupby(sorted(log, key=key), key=key):
        group = list(group)
        most = max(most, *(sum(1 for y in group if y[3] <= x[3] < y[4]) for x in group))
    return most


@pytest.fixture
def homes(tmp_path):
    from ninshubur.home import ensure_home
    return [ensure_home(tmp_path / str(i)) for i in range(2)]


def test_the_rows_are_those_of_one_at_a_time_in_less_time(homes, policy):
    one, web1, rows1, took1 = _cycle(homes[0], policy, 1, slow=("site0.example",))
    four, web4, rows4, took4 = _cycle(homes[1], policy, 4, slow=("site0.example",))
    assert [(x.url, x.code, x.stage) for x in one.lines] == [(x.url, x.code, x.stage) for x in four.lines] and len(one.lines) == len(SITES)
    assert rows1 == rows4 and one.records == four.records and one.records and one.probes == four.probes == len(SITES)
    assert sorted(x[:2] for x in web1.log if "probe" not in x[1]) == sorted(x[:2] for x in web4.log if "probe" not in x[1])
    assert _most_open(web1.log, lambda x: "") == 1 and _most_open(web4.log, lambda x: "") == 4
    assert took4 < took1 / 2


def test_no_site_is_asked_faster_or_twice_at_once(homes, policy):
    _, web, _, _ = _cycle(homes[0], policy, 4)
    assert _most_open(web.log, lambda x: x[0]) == 1
    for _, group in itertools.groupby(sorted(web.log, key=lambda x: (x[0], x[3])), key=lambda x: x[0]):
        starts = [x[3] for x in group]
        assert len(starts) == 3 and all(b - a >= 5 for a, b in itertools.pairwise(starts))


def test_names_at_one_address_are_not_asked_together(homes, policy):
    _, web, _, _ = _cycle(homes[0], policy, 4, resolve=lambda h: ["93.184.216.34"] if h[4] in "0123" else _own_address(h))
    assert _most_open(web.log, lambda x: x[2]) == 1
    assert _most_open(web.log, lambda x: "") > 1


def test_near_the_end_of_the_days_bytes_only_as_many_as_fit(homes, policy):
    _, web, _, _ = _cycle(homes[0], policy, 4, daily=3_000_000)  # a page may have 1 MB, and as much again beside it
    assert _most_open(web.log, lambda x: "") == 1


def test_the_stop_file_ends_the_requests_of_every_site(homes, policy):
    def before(gate, web):
        web.on["site2.example", "/robots.txt"] = lambda: gate.stop_path.write_text("stop")
    rep, web, rows, _ = _cycle(homes[0], policy, 4, before=before)
    assert "STOP" in rep.halted and not rep.lines
    assert {x[1] for x in web.log} == {"/robots.txt"} and len(web.log) <= 4  # those open when it appeared, none after
    assert {r[2] for r in rows} == {"queued"}


def test_a_name_that_does_not_resolve_is_asked_alone_and_its_neighbours_are_read(homes, policy):
    rep, web, _, _ = _cycle(homes[0], policy, 4, resolve=lambda h: [] if h[4] == "2" else _own_address(h))
    assert [x.url for x in rep.lines] == [f"https://{s}/" for s in SITES]
    assert [x.code for x in rep.lines].count("ok") == len(SITES) - 1 and all(x[0] != SITES[2] for x in web.log)


def test_an_error_of_ours_while_asking_ends_that_url_in_its_turn(homes, policy):
    def before(gate, web):
        ask = gate.ask

        async def broken(url):
            if "site1." in url:
                raise ValueError("a bug")
            return await ask(url)
        gate.ask = broken
    rep, _, _, _ = _cycle(homes[0], policy, 4, before=before)
    assert [x.code for x in rep.lines] == ["ok", "cycle_error:ValueError", *["ok"] * 7]
    assert rep.lines[1].error_step == "fetch" and rep.halted is None


def test_a_denied_name_is_not_looked_up(homes, policy, monkeypatch):
    asked = []

    def before(gate, web):  # queued earlier, denied since
        asked.clear()
        monkeypatch.setattr(type(policy), "host_denied", lambda self, h: h == SITES[4])
    _cycle(homes[0], policy, 4, resolve=lambda h: asked.append(h) or _own_address(h), before=before)
    assert SITES[4] not in asked and SITES[5] in asked


def test_a_lookup_that_breaks_ends_that_url_only(homes, policy):
    """A name Python can't encode raises a UnicodeError and no OSError. Looked up ahead of its turn it must not end the cycle."""
    def resolve(host):
        if host == SITES[1]:
            raise UnicodeEncodeError("idna", host, 0, 1, "label too long")
        return _own_address(host)
    rep, _, _, _ = _cycle(homes[0], policy, 4, resolve=resolve)
    assert [x.code for x in rep.lines] == ["ok", "cycle_error:UnicodeEncodeError", *["ok"] * 7]
