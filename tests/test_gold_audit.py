# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The blind-check sheet: blind (no API value in the page), repeatable order, strict CSV reading, fair comparison."""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ninshubur.gold import audit as A

FIELDS = {
    "alpha": (A.Field("status", "Status", "shown near the top", "choice", ("Open", "Closed")),
              A.Field("start", "Start date", kind="date"),
              A.Field("count", "Count", kind="number")),
    "beta": (A.Field("place", "Place"),),
}


def recs():
    return [
        A.Record("alpha", "a1", "https://example.org/a1", "2026-12-07T13:00:00Z",
                 {"status": "Recruiting-SECRET-1", "start": "2024-12-03", "count": "1,250"}),
        A.Record("alpha", "a2", "https://example.org/a2", "2026-12-07T13:00:00Z",
                 {"status": "Closed-SECRET-2", "start": "2023-01", "count": ""}),
        A.Record("beta", "b1", "https://example.org/b1", "2026-12-07T13:00:00Z", {"place": "Lyon-SECRET-3"}),
    ]


def test_sheet_never_contains_an_api_value():
    page = A.render_sheet(recs(), FIELDS, seed=7)
    for r in recs():
        for v in r.api.values():
            if v:
                assert v not in page
    assert "SECRET" not in page
    assert "https://example.org/a1" in page and "Start date" in page


def test_sheet_escapes_script_breakouts_in_data():
    r = [A.Record("beta", "</script><script>alert(1)</script>", "https://example.org/x", "t", {"place": ""})]
    page = A.render_sheet(r, FIELDS, seed=1)
    assert "</script><script>alert(1)" not in page
    blob = page.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(blob)["rows"][0]["id"] == "</script><script>alert(1)</script>"


def test_order_and_sheet_id_are_repeatable_and_seeded():
    a, b = A.ordered(recs(), 3), A.ordered(list(reversed(recs())), 3)
    assert [r.key for r in a] == [r.key for r in b]
    assert A.sheet_id(recs(), 3) == A.sheet_id(list(reversed(recs())), 3)
    assert A.sheet_id(recs(), 3) != A.sheet_id(recs(), 4)


