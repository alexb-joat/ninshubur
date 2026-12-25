# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Orders on four topics that no reading fix was made on: how many rows of the sheet of 20 hold what a person would copy.

``tests/samples/unseen_topics`` holds the invented pages and ``wanted.json``, what a person would copy from each. Both were written
before the code that reads them was opened. A row is right when the record is what the question asks for and has every wanted value.
The count is the measure: a test here holds it at what it is, and a change that raises it raises the number. The first count, before any
fix, was podcasts 9, vans 11, flats 14 and games 17; the fixes since were made on the first three topics only, but for the reading of pounds with a comma."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ninshubur import bench
from ninshubur.schemas import unregister_order
from tests import test_order_any_topic as any_topic
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_order_any_topic import MUCH, MUST, _how, sheet_of

SAMPLES = Path(__file__).parent / "samples" / "unseen_topics"
WANTED = json.loads((SAMPLES / "wanted.json").read_text(encoding="utf-8"))["topics"]


class QueryWeb(bench.Web):
    """The offline web with a page for ``/list?page=2`` too: ``bench.Web`` looks a page up by its path alone and would answer page 1 again."""

    def handle(self, req):
        host = (req.extensions.get("sni_hostname") or req.url.host or "").lower()
        full = f"{req.url.path}?{req.url.query.decode()}"
        entry = self.manifest["hosts"].get(host, {"paths": {}})["paths"].get(full)
        if entry is None:
            return super().handle(req)
        self.requests.append((host, full))
        return bench._wire(200, (self.root / host / entry["file"]).read_bytes(), entry["type"], None)


def _order(oid: str, title: str, question: str, sites: list[str], kind: str | list[str], fields: dict[str, tuple[str, str]]) -> dict:
    how = _how("", {"name": "name", "url": "url", **{f: path for f, (_, path) in fields.items()}})
    how["structured"]["types"] = [kind] if isinstance(kind, str) else kind
    return {"id": oid, "title": title, "question": question, "fields": {**MUST, **{f: {"type": t} for f, (t, _) in fields.items()}},
            "where": {"sites": [f"https://{s}" for s in sites], "search": [], "sources": []}, "how": how, "much": MUCH}


# Typed as a person would after a try of one page of each site. A name that ends in _b is the second site's name for the same thing.
ORDERS = {
    "podcasts": _order(
        "bee-podcasts", "Beekeeping episodes",
        "Which podcast episodes are about keeping bees, when did they come out, how long are they and where is the audio?",
        ["hive.merrow.example/episodes/", "shows.tessaly.example/frames-and-smoke"], "PodcastEpisode",
        {"published": ("date", "datePublished"), "length": ("str", "timeRequired"), "length_b": ("str", "duration"),
         "show": ("str", "partOfSeries.name"), "audio": ("url", "associatedMedia.contentUrl")}),
    "vans": _order(
        "used-vans", "Used vans", "Which used vans are for sale, how old are they, how far have they gone and what do they cost?",
        ["vans.cobden.example/used-vans", "motors.hexley.example"], ["Car", "Vehicle"],
        {"make": ("str", "brand.name"), "year": ("int", "vehicleModelDate"), "price": ("money", "offers.price"), "miles": ("int", "mileageFromOdometer.value"),
         "fuel": ("str", "fuelType"), "gearbox": ("str", "vehicleTransmission")}),
    "flats": _order(
        "flats-to-rent", "Flats to rent", "Which flats are to rent, where, how big are they, what is the rent and from when are they free?",
        ["lets.ashgrove.example/to-let/", "rooms.varley.example/flats"], "RealEstateListing",
        {"town": ("str", "mainEntity.address.addressLocality"), "rooms": ("int", "mainEntity.numberOfRooms"),
         "rooms_b": ("int", "mainEntity.numberOfRooms.value"), "size_m2": ("float", "mainEntity.floorSize.value"),
         "rent": ("money", "offers.price"), "posted": ("date", "datePosted"), "free_from": ("date", "offers.availabilityStarts")}),
    "games": _order(
        "puzzle-games", "Puzzle games", "Which puzzle games are there, what do they cost, how are they rated and what do they run on?",
        ["play.osmund.example/t/puzzle", "arcade.brindle.example/puzzle"], "VideoGame",
        {"genre": ("list_str", "genre"), "price": ("money", "offers.price"), "rating": ("float", "aggregateRating.ratingValue"),
         "released": ("date", "datePublished"), "plays_on": ("list_str", "gamePlatform"), "maker": ("str", "publisher.name")}),
}
# With both lists at their default size Save refuses the order and says to make them smaller.
for _f in ("genre", "plays_on"):
    ORDERS["games"]["fields"][_f] |= {"max_items": 8, "max": 40}


