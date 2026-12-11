# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The sandbox's ``mapped`` answer: asked for only with an order's ``how`` block, checked key by key, and refused whole
when anything is off (G58)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ninshubur.explorer import extract as extract_mod
from ninshubur.explorer.extract import extract
from ninshubur.explorer.sandbox import MAPPED_CHECK, MAX_HEADER, Sandbox, SandboxError, check_output

BASE = "https://shelf.example/"
SAMPLES = Path(__file__).parent / "samples" / "structured"
HOW = {"structured": {"types": ["Dataset"], "map": {"name": "name", "url": "url"}}}
MAX = 2_000_000


def _bwrap_works() -> bool:
    sb = Sandbox()
    if sb.unavailable():
        return False
    try:
        return sb.run("print('ok')").strip() == b"ok"
    except SandboxError:
        return False


needs_bwrap = pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap can't run here")


def answer(mapped=None, *, with_key: bool = True, notes=None) -> bytes:
    o = extract(b"<html><head><title>T</title></head><body><a href='/a'>a</a></body></html>", BASE, "text/html")
    if with_key:
        o["mapped"] = [] if mapped is None else mapped
        o["mapped_notes"] = [] if notes is None else notes
    return json.dumps(o).encode()


def test_the_numbers_here_are_the_sandbox_numbers():
    c = extract_mod.MAPPED_CAPS
    assert {k: v for k, v in MAPPED_CHECK.items() if k != "notes"} == {
        "records": extract_mod.MAX_RECORDS, "keys": c["fields"], "name": c["name"], "value": c["value"], "items": c["items"]}
    assert MAX_HEADER == extract_mod.MAX_HEADER


# -- the answer ---------------------------------------------------------------------------------------------------
def test_mapped_is_refused_when_the_call_did_not_ask_for_it():
    with pytest.raises(SandboxError) as e:
        check_output(answer([{"name": "x"}]), MAX)
    assert e.value.code == "parser_output_invalid"
    with pytest.raises(SandboxError):
        check_output(answer([]), MAX)  # even an empty list: the key itself is not one the call may get


def test_an_answer_without_mapped_is_refused_when_the_call_asked_for_it():
    with pytest.raises(SandboxError) as e:
        check_output(answer(with_key=False), MAX, mapped=True)
    assert e.value.code == "parser_output_invalid"


def test_without_the_key_the_answer_is_today_s_byte_for_byte():
    raw = answer(with_key=False)
    assert check_output(raw, MAX) == json.loads(raw)
    assert "mapped" not in check_output(raw, MAX)


@pytest.mark.parametrize("bad", ["a note", [1], ["x" * 301], ["a"] * (MAPPED_CHECK["notes"] + 1), {"a": "b"}])
def test_the_notes_are_a_short_list_of_short_strings(bad):
    with pytest.raises(SandboxError) as e:
        check_output(answer([], notes=bad), MAX, mapped=True)
    assert e.value.code == "parser_output_invalid"
    assert check_output(answer([], notes=["2 mapped record(s) dropped"]), MAX, mapped=True)["mapped_notes"]


def test_mapped_is_accepted_when_asked_for():
    m = [{"name": "A", "keywords": ["a", "b"]}, {}]
    assert check_output(answer(m), MAX, mapped=True)["mapped"] == m
    assert check_output(answer([]), MAX, mapped=True)["mapped"] == []


@pytest.mark.parametrize("bad", [
    "text",
    {"name": "x"},
    [{"name": "x"}] * (MAPPED_CHECK["records"] + 1),
    ["not a dict"],
    [[("name", "x")]],
    [{f"k{i}": "x" for i in range(MAPPED_CHECK["keys"] + 1)}],
    [{"k" * (MAPPED_CHECK["name"] + 1): "x"}],
    [{"": "x"}],
    [{"name": "x" * (MAPPED_CHECK["value"] + 1)}],
    [{"name": 5}],
    [{"name": None}],
    [{"name": True}],
    [{"name": {"a": "b"}}],
    [{"name": ["x"] * (MAPPED_CHECK["items"] + 1)}],
    [{"name": ["x", 1]}],
    [{"name": [["x"]]}],
    [{"name": ["x" * (MAPPED_CHECK["value"] + 1)]}],
])
def test_mapped_is_refused_when_any_key_type_or_size_is_off(bad):
    with pytest.raises(SandboxError) as e:
        check_output(answer(bad), MAX, mapped=True)
    assert e.value.code == "parser_output_invalid"


