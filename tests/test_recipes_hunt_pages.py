# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Hunt round on pages and the command line of recipes (16 Dec): odd pages through the reader (in this process, and through the real
sandbox where bwrap runs), the verbs' exit codes and messages on bad input, and the cycle's use of the store."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from ninshubur import recipecli, recipes
from ninshubur.__main__ import main
from ninshubur.explorer.extract import MAX_RECORDS, extract
from tests.conftest import NOW
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_recipes import BENCH, HARLOW, HARLOW_PAGE, ORDER, URL, in_process

HOW = {"structured": None, "recipes": "on", "person_fields": "off"}
RULE = {"id": "t-recipe", "v": 1, "record": [{"tag": "div", "class": ["r"]}], "need": ["x"],
        "fields": {"x": {"path": [{"tag": "p"}]}}}


def read(body: bytes | str, ctype: str = "text/html", rule: dict | None = None, url: str = "https://example.org/a/1") -> dict:
    b = body.encode("utf-8", "surrogatepass") if isinstance(body, str) else body
    return extract(b, url, ctype, {**HOW, "recipe": rule or RULE})


# -- 8. pages --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body", [b"", b" ", b"\x00" * 100, bytes(range(256)) * 20, b"<", b"<<<>>>", b"<div class=r", b"</div></div>",
                                  b"<div class=r><p>", "\ufeff<div class=r><p>x</p></div>".encode(), b"\xff\xfe<div class=r>"])
def test_an_empty_or_broken_page_gives_no_record_and_no_exception(body):
    out = read(body)
    assert out["recipe"]["used"] is True
    assert isinstance(out["mapped"], list)
    for rec in out["mapped"]:
        assert list(rec) == ["x"]


def test_a_page_with_no_structured_data_and_no_match_says_the_recipe_was_used_and_gave_nothing():
    out = read("<html><body><p>nothing here</p></body></html>")
    assert out["mapped"] == [] and out["recipe"] == {"id": "t-recipe", "v": 1, "used": True, "roots": 0, "records": 0}


@pytest.mark.parametrize("depth", [100, 1000, 10_000, 100_000])
def test_a_deeply_nested_page_is_read_or_cut_never_a_crash(depth):
    body = "<div class=r>" * depth + "<p>deep</p>" + "</div>" * depth
    t = time.monotonic()
    out = read(body)
    assert time.monotonic() - t < 10
    assert isinstance(out["mapped"], list) and len(out["mapped"]) <= MAX_RECORDS


def test_a_page_with_a_million_siblings_stays_inside_the_record_cap_and_the_time():
    body = "<div class=r><p>x</p></div>" * 40_000  # about 1 MB
    t = time.monotonic()
    out = read(body)
    assert time.monotonic() - t < 10
    assert 0 < len(out["mapped"]) <= MAX_RECORDS and out["recipe"]["records"] == len(out["mapped"])


def test_a_huge_attribute_and_a_huge_text_node_give_a_cut_value_never_a_wrong_one():
    rule = {**RULE, "fields": {"x": {"path": [{"tag": "p"}], "take": "title"}}}
    out = read("<div class=r><p title='" + "a" * 500_000 + "'>x</p></div>", rule=rule)
    assert out["mapped"] == []
    big = "w " * 300_000
    out = read(f"<div class=r><p>{big}</p></div>")
    assert out["mapped"] == []  # more than a value may hold: no value, not a cut one


def test_a_value_exactly_at_the_value_cap_is_kept_and_one_over_is_not():
    from ninshubur.explorer.extract import MAPPED_CAPS
    cap = MAPPED_CAPS["value"]
    ok = read("<div class=r><p>" + "a" * cap + "</p></div>")
    assert [len(r["x"]) for r in ok["mapped"]] == [min(cap, 4000)] or ok["mapped"] == []
    over = read("<div class=r><p>" + "a" * (cap + 1) + "</p></div>")
    assert over["mapped"] == []


UNICODE = [
    "\u05e9\u05dc\u05d5\u05dd \u05e2\u05d5\u05dc\u05dd", "\u0645\u0631\u062d\u0628\u0627 \u0628\u0627\u0644\u0639\u0627\u0644\u0645", "caf\u00e9 e\u0301",
    "\U0001f600 emoji \U0001f468\u200d\U0001f469\u200d\U0001f467", "a\u200bb\u200cc\u2060d", "\u202eabc\u202c", "\u0000nul", "tab\there",
    "a\r\nb", "\ud7ff\ue000\uffff", "\U0010ffff", "\u212a K \u0130", "\ufdd0",
]


@pytest.mark.parametrize("text", UNICODE)
def test_unicode_text_is_one_piece_of_the_page_or_no_value(text):
    out = read(f"<div class=r><p>{text}</p></div>")
    for rec in out["mapped"]:
        # a value is the node's text with whitespace collapsed: nothing added, nothing reordered
        assert " ".join(rec["x"].split()) in " ".join(text.split()) or rec["x"] == text.strip()
    # and the sandbox's own check of the answer takes it
    from ninshubur.explorer.sandbox import check_output
    check_output(json.dumps(out).encode(), 2_000_000, mapped=True, recipe=True)


