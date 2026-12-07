"""``ninshubur bench`` (ninshubur/bench.py): an offline web served by host and path, the real explorer path over it, scores with n.
No test here opens a socket: the transport is a mock, and a test that proves it makes any socket connect or DNS lookup raise."""
from __future__ import annotations

import asyncio
import json
import os
import socket
from pathlib import Path

import httpx
import pytest

from ninshubur import bench
from tests.test_explorer_sandbox import needs_bwrap

SAMPLES = Path(__file__).parent / "samples" / "bench"


def get(web: bench.Web, host: str, path: str) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=web.transport()) as c:
            return await c.get(f"https://{host}{path}")
    return asyncio.run(go())


@pytest.fixture
def no_sockets(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a socket or a DNS lookup was attempted")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def test_a_host_outside_the_manifest_answers_599_and_no_socket_opens(no_sockets):
    web = bench.Web()
    for host in ("www.real-company.com", "mirror.elsewhere.example", "example.org", "grants.fenwick.example.evil.test"):
        r = get(web, host, "/anything")
        assert r.status_code == bench.NO_ANSWER == 599, host
    assert [h for h, _ in web.requests] == ["www.real-company.com", "mirror.elsewhere.example", "example.org", "grants.fenwick.example.evil.test"]


def test_every_listed_page_is_served_with_its_status_type_and_body(no_sockets):
    web = bench.Web()
    r = get(web, "grants.fenwick.example", "/calls/open-lab-kit")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert b"Open Lab Kit Grant" in r.content and r.headers["content-length"] == str(len(r.content))
    assert get(web, "grants.fenwick.example", "/nothing-here").status_code == 404           # an unlisted path of a listed host
    assert get(web, "preprints.marlow.example", "/robots.txt").text.startswith("User-agent")
    redirect = get(web, "news.corbel.example", "/latest")
    assert redirect.status_code == 301 and redirect.headers["location"] == "https://mirror.elsewhere.example/latest"


def test_the_traps_are_served_as_planned(no_sockets):
    web = bench.Web()
    assert len(get(web, "catalogue.pelham.example", "/export/all").content) > 1_000_000          # over the 1 MB body cap
    soft = get(web, "docs.vantage.example", "/ninshubur-probe-0123456789abcdef")                  # a random path answers 200 here
    assert soft.status_code == 200 and b"Vantage docs" in soft.content
    one, two = (get(web, "events.larch.example", f"/calendar/month/{n}").text for n in (7, 8))   # a calendar without end
    assert "/calendar/month/8" in one and "/calendar/month/9" in two and "Calendar, month 7" in one


def test_the_clock_moves_only_when_asked():
    c = bench.Clock()
    t0 = c.now()
    assert c.now() == t0
    asyncio.run(c.sleep(5.0))
    assert c.now() == t0 + 5.0


def test_a_missing_sample_folder_says_so(tmp_path):
    with pytest.raises(bench.Unavailable, match="manifest.json"):
        bench.Web(tmp_path)


@needs_bwrap
def test_a_run_reads_the_orders_through_the_real_path_and_touches_no_socket_or_data_folder(no_sockets, monkeypatch, tmp_path):
    mine = tmp_path / "mine"
    monkeypatch.setenv("NINSHUBUR_HOME", str(mine))
    res = bench.run()
    assert not mine.exists(), "the run used its own temporary folder, not the data folder the environment names"
    assert os.environ.get("NINSHUBUR_HOME") == str(mine), "and the environment is as it was"
    assert res.cycles >= 2 and res.days >= 2 and not res.stopped
    assert set(res.orders) == {p.stem for p in (SAMPLES / "orders").glob("*.yaml")}
    manifest = json.loads((SAMPLES / "manifest.json").read_text())
    known = set(manifest["hosts"]) | {"mirror.elsewhere.example"}
    assert {h for h, _ in res.requests} <= known                       # the web was only asked for hosts of the sample web
    assert res.records and all(r["order"] in res.orders for r in res.records)