def test_sheet_groups_records_by_source_in_declared_order_and_keeps_the_sheet_id():
    many = [A.Record(s, f"{s}{i}", f"https://example.org/{s}{i}", "t", {}) for i in range(6) for s in ("beta", "alpha")]
    fields = {"beta": FIELDS["beta"], "alpha": FIELDS["alpha"]}         # declared order: beta first
    page = A.render_sheet(many, fields, seed=5)
    data = json.loads(page.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert [r["source"] for r in data["rows"]] == ["beta"] * 6 + ["alpha"] * 6
    assert [r["n"] for r in data["rows"]] == list(range(1, 13))
    seeded = [r.id for r in A._seeded(many, 5)]                          # within a source: the seeded order
    assert [r["id"] for r in data["rows"] if r["source"] == "alpha"] == [i for i in seeded if i.startswith("alpha")]
    # the id names the sample and seed, not the layout, so answers saved under it survive a re-made sheet
    h = hashlib.sha256(b"5\n")
    for r in sorted(many, key=lambda r: hashlib.sha256(f"5:{r.key}".encode()).hexdigest()):
        h.update(f"{r.key}\n".encode())
    assert data["sheet"] == A.sheet_id(many, 5) == h.hexdigest()[:12]


def test_unknown_source_is_refused_with_the_fix():
    r = [A.Record("gamma", "g1", "https://example.org/g", "t", {})]
    with pytest.raises(ValueError, match="gold/fields.py"):
        A.render_sheet(r, FIELDS, seed=1)


def test_sample_round_trip_and_checks(tmp_path):
    p = tmp_path / "s.jsonl"
    A.write_sample(p, recs())
    back = A.read_sample(p)
    assert [(r.key, r.api) for r in back] == [(r.key, r.api) for r in recs()]
    p.write_text(p.read_text() + p.read_text().splitlines()[0] + "\n")
    with pytest.raises(ValueError, match="appears twice"):
        A.read_sample(p)
    p.write_text(json.dumps({"v": 1, "source": "a", "id": "1", "url": "http://x", "frozen_at": "t", "api": {}}) + "\n")
    with pytest.raises(ValueError, match="https"):
        A.read_sample(p)


@pytest.mark.parametrize("kind,a,b", [
    ("date", "3 December 2024", "2024-12-03"),
    ("date", "Tue, 3 Dec 2024", "2024-12-03T10:00:00Z"),
    ("date", "December 3, 2024", "2024-12-03"),
    ("date", "03.12.2024", "2024-12-03"),
    ("date", "January 2023", "2023-01"),
    ("number", "1 250", "1,250"),
    ("text", "  “Lyon”. ", "lyon"),
    ("choice", "RECRUITING", "Recruiting"),
    ("list", "Seattle, WA; San Francisco, CA", "San Francisco, CA | Seattle, WA"),
    ("list", "London and Paris", "Paris / London"),
])
def test_normalise_evens_out_spelling(kind, a, b):
    assert A.normalise(kind, a) == A.normalise(kind, b)


def test_normalise_keeps_real_differences():
    assert A.normalise("date", "2024-12-03") != A.normalise("date", "2024-12-04")
    assert A.normalise("date", "2024-12") != A.normalise("date", "2024-12-03")
    assert A.normalise("text", "Lyon") != A.normalise("text", "Lille")
    assert A.normalise("list", "London | Paris") != A.normalise("list", "London")


@pytest.mark.parametrize("a,b", [
    ("1.5", "15"),                  # a decimal point is not a separator
    ("1,5", "15"),                  # a comma that is not between groups of three digits is not a thousands separator
    ("03000000", "3000000"),        # the leading zero of a code is part of it
    ("1.250", "1250"),
    ("12", "12 versions"),
    ("n/a", ""),                    # words are not nothing
    ("none", ""),
    ("1,25", "125"),
])
def test_numbers_are_compared_as_written(a, b):
    assert A.normalise("number", a) != A.normalise("number", b)


@pytest.mark.parametrize("a,b", [
    ("1,250", "1250"), ("1 250", "1,250"), ("1 250", "1250"), ("  12  ", "12"), ("12,345,678", "12 345 678"),
    ("1,250.5", "1250.5"),
])
def test_a_thousands_separator_is_not_a_difference(a, b):
    assert A.normalise("number", a) == A.normalise("number", b)


@pytest.mark.parametrize("a,b", [
    ("2024", "2024-12-03"),                         # a year is not a day
    ("2024-12-03 and 2025-01-01", "2024-12-03"),
    ("2024-12-03 (revised)", "2024-12-03"),
    ("2024-12-03abc", "2024-12-03"),
    ("2024-12-03T10:00:00Z and more", "2024-12-03"),
])
def test_a_date_is_compared_whole_not_by_its_first_ten_characters(a, b):
    assert A.normalise("date", a) != A.normalise("date", b)


def test_a_whole_timestamp_is_still_its_date():
    for stamp in ("2024-12-03T10:00:00Z", "2024-12-03 10:00", "2024-12-03T10:00:00.250+01:00", "2024-12-03T10:00:00+0100"):
        assert A.normalise("date", stamp) == "2024-12-03", stamp


def test_a_typed_n_a_is_not_an_empty_api_value_but_the_sheets_own_mark_is(tmp_path):
    rs = [A.Record("alpha", "a1", "https://e.org/1", "t", {"count": "", "status": ""})]
    sid = A.sheet_id(rs, 1)
    p = tmp_path / "a.csv"
    _csv(p, sid, [(1, "alpha", "a1", "count", "n/a", "", "x"), (1, "alpha", "a1", "status", "n/a", "", "x")])
    s = A.score(rs, FIELDS, A.read_answers(p, sid))
    by = {(r["source"], r["field"]): r for r in s["fields"]}
    assert by["alpha", "count"]["agree"] == 0 and by["alpha", "status"]["agree"] == 0
    assert {d["field"] for d in s["disagreements"]} == {"count", "status"}
    _csv(p, sid, [(1, "alpha", "a1", "count", "", "not_shown", "x"), (1, "alpha", "a1", "status", "", "not_shown", "x")])
    s2 = A.score(rs, FIELDS, A.read_answers(p, sid))
    assert s2["disagreements"] == [] and {r["field"]: r["agree"] for r in s2["fields"] if r["source"] == "alpha"}["count"] == 1


def test_a_list_value_in_a_sample_is_kept_as_its_items_in_order(tmp_path):
    p = tmp_path / "sample.jsonl"
    p.write_text(json.dumps({"v": 1, "source": "beta", "id": "b1", "url": "https://e.org/1", "frozen_at": "t",
                             "api": {"place": ["Seattle, WA", None, "Remote"], "n": 3}}) + "\n")
    (r,) = A.read_sample(p)
    assert r.api == {"place": ("Seattle, WA", "", "Remote"), "n": "3"}
    A.write_sample(p, [r])
    assert json.loads(p.read_text())["api"]["place"] == ["Seattle, WA", "", "Remote"]      # written back as a list
    assert A.read_sample(p)[0].api == r.api


def test_a_list_value_compares_item_by_item_with_the_order_kept():
    api = ("Seattle, WA", "Remote")
    assert A.agrees("list", "Seattle, WA | Remote", api)
    assert A.agrees("list", "Seattle, WA; Remote", api) and A.agrees("list", "seattle, wa and remote", api)
    assert not A.agrees("list", "Remote | Seattle, WA", api)             # the API's order is part of the value
    assert not A.agrees("list", "Seattle, WA", api) and not A.agrees("list", "Seattle, WA | Remote | Paris", api)
    assert not A.agrees("list", "['Seattle, WA', 'Remote']", api)
    assert A.agrees("text", "Remote", ("Remote",)) and not A.agrees("text", "Remote", ("Remote", "Paris"))
    assert A.agrees("list", "", ()) and A.agrees("list", "", ("",))
    assert A.agrees("list", "AC/DC | Remote", ("AC/DC", "Remote"))          # an item with a separator in it splits the same way
    assert A.agrees("list", "London | Paris", "Paris; London")               # a text value keeps the old rule: order does not matter


def test_a_sample_with_a_list_value_scores_and_lists_the_disagreement_readably():
    rs = [A.Record("beta", "b1", "https://e.org/1", "t", {"place": ("Seattle, WA", "Remote")}),
          A.Record("beta", "b2", "https://e.org/2", "t", {"place": ("Lyon", "Lille")})]
    sid = A.sheet_id(rs, 1)
    answers = {("beta", "b1", "place"): A.Answer("Seattle, WA | Remote", ""), ("beta", "b2", "place"): A.Answer("Lille | Lyon", "")}
    s = A.score(rs, FIELDS, answers)
    row = next(r for r in s["fields"] if r["field"] == "place")
    assert row["n"] == 2 and row["agree"] == 1 and row["api_empty"] == 0
    assert s["disagreements"][0]["api"] == "Lyon | Lille" and sid


def _csv(path, sheet, rows):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(A.CSV_HEADER)
        for r in rows:
            w.writerow([sheet, *r])


def test_score_counts_agreement_not_shown_and_disagreements(tmp_path):
    rs = [A.Record("alpha", "a1", "https://e.org/1", "t", {"status": "Recruiting", "start": "2024-12-03", "count": "1,250"}),
          A.Record("alpha", "a2", "https://e.org/2", "t", {"status": "Closed", "start": "2023-01", "count": ""}),
          A.Record("beta", "b1", "https://e.org/3", "t", {"place": "Lyon"})]
    sid = A.sheet_id(rs, 1)
    p = tmp_path / "a.csv"
    _csv(p, sid, [
        (1, "alpha", "a1", "status", "recruiting", "", "x"),
        (1, "alpha", "a1", "start", "3 Dec 2024", "", "x"),
        (1, "alpha", "a1", "count", "1250", "", "x"),
        (2, "alpha", "a2", "status", "Active", "", "x"),
        (2, "alpha", "a2", "count", "", "not_shown", "x"),
        (2, "alpha", "a2", "start", "", "not_shown", "x"),
    ])
    s = A.score(rs, FIELDS, A.read_answers(p, sid))
    by = {(r["source"], r["field"]): r for r in s["fields"]}
    assert by["alpha", "status"]["n"] == 2 and by["alpha", "status"]["agree"] == 1
    assert by["alpha", "start"]["agree"] == 1 and by["alpha", "count"]["not_shown"] == 1
    assert by["alpha", "count"]["n"] == 2 and by["alpha", "count"]["agree"] == 2   # a2: not on the page, API empty: agree
    assert by["beta", "place"]["n"] == 0 and "ci" not in by["beta", "place"]
    lo, hi = by["alpha", "status"]["ci"]
    assert 0 < lo < 0.5 < hi < 1
    assert s["answered_records"] == 2
    assert s["disagreements"] == [
        {"source": "alpha", "id": "a2", "url": "https://e.org/2", "field": "status", "page": "Active", "api": "Closed"},
        {"source": "alpha", "id": "a2", "url": "https://e.org/2", "field": "start", "page": "(not on the page)", "api": "2023-01"}]
    assert "2 disagreements" in A.format_score(s)


def test_answers_from_another_sheet_or_a_bad_header_are_refused(tmp_path):
    p = tmp_path / "a.csv"
    _csv(p, "other", [(1, "alpha", "a1", "status", "x", "", "t")])
    with pytest.raises(ValueError, match="expected 'mine'"):
        A.read_answers(p, "mine")
    p.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="export it again"):
        A.read_answers(p, "mine")


