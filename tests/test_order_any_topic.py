# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An order for a topic the code has never named (lighthouses), typed on the Orders page and followed to its rows in Results, with
no terminal step: the page's own HTTP calls in the order ``static/orders.js`` makes them (preview, Try on a page, save, apply),
then what runs by itself (the explorer's timer run, ``explore run``, and the daemon's tick), then ``/api/order/results``.

The web is ``tests/samples/any_topic``: two invented sites on reserved ``.example`` hosts, served by the bench's offline web on
the replay transport. The only socket is the test's own page on 127.0.0.1."""
from __future__ import annotations

import asyncio
import csv
import functools
import io
import json
import socket
from pathlib import Path

import pytest

from ninshubur import bench, orders, web, webstate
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


# -- a rehearsal of live orders ---------------------------------------------------------------------------------------------------
# Three more invented topics on messy pages: missing fields, prices with a currency sign or a decimal comma, dates in several forms, text
# too long for its field, and the same record on two pages (or twice on one page). Each goes from the order on the page to its first 20
# rows and their CSV. The tables below say what a person reading the pages would write down; an empty cell is a value the page does not
# give, or gives in a form that is left out and never guessed.
MUCH = {"pages_per_day": 20, "budget_share": 0.1, "look_again": "7d"}
MUST = {"name": {"type": "str", "required": True}, "url": {"type": "url", "required": True}}


def _how(kind: str, paths: dict) -> dict:
    return {"recipes": "off", "person_fields": "off", "structured": {"types": [kind], "map": paths}}


LOOMS = {
    "id": "used-looms", "title": "Used looms", "question": "Which looms are for sale, at what price and in what state?",
    "fields": {**MUST, "price": {"type": "float"}, "currency": {"type": "str"},
               "condition": {"type": "enum", "values": ["NewCondition", "UsedCondition", "RefurbishedCondition"]},
               "listed": {"type": "date"}, "width_cm": {"type": "float"}, "notes": {"type": "str"}},
    "where": {"sites": ["looms.carrow.example", "yard.tolland.example"], "search": [], "sources": []},
    "how": _how("Product", {"name": "name", "url": "url", "price": "offers.price", "currency": "offers.priceCurrency",
                            "condition": "itemCondition", "listed": "releaseDate", "width_cm": "width.value", "notes": "description"}),
    "much": MUCH,
}
CARROW, YARD = "looms.carrow.example", "yard.tolland.example"
LOOM_ROWS = [
    # name, url, price, currency, condition, listed, width_cm, notes
    ("Hollin eight-shaft", f"{CARROW}/floor/hollin-8", 1675.0, "GBP", "UsedCondition", "2026-10-19", 132.0, None),
    ("Fenn countermarch", f"{CARROW}/floor/fenn", 1250.0, "GBP", "UsedCondition", "2026-11-03", 120.0, None),
    ("Marlock jack loom", f"{CARROW}/floor/marlock", 980.0, "GBP", "UsedCondition", "2026-11-03", 91.5, None),
    ("Old barn loom", f"{CARROW}/floor/barn", None, None, "UsedCondition", "2026-11-09", None, None),   # "£1,400.00", "about 140"
    ("Sallow draw loom", f"{CARROW}/floor/sallow", 2100.5, "GBP", "RefurbishedCondition", "2026-11-12", 150.0, None),
    ("Tarn counterbalance", f"{CARROW}/floor/tarn", None, None, None, None, 110.0, None),
    ("Wren table loom", f"{CARROW}/small/wren", 310.0, "GBP", "UsedCondition", "2026-10-28", 40.0, None),   # its notes are over 200 characters
    ('Pike rigid heddle 24"', f"{CARROW}/small/pike", 95.0, "GBP", "NewCondition", "2026-11-02", 61.0, "Never warped."),
    ("Inkle loom, beech", f"{CARROW}/small/inkle", 45.0, "GBP", None, "2026-10-28", None, None),   # "SlightlyScratched", "28/10/2026"
    ("Tapestry frame", f"{CARROW}/small/frame", None, "GBP", "UsedCondition", None, 75.0, None),   # "last week"; a 0 no label of the page says
    ("Bracken four-shaft", f"{YARD}/l/1", 540.0, "EUR", "UsedCondition", "2026-09-30", 100.0, None),
    ("Dobby loom, oak", f"{YARD}/l/2", None, "EUR", "UsedCondition", "2026-10-02", 130.0, None),   # "1.250,00 €"
    ("Folding loom", f"{YARD}/l/3", None, None, "UsedCondition", "2026-10-02", 90.0, None),   # "620 EUR"
    ("Band loom", f"{YARD}/l/4", 75.0, "EUR", "UsedCondition", "2026-10-05", 20.0, None),
    ("Child's loom", f"{YARD}/l/5", 30.0, "EUR", "NewCondition", "2026-10-06", 30.0, None),
    ("Rug loom", f"{YARD}/l/6", 880.0, "EUR", "UsedCondition", "2026-10-08", 160.0, None),
    ("Backstrap set", f"{YARD}/l/7", 60.0, "EUR", "NewCondition", "2026-10-09", None, None),
    ("Warping mill", f"{YARD}/l/8", 145.5, "EUR", "UsedCondition", "2026-10-11", None, None),
    ("Sample loom", f"{YARD}/l/9", 210.0, "EUR", "RefurbishedCondition", "2026-10-11", 38.0, None),
    ("Upright loom", f"{YARD}/l/10", 399.99, "EUR", "UsedCondition", "2026-10-12", 125.0, None),
]