def cell(value) -> str:
    """A wanted value as the sheet writes it."""
    if value is None:
        return ""
    if isinstance(value, list):
        return " | ".join(value)
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def plain(text: str) -> str:
    """A number, or an amount and its currency, without the zeros that change nothing: ``655.50 EUR`` is ``655.5 EUR``."""
    number, _, rest = text.partition(" ")
    if number.replace(".", "", 1).isdigit():
        number = f"{float(number):.10g}"
    return f"{number} {rest}".strip()


def judge(topic: str, head: list[str], row: list[str]) -> list[str]:
    """What is wrong with a row of the sheet; nothing when it is right."""
    got = dict(zip(head, row, strict=True))
    wanted = [w for w in WANTED[topic] if w["name"] == got["name"]]
    if not wanted:
        return [f"no such thing on the pages: {got['name']!r}"]
    [w] = wanted
    wrong = [] if w["asked"] else [f"not asked for: {w['why']}"]
    for field, value in w["values"].items():
        have = [c for c in (got[field], got.get(field + "_b", "")) if c]
        if [plain(c) for c in have] != ([plain(cell(value))] if value is not None else []):
            wrong.append(f"{field}: {' / '.join(have) or 'empty'}, the page has {cell(value) or 'none'}")
    return wrong


def count(m, topic: str, tmp_path, days: int = 14) -> tuple[int, int, dict[str, list[str]]]:
    """The order run until three days bring no change to its rows: all rows, right rows of the sheet, and what is wrong with the others."""
    body = ORDERS[topic]
    assert m.post("/api/order/preview", {"order": body, "new": True})["ok"] is True
    m.start(body)
    before, same = None, 0
    for _ in range(days * 24):
        m.hour()
        table = m.get(f"/api/order/results?id={body['id']}")["table"]
        now = sorted(json.dumps(r["fields"], sort_keys=True) for r in table["rows"])
        same = same + 1 if now == before else 0
        before = now
        if len(now) >= 20 and same >= 72:
            break
    head, *rows = sheet_of(m, body, tmp_path)
    if os.environ.get("SHOW_ROWS"):
        print(f"\n== {topic}: {len(before)} rows in the table, {len(rows)} on the sheet")
        for r in rows:
            print(" | ".join(r[:1] + r[2:]))
    judged = {r[2]: judge(topic, head, r) for r in rows}
    wrong = {name: why for name, why in judged.items() if why}
    if os.environ.get("SHOW_ROWS"):
        print(f"-- {len(rows) - len(wrong)} right of {len(rows)}")
        for name, why in wrong.items():
            print(f"   {name}: {'; '.join(why)}")
    return len(before), len(rows) - len(wrong), wrong


@pytest.fixture
def unseen(monkeypatch):
    monkeypatch.setattr(any_topic, "SAMPLES", SAMPLES)
    monkeypatch.setattr(bench, "Web", QueryWeb)


@needs_bwrap
@pytest.mark.parametrize(("topic", "found", "good"), [("podcasts", 25, 16), ("vans", 20, 16), ("flats", 21, 17), ("games", 22, 17)])
def test_an_unseen_topic_gives_this_many_right_rows_on_its_sheet(unseen, machine, request, tmp_path, topic, found, good):
    request.addfinalizer(lambda: unregister_order(ORDERS[topic]["id"]))
    rows, right, wrong = count(machine, topic, tmp_path)
    assert (rows, right) == (found, good), wrong


machine = any_topic.machine
