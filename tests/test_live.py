"""The Crawler screen's feed (ninshubur/live.py): events in step order, nothing built with nobody watching, the socket."""
from __future__ import annotations

import asyncio
import json
import random

import pytest
from conftest import SAMPLES, _Clock, trust, write_config

from ninshubur import live
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.fetch import Fetcher
from ninshubur.ingest import Ingestor
from ninshubur.policy import Policy
from ninshubur.replay import replay_resolver, replay_transport
from ninshubur.schedule import Scheduler

GREENHOUSE = {"acme-jobs": {"adapter": "greenhouse", "params": {"boards": ["acme"]}, "trust": trust(0, "greenhouse_jobs.v1")}}
ORDER = ["robots", "request", "response", "transport_check", "byte_check", "field", "parse", "item", "done"]


def scheduler(home, root=SAMPLES, sources=GREENHOUSE):
    write_config(home, sources)
    clock = _Clock()
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = connect(home)
    fetcher = Fetcher(conn, policy, cfg, home, transport=replay_transport(root), resolve=replay_resolver,
                      sleep=clock.sleep, now=clock.now)
    ingestor = Ingestor(conn, policy, cfg, home, now=clock.now)
    return Scheduler(conn, policy, cfg, home, fetcher, ingestor, now=clock.now, rng=random.Random(1))


@pytest.fixture
def watch():
    """Subscribe a list to the hub for the length of a test."""
    got: list[dict] = []
    sid = live.HUB.subscribe(got.append)
    yield got
    live.HUB.unsubscribe(sid)


def test_live_events_come_in_step_order_for_a_replay_fetch(home, watch):
    sch = scheduler(home)
    report = asyncio.run(sch.run_source("acme-jobs"))
    assert report.stored > 0
    steps = [e["step"] for e in watch]
    firsts = [steps.index(s) for s in ORDER]
    assert firsts == sorted(firsts), steps
    assert steps[-1] == "done"
    page = next(e for e in watch if e["step"] == "page")  # a viewer that takes the page gets it after both checks pass
    assert steps.index("byte_check") < steps.index("page") < steps.index("field")
    assert page["kind"] == "json" and page["truncated"] is False and '"jobs"' in page["text"]
    for e in watch:
        assert {"seq", "ts", "source", "step", "url", "status", "bytes", "ms", "verdict", "reason"} <= set(e)
        assert e["source"] == "acme-jobs"
    assert [e["seq"] for e in watch] == sorted(e["seq"] for e in watch)
    req = next(e for e in watch if e["step"] == "request")
    assert req["url"] == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content="  # query values dropped
    resp = next(e for e in watch if e["step"] == "response")
    assert resp["status"] == 200 and resp["bytes"] > 0 and resp["ms"] is not None
    kept = [e for e in watch if e["step"] == "field" and e["verdict"] == "kept"]
    assert any(e["name"] == "title" and e["where"].startswith("$.jobs[") for e in kept)
    assert any(e["where"] == "$.jobs[0].location.name" for e in kept)
    items = [e for e in watch if e["step"] == "item"]
    assert len([e for e in items if e["verdict"] == "kept"]) == report.stored
    done = watch[-1]
    assert done["verdict"] == "ok" and done["stored"] == report.stored and done["health"] == "ok"


def test_live_events_a_dropped_field_says_why(home, watch, tmp_path):
    root = tmp_path / "replay"
    (root / "greenhouse").mkdir(parents=True)
    body = json.loads((SAMPLES / "greenhouse" / "jobs.json").read_text())
    body["jobs"][0]["absolute_url"] = "javascript:alert(1)"
    (root / "greenhouse" / "jobs.json").write_text(json.dumps(body))
    asyncio.run(scheduler(home, root).run_source("acme-jobs"))
    dropped = [e for e in watch if e["step"] == "field" and e["verdict"] == "dropped"]
    assert any(e["name"] == "absolute_url" and e["where"] == "$.jobs[0].absolute_url" and "URL" in e["reason"] for e in dropped)
    assert any(e["step"] == "item" and e["verdict"] == "dropped" and "absolute_url" in e["reason"] for e in watch)


def test_live_events_with_no_viewer_no_event_is_built(home, monkeypatch):
    assert not live.HUB.on
    built = []

    def boom(*a, **k):
        built.append(a)
        raise AssertionError("an event was built with nobody watching")

    monkeypatch.setattr(live.Hub, "emit", boom)
    monkeypatch.setattr(live.Hub, "page", boom)
    monkeypatch.setattr(live, "page_event_fields", boom)
    monkeypatch.setattr(live, "clean_url", boom)
    report = asyncio.run(scheduler(home).run_source("acme-jobs"))
    assert report.stored > 0 and built == []


def test_live_events_a_broken_viewer_is_dropped_and_the_fetch_goes_on(home):
    def broken(ev):
        raise OSError("viewer gone")

    sid = live.HUB.subscribe(broken)
    try:
        report = asyncio.run(scheduler(home).run_source("acme-jobs"))
    finally:
        live.HUB.unsubscribe(sid)
    assert report.stored > 0
    assert not live.HUB.on


def test_live_events_logs_stay_as_they_were(home, watch):
    asyncio.run(scheduler(home).run_source("acme-jobs"))
    lines = [json.loads(x) for x in (home / "logs" / "fetch.jsonl").read_text().splitlines()]
    assert len(lines) == 1
    assert set(lines[0]) == {"ts", "source", "url", "status", "bytes", "changed", "duration_ms", "conditional", "boosted", "error"}


def test_live_events_clean_url():
    assert live.clean_url("https://h.example/a/b?token=SECRET&page=2#frag") == "https://h.example/a/b?token=&page="
    assert live.clean_url("https://user:pw@h.example/x") == "https://h.example/x"
    assert live.clean_url(None) is None