HUTS = {
    "id": "mountain-huts", "title": "Mountain huts", "question": "Which huts can a walker sleep in, how high are they and when do they open?",
    "fields": {**MUST, "bunks": {"type": "int"}, "elevation_m": {"type": "int"}, "night": {"type": "float"}, "opens": {"type": "date"},
               "photo": {"type": "url"}},
    "where": {"sites": ["huts.brannoch.example"], "search": [], "sources": []},
    "how": _how("LodgingBusiness", {"name": "name", "url": "url", "bunks": "numberOfRooms", "elevation_m": "geo.elevation",
                                    "night": "makesOffer.price", "opens": "validFrom", "photo": "image"}),
    "much": MUCH,
}
HUT = "huts.brannoch.example"
HUT_ROWS = [
    # name, url, bunks, elevation_m, night, opens, photo: the register gives a hut's bunks, its own page (four have one) the rest
    ("Low Pass Hut", f"{HUT}/huts/low-pass", 24, 1850, 18.5, "2027-05-01", f"{HUT}/img/low-pass.jpg"),
    ("Gannet Bothy", f"{HUT}/huts/gannet", 6, 412, None, None, f"{HUT}/img/gannet.jpg"),   # "free", "2027-03"
    ("Corrie Hut", f"{HUT}/huts/corrie", 18, 930, None, "2027-04-12", f"{HUT}/img/corrie.jpg"),   # "£22"
    ("Birks Refuge", f"{HUT}/huts/birks", 12, 705, 15.0, "2027-04-09", f"{HUT}/img/birks.jpg"),
    *((name, f"{HUT}/huts/{path}", bunks, None, None, None, None) for name, path, bunks in [
        ("Stell Hut", "stell", 30), ("Moss End Bothy", "moss", 4), ("Cairn Shelter", "cairn", 8), ("Ewe Hut", "ewe", 16),
        ("Raven Refuge", "raven", 20), ("Scree Hut", "scree", 22), ("Linn Bothy", "linn", 5), ("Tor Hut", "tor", 14),
        ("Drift Refuge", "drift", 10), ("Heather Hut", "heather", 28), ("Saddle Hut", "saddle", 36), ("Burnside Bothy", "burn", 6),
        ("Ridge Hut", "ridge", 26), ("Col Refuge", "col", 12), ("Tarn Hut", "tarn", 18), ("Last Hut", "last", 9)]),
]

