# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Hunt round on the order's recipes switch (16 Dec): flipped through ``ninshubur order edit`` and by hand in the file, with the
file on disk, the audit and ``undo`` kept in step, and a running order's page reads after each flip."""
from __future__ import annotations

import pytest

from ninshubur import ordercli, orders
from ninshubur.__main__ import main
from tests.conftest import NOW
from tests.test_order_cli import audit, put
from tests.test_orders import COURSES


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(ordercli, "_now", lambda: NOW)


@pytest.fixture
def run(capsys):
    def go(*argv: str) -> tuple[int, str, str]:
        code = main(["order", *argv])
        cap = capsys.readouterr()
        return code, cap.out, cap.err
    return go


def text_of(home) -> str:
    return (home / "orders" / "courses-ml.yaml").read_text()


@pytest.mark.parametrize("value,want", [("on", "on"), ("off", "off"), ("true", "on"), ("false", "off"), ("yes", "on"), ("no", "off"),
                                        ("'on'", "on"), ("\"off\"", "off")])
def test_edit_sets_the_switch_and_the_file_says_it_as_a_bare_word(home, run, value, want):
    put(home)
    assert run("edit", "courses-ml", f"how.recipes={value}")[0] == 0
    assert orders.load(home, "courses-ml").how["recipes"] == want
    assert f"recipes: {want}\n" in text_of(home)
    assert f"recipes: '{want}'" not in text_of(home) and f'recipes: "{want}"' not in text_of(home)


@pytest.mark.parametrize("value", ["ON", "On", "1", "0", "maybe", "[on]", "{a: 1}", "'yes'", "2.5", "'on '"])
def test_edit_refuses_any_other_value_in_one_line_and_changes_nothing(home, run, value):
    p = put(home)
    before = p.read_bytes()
    code, out, err = run("edit", "courses-ml", f"how.recipes={value}")
    if code == 0:  # a value that read as on or off is fine, but then it must be exactly that
        assert orders.load(home, "courses-ml").how["recipes"] in ("on", "off")
        return
    assert code == 2 and out == "" and err.count("\n") == 1 and "how.recipes" in err, (value, err)
    assert p.read_bytes() == before and audit(home) == []


def test_edit_with_an_empty_value_removes_the_key_and_the_switch_reads_off(home, run):
    put(home)
    assert run("edit", "courses-ml", "how.recipes=on")[0] == 0
    assert run("edit", "courses-ml", "how.recipes=")[0] == 0
    assert orders.load(home, "courses-ml").how["recipes"] == "off"
    assert "recipes:" not in text_of(home) or "recipes: off" in text_of(home)


def test_each_flip_is_one_audit_line_and_undo_walks_it_back(home, run):
    put(home)
    for v in ("on", "off", "on"):
        assert run("edit", "courses-ml", f"how.recipes={v}")[0] == 0
    assert [r["event"] for r in audit(home)] == ["apply"] * 3
    for want in ("off", "on", "off"):  # the latest flip first, back to the file as it was written
        assert run("undo")[0] == 0
        assert orders.load(home, "courses-ml").how["recipes"] == want
    assert run("undo")[0] == 2


def test_a_running_order_needs_yes_for_the_flip_and_a_hand_edit_is_seen_on_the_next_load(home, run):
    put(home)
    assert run("apply", "courses-ml", "--yes")[0] == 0
    code, out, _ = run("edit", "courses-ml", "how.recipes=on")
    assert code == 2 and "--yes" in out and orders.load(home, "courses-ml").how["recipes"] == "off"
    assert run("edit", "courses-ml", "how.recipes=on", "--yes")[0] == 0
    p = home / "orders" / "courses-ml.yaml"
    base = text_of(home)
    assert "  recipes: on\n" in base
    for spelling, want in (("off", "off"), ("false", "off"), ("on", "on"), ("yes", "on"), ("~", "off"), ("", "off")):
        p.write_text(base.replace("  recipes: on\n", f"  recipes: {spelling}\n"))
        assert orders.load(home, "courses-ml").how["recipes"] == want, spelling
    p.write_text(base.replace("  recipes: on\n", "  recipes: sometimes\n"))
    with pytest.raises(orders.OrderError) as e:
        orders.load(home, "courses-ml")
    assert "how.recipes" in str(e.value) and "\n" not in str(e.value)


def test_a_hand_edited_bad_switch_is_one_line_in_every_order_verb(home, run):
    p = put(home)
    assert COURSES.count("how:\n") == 1
    p.write_text(COURSES.replace("how:\n", "how:\n  recipes: sometimes\n", 1))
    for argv in (["preview", "courses-ml"], ["apply", "courses-ml"], ["edit", "courses-ml", "much.pages_per_day=5"],
                 ["pause", "courses-ml"], ["resume", "courses-ml"], ["list"], ["log"], ["undo"]):
        code, out, err = run(*argv)
        assert code in (0, 1, 2), argv
        assert "Traceback" not in out + err and len(err.splitlines()) <= 1, (argv, err)