in_node = pytest.mark.skipif(shutil.which("node") is None, reason="runs the page's script in Node")


def _in_tabs(tmp_path, *mode: str) -> dict:
    fields = {"alpha": (A.Field("status", "Status"),)}
    some = [A.Record("alpha", f"a{i}", f"https://alpha.example/a{i}", "2026-12-07T13:00:00Z", {"status": "x"}) for i in range(3)]
    page = tmp_path / "sheet.html"
    page.write_text(A.render_sheet(some, fields, seed=1), encoding="utf-8")
    script = Path(__file__).with_name("blind_check_tabs.js")
    run = subprocess.run(["node", str(script), str(page), *mode], capture_output=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr[-800:]
    return json.loads(run.stdout)


@in_node
@pytest.mark.parametrize("events", [True, False], ids=["told of each save", "not told"])
def test_two_tabs_of_one_sheet_keep_each_others_answers(tmp_path, events):
    got = _in_tabs(tmp_path, *(["events"] if events else []))
    assert got["saved"] == ["first", "second", "third"] and got["shown"] == "first"
    assert got["last"] == ["changed", "second", "third"]
    assert got["exported"] == ["changed", "latest", "second"] and got["line"]
    assert got["live"] is events and got["count"] == "3 of 3 done"


@in_node
@pytest.mark.parametrize("fault", ["full", "blocked"])
def test_an_answer_the_browser_cannot_save_stays_in_the_page_and_is_exported(tmp_path, fault):
    got = _in_tabs(tmp_path, fault)
    assert got["shown"] == "corrected" and got["exported"] == got["again"] == ["corrected", "second"]
    assert got["count"] == "2 of 3 done" and got["late"]
    assert got["told"] == 1 and "export the CSV" in got["line"]
    assert got["saved"] == ["corrected", "second"] and got["after"].startswith("Saved in this browser · last export")


@in_node
@pytest.mark.parametrize("events", [True, False], ids=["told of each save", "not told"])
@pytest.mark.parametrize("fault", ["full", "blocked"])
def test_the_answer_given_last_wins_when_one_tab_could_not_save(tmp_path, fault, events):
    got = _in_tabs(tmp_path, fault, *(["events"] if events else []))
    assert got["savedLast"] == ["saved"] * 3         # exported by the first tab, by the second, and in the storage
    assert got["unsavedLast"] == ["unsaved"] * 3


def test_answers_whose_id_is_not_in_the_sample_are_counted_and_named(tmp_path):
    rs = [A.Record("alpha", i, f"https://e.example/{i}", "t", {"status": "open"}) for i in ("2412.01230", "2412.5")]
    p = tmp_path / "a.csv"
    _csv(p, sid := A.sheet_id(rs, 1), [(1, "alpha", "2412.0123", "status", "open", "", "x"), (1, "alpha", "2412.0123", "start", "", "not_shown", "x"),
                                       (2, "alpha", "2412.5", "status", "open", "", "x"), (3, "alpha", "gone", "status", "", "", "x")])
    s = A.score(rs, FIELDS, A.read_answers(p, sid))
    assert s["answered_records"] == 1 and s["unknown_ids"] == ["alpha:2412.0123"]      # an empty cell is no answer
    assert "1 id in the answers is not in the sample, so its answers are not counted: alpha:2412.0123" in A.format_score(s)
    assert "not in the sample" not in A.format_score({**s, "unknown_ids": []})