SHEETS = {
    "id": "survey-sheets", "title": "Survey sheets", "question": "Which old survey sheets are in the drawers, and when were they drawn?",
    "fields": {**MUST, "sheet": {"type": "int"}, "surveyed": {"type": "date"}, "printed": {"type": "date"}, "scale": {"type": "str"},
               "printer": {"type": "str"}, "free": {"type": "bool"}, "subjects": {"type": "list_str"}},
    "where": {"sites": ["sheets.ardley.example"], "search": [], "sources": []},
    "how": _how("Map", {"name": "name", "url": "url", "sheet": "position", "surveyed": "dateCreated", "printed": "datePublished",
                        "scale": "additionalProperty.value", "printer": "publisher.name", "free": "isAccessibleForFree",
                        "subjects": "keywords"}),
    "much": MUCH,
}
TEN, TWENTY_FIVE, TOWN, HARLOW = "1:10,560", "1:25,000", "1:2,500", "Harlow Lithographic"
SHEET_ROWS = [(name, f"sheets.ardley.example/sheet/{n}", n, *rest) for n, (name, *rest) in enumerate([
    # name, surveyed, printed, scale, printer, free, subjects: a drawer's page gives the survey, the printers' page the printing
    ("Orrin Mouth", "1874-06-01", "1876-01-10", TEN, HARLOW, True, ["coast", "harbour"]),
    ("Carse Sands", "1881-03-12", None, TEN, None, None, None),
    ("Holm and Skerries", "1881-03-30", None, TEN, None, None, None),
    ("Varne Head", None, None, TEN, None, None, None),           # "1893"
    ("Tidal Flats", None, None, None, None, None, None),         # "c. 1895"
    ("North Quay", None, None, TWENTY_FIVE, None, True, ["harbour"]),   # "1902-07"
    ("South Quay", "1902-07-19", None, TWENTY_FIVE, None, None, None),
    ("Brannoch Ridge", "1911-10-04", None, TWENTY_FIVE, None, None, None),
    ("Corrie Water", "1911-10-05", "1913-05-02", TWENTY_FIVE, HARLOW, False, None),
    ("Stell Moor", "1911-10-05", None, TWENTY_FIVE, None, None, None),
    ("Upper Linn", "1911-10-05", None, TWENTY_FIVE, None, None, None),   # midnight at +0100 is the evening before in UTC
    ("Tor and Tarn", None, None, TWENTY_FIVE, None, None, None),
    ("Raven Scar", "1912-02-29", None, TWENTY_FIVE, None, None, None),
    ("High Saddle", None, None, TWENTY_FIVE, None, None, None),  # "1913-02-29", a day that never was
    ("Ardley, west sheet", "1921-04-11", None, TOWN, None, None, None),
    ("Ardley, east sheet", "1921-04-12", "1923-05-02", TOWN, "Quenby Press", None, None),
    ("Tolland", "1921-04-13", None, TOWN, None, None, None),
    ("Carrow", "1921-04-14", None, TOWN, None, None, None),      # "14/04/1921"
    ("Pelham Cross", "1921-04-15", None, TOWN, None, None, None),
    ("Market Fenn", "1921-04-16", None, TOWN, None, None, None), # "16.04.1921"
], 1)]


def run_to_rows(m: Machine, body: dict, expected: list[tuple], hours: int = 60) -> dict[str, dict]:
    """The order typed on the page, applied and run until its rows are ``expected`` (or the hours are over). The rows by name; two rows
    of one name fail."""
    assert m.post("/api/order/preview", {"order": body, "new": True})["ok"] is True
    m.start(body)
    want = {row[0]: dict(zip(body["fields"], row, strict=True)) for row in expected}
    for _ in range(hours):
        m.hour()
        table = m.get(f"/api/order/results?id={body['id']}")["table"]
        got = {r["fields"]["name"]: r["fields"] for r in table["rows"]}
        if got == want:
            break
    assert got == want
    assert table["total"] == len(want) >= 20 and table["left_out"] == 0
    return got


def csv_of(m: Machine, body: dict) -> list[list[str]]:
    """The CSV the Results page saves, as cells; the first line is the head."""
    answer = m.get(f"/api/order/results?id={body['id']}&format=csv")
    assert answer["filename"] == f"{body['id']}.csv"
    return list(csv.reader(io.StringIO(answer["text"].removeprefix("\ufeff"))))


FIXED = ["source", "stage", "grade", "found_at"]