def test_mapped_at_every_cap_is_accepted():
    c = MAPPED_CHECK
    rec = {"k" * c["name"]: "x" * c["value"], **{f"f{i}": ["y" * c["value"]] * c["items"] for i in range(c["keys"] - 1)}}
    assert len(rec) == c["keys"]
    got = check_output(answer([rec] * c["records"]), 100_000_000, mapped=True)
    assert len(got["mapped"]) == c["records"]


# -- the request --------------------------------------------------------------------------------------------------
def test_a_how_too_big_for_the_header_is_refused_before_anything_starts(monkeypatch):
    sb = Sandbox()
    monkeypatch.setattr(sb, "run", lambda *a, **k: pytest.fail("the sandbox must not start"))
    big = {"structured": {"types": ["T"], "map": {f"f{i}": "a.b.c" for i in range(300)}}}
    with pytest.raises(SandboxError) as e:
        sb.parse(b"<p>x</p>", BASE, "text/html", how=big)
    assert e.value.code == "how_too_large" and "\n" not in str(e.value)


def test_the_header_at_the_limit_goes_and_one_byte_over_does_not(monkeypatch):
    sb = Sandbox()
    sent = []

    def fake_run(code, stdin=b"", args=()):
        sent.append(stdin.split(b"\n", 1)[0])
        return answer([])

    monkeypatch.setattr(sb, "run", fake_run)
    base = len(json.dumps({"url": BASE, "content_type": "text/html", "max_bytes": 8, "how": {"x": ""}}).encode()) + 1
    fill = "a" * (MAX_HEADER - base)
    sb.parse(b"<p>x</p>x", BASE, "text/html", how={"x": fill})
    assert len(sent[0]) + 1 == MAX_HEADER
    with pytest.raises(SandboxError) as e:
        sb.parse(b"<p>x</p>x", BASE, "text/html", how={"x": fill + "a"})
    assert e.value.code == "how_too_large"


def test_a_how_that_is_not_json_is_refused_in_one_line():
    with pytest.raises(SandboxError) as e:
        Sandbox().parse(b"<p>x</p>", BASE, "text/html", how={"x": {1, 2}})
    assert e.value.code == "how_too_large"


@needs_bwrap
def test_the_real_sandbox_gives_mapped_records_when_asked_and_today_s_answer_when_not():
    body = (SAMPLES / "dataset_jsonld.html").read_bytes()
    sb = Sandbox()
    plain = sb.parse(body, BASE, "text/html")
    asked = sb.parse(body, BASE, "text/html", how=HOW)
    assert "mapped" not in plain and plain == extract(body, BASE, "text/html")
    assert {k: v for k, v in asked.items() if k not in ("mapped", "mapped_notes")} == plain
    assert [m["name"] for m in asked["mapped"]] == ["Coastal sensor readings 2025", "Glacier outlines 2020"]
    assert asked["mapped"][0]["url"] == "https://shelf.example/datasets/coastal-2025"


@needs_bwrap
def test_the_real_sandbox_answers_a_hostile_header_without_mapped_for_a_call_that_sent_no_how(monkeypatch):
    """A parser that adds ``mapped`` on its own is refused: the call did not ask."""
    monkeypatch.setattr("ninshubur.explorer.sandbox.BOOT", extract_boot_with_mapped())
    with pytest.raises(SandboxError) as e:
        Sandbox().parse(b"<p>x</p>", BASE, "text/html")
    assert e.value.code == "parser_output_invalid"


def extract_boot_with_mapped() -> str:
    return ("import sys, json; sys.stdin.read(); "
            "print(json.dumps({'v': 1, 'title': '', 'description': '', 'lang': '', 'links': [], 'hidden_links': 0, "
            "'records': [], 'attr_texts': [], 'text': '', 'limited': False, 'nodes': 0, 'mapped': []}))")