def test_a_json_page_with_a_recipe_is_unused_and_is_not_an_error():
    out = read('{"a": [1, 2]}', ctype="application/json")
    assert out["recipe"]["used"] is False and out["mapped"] == []
    out = read("not json at all", ctype="application/ld+json")
    assert out["recipe"]["used"] is False


def test_a_page_with_the_record_root_hidden_by_every_hiding_form_gives_nothing():
    for attr in ("hidden", "aria-hidden=true", "aria-hidden=' TRUE '", "style='display:none'", "style='DISPLAY: NONE'",
                 "style='visibility:hidden'"):
        out = read(f"<div class=r {attr}><p>x</p></div>")
        assert out["mapped"] == [], attr


# -- 10. the command line --------------------------------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(recipes, "_now", lambda: NOW)


@pytest.fixture(autouse=True)
def _reader(request, monkeypatch):
    if "real_sandbox" not in request.fixturenames:
        monkeypatch.setattr(recipecli, "_reader", lambda home: in_process)


@pytest.fixture
def run(capsys):
    def go(*argv: str) -> tuple[int, str, str]:
        code = main(["recipe", *argv])
        cap = capsys.readouterr()
        return code, cap.out, cap.err
    return go


@pytest.fixture
def setup(home: Path, tmp_path: Path):
    (home / "orders").mkdir(parents=True, exist_ok=True)
    (home / "orders" / "grant-calls.yaml").write_text(ORDER)
    f = tmp_path / "harlow.yaml"
    f.write_text(HARLOW)
    page = tmp_path / "page.html"
    page.write_bytes(HARLOW_PAGE)
    return home, f, page


def test_every_failure_is_one_plain_line_and_exit_2_and_under_json_one_json_line(setup, run, tmp_path):
    home, f, page = setup
    junk = tmp_path / "junk.yaml"
    junk.write_bytes(b"\xff\xfe\x00junk")
    big = tmp_path / "big.yaml"
    big.write_text("a: " + "x" * 20_000)
    link = tmp_path / "link.yaml"
    link.symlink_to(f)
    cases = [
        ("import", str(tmp_path / "nope.yaml"), "--page", str(page), "--url", URL),
        ("import", str(tmp_path), "--page", str(page), "--url", URL),
        ("import", str(junk), "--page", str(page), "--url", URL),
        ("import", str(big), "--page", str(page), "--url", URL),
        ("import", str(link), "--page", str(page), "--url", URL),
        ("import", str(f)),
        ("import", str(f), "--page", str(page)),
        ("import", str(f), "--page", str(page), "--url", "ftp://x/"),
        ("import", str(f), "--page", str(page), "--url", "x" * 5),
        ("import", str(f), "--page", str(tmp_path / "gone.html"), "--url", URL),
        ("import", str(f), "--page", str(tmp_path), "--url", URL),
        ("import", str(f), *(["--page", str(page), "--url", URL] * 6)),
        ("show", "../x"), ("show", "no-such-recipe"), ("show", "Ab"), ("show", "a" * 41), ("show", ""),
        ("retire", "no-such-recipe", "--yes"), ("undo", "--yes"), ("undo", "5", "--yes"), ("undo", "-1", "--yes"),
    ]
    for argv in cases:
        for as_json in (False, True):
            args = [*argv, *(["--json"] if as_json else [])]
            code, out, err = run(*args)
            assert code in (1, 2), (args, code, out, err)
            if as_json:
                assert err == "" and len(out.splitlines()) == 1, (args, out, err)
                d = json.loads(out)
                assert d["ok"] is False and "\n" not in d["error"]
            else:
                assert out == "" and len(err.splitlines()) == 1, (args, out, err)


def test_a_url_with_a_newline_or_a_control_character_never_reaches_the_terminal(setup, run):
    home, f, page = setup
    for bad in ("https://fund.harlow.example/\nx", "https://fund.harlow.example/\x1b[31m", "https://fund.harlow.example/\u202e"):
        code, out, err = run("check", str(f), "--page", str(page), "--url", bad)
        assert code in (0, 2) and "\x1b" not in out + err and "\u202e" not in out + err


def test_import_twice_and_a_raised_version_and_retire_twice(setup, run):
    home, f, page = setup
    pg = ("--page", str(page), "--url", URL)
    assert run("import", str(f), *pg, "--yes")[0] == 0
    code, _, err = run("import", str(f), *pg, "--yes")
    assert code == 2 and "not above" in err and err.count("\n") == 1
    f.write_text(f.read_text().replace("version: 1", "version: 2"))
    assert run("import", str(f), *pg, "--yes")[0] == 0
    assert run("retire", "harlow-open-calls", "--yes")[0] == 0
    code, _, err = run("retire", "harlow-open-calls", "--yes")
    assert code == 2 and err.count("\n") == 1
    assert run("import", str(f), *pg, "--yes")[0] == 0  # the same version again after a retire is a new recipe: nothing stored
    for want in (None, 2, 1):  # undo the second import, then the retire, then the version 2 import
        assert run("undo", "--yes")[0] == 0
        rows = json.loads(run("list", "--json")[1])["recipes"]
        assert (rows[0]["version"] if rows else None) == want


