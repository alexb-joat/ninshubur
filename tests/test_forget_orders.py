# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``forget person`` and the rows of orders: the person's rows, their older values, the hand-off lines and the order sheets
go; rows about people with similar names stay as they were. Every name here is invented."""
from __future__ import annotations

import csv
import json

import pytest

from ninshubur.__main__ import main
from ninshubur.db import rows
from ninshubur.explorer.handoff import out_dir
from ninshubur.forget_orders import Person
from ninshubur.logs import read_jsonl
from ninshubur.ordersheet import render, rows_of
from tests.conftest import needs_linux
from tests.test_order_list_and_page import LIST, NOW, order, read, thing  # noqa: F401 - fixtures

GONE = ["Ottilie Vanterpool", "Bramwell Quist", "Saoirse Pendlebury", "Ignatius Fairclough", "Temperance Okwuosa",
        "Leocadia Brandvold", "Peregrine Ashdown", "Ysolde Marchetti", "Casimir Holloway", "Rosalind Nettleship",
        "Evander Crabtree", "Wilhelmina Soares", "Thaddeus Merriweather", "Isaura Lindqvist", "Barnaby Oyelaran"]
STAY = ["Ottilie Vanterpool-Reyes", "Bramwell Quisten", "Saoirse Pendle", "Mary-Ignatius Fairclough", "T. Okwuosa",
        "Leocadia M. Brandvold", "Peregrine Ashdown Jr", "Marchetti", "Casimira Holloway", "Rosalind Nettleship-Hale",
        "Jean Evander Crabtree", "Wilhelmina da Soares", "Thaddeus Merri Weather", "Isaura Lindkvist", "Barnaby Oyelaran III"]


def _state(conn):
    return rows(conn, "SELECT id, title, url, attrs FROM items ORDER BY id")


def _everything(conn, home):
    """All that orders hold, as one text."""
    held = [str(r) for t in ("items", "item_changes") for r in rows(conn, f"SELECT * FROM {t}")]  # noqa: S608
    held += [p.read_text() for p in sorted(out_dir(home).glob("*.jsonl"))]
    held += [p.read_text() for p in sorted((home / "feeds").glob("*.csv"))]
    return "\n".join(held)


@pytest.fixture
def filled(home, read, order):  # noqa: F811
    for n, name in enumerate(GONE):
        # an older value first, so that there is one in item_changes, then the value of today
        read(LIST, thing(f"Recital {n}", publisher=name, price=1.0))
        read(LIST, thing(f"Recital {n}", publisher=name, price=2.0))
    for n, name in enumerate(STAY):
        read(LIST, thing(f"Reading {n}", publisher=name, price=1.0))
        read(LIST, thing(f"Reading {n}", publisher=name, price=2.0))
    (home / "feeds").mkdir(exist_ok=True)
    sheet = home / "feeds" / "order-sheet-shelf-data-seed1.csv"
    sheet.write_text(render(order, rows_of(read.conn, order, NOW)))
    return read, sheet


@needs_linux
def test_the_preview_says_how_many_rows_of_which_order_and_changes_nothing(home, filled, capsys):
    read, _ = filled  # noqa: F811
    before = _everything(read.conn, home)
    assert main(["forget", "person", GONE[0], "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "order shelf-data: 1 row(s) deleted" in out and "dry run" in out
    assert "exported elsewhere" in out
    assert _everything(read.conn, home) == before


@needs_linux
def test_fifteen_people_go_and_fifteen_similar_names_stay(home, filled):
    read, sheet = filled  # noqa: F811
    keep = [r for r in _state(read.conn) if json.loads(r["attrs"])["fields"]["publisher"] in STAY]
    assert len(keep) == 15
    for name in GONE:
        assert main(["forget", "person", name, "--yes"]) == 0
    assert _state(read.conn) == keep
    left = _everything(read.conn, home)
    with sheet.open(newline="", encoding="utf-8-sig") as f:
        on_sheet = sorted(row["publisher"] for row in csv.DictReader(f))
    assert on_sheet == sorted(STAY)
    for name in GONE:  # the longer names hold some of these inside them, so take those out before looking
        rest = left
        for other in STAY:
            rest = rest.replace(other, "")
        assert name not in rest, name
    for other in STAY:
        assert other in left


@needs_linux
def test_a_name_inside_a_longer_text_is_replaced_and_the_row_stays(home, read, order):  # noqa: F811
    read(LIST, thing("Recital by Ottilie Vanterpool", publisher="Harbour Joinery"))
    read(LIST, thing("Recital by Ottilie Vanterpool-Reyes", publisher="Harbour Joinery"))
    assert main(["forget", "person", "Ottilie Vanterpool", "--yes"]) == 0
    assert sorted(r["title"] for r in _state(read.conn)) == ["Recital by Ottilie Vanterpool-Reyes", "Recital by [removed]"]


@needs_linux
def test_an_older_value_that_named_the_person_goes(home, read, order):  # noqa: F811
    read(LIST, thing("Oak bench", publisher="Ottilie Vanterpool"))
    read(LIST, thing("Oak bench", publisher="Harbour Joinery"))
    assert main(["forget", "person", "Ottilie Vanterpool", "--yes"]) == 0
    assert len(_state(read.conn)) == 1
    assert "Vanterpool" not in _everything(read.conn, home)


@needs_linux
def test_a_row_of_a_forgotten_person_read_again_is_not_stored(home, read, order):  # noqa: F811
    read(LIST, thing("Oak bench", publisher="Ottilie Vanterpool"))
    assert main(["forget", "person", "Ottilie Vanterpool", "--yes"]) == 0
    read(LIST, thing("Oak bench", publisher="Dr. Ottilie Vanterpool"), thing("Pine stool", publisher="Ottilie Vanterpool-Reyes"))
    assert [r["title"] for r in _state(read.conn)] == ["Pine stool"]


@needs_linux
def test_main_goes_on_reading_the_hand_off_file_at_the_same_line(home, read, order):  # noqa: F811
    read(LIST, thing("Oak bench", publisher="Ottilie Vanterpool"), thing("Pine stool", f"{LIST}/pine", publisher="Harbour Joinery"))
    assert main(["forget", "person", "Ottilie Vanterpool", "--yes"]) == 0
    [before] = rows(read.conn, "SELECT offset FROM explorer_inbox")
    [path] = out_dir(home).glob("*.jsonl")
    assert before["offset"] == path.stat().st_size
    read(LIST, thing("Ash shelf", f"{LIST}/ash", publisher="Harbour Joinery"))
    assert sorted(r["title"] for r in _state(read.conn)) == ["Ash shelf", "Pine stool"]
    assert not [e for e in read_jsonl(home / "explorer" / "logs" / "explorer.jsonl") if e.get("event") == "explorer_inbox_reset"]


@needs_linux
def test_an_item_list_under_feeds_loses_the_persons_rows_only(home, read, order):  # noqa: F811
    read(LIST, thing("Recital 1", publisher="Ottilie Vanterpool"), thing("Recital 2", f"{LIST}/2", publisher="Ottilie Vanterpool-Reyes"))
    assert main(["export", "items", "--format", "csv"]) == 0
    [listed] = (home / "feeds").glob("items-*.csv")
    assert main(["forget", "person", "Ottilie Vanterpool", "--yes"]) == 0
    text = listed.read_text(encoding="utf-8-sig")
    assert "Recital 1" not in text and "Recital 2" in text


def test_one_name_in_a_list_of_two_keeps_the_row(home, read, order):  # noqa: F811
    p = Person("Ottilie Vanterpool", ["Ottilie Vanterpool"])
    fields = {"name": "Duo evening", "speakers": ["Ottilie Vanterpool", "Bramwell Quist"]}
    assert not p.about(fields)
    assert p.scrub_all(fields)["speakers"] == ["[removed]", "Bramwell Quist"]


@needs_linux
def test_every_row_is_shown_with_what_matched_before_the_yes(home, read, order, capsys):  # noqa: F811
    for n in range(25):
        read(LIST, thing(f"Recital {n}", publisher="Ottilie Vanterpool", price=1.0))
    assert main(["forget", "person", "Ottilie Vanterpool", "--dry-run"]) == 0
    out = capsys.readouterr().out
    shown = [ln for ln in out.splitlines() if "delete: " in ln]
    assert len(shown) == 25 and all("shelf-data" in ln and "publisher='Ottilie Vanterpool'" in ln for ln in shown)
    assert all(f"'Recital {n}'" in out for n in range(25))


@needs_linux
def test_a_one_word_name_lists_order_rows_and_deletes_and_blocks_none(home, read, order, capsys):  # noqa: F811
    read(LIST, thing("Guide to bridges", publisher="Paris", price=1.0))
    read(LIST, thing("Guide to bridges", publisher="Paris", price=2.0))
    read(LIST, thing("Paris", publisher="Harbour Joinery", price=1.0))
    (home / "feeds").mkdir(exist_ok=True)
    (home / "feeds" / "order-sheet-shelf-data-seed1.csv").write_text(render(order, rows_of(read.conn, order, NOW)))
    before = _everything(read.conn, home)
    assert main(["forget", "person", "Paris", "--yes"]) == 0
    out = capsys.readouterr().out
    left = [ln for ln in out.splitlines() if "left: " in ln]
    assert any("'Guide to bridges'" in ln and "publisher='Paris'" in ln for ln in left)
    assert any("title='Paris'" in ln for ln in left)
    assert "one word" in out and "nothing stored matches" not in out
    assert _everything(read.conn, home) == before
    read(LIST, thing("Walks by the river", publisher="Paris", price=3.0))
    assert "Walks by the river" in [r["title"] for r in _state(read.conn)]
