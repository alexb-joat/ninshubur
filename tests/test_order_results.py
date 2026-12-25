# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order results ID [--csv|--json]``: an order's records as one generic table (ninshubur/results.py), through the
export formula guard. Records are invented; the database is a temporary one."""
from __future__ import annotations

import csv
import hashlib
import io
import itertools
import json

import pytest

from ninshubur import export, orders, ordertry
from ninshubur.__main__ import main
from ninshubur.db import connect, connect_readonly
from ninshubur.results import order_csv, order_lines, order_table
from ninshubur.schemas import parse_when
from tests.conftest import NOW, public_resolver
from tests.test_explorer_ladder import Clock
from tests.test_ordertry import ORDER, URL, InProcess, Rig

_UIDS = itertools.count()
FORMULA = '=HYPERLINK("https://evil.example/","click")'


def put(conn, order_id: str, fields: dict, *, site: str = "shelf.example", stage: str = "trial", tainted: int = 0, at: float = NOW,
        uid: str | None = None) -> None:
    attrs = {"found_by": "explorer", "order": order_id, "fields": fields, "site": site, "page": f"https://{site}/p", "stage": stage}
    with conn:
        conn.execute("""INSERT INTO items(uid, source, kind, title, url, first_seen_at, last_seen_at, attrs, legal_basis, tainted, held)
                        VALUES (?, 'explorer', 'discovery', ?, ?, ?, ?, ?, 'public_business_info', ?, 1)""",
                     (uid or f"u{next(_UIDS)}", str(fields.get("name", "")), fields.get("page"),
                      at, at, json.dumps(attrs), tainted))


@pytest.fixture
def order():
    return orders.parse(ORDER)


@pytest.fixture
def conn(home):
    c = connect(home)
    yield c
    c.close()


def test_the_table_has_the_fields_as_columns_then_source_stage_grade_and_found(conn, order):
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/d/tides", "publisher": "Harbour Office"}, at=NOW)
    t = order_table(conn, order, NOW)
    assert t["columns"] == ["name", "page", "publisher", "price"] and t["left_out"] == 0
    [row] = t["rows"]
    assert row["fields"] == {"name": "Tides", "page": "https://shelf.example/d/tides", "publisher": "Harbour Office", "price": None}
    assert (row["source"], row["stage"], row["grade"], row["found_at"]) == ("shelf.example", "trial", "F3", "2026-10-12 12:00")
    lines = order_lines(t)
    assert lines[0].split() == ["name", "page", "publisher", "price", "source", "stage", "grade", "found_at"]
    assert lines[1].startswith("Tides") and lines[-1] == "1 record of order shelf-data"


@pytest.mark.parametrize("stored, shown", [("1874-06-01", "1874-06-01"), ("2027-01-15", "2027-01-15"), ("1970-01-01", "1970-01-01"),
                                           ("2027-01-15T19:30:00+01:00", "2027-01-15 18:30 UTC"), ("0874-06-01", "0874-06-01"), (None, None)])
def test_a_date_is_shown_as_a_date_and_never_as_seconds(conn, stored, shown):
    # the store holds a date as seconds since 1970: the table showed -3016396800.0 for 1874-06-01
    o = orders.parse(ORDER.replace("publisher: {type: str}", "made: {type: date}").replace("publisher: publisher.name", "made: dateCreated"))
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/t", "made": parse_when(stored)})
    t = order_table(conn, o, NOW)
    assert t["rows"][0]["fields"]["made"] == shown
    rows = list(csv.reader(io.StringIO(order_csv(t).lstrip("\ufeff"))))
    assert rows[1][2] == (shown or "")


def test_only_this_orders_records_are_listed_newest_first(conn, order):
    put(conn, "shelf-data", {"name": "Old", "page": "https://shelf.example/o"}, at=NOW - 100)
    put(conn, "shelf-data", {"name": "New", "page": "https://shelf.example/n"}, at=NOW)
    put(conn, "other-order", {"name": "Elsewhere", "page": "https://shelf.example/e"})
    conn.execute("INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, attrs, legal_basis) "
                 "VALUES ('h1', 'greenhouse', 'hiring', 'A job', 1, 1, '{}', 'public_business_info')")
    assert [r["fields"]["name"] for r in order_table(conn, order, NOW)["rows"]] == ["New", "Old"]


def test_records_a_detector_flagged_are_counted_and_not_listed(conn, order):
    put(conn, "shelf-data", {"name": "Fine", "page": "https://shelf.example/f"})
    put(conn, "shelf-data", {"name": "Flagged", "page": "https://shelf.example/x"}, tainted=1)
    t = order_table(conn, order, NOW)
    assert [r["fields"]["name"] for r in t["rows"]] == ["Fine"] and t["left_out"] == 1
    assert "1 left out because a detector flagged them" in order_lines(t)[-1]


def test_the_same_record_from_two_sites_is_confirmed(conn, order):
    put(conn, "shelf-data", {"name": "Tides", "page": "https://a.example/t"}, site="a.example")
    put(conn, "shelf-data", {"name": "Tides", "page": "https://a.example/t"}, site="b.example")
    put(conn, "shelf-data", {"name": "Lone", "page": "https://a.example/l"}, site="a.example")
    grades = {r["fields"]["name"]: r["grade"] for r in order_table(conn, order, NOW)["rows"]}
    assert grades == {"Tides": "F1", "Lone": "F3"}


def test_a_value_starting_with_an_equals_sign_is_neutralised_in_csv_as_today(conn, order):
    put(conn, "shelf-data", {"name": FORMULA, "page": "https://shelf.example/f", "publisher": "+1 555"})
    text = order_csv(order_table(conn, order, NOW))
    assert text.startswith("﻿")
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    assert rows[0] == ["name", "page", "publisher", "price", "source", "stage", "grade", "found_at"]
    assert rows[1][0] == export._cell(FORMULA) == "'" + FORMULA  # exactly what the other exports write
    assert rows[1][2] == "'+1 555" and rows[1][3] == ""
    assert '"' + "'" + FORMULA.replace('"', '""') + '"' in text  # every data cell is quoted


def test_a_list_value_is_one_cell_and_a_field_named_like_a_fixed_column_is_headed_apart(conn):
    o = orders.parse(ORDER.replace("publisher: {type: str}", "source: {type: list_str}").replace("publisher: publisher.name", "source: keywords"))
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/t", "source": ["a", "=b"]})
    rows = list(csv.reader(io.StringIO(order_csv(order_table(conn, o, NOW)).lstrip("﻿"))))
    assert rows[0][:4] == ["name", "page", "field_source", "price"] and rows[0][4:] == ["source", "stage", "grade", "found_at"]
    assert rows[1][2] == "a | =b"   # the joined text starts with a, so the guard has nothing to neutralise
    put(conn, "shelf-data", {"name": "Two", "page": "https://shelf.example/2", "source": ["=b"]})
    assert list(csv.reader(io.StringIO(order_csv(order_table(conn, o, NOW)).lstrip("﻿"))))[1][2] == "'=b"


def test_the_cli_json_parses_back_to_the_same_rows(home, conn, order, capsys):
    orders.path_for(home, "shelf-data").parent.mkdir(parents=True, exist_ok=True)
    orders.path_for(home, "shelf-data").write_text(ORDER)
    put(conn, "shelf-data", {"name": FORMULA, "page": "https://shelf.example/f", "publisher": "Harbour Office"})
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/t"}, at=NOW - 5)
    conn.close()
    want = order_table(connect(home), order, NOW)
    assert main(["order", "results", "shelf-data", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got == want
    assert [r["fields"]["name"] for r in got["rows"]] == [FORMULA, "Tides"]  # JSON keeps the value as stored; only CSV is guarded
    assert got["columns"] == want["columns"] and got["left_out"] == 0


def test_the_cli_csv_goes_through_the_guard_and_the_plain_view_shows_the_table(home, conn, capsys):
    orders.path_for(home, "shelf-data").parent.mkdir(parents=True, exist_ok=True)
    orders.path_for(home, "shelf-data").write_text(ORDER)
    put(conn, "shelf-data", {"name": FORMULA, "page": "https://shelf.example/f"})
    conn.close()
    assert main(["order", "results", "shelf-data", "--csv"]) == 0
    assert "'" + FORMULA.replace('"', '""') in capsys.readouterr().out
    assert main(["order", "results", "shelf-data"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("name") and "1 record of order shelf-data" in out


def test_an_order_with_no_records_and_no_database_says_so(home, capsys):
    orders.path_for(home, "shelf-data").parent.mkdir(parents=True, exist_ok=True)
    orders.path_for(home, "shelf-data").write_text(ORDER)
    assert main(["order", "results", "shelf-data"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "0 records of order shelf-data"


def test_an_unknown_order_is_one_plain_line_and_exit_2(home, capsys):
    assert main(["order", "results", "nope-order"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("order results: ") and "\n" not in err.strip()


def test_results_reads_only(home, conn, order):
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/t"})
    conn.close()
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in home.rglob("*.db")}
    ro = connect_readonly(home)
    order_table(ro, order, NOW)
    ro.close()
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in home.rglob("*.db")} == before


# -- the commands go through main ----------------------------------------------------------------------------------------
def test_order_try_through_the_cli_prints_each_field_and_json(home, policy, capsys, monkeypatch):
    orders.path_for(home, "shelf-data").parent.mkdir(parents=True, exist_ok=True)
    orders.path_for(home, "shelf-data").write_text(ORDER)
    rig, clock = Rig(home, policy), Clock(NOW)
    real = ordertry.try_page

    async def wired(*a, **kw):
        kw.update(transport=rig.transport, resolve=public_resolver, sleep=clock.sleep, now=clock.now, sandbox=InProcess())
        return await real(*a, **kw)
    monkeypatch.setattr(ordertry, "try_page", wired)
    assert main(["order", "try", "shelf-data", URL]) == 0
    out = capsys.readouterr().out
    assert "Coastal sensor readings 2025" in out and "not on this page" in out and "nothing from this page was stored" in out
    clock.t += 700
    assert main(["order", "try", "shelf-data", URL, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["record_count"] == 2
    assert main(["order", "try", "shelf-data", URL]) == 2   # the clock is the wired one's, which stood still: ten minutes not up
    assert "one page per host per 10 min" in capsys.readouterr().out


def test_order_try_with_an_unknown_order_is_one_plain_line_and_exit_2(home, capsys):
    assert main(["order", "try", "nope-order", URL]) == 2
    assert capsys.readouterr().err.startswith("order try: ")
