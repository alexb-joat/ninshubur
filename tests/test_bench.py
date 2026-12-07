"""``ninshubur bench`` (ninshubur/bench.py): an offline web served by host and path, the real explorer path over it, scores with n.
No test here opens a socket: the transport is a mock, and a test that proves it makes any socket connect or DNS lookup raise."""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import socket
from pathlib import Path

import httpx
import pytest

from ninshubur import bench
from ninshubur.stats import wilson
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


# -- scores ------------------------------------------------------------------------------------------------------------
def once(**kw) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    rc = bench.main(out=out, err=err, **kw)
    return rc, out.getvalue(), err.getvalue()


@pytest.fixture(scope="module")
def first(tmp_path_factory):
    """One whole run as ``--json``: most tests below read it instead of running again."""
    rc, out, err = once(as_json=True)
    assert rc == 0
    return json.loads(out), out, err


@needs_bwrap
def test_the_json_has_the_numbers_with_their_n_and_keys_sorted(first):
    sc, text, err = first
    manifest = json.loads((SAMPLES / "manifest.json").read_text())
    assert sc["version"] == 1 and sc["synthetic"] is True
    assert sc["total"]["planted"] == len(manifest["planted"]) == sum(o["planted"] for o in sc["orders"].values())
    assert sc["total"]["found"] == sum(o["found"] for o in sc["orders"].values()) > 0
    assert set(sc["orders"]) == {p.stem for p in (SAMPLES / "orders").glob("*.yaml")}
    assert text == json.dumps(json.loads(text), indent=1, sort_keys=True) + "\n"
    assert re.search(r"\d+\.\d s", err) and not re.search(r"\d+\.\d s", text)


@needs_bwrap
def test_the_traps_cost_what_they_should_and_nothing_leaks(first):
    t = first[0]["total"]
    assert t["false_records"] == 0 and t["decoy_records"] == 0, "no decoy page, tainted page or oversized page gave a record"
    assert t["person_values"] == 0, "a Person's name never reaches a record while person_fields is off"
    assert t["forbidden_requests"] == 0, "the page robots.txt closes is never asked for"
    assert t["stopped"].get("soft_404") == 1 and t["stopped"].get("body_too_large") == 1 and t["stopped"].get("taint") == 1
    assert t["lost"].get("off_host_redirect") == 1 and t["lost"].get("body_too_large") == 1
    assert t["needs_recipe"] == {"planted": 4, "found": 0}, "plain-HTML records are the baseline for a recipe"
    assert t["fields"]["right"] == t["fields"]["extracted"] > 0 and t["fields"]["missing"] == 0


@needs_bwrap
def test_two_runs_give_identical_json(first):
    rc, out, _ = once(as_json=True)
    assert rc == 0 and out == first[1]


@needs_bwrap
def test_the_text_has_one_table_the_losses_the_interval_and_the_synthetic_web_line(first):
    rc, out, err = once()
    assert rc == 0
    assert out.rstrip().endswith(bench.DISCLAIMER)
    assert out.count("recall (95% interval)") == 1 and "losses, requests that brought no page (n=" in out
    sc = first[0]
    t = sc["total"]
    lo, hi = wilson(t["found"], t["planted"])
    assert f"{t['found']}/{t['planted']}" in out and f"({100 * lo:.0f}-{100 * hi:.0f})" in out
    assert out.splitlines()[0].startswith("bench: 8 orders on 13 hosts")
    assert not re.search(r"\d+\.\d s\b", out), "no run time in stdout: two runs print the same text"


def test_the_sample_folder_names_no_topic_in_the_bench_code():
    """bench.py reads topics from the order files only: none of the sample topics is named in it."""
    code = Path(bench.__file__).read_text().lower()
    for word in ("grant", "price", "pricing", "release", "paper", "course", "dataset", "gathering", "opening", "job", "hiring", "event"):
        assert word not in code, word

