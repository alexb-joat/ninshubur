# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A stored day is a day: the CSV files, the digest, ``show`` and the calendar name the same one in every time zone.
The event and its suggestion are invented."""
from __future__ import annotations

import csv
import io
import re
from zoneinfo import ZoneInfo

import pytest

from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.export import stored_day
from ninshubur.schemas import parse_when
from tests.conftest import write_config

NOW = parse_when("2027-01-10T02:30:00Z")   # still 9 January in New York, already the 10th in Lisbon and Auckland
CLOSES, STARTS = parse_when("2027-02-01"), parse_when("2027-05-10")
ZONES = ["America/New_York", "America/Los_Angeles", "Pacific/Pago_Pago", "UTC", "Europe/Lisbon", "Europe/Berlin", "Asia/Tokyo",
         "Pacific/Auckland", "Pacific/Kiritimati"]


@pytest.fixture
def desk(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)

    def start(zone: str, *, closes: float = CLOSES, starts: float = STARTS):
        write_config(home, sources={}, extra={"timezone": zone})
        conn = connect(home)
        conn.execute("""INSERT INTO items(uid, source, kind, title, url, published_at, first_seen_at, last_seen_at, legal_basis)
                        VALUES ('ev', 'confs', 'event', 'Loom Days', 'https://loom.example/', NULL, ?, ?, 'open_data')""", (NOW, NOW))
        conn.executemany("INSERT INTO item_dates(item_id, kind, at) VALUES (1, ?, ?)", [("cfp_deadline", closes), ("event_start", starts)])
        conn.execute("""INSERT INTO suggestions(fingerprint, kind, title, steps, reasons, evidence, confidence, est_value, est_cost, deadline,
                                                best_window_start, best_window_end, expires_at, status, created_at, updated_at)
                        VALUES ('f1', 'cfp_submit', 'Loom Days', '[]', '["CFP closes 2027-02-01"]', '[]', 0.5, 10, 1, ?, ?, ?, ?, 'new', ?, ?)""",
                     (closes, NOW, closes - 3 * 86400, closes, NOW, NOW))
        conn.close()

        def call(*args: str) -> str:
            assert main(list(args)) == 0
            return capsys.readouterr().out
        return call
    return start


def table(path) -> list[dict]:
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8").lstrip("\ufeff"))))


def ics_days(home) -> list[str]:
    text = (home / "feeds" / "timings.ics").read_text(encoding="utf-8")
    return [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in re.findall(r"DTSTART;VALUE=DATE:(\d{8})", text)]


@pytest.mark.parametrize("zone", ZONES)
def test_a_suggestions_days_are_the_calendars_in_every_time_zone(desk, home, tmp_path, zone):
    call = desk(zone)
    call("accept", "1")
    assert ics_days(home) == ["2027-02-01", "2027-01-10"]
    call("export", "suggestions", "--format", "csv", "-o", str(tmp_path / "s.csv"))
    [row] = table(tmp_path / "s.csv")
    assert [row[k] for k in ("deadline", "window_start", "window_end", "expires")] == ["2027-02-01", "2027-01-10", "2027-01-29", "2027-02-01"]
    said = "Due 2027-02-01 (best 2027-01-10 to 2027-01-29); expires 2027-02-01."
    for fmt in ("md", "html"):
        call("export", "digest", "--format", fmt, "-o", str(tmp_path / f"d.{fmt}"))
        assert said in (tmp_path / f"d.{fmt}").read_text(encoding="utf-8")
    assert "due 2027-02-01 (best: 2027-01-10 to 2027-01-29)  expires 2027-02-01" in call("show", "1")


@pytest.mark.parametrize("zone", ZONES)
def test_an_events_days_are_the_days_its_source_gave(desk, tmp_path, zone):
    desk(zone)("export", "items", "-o", str(tmp_path / "i.csv"))
    [row] = table(tmp_path / "i.csv")
    assert sorted(row["dates"].split("; ")) == ["cfp_deadline 2027-02-01", "event_start 2027-05-10"]


@pytest.mark.parametrize("zone", ["America/New_York", "Europe/Berlin", "Pacific/Auckland"])
@pytest.mark.parametrize("day", ["2027-03-13", "2027-03-14", "2027-03-15", "2027-03-28", "2027-03-29", "2027-04-04", "2027-09-26",
                                 "2027-10-31", "2027-11-07", "2027-11-08"])
def test_the_change_to_and_from_summer_time_moves_no_day(desk, home, tmp_path, zone, day):
    call = desk(zone, closes=parse_when(day), starts=parse_when(day))
    call("accept", "1")
    call("export", "suggestions", "--format", "csv", "-o", str(tmp_path / "s.csv"))
    call("export", "items", "-o", str(tmp_path / "i.csv"))
    assert table(tmp_path / "s.csv")[0]["deadline"] == ics_days(home)[0] == day
    assert f"event_start {day}" in table(tmp_path / "i.csv")[0]["dates"]


@pytest.mark.parametrize("zone, day", [("America/New_York", "2027-05-10"), ("Europe/Berlin", "2027-05-11")])
def test_an_event_with_a_time_of_day_is_shown_on_the_day_it_is_in_your_zone(desk, tmp_path, zone, day):
    desk(zone, starts=parse_when("2027-05-10T18:30:00-04:00"))("export", "items", "-o", str(tmp_path / "i.csv"))
    assert f"event_start {day}" in table(tmp_path / "i.csv")[0]["dates"]


def test_a_review_date_is_the_day_that_was_set():
    due = parse_when("2027-01-01") + 90 * 86400
    assert {stored_day(due, ZoneInfo(z)) for z in ZONES} == {"2027-04-01"} and stored_day(None, ZoneInfo("UTC")) == "-"


@pytest.mark.parametrize("closes, day", [("2027-02-03T23:30:00-05:00", "2027-02-04"), ("2027-02-03T23:59:00Z", "2027-02-03"),
                                         ("2027-02-10T00:00:00+01:00", "2027-02-09")])
@pytest.mark.parametrize("zone", ["America/New_York", "Europe/Berlin", "Pacific/Auckland"])
def test_a_deadline_with_a_time_of_day_is_one_day_in_every_file(desk, home, tmp_path, zone, closes, day):
    call = desk(zone, closes=parse_when(closes))
    call("accept", "1")
    call("export", "items", "-o", str(tmp_path / "i.csv"))
    call("export", "suggestions", "-o", str(tmp_path / "s.csv"))
    assert f"cfp_deadline {day}" in table(tmp_path / "i.csv")[0]["dates"]
    assert table(tmp_path / "s.csv")[0]["deadline"] == ics_days(home)[0] == day and f"due {day}" in call("show", "1")
