# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One order file that cannot be read stops nothing but itself: it is named with its fault, and every other order still lists,
previews and runs (from the command line, on the page and in the explorer's run). The files are invented, on ``.example`` hosts."""
from __future__ import annotations

import json
import os
import random
import sys

import pytest

from ninshubur import orders
from ninshubur.__main__ import main
from tests.conftest import needs_linux
from tests.test_orders import COURSES
from tests.test_web_orders import get, page, put  # noqa: F401 — page is a fixture

GOOD = COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running")
BAD = COURSES.replace("id: courses-ml", "id: bad-a")
SEARCH = 'search: ["free machine learning course"]'
TITLE = "title: Free machine-learning courses"
CASES = {
    "a date that does not exist": (SEARCH, "search: [2026-02-30]", "2026-02-30"),
    "a month that does not exist": (SEARCH, "search: [2026-13-01]", "2026-13-01"),
    "a title like such a date": (TITLE, "title: 2026-02-30", "2026-02-30"),
    "a list as a type": ("provider: {type: str}", "provider: {type: [str]}", "field provider: type"),
    "a mapping as a type": ("provider: {type: str}", "provider: {type: {str: 1}}", "field provider: type"),
    "a tag its value does not fit": (TITLE, "title: !!int x", "line 3"),
    "a tag on an empty value": (TITLE, 'title: !!int ""', "line 3"),
    "a time tag its value does not fit": (TITLE, "title: !!timestamp x", "line 3"),
    "a character that does not exist": (TITLE, 'title: "\\UFFFFFFFF"', "not valid YAML"),
    "half a character": (TITLE, 'title: "a \\ud800"', "line 3"),
    "a number too long to print": ("pages_per_day: 40", "pages_per_day: 0x" + "f" * 9000, "number"),
    "a number too long to read": ("pages_per_day: 40", "pages_per_day: " + "9" * 9000, "number"),
}


def bad_file(old: str, new: str) -> str:
    assert old in BAD
    return BAD.replace(old, new)


@pytest.mark.parametrize("case", CASES)
def test_a_file_with_a_value_that_cannot_be_read_is_refused_in_one_plain_line(home, case):
    old, new, says = CASES[case]
    put(home)
    put(home, bad_file(old, new), "bad-a")
    good, bad = orders.load_all(home)
    assert [o.id for o in good] == ["courses-ml"] and list(bad) == ["bad-a.yaml"]
    assert says in bad["bad-a.yaml"] and "\n" not in bad["bad-a.yaml"] and len(bad["bad-a.yaml"]) < 400
    bad["bad-a.yaml"].encode()                          # it can be printed


@needs_linux
@pytest.mark.parametrize("case", ["a date that does not exist", "a list as a type", "half a character"])
def test_the_other_orders_still_list_preview_and_run_beside_a_bad_file(home, page, capsys, case):  # noqa: F811
    old, new, says = CASES[case]
    put(home, GOOD)
    put(home, bad_file(old, new), "bad-a")
    assert main(["order", "list"]) == 0
    out = capsys.readouterr().out
    assert "running  courses-ml" in out and "refused   bad-a.yaml: " in out and says in out
    assert main(["order", "preview", "courses-ml"]) == 0
    assert "2 URLs queued" in capsys.readouterr().out
    assert main(["order", "preview", "bad-a"]) == 2
    assert says in capsys.readouterr().err
    assert main(["explore", "run", "--dry-run"]) == 0
    capsys.readouterr()
    s, got = get(page, "/api/orders")
    assert s == 200 and [r["id"] for r in got["orders"]] == ["courses-ml"] and says in got["refused"]["bad-a.yaml"]


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux takes a file name that is not UTF-8")
def test_a_file_name_that_cannot_be_printed_does_not_stop_the_list(home, page, capsys):  # noqa: F811
    put(home, GOOD)
    (home / "orders" / os.fsdecode(b"caf\xe9.yaml")).write_text(BAD)
    assert main(["order", "list"]) == 0
    out = capsys.readouterr().out
    out.encode()
    assert "running  courses-ml" in out and "refused   caf" in out
    s, got = get(page, "/api/orders")
    assert s == 200 and len(got["refused"]) == 1


def test_no_small_change_to_a_file_gets_past_the_refusal():
    """Seeded damage to the example file, one to three tokens at a time: it loads or it is refused with an OrderError, never another error."""
    rnd = random.Random(20261224)
    odd = ["2026-02-30", "[str]", "{a: 1}", "!!int x", "!!float x", "!!bool x", "!!null x", "!!set {a}", "!!omap [a]", "!!binary x", "? [a]", "~", "'", '"',
           ".nan", ".inf", "-.inf", "1e999", "0b", "0x", "1:99:99", "=", "<<", "<<: 1", "<<: {a: b}", "true", "2026-01-01 00:00:00+99:00", "99999-01-01",
           '"\\ud800"', '"\\UFFFFFFFF"', "\t", "- ", ": ", "#", "|", ">", "%", "@", "`", "&a", "*a", "0" * 5000 + "1", "0x" + "f" * 5000, "[" * 60, "!<x> y"]
    refused = 0
    for _ in range(1500):
        words = COURSES.split(" ")
        for _ in range(rnd.randint(1, 3)):
            words[rnd.randrange(len(words))] = rnd.choice(odd)
        text = " ".join(words)
        try:
            order = orders.parse(text)
            json.dumps(order.to_data(), ensure_ascii=False).encode()
        except orders.OrderError as e:
            refused += 1
            str(e).encode()
    assert refused > 1000

# --- the folder itself ---------------------------------------------------------------------------------------------------------------
def linked(home, tmp_path):
    real = tmp_path / "synced"
    real.mkdir()
    (real / "courses-ml.yaml").write_text(GOOD)
    home.mkdir(exist_ok=True)
    try:
        (home / "orders").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this system makes no links")
    return real


def test_a_linked_orders_folder_is_refused_by_every_command_and_not_called_empty(home, tmp_path, page, capsys):  # noqa: F811
    real = linked(home, tmp_path)
    good, bad = orders.load_all(home)
    assert good == [] and list(bad) == ["orders"] and "is a link" in bad["orders"]
    assert main(["order", "list"]) == 0
    out = capsys.readouterr().out
    assert "no orders yet" not in out and "refused   orders: " in out and "is a link" in out
    for argv in (["preview", "courses-ml"], ["edit", "courses-ml", "title=x", "--yes"], ["apply", "courses-ml", "--yes"], ["pause", "courses-ml"],
                 ["new", "other-one"]):
        assert main(["order", *argv]) == 2, argv
        cap = capsys.readouterr()
        assert "is a link" in cap.err and cap.out == "", argv
    assert [p.name for p in real.iterdir()] == ["courses-ml.yaml"] and (real / "courses-ml.yaml").read_text() == GOOD
    s, got = get(page, "/api/orders")
    assert s == 200 and got["orders"] == [] and "is a link" in got["refused"]["orders"]
    s, got = get(page, "/api/order?id=courses-ml")
    assert s in (404, 422) and "is a link" in got["error"]


def test_a_file_in_place_of_the_orders_folder_is_named(home, capsys):
    home.mkdir(exist_ok=True)
    (home / "orders").write_text("not a folder")
    assert main(["order", "list"]) == 0
    out = capsys.readouterr().out
    assert "no orders yet" not in out and "refused   orders: " in out and "is not a folder" in out


def test_no_orders_folder_is_still_no_orders_yet(home, capsys):
    assert main(["order", "list"]) == 0
    assert "no orders yet" in capsys.readouterr().out and orders.load_all(home) == ([], {})