@needs_bwrap
def test_used_looms_with_prices_in_many_forms_go_to_twenty_rows_and_their_csv(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    run_to_rows(m, LOOMS, LOOM_ROWS)
    head, *body = csv_of(m, LOOMS)
    assert head == [*LOOMS["fields"], *FIXED] and len(body) == 20
    cells = {r[0]: r[2:8] for r in body}
    assert cells["Hollin eight-shaft"] == ["1675.0", "GBP", "UsedCondition", "2026-10-19", "132.0", ""]
    assert cells["Old barn loom"] == ["", "", "UsedCondition", "2026-11-09", "", ""]


# The same looms with one ``money`` field for the price: what the page says of each, amount and currency together. A bare number takes the
# currency of the markup beside it, and "£1,400.00", "1.250,00 €" and "620 EUR", which a float leaves out, are read too.
PRICED = {**LOOMS, "id": "looms-priced", "fields": {n: {"type": "money"} if n == "price" else s for n, s in LOOMS["fields"].items() if n != "currency"},
          "how": _how("Product", {n: p for n, p in LOOMS["how"]["structured"]["map"].items() if n != "currency"})}
WRITTEN = {"Old barn loom": "1400 £", "Dobby loom, oak": "1250 EUR", "Folding loom": "620 EUR", "Sallow draw loom": "2100.50 GBP", "Warping mill": "145.50 EUR"}
PRICED_ROWS = [(name, url, WRITTEN.get(name, None if price is None else f"{price:.2f} {currency}".replace(".00 ", " ")), *rest)
               for name, url, price, currency, *rest in LOOM_ROWS]


@needs_bwrap
def test_prices_with_their_currency_go_from_the_page_to_twenty_rows_the_csv_and_the_json(machine, request, capsys):
    m = machine
    request.addfinalizer(lambda: unregister_order(PRICED["id"]))
    tried = m.post("/api/order/try", {"order": PRICED, "url": f"https://{YARD}/", "confirm": True})
    shown = {f["name"]: f for f in tried["records"][1]["fields"]}
    assert (shown["name"]["value"], shown["price"]["value"], shown["price"]["type"]) == ("Dobby loom, oak", "1250 EUR", "money")
    m.clock.advance(HOUR)

    run_to_rows(m, PRICED, PRICED_ROWS)
    assert m.get(f"/api/order/results?id={PRICED['id']}")["types"]["price"] == "money"
    head, *body = csv_of(m, PRICED)
    assert head == ["name", "url", "price", "price_currency", "condition", "listed", "width_cm", "notes", *FIXED] and len(body) == 20
    cells = {r[0]: r[2:4] for r in body}
    assert cells["Old barn loom"] == ["1400", "£"] and cells["Dobby loom, oak"] == ["1250", "EUR"] and cells["Folding loom"] == ["620", "EUR"]
    assert cells["Upright loom"] == ["399.99", "EUR"] and cells["Hollin eight-shaft"] == ["1675", "GBP"] and cells["Tarn counterbalance"] == ["", ""]
    # a spreadsheet can sum each currency: every amount is a plain number, and none stands without its currency
    assert all(bool(a) == bool(c) and (not a or float(a) >= 0) for a, c in cells.values())
    assert sum(float(a) for a, c in cells.values() if c == "EUR") == 540 + 1250 + 620 + 75 + 30 + 880 + 60 + 145.5 + 210 + 399.99

    file = json.loads(m.get(f"/api/order/results?id={PRICED['id']}&format=json")["text"])
    assert file["money"] == ["price"]
    assert {r["fields"]["name"]: r["fields"]["price"] for r in file["rows"]}["Old barn loom"] == {"amount": "1400", "currency": "£"}
    capsys.readouterr()
    assert main(["order", "results", PRICED["id"]]) == 0
    [line] = [x for x in capsys.readouterr().out.splitlines() if x.startswith("Old barn loom")]
    assert "  1400 £  " in line


@needs_bwrap
def test_mountain_huts_in_microdata_go_to_twenty_rows_and_their_csv(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(HUTS["id"]))
    run_to_rows(m, HUTS, HUT_ROWS)
    head, *body = csv_of(m, HUTS)
    assert head == [*HUTS["fields"], *FIXED] and len(body) == 20
    assert {r[0]: r[1:7] for r in body}["Low Pass Hut"] == [f"https://{HUT}/huts/low-pass", "24", "1850", "18.5", "2027-05-01",
                                                          f"https://{HUT}/img/low-pass.jpg"]


@needs_bwrap
def test_survey_sheets_with_dates_in_many_forms_go_to_twenty_rows_and_their_csv(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(SHEETS["id"]))
    run_to_rows(m, SHEETS, SHEET_ROWS)
    head, *body = csv_of(m, SHEETS)
    assert head == [*SHEETS["fields"], *FIXED] and len(body) == 20
    assert {r[0]: r[2:9] for r in body}["Orrin Mouth"] == ["1", "1874-06-01", "1876-01-10", TEN, HARLOW, "True", "coast | harbour"]


@needs_bwrap
def test_stop_at_records_counts_the_rows_of_the_table_and_not_the_times_a_record_was_handed_off(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(SHEETS["id"]))
    m.start({**SHEETS, "much": {**MUCH, "stop": {"records": 17}}})   # three sheets stand on two pages each: 23 hand-offs give 20 rows
    for _ in range(3 * 24):
        m.hour()
        if orders.load(m.home, SHEETS["id"]).state == "done":
            break
    lines = orders.record_lines(m.home, SHEETS["id"])
    rows = m.get(f"/api/order/results?id={SHEETS['id']}")["table"]["total"]
    note = next(r["note"] for r in reversed(orders.read_audit(m.home)) if r.get("state") == "done")
    assert len(lines) > rows >= 17 and note == f"stop rule met, records: {rows} of 17"


@needs_bwrap
def test_an_order_that_never_finds_its_number_of_records_still_ends_by_its_days_inside_its_pages_a_day(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(SHEETS["id"]))
    m.start({**SHEETS, "much": {**MUCH, "pages_per_day": 2, "stop": {"records": 21, "days": 4}}})   # the site has 20 sheets, handed off 23 times
    pages = m.web.manifest["hosts"]["sheets.ardley.example"]["paths"]                # not robots.txt, nor the one address asked to see its 404
    began, days = m.clock.now(), {}
    while orders.load(m.home, SHEETS["id"]).state == "running" and m.clock.now() < began + 8 * 86400:
        day, before = int(m.clock.now() // 86400), len(m.web.requests)
        m.hour()
        days[day] = days.get(day, 0) + sum(path in pages for _, path in m.web.requests[before:])
        shown = m.get(f"/api/order?id={SHEETS['id']}")["row"]
    assert max(days.values()) == 2 and sum(days.values()) == 5                      # the quota held every day, and every page was read
    assert len(orders.record_lines(m.home, SHEETS["id"])) == 23
    assert m.get(f"/api/order/results?id={SHEETS['id']}")["table"]["total"] == 20
    note = next(r["note"] for r in reversed(orders.read_audit(m.home)) if r.get("state") == "done")
    assert note == "stop rule met, days: it has run 4 days" and m.clock.now() < began + 4 * 86400 + 2 * HOUR, (note, shown["progress"])
    asked = len(m.web.requests)
    m.hour()
    assert len(m.web.requests) == asked                                              # done: nothing more is asked of the site


@needs_bwrap
def test_the_trace_says_which_records_were_refused_and_which_fields_were_left_out_and_why(machine, request):
    m = machine
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    m.start({**LOOMS, "where": {**LOOMS["where"], "sites": [YARD]}})
    m.hour()
    [step] = m.get(f"/api/order?id={LOOMS['id']}")["trace"]["steps"]
    assert step["step"] == "handed off" and step["result"] == "10 records"
    assert step["why"] == ["1 record refused: no usable url, which the order requires",
                           "price left out of 2 records: not a plain float; a field of type money reads an amount with its currency"]


@needs_bwrap
def test_a_try_says_a_value_it_cannot_read_and_a_text_over_its_size_are_left_out_and_keeps_the_record(machine):
    tried = machine.post("/api/order/try", {"order": LOOMS, "url": f"https://{CARROW}/small", "confirm": True})
    left = [{f["name"]: f["left_why"] for f in rec["fields"] if f["left_out"]} for rec in tried["records"]]
    assert left == [{"notes": "longer than this field takes (200 characters)"}, {},
                    {"condition": "not one of this field's values"}]
    assert [r["handed_off"] for r in tried["records"]] == [True, True, True]
    assert [f["value"] for f in tried["records"][1]["fields"] if f["name"] == "listed"] == ["2026-11-02"]
    assert [f["value"] for f in tried["records"][2]["fields"] if f["name"] == "listed"] == ["2026-10-28"]   # "28/10/2026"


# -- a second rehearsal -----------------------------------------------------------------------------------------------------------
# Three more invented topics, on pages built the way site software builds them: a graph whose nodes point to each other, a list of plain
# links to one page for each record, a text typed over two lines, a record that leaves out its own address, an image as an object, a filler
# where there is no value. The tables say what the rows hold. A remark names what a person would have written and the row does not have.
HARROWBY, DUNMARA = "funds.harrowby.example", "aid.dunmara.example"
GRANTS = {
    "id": "repair-grants", "title": "Repair grants",
    "question": "Which grants can a village hall apply for to repair its building, how much do they pay and when do they close?",
    "fields": {**MUST, "pays": {"type": "money"}, "pays_from": {"type": "money"}, "pays_up_to": {"type": "money"}, "funder": {"type": "str"},
               "closes": {"type": "date"}, "covers": {"type": "list_str"}},
    "where": {"sites": [HARROWBY, DUNMARA], "search": [], "sources": []},
    "how": _how("MonetaryGrant", {"name": "name", "url": "url", "pays": "amount.value", "pays_from": "amount.minValue", "pays_up_to": "amount.maxValue",
                                  "funder": "funder.name", "closes": "validThrough", "covers": "keywords"}),
    "much": MUCH,
}
GRANT_ROWS = [
    # the funder of the first twelve is told once on the page, and each grant points to it
    *((name, f"{HARROWBY}/g/{path}", pays, low, high, "Harrowby Trust", closes, covers) for name, path, pays, low, high, closes, covers in [
        ("Hall Roof Fund", "hall-roof", "8000 GBP", None, None, "2027-03-31", ["roof", "gutters"]),
        ("Bell & Frame Fund", "bell-frame", "4500 GBP", None, None, "2027-02-28", ["bells"]),
        ("Damp and Drains Grant", "damp", "3500 GBP", None, None, "2027-01-29", ["damp", "drains"]),
        ("Hall Floor Grant", "floor", "2500 GBP", None, None, "2027-04-30", ["floors"]),   # "2,500" with GBP
        ("Accessible Hall Grant", "access", "12000 GBP", None, None, "2027-06-30", ["ramps", "doors"]),
        ("Window Repair Grant", "windows", None, "300 GBP", "1500 GBP", "2027-03-31", ["windows"]),
        ("Hall Heating Grant", "heating", "6000 GBP", None, None, None, ["heating"]),   # closes "Rolling"
        ("Hall Kitchen Grant", "kitchen", "750 GBP", None, None, "2027-02-12", ["kitchens"]),
        ("Noticeboard Grant", "noticeboard", "150 GBP", None, None, "2027-01-15", ["noticeboards"]),
        ("Both Shores Repair Fund", "both-shores", "2000 GBP", None, None, "2027-05-28", ["roof", "walls"]),   # and 2300 EUR: the first counts
        ("Choir Tour Grant", "choir-tour", "900 GBP", None, None, "2027-03-05", ["travel"]),   # not a repair
        ("Stage Lights Grant", "stage-lights", "1250.50 GBP", None, None, "2027-03-19", ["lighting"])]),
    *((name, f"{DUNMARA}/fund/{path}", pays, None, None, "Dunmara County Fund", closes, covers) for name, path, pays, closes, covers in [
        ("Slate and Thatch Fund", "slate", "5000 EUR", "2027-05-14", ["roof"]),
        ("Old Bells Fund", "bells", "3200 EUR", "2027-04-02", ["bells", "ropes"]),
        ("Hall Wiring Grant", "wiring", "1800 EUR", "2027-02-26", ["wiring"]),
        ("Hearth and Chimney Grant", "hearth", None, "2027-03-12", ["chimneys"]),   # "€2,000": G57 leaves it out
        ("Gable Wall Grant", "gable", "2750.50 EUR", "2027-06-11", ["walls"]),
        ("Storm Damage Grant", "storm", "10000 EUR", None, ["roof", "walls", "windows"]),
        ("Floorboards Grant", "floorboards", "600 EUR", "2027-01-22", ["floors"]),
        ("Rainwater Grant", "rainwater", "450 EUR", "2027-01-22", ["gutters"]),
        ("Fire Doors Grant", "fire-doors", "1100 EUR", "2027-04-16", ["doors"]),
        ("Parish Band Grant", "band", "300 EUR", "2027-02-05", ["instruments"])]),   # not a repair
]

RIVERS = "data.tarnwater.example"
DATASETS = {
    "id": "river-datasets", "title": "River datasets",
    "question": "Which readings of this valley's rivers can be downloaded, what do they measure and for which years?",
    "fields": {**MUST, "measures": {"type": "list_str", "max_items": 8, "max": 40}, "covers": {"type": "str"}, "updated": {"type": "date"},
               "licence": {"type": "str"}, "publisher": {"type": "str"}, "file": {"type": "url"}, "free": {"type": "bool"}},
    "where": {"sites": [f"https://{RIVERS}/datasets"], "search": [], "sources": []},
    "how": _how("Dataset", {"name": "name", "url": "url", "measures": "variableMeasured", "covers": "temporalCoverage", "updated": "dateModified",
                            "licence": "license", "publisher": "creator.name", "file": "distribution.contentUrl", "free": "isAccessibleForFree"}),
    "much": MUCH,
}
GAUGED = ("creativecommons.org/licenses/by/4.0/", "Tarnwater Gauging Office")   # nine pages with a graph, their maker a pointer
TYPED_IN = ("CC BY 4.0", "Tarnwater Archive")   # seven pages that name themselves as mainEntityOfPage, and four that give no address at all
DATASET_ROWS = [(name, f"{RIVERS}/dataset/{path}", measures, covers, updated, *made, f"{RIVERS}/files/{path}.csv", free)
                for name, path, measures, covers, updated, made, free in [
    ("River Linn at Stell", "linn-stell", ["flow", "level"], "1961-01-01/2020-12-31", "2026-11-03", GAUGED, True),   # 23:15 at -0200
    ("River Linn at Moss End", "linn-moss", ["level"], "1974-04-01/..", "2026-11-03", GAUGED, True),
    ("Orrin Water at the mouth", "orrin-mouth", ["level", "salinity"], "1988-10-01/2019-09-30", "2026-09-17", GAUGED, True),
    ("Orrin Water at Long Bridge", "orrin-bridge", ["flow"], "1955/2011", "2025-02-01", GAUGED, False),
    ("Carse Burn above the weir", "carse-weir", ["flow"], "2001-06-01/..", "2026-12-01", GAUGED, True),
    ("Carse Burn & mill lade", "carse-mill", ["flow", "level"], "2001-06-01/2009-05-31", "2024-08-20", GAUGED, True),
    ("Upper Varne", "varne-top", ["flow", "temperature"], "1993-01-01/..", "2026-12-02", GAUGED, True),
    ("Lower Varne", "varne-low", ["flow"], "1968-01-01/..", "2026-12-02", GAUGED, True),
    ("Tor Loch level", "tor-loch", ["level"], "1980-05-01/..", "2026-11-28", GAUGED, True),
    ("Birks spring", "birks-spring", ["flow"], "1931/1958", "2019-05-04", TYPED_IN, True),
    ("Ewe at the ford", "ewe-ford", ["level"], "1949/1972", "2019-05-04", TYPED_IN, True),             # a line break inside its description
    ("Ewe snowmelt survey", "ewe-snow", ["snow depth", "flow"], "1963/1964", "2019-06-11", TYPED_IN, True),   # the same
    ("Drift Moss peat water", "drift-peat", ["acidity"], "1977/1981", "2019-06-11", TYPED_IN, True),   # free is "True", in quotes: G57
    ("Ridge rain gauges", "ridge-rain", ["rainfall"], "1922/1990", "2019-07-02", TYPED_IN, True),
    ("Col storm drain", "col-storm", ["flow"], "1998/2002", "2019-07-02", TYPED_IN, True),             # a line break too
    ("Saddle ice dates", "saddle-ice", ["ice cover"], "1890/1939", "2019-07-02", TYPED_IN, True),      # free is "True"
    ("Heather well", "heather-well", ["level"], "1905/1947", "2016-03-08", TYPED_IN, True),
    ("Scree Tarn", "scree-tarn", ["level", "temperature"], "1952/1960", "2016-03-08", TYPED_IN, True),
    ("Last Ferry tide board", "last-ferry", ["tide"], "1888/1912", "2016-03-09", TYPED_IN, True),
    ("Cairn pools", "cairn-pools", ["temperature"], "1971/1975", "2016-03-10", TYPED_IN, True)]]

PANTRY, JARS = "pantry.quillon.example", "jars.velmont.example"
PRESERVES = {
    "id": "preserves", "title": "Preserves", "question": "Which recipes for preserves are there, how long do they take and what do they make?",
    "fields": {**MUST, "takes": {"type": "str"}, "makes": {"type": "str"}, "needs": {"type": "list_str", "max_items": 12, "max": 40},
               "rating": {"type": "float"}, "published": {"type": "date"}, "photo": {"type": "url"}},
    "where": {"sites": [PANTRY, JARS], "search": [], "sources": []},
    "how": _how("Recipe", {"name": "name", "url": "url", "takes": "totalTime", "makes": "recipeYield", "needs": "recipeIngredient",
                           "rating": "aggregateRating.ratingValue", "published": "datePublished", "photo": "image"}),
    "much": MUCH,
}
NOTHING = (None,) * 6
PRESERVE_ROWS = [
    # name, url, takes, makes, needs, rating, published, photo: eleven of the 21 pages give no more than a name and an address
    ("Plum cheese", f"{PANTRY}/r/plum-cheese", "PT3H", "6 jars", ["2 kg plums", "1.5 kg sugar", "1 lemon"], 4.5, "2026-09-14", f"{PANTRY}/img/plum.jpg"),
    ("Rowan jelly", f"{PANTRY}/r/rowan", None, None, None, None, "2025-10-02", None),
    ("Pickled walnuts", f"{PANTRY}/r/walnuts", None, None, None, None, None, f"{PANTRY}/img/walnuts.jpg"),
    ("Seed crackers", f"{PANTRY}/r/crackers", "PT40M", None, None, None, None, None),   # not a preserve
    ("Bramble vinegar", f"{PANTRY}/r/bramble", "P5D", None, None, None, None, None),
    ("Dill cucumbers", f"{PANTRY}/r/dill", None, None, ["cucumbers", "dill", "salt & water"], None, None, None),
    *((name, f"{PANTRY}/r/{path}", *NOTHING) for name, path in [
        ("Beetroot & horseradish relish", "beet-relish"), ("Aunt Ida\u2019s piccalilli", "piccalilli"),
        ("Green tomato chutney", "green-tomato"),   # makes "N/A"
        ("Salted lemons", "lemons"),                # makes "1" and "1 jar": two values, and none is picked (G57)
        ("Medlar butter", "medlar"), ("Quince paste", "quince"), ("Marrow and ginger jam", "marrow")]),
    ("Sour cherries in syrup", f"{JARS}/cherries/", None, None, None, None, None, f"{JARS}/pics/cherries.jpg"),
    ("Lime & chilli pickle", f"{JARS}/lime/", "PT50M", "3 small jars", None, None, None, None),   # told twice on its page, each with one of these
    ("Onion marmalade", f"{JARS}/onion/", "PT1H30M", None, None, None, None, None),
    ("Pear mostarda", f"{JARS}/mostarda/", None, None, None, None, "2024-11-30", None),
    *((name, f"{JARS}/{path}/", *NOTHING) for name, path in [
        ("Fermented garlic", "garlic"), ("Apple and sage jelly", "apple-sage"), ("Kelp pickle", "kelp"),
        ("Elderflower cordial", "elderflower")]),   # makes "-"
]


@pytest.mark.parametrize(("text", "cell"), [
    ("https://shelf.example/terms/4.0/?from=list", "shelf.example/terms/4.0/"), ("CC BY 4.0", "CC BY 4.0"), ("see https://shelf.example/terms", "see [link]"),
    ("https://[shelf", "[link]")])
def test_a_text_that_is_one_link_shows_in_the_table_as_host_and_path(monkeypatch, tmp_path, text, cell):
    row = {"id": 1, "fields": {"licence": text}, "source": "shelf.example", "stage": "trial"}
    monkeypatch.setattr(webstate, "order_table_raw", lambda *a: {"rows": [row]})
    order = type("Order", (), {"fields": {"licence": {"type": "str"}}})
    assert webstate.order_table_for(tmp_path, order, NOW)["rows"][0]["fields"] == {"licence": cell}


def sheet_of(m: Machine, body: dict, tmp_path) -> list[list[str]]:
    """The sheet for the person who asked (``order sheet``), as cells."""
    assert main(["order", "sheet", body["id"], "--out", str(tmp_path / "sheet.csv")]) == 0
    return list(csv.reader(io.StringIO((tmp_path / "sheet.csv").read_text(encoding="utf-8-sig"))))


@needs_bwrap
def test_repair_grants_in_two_currencies_go_to_twenty_rows_their_sheet_and_their_csv(machine, request, tmp_path):
    m = machine
    request.addfinalizer(lambda: unregister_order(GRANTS["id"]))
    run_to_rows(m, GRANTS, GRANT_ROWS)
    head, *body = csv_of(m, GRANTS)
    assert head[2:4] == ["pays", "pays_currency"] and len(body) == 22
    paid = {r[0]: tuple(r[2:4]) for r in body}
    assert paid["Hall Wiring Grant"] == ("1800", "EUR") and paid["Stage Lights Grant"] == ("1250.50", "GBP") and paid["Hall Floor Grant"] == ("2500", "GBP")
    head, *rows = sheet_of(m, GRANTS, tmp_path)
    assert head[:5] == ["row", "look here", "name", "url", "pays"] and len(rows) == 20
    [roof] = [r for r in rows if r[2] == "Hall Roof Fund"]
    assert roof[1:] == [f"https://{HARROWBY}/grants/buildings", "Hall Roof Fund", f"https://{HARROWBY}/g/hall-roof", "8000 GBP", "", "",
                        "Harrowby Trust", "2027-03-31", "roof | gutters", "", "", ""]


@needs_bwrap
def test_river_datasets_on_pages_a_list_links_to_go_to_twenty_rows_their_sheet_and_their_csv(machine, request, tmp_path):
    m = machine
    request.addfinalizer(lambda: unregister_order(DATASETS["id"]))
    run_to_rows(m, DATASETS, DATASET_ROWS, hours=6 * 24)   # a page a day, then five: the lists and the 20 pages take four days
    head, *body = csv_of(m, DATASETS)
    assert head == [*DATASETS["fields"], *FIXED] and len(body) == 20
    assert {r[0]: r[5] for r in body}["Lower Varne"] == "https://creativecommons.org/licenses/by/4.0/"   # the table shows a link as host and path
    rows = sheet_of(m, DATASETS, tmp_path)[1:]
    assert len(rows) == 20 and all(r[1] == r[3] == f"https://{RIVERS}/dataset/{r[3].rsplit('/', 1)[1]}" for r in rows)   # each was read on its own page


@needs_bwrap
def test_preserves_with_most_fields_missing_go_to_twenty_rows_their_sheet_and_their_csv(machine, request, tmp_path):
    m = machine
    request.addfinalizer(lambda: unregister_order(PRESERVES["id"]))
    run_to_rows(m, PRESERVES, PRESERVE_ROWS)
    head, *body = csv_of(m, PRESERVES)
    assert head == [*PRESERVES["fields"], *FIXED] and len(body) == 21
    assert {r[0]: r[2:8] for r in body}["Green tomato chutney"] == [""] * 6
    assert len(sheet_of(m, PRESERVES, tmp_path)) == 21   # the head and 20 rows
