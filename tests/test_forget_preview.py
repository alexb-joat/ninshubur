# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the preview of ``forget`` says about the result feeds, the feed files and rows it leaves. Every name is invented."""
import json

from ninshubur.__main__ import main
from ninshubur.db import rows
from tests.conftest import needs_linux
from tests.test_order_list_and_page import LIST, order, read, thing  # noqa: F401

pytestmark = needs_linux  # it drives the explorer or reads its hand-off files


def _titles(home):
    return [json.loads(x)["title"] for x in (home / "feeds" / "order-shelf-data.jsonl").read_text().splitlines()]


def _preview(capsys, *args):
    capsys.readouterr()
    assert main(["forget", *args, "--dry-run"]) == 0
    return capsys.readouterr().out


def test_a_one_word_name_says_which_feed_entries_leave(home, read, order, capsys):  # noqa: F811
    read(LIST, thing("Hotel Paris Nord", publisher="Harbour", price=1.0), thing("Paris walking tour", publisher="Quist", price=2.0),
         thing("Lyon tour", publisher="Quist", price=3.0))
    assert main(["export", "feed"]) == 0
    out = _preview(capsys, "person", "Paris")
    assert "2 feed entries will no longer be handed out" in out
    assert "feed order-shelf-data: 'Hotel Paris Nord'" in out and "feed order-shelf-data: 'Paris walking tour'" in out
    assert "Lyon tour" not in out and "the name is one word" in out.split("feed entries")[1]
    assert "deleted, changed or blocked" not in out
    assert len(_titles(home)) == 3 and not rows(read.conn, "SELECT * FROM forgotten")      # a preview changes nothing
    assert main(["forget", "person", "Paris", "--yes"]) == 0
    assert _titles(home) == ["Lyon tour"]


def test_a_company_preview_lists_entries_of_rows_it_keeps(home, read, order, capsys):  # noqa: F811
    read(LIST, thing("Sauna day", publisher="Nordic Spa Ltd", price=1.0), thing("Lamp", publisher="Quist", price=3.0))
    assert main(["export", "feed"]) == 0
    out = _preview(capsys, "company", "Nordic")
    assert "1 feed entry will no longer be handed out" in out and "feed order-shelf-data: 'Sauna day'" in out
    assert "nothing stored matches" not in out and "no company record is stored under 'Nordic'" in out


def test_feed_files_that_are_rewritten_are_not_called_unchanged(home, read, order, capsys):  # noqa: F811
    read(LIST, thing("Evening", publisher="Ottilie Vanterpool", price=2.0), thing("Lamp", publisher="Quist", price=3.0))
    assert main(["export", "feed"]) == 0
    out = _preview(capsys, "person", "Ottilie Vanterpool")
    assert "order-shelf-data.atom" not in out and "order-shelf-data.jsonl" not in out


def test_a_row_with_the_name_only_in_its_address_is_named(home, read, order, capsys):  # noqa: F811
    read(LIST, thing("Profile", "https://shelf.example/p/ottilie-vanterpool", publisher="Harbour", price=2.0))
    out = _preview(capsys, "person", "Ottilie Vanterpool")
    assert "only inside a web address" in out and "'Profile'" in out and "p/ottilie-vanterpool" in out
