"""The blind-check sheet: blind (no API value in the page), repeatable order, strict CSV reading, fair comparison."""
from __future__ import annotations

import csv
import hashlib
import json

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
