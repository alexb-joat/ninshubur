# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An order for a topic the code has never named (lighthouses), typed on the Orders page and followed to its rows in Results, with
no terminal step: the page's own HTTP calls in the order ``static/orders.js`` makes them (preview, Try on a page, save, apply),
then what runs by itself (the explorer's timer run, ``explore run``, and the daemon's tick), then ``/api/order/results``.

The web is ``tests/samples/any_topic``: two invented sites on reserved ``.example`` hosts, served by the bench's offline web on
the replay transport. The only socket is the test's own page on 127.0.0.1."""
from __future__ import annotations

import asyncio
import functools
import json
import socket
from pathlib import Path

import pytest

from ninshubur import bench, orders, web
from ninshubur.__main__ import main
from ninshubur.explorer import gate as gate_module
from ninshubur.replay import replay_resolver
from ninshubur.schemas import unregister_order
from tests.conftest import NOW, Env, _Clock, write_config, write_profiles
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_web import Page

SAMPLES = Path(__file__).parent / "samples" / "any_topic"
HOUR = 3600.0

# What ``toBody`` in static/orders.js sends for the form below: a new order's defaults (20 pages a day, 10 %, look again 7d, name and
# url required) with the title, question, four more fields, two sites and the type typed in.
TYPED = {
    "id": "coastal-lighthouses", "title": "Coastal lighthouses", "question": "Which lighthouses stand on this coast, how tall and how old are they?",
    "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url", "required": True}, "other_names": {"type": "list_str"},
               "first_lit": {"type": "date"}, "height_m": {"type": "float"}, "open": {"type": "bool"},
               "light": {"type": "enum", "values": ["fixed", "flashing", "occulting"]}},
    "where": {"sites": ["keepers.skerrin.example", "https://capes.varne.example/"], "search": [], "sources": []},
    "how": {"recipes": "off", "person_fields": "off", "structured": {"types": ["LandmarksOrHistoricalBuildings"], "map": {
        "name": "name", "url": "url", "other_names": "alternateName", "first_lit": "dateCreated", "height_m": "height.value",
        "open": "isAccessibleForFree", "light": "additionalProperty.value"}}},
    "much": {"pages_per_day": 20, "budget_share": 0.1, "look_again": "7d"},
}
OID = TYPED["id"]
# What the pages say, as the Results table shows it (a link as host and path).
PLANTED = {
    "Skerrin Point Light": ("keepers.skerrin.example/lights/skerrin-point", ["The Old Lamp", "Skerrin Upper"], "1874-06-01", 41.5, True, "flashing"),
    "Gull Rock Light": ("keepers.skerrin.example/lights/gull-rock", ["The Pepperpot"], "1931-09-15", 18.0, False, "occulting"),
    "North Mole Light": ("keepers.skerrin.example/lights/north-mole", None, "2024-05-04", 9.25, True, "fixed"),
    "East Cape Light": ("capes.varne.example/east-cape", ["Long Meg"], "1902-11-20", 33.0, True, "flashing"),
    "Saltness Light": ("capes.varne.example/saltness", ["The Candle"], "1859-03-02", 22.5, False, "fixed"),
}


class Machine:
    """One data folder, one clock and the three processes a person has running: the page, the explorer's hourly timer, the daemon."""

    def __init__(self, home: Path, monkeypatch):
        write_config(home, {})
        write_profiles(home)
        self.home, self.clock, self.web = home, _Clock(NOW), bench.Web(SAMPLES)
        offline = {"transport": self.web.transport(), "resolve": replay_resolver, "sleep": self.clock.sleep}
        monkeypatch.setattr("ninshubur.__main__.time.time", self.clock.now)
        monkeypatch.setattr(gate_module, "ExplorerGate", functools.partial(gate_module.ExplorerGate, **offline))
        self.page = Page(home)
        self.page.site.now = self.clock.now
        self.page.site.order_try_kwargs = offline
        self.daemon = Env(home, {}, clock=self.clock)

    def get(self, path: str) -> dict:
        status, _, body = self.page.get(path, headers={web.TOKEN_HEADER: self.page.site.token})
        assert status == 200, body
        return json.loads(body)

    def post(self, path: str, payload: dict) -> dict:
        status, _, body = self.page.post(path, payload)
        assert status == 200, body
        return json.loads(body)

    def ask(self, path: str, payload: dict) -> dict:
        """``NinshuburPanels.ask``: the preview, then the confirming call with the hash the preview showed."""
        shown = self.post(path, {**payload, "confirm": False})
        assert shown["written"] is False
        done = self.post(path, {**payload, "expect": shown["before"], "confirm": True})
        assert done["written"] is True, done
        return done

    def explore(self) -> None:
        """The explorer timer's run as its unit starts it."""
        assert main(["explore", "run", "--limit", "20"]) == 0

    def tick(self) -> None:
        """The daemon's next tick; an hour passes."""
        stop = asyncio.Event()
        self.daemon.scheduler.after_tick = stop.set
        asyncio.run(self.daemon.scheduler.daemon(stop=stop, tick_s=0.01))
        self.clock.advance(HOUR)

    def hour(self) -> None:
        self.explore()
        self.tick()

    def handed_off(self, oid: str = OID) -> set[str]:
        """The names of the order's records in the explorer's hand-off files."""
        return {r["fields"]["name"] for r in orders.record_lines(self.home, oid)}

    def start(self, body: dict) -> None:
        """New order, filled in, Save draft, then Apply on the draft's own page."""
        self.ask("/api/order/save", {"order": body, "new": True, "expect": ""})
        draft = self.get(f"/api/order?id={body['id']}")
        assert draft["order"]["state"] == "draft"
        done = self.ask("/api/order/apply", {"id": body["id"], "expect": draft["hash"], "note": ""})
        assert done["state"] == "running" and done["queued"]["urls"] == len(body["where"]["sites"]), done

    def rows(self, oid: str = OID) -> dict[str, dict]:
        """The Results page's table of the order: name -> its fields."""
        table = self.get(f"/api/order/results?id={oid}")["table"]
        assert table["left_out"] == 0 and table["total"] == len(table["rows"])
        return {r["fields"]["name"]: r["fields"] for r in table["rows"]}


