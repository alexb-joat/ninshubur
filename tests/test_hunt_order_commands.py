# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The order and recipe commands and the Orders tab: the CSV on a console that is not UTF-8, renaming a field, a value that holds
a ``#``, and undoing a recipe change. Records, orders and recipes are invented."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ninshubur import orders
from ninshubur.__main__ import main
from ninshubur.db import connect
from tests.test_order_results import ORDER, put
from tests.test_recipes_store import PAGE, bump, clock, files, reader, run, setup  # noqa: F401 - fixtures

NAME = "Řeka Łódź 東"


@pytest.mark.parametrize("encoding", ["cp1252", "cp1251"])
def test_the_cli_csv_is_utf_8_whatever_the_console_uses(home, monkeypatch, encoding):
    orders.path_for(home, "shelf-data").parent.mkdir(parents=True, exist_ok=True)
    orders.path_for(home, "shelf-data").write_text(ORDER, encoding="utf-8")
    conn = connect(home)
    put(conn, "shelf-data", {"name": NAME + "\x1b[2J", "page": "https://shelf.example/f"})
    conn.close()
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding, newline="\n"))
    assert main(["order", "results", "shelf-data", "--csv"]) == 0
    sys.stdout.flush()
    out = raw.getvalue().decode("utf-8")
    assert out.startswith("\ufeff") and NAME + "?[2J" in out  # still through the terminal guard