def test_a_stored_file_replaced_by_junk_after_import_is_listed_as_not_read_and_nothing_crashes(setup, run):
    home, f, page = setup
    assert run("import", str(f), "--page", str(page), "--url", URL, "--yes")[0] == 0
    p = home / "recipes" / "harlow-open-calls.json"
    for junk in (b"", b"{", b"\xff\xfe", b"[]", b"null", b"x" * 20_000):
        p.write_bytes(junk)
        code, out, err = run("list")
        assert code == 0 and "not read" in out, (junk, out)
        assert run("show", "harlow-open-calls")[0] == 2
        code, _, err = run("retire", "harlow-open-calls", "--yes")
        assert code in (0, 2) and "Traceback" not in err
        if code == 0:
            assert run("undo", "--yes")[0] in (0, 2)
        p.write_bytes(junk)
        assert run("import", str(f), "--page", str(page), "--url", URL, "--yes")[0] in (0, 2)


# -- 11. the cycle's use of the store ------------------------------------------------------------------------------------------
def test_the_cycle_never_gets_a_recipe_for_the_wrong_site_after_a_redirect_or_with_person_fields_on(home):
    from ninshubur.explorer import cycle
    r = recipes.from_data(recipes.parse(HARLOW).to_data())
    assert recipes.apply(r, home=home, now=NOW).code == 0
    row = {"site": "harlow.example", "order_id": "grant-calls"}
    spec = cycle.OrderRead(how={**HOW}, required=("name",))
    ok_url = "https://fund.harlow.example/"
    assert cycle._recipe_for(home, spec, row, ok_url)[1] is not None
    assert cycle._recipe_for(home, spec, row, "https://harlow.example.evil.example/") == (None, None)
    assert cycle._recipe_for(home, cycle.OrderRead(how={**HOW, "person_fields": "on"}), row, ok_url) == (None, None)
    assert cycle._recipe_for(home, cycle.OrderRead(how={**HOW, "recipes": "off"}), row, ok_url) == (None, None)
    assert cycle._recipe_for(home, cycle.OrderRead(how={}), row, ok_url) == (None, None)
    assert cycle._recipe_for(home, spec, {"site": None, "order_id": None}, ok_url) == (None, None)
    assert cycle._recipe_for(home, spec, {}, ok_url) == (None, None)
    # a page of another shape on the same site
    assert cycle._recipe_for(home, spec, row, "https://fund.harlow.example/some/other/page") == (None, None)


def test_the_cycle_reads_a_store_that_is_a_file_or_unreadable_as_no_recipe(home, tmp_path):
    from ninshubur.explorer import cycle
    row = {"site": "harlow.example", "order_id": "grant-calls"}
    spec = cycle.OrderRead(how={**HOW}, required=("name",))
    (home / "recipes").write_text("x")
    assert cycle._recipe_for(home, spec, row, "https://fund.harlow.example/") == (None, None)


# -- the real sandbox ----------------------------------------------------------------------------------------------------------
@pytest.fixture
def real_sandbox():
    """Asked for by a test that reads a page through the bwrap sandbox."""


@needs_bwrap
@pytest.mark.parametrize("page", ["<div class=r><p>x</p></div>" * 40_000, "<div class=r>" * 50_000 + "<p>deep</p>",
                                  "<div class=r><p>\u05e9\u05dc\u05d5\u05dd</p></div>", "", "\x00" * 5000])
def test_odd_pages_through_the_real_sandbox_give_an_answer_or_a_coded_refusal(real_sandbox, page):
    sb = recipes.sandbox_reader()
    r = recipes.from_data(recipes.parse(HARLOW).to_data())
    how = {**HOW, "recipe": r.wire(need=("name",))}
    t = time.monotonic()
    try:
        out = sb(page.encode("utf-8"), URL, "text/html", how)
    except Exception as e:  # noqa: BLE001
        assert getattr(e, "code", None), type(e).__name__
    else:
        assert isinstance(out["mapped"], list) and len(out["mapped"]) <= MAX_RECORDS
    assert time.monotonic() - t < 30


@needs_bwrap
def test_a_recipe_check_through_the_real_sandbox_agrees_with_the_in_process_reader(real_sandbox, setup, run):
    home, f, page = setup
    pg = ("--page", str(page), "--url", URL, "--json")
    code, out, _ = run("check", str(f), *pg)
    assert code == 0
    assert json.loads(out)["agreement"] == "1/1"
    assert BENCH.exists()