@pytest.fixture
def machine(home, monkeypatch):
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(sock, address):
        assert sock.family != socket.AF_INET6 and (sock.family != socket.AF_INET or address[0] == "127.0.0.1"), f"a connection to {address}"
        return real_connect(sock, address)

    def lookup(host, *a, **k):
        assert host == "127.0.0.1", f"a lookup of {host}"
        return real_lookup(host, *a, **k)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    m = Machine(home, monkeypatch)
    yield m
    m.page.close()
    m.daemon.conn.close()
    unregister_order(OID)


def fields_of(name: str) -> dict:
    url, *rest = PLANTED[name]
    return {"name": name, "url": url, **dict(zip(["other_names", "first_lit", "height_m", "open", "light"], rest, strict=True))}


@needs_bwrap
def test_an_order_for_a_topic_never_named_goes_from_the_page_to_rows_in_results(machine):
    m = machine
    assert m.get("/api/orders")["orders"] == []
    shown = m.post("/api/order/preview", {"order": TYPED, "new": True})
    assert shown["ok"] is True and shown["schema"]["required"] == ["name", "url"] and shown["counts"]["urls"] == 2

    tried = m.post("/api/order/try", {"order": TYPED, "url": "https://keepers.skerrin.example/lights/gull-rock", "confirm": True})
    assert tried["verdict"] == "read" and tried["record_count"] == 1, tried
    [rec] = tried["records"]
    assert {f["name"]: f["value"] for f in rec["fields"]} == fields_of("Gull Rock Light") and rec["handed_off"] is True, rec
    m.clock.advance(HOUR)

    m.start(TYPED)
    for _ in range(3 * 24):  # a new site is read a page a day until its first clean page, then five a day
        m.hour()
        if len(m.rows()) == len(PLANTED):
            break
    assert m.rows() == {name: fields_of(name) for name in PLANTED}
    assert orders.load(m.home, OID).state == "running"


@needs_bwrap
def test_the_records_that_meet_the_stop_rule_reach_results_too(machine):
    m = machine
    m.start({**TYPED, "much": {**TYPED["much"], "stop": {"records": 2}}})     # "Stop at records" typed as 2: one page of this web holds two
    for _ in range(3):
        m.hour()
    assert m.rows() == {name: fields_of(name) for name in ("East Cape Light", "Saltness Light")}
    assert orders.load(m.home, OID).state == "done"


@needs_bwrap
def test_a_pause_between_the_explorers_run_and_the_daemons_tick_keeps_that_runs_records(machine):
    m = machine
    m.start(TYPED)
    for _ in range(3):
        m.explore()
        if m.handed_off():
            break
        m.tick()
    found = m.handed_off()
    assert found and m.rows() == {}
    m.clock.advance(60)
    m.ask("/api/order/pause", {"id": OID, "note": ""})
    m.tick()
    assert m.rows() == {name: fields_of(name) for name in found}
    assert orders.load(m.home, OID).state == "paused"


# Another topic the code has never named, on a site of its own: a page gives two images for the one ``photo`` a record has room for.
BRIDGES = {
    "id": "river-footbridges", "title": "River footbridges", "question": "Which footbridges cross this river, and what do they look like?",
    "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url", "required": True}, "photo": {"type": "url"},
               "other_names": {"type": "list_str"}},
    "where": {"sites": ["spans.orrin.example"], "search": [], "sources": []},
    "how": {"recipes": "off", "person_fields": "off", "structured": {"types": ["Bridge"], "map": {
        "name": "name", "url": "url", "photo": "image", "other_names": "alternateName"}}},
    "much": {"pages_per_day": 20, "budget_share": 0.1, "look_again": "7d"},
}


@needs_bwrap
def test_a_page_with_two_values_for_a_one_value_field_gives_a_record_with_that_field_empty(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(BRIDGES["id"]))
    tried = m.post("/api/order/try", {"order": BRIDGES, "url": "https://spans.orrin.example/", "confirm": True})
    left = [{f["name"]: f["left_why"] for f in rec["fields"] if f["left_out"]} for rec in tried["records"]]
    why = "the page gives several values and this field holds one"
    assert left == [{"photo": why}, {}, {"url": why}] and [r["handed_off"] for r in tried["records"]] == [True, True, False]
    m.clock.advance(HOUR)
    m.start(BRIDGES)
    m.hour()
    # Neither image of Tanner's Plank is picked, and both of its other names stay. Heron Crossing has two values for the required url: refused.
    assert m.rows(BRIDGES["id"]) == {
        "Tanner's Plank": {"name": "Tanner's Plank", "url": "spans.orrin.example/tanners-plank", "photo": None,
                           "other_names": ["The Plank", "Long Board"]},
        "Mill Lane Steps": {"name": "Mill Lane Steps", "url": "spans.orrin.example/mill-lane-steps",
                            "photo": "spans.orrin.example/img/mill-lane.jpg", "other_names": ["The Steps"]}}
