# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Parity of ``gold build`` and ``forget`` (row G64): what ``forget`` would delete, the build never saves, writes or asks for.

Built from the round-2 review of 11 Dec 2026 (its five probes, turned around so each asserts the right behaviour) and its
findings F1 to F10. Made-up names only; a public body's name uses only the generic words such a name has."""
from __future__ import annotations

import json
import os

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import pages
from tests.conftest import NOW, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import HTML, ROBOTS_OK, app_and_fetcher, build, page_sources, recs, routes_ok
from tests.test_gold_fixes import BOARD_URL, COMPANY, board_record
from tests.test_gold_pages import POSIX, pair_lines, sample_file, seed
from tests.test_gold_races import fake_fetcher  # noqa: F401 — the fixture: `gold build` through the real command

TED_URL = "https://ted.europa.eu/en/notice/100-2026/html"
FIVE = "Maria de los Angeles Quillfeather"

# F1: the name shapes the review found the build missed while forget deleted the page. "Q&F" and "QW&F" have the shape of
# a three-letter and a four-letter name joined by "&"; the buyers are made up from a public body's generic words.
SHAPES = [
    pytest.param("person", FIVE, f"<p>Contact person: {FIVE}</p>", id="five-word-person"),
    pytest.param("company", "Consejeria de Hacienda y Funcion Publica de Quillfeather",
                 "<p>Buyer: Consejeria de Hacienda y Funcion Publica de Quillfeather</p>", id="long-buyer-name"),
    pytest.param("company", "Ayuntamiento de Villa Quillfeather de Abajo",
                 "<td>Ayuntamiento de Villa Quillfeather de Abajo</td>", id="six-word-buyer"),
    pytest.param("company", "Q&F", "<p>Jobs at Q&amp;F</p>", id="three-letter-ampersand"),
    pytest.param("company", "QW&F", "<h1>QW&amp;F careers</h1>", id="four-letter-ampersand"),
]


def _forget(home, etype, name, *, with_gold=True):
    conn = connect(home)
    try:
        return erase.forget(conn, erase.find(conn, etype, name, home=home if with_gold else None), NOW,
                            home=home if with_gold else None)
    finally:
        conn.close()


def _board_routes(status=404, body="gone"):
    return routes_ok({("jobs.ashbyhq.com", "/robots.txt"): ROBOTS_OK,
                      ("jobs.ashbyhq.com", "/quillfeather-works/0a1b2c3d-0000-4000-8000-000000000001"):
                          {"status": status, "body": body, **HTML}})


def _lines(out):
    return pair_lines(out) if (out / "pairs.jsonl").exists() else {}


def _refuse_fetches(f):
    """Make the Fetcher fail the test the moment anything asks it for a page."""
    called = []

    async def refuse(plan, *a, **kw):
        called.append(plan.url)
        pytest.fail(f"the build asked for {plan.url}")

    f.fetch = refuse
    return called


# ------------------------------------------------------------------------------------------ F1: one matcher, any length

@pytest.mark.parametrize(("etype", "name", "html"), SHAPES)
def test_gold_the_build_withholds_a_page_showing_a_forgotten_name_of_any_length_or_shape(home, tmp_path, etype, name, html):
    page = f"<html><body>{html}</body></html>"
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok({("ted.europa.eu", "/en/notice/100-2026/html"): {"body": page, **HTML}}))
    _forget(home, etype, name, with_gold=False)
    rec = A.Record("ted", "100-2026", TED_URL, "t", {"buyer_country": "Spain"})
    build(f, [rec], out)
    line = pair_lines(out)["100-2026"]
    assert line["sha256"] is None and line["removed"] == "forget" and line["error"].startswith("withheld")
    assert pages.page_files(out) == []


@pytest.mark.parametrize(("etype", "name", "html"), SHAPES)
def test_gold_forget_deletes_a_saved_page_showing_a_name_of_any_length_or_shape(home, etype, name, html):
    out = seed(home, {"2001.00001": f"<html><body>{html}</body></html>", "2001.00002": "<html><p>nobody</p></html>"})
    write_config(home, sources={})
    assert main(["forget", etype, name, "--yes"]) == 0
    left = pages.page_files(out)
    assert len(left) == 1 and b"nobody" in left[0].read_bytes()
    assert pair_lines(out)["2001.00001"]["removed"] == "forget"


def test_gold_r2_probe_5_a_page_showing_a_forgotten_five_word_name_is_not_saved(home, tmp_path):
    """Probe 5 of the review, turned around."""
    page = f"<html><p>Contact person: {FIVE}</p></html>"
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok({("ted.europa.eu", "/en/notice/100-2026/html"): {"body": page, **HTML}}))
    conn = connect(home)
    erase.forget(conn, erase.find(conn, "person", FIVE), NOW)
    conn.close()
    build(f, [A.Record("ted", "100-2026", TED_URL, "t", {"buyer_country": "Spain"})], out)
    line = pair_lines(out)["100-2026"]
    assert line["sha256"] is None and line["removed"] == "forget"


def test_gold_a_name_that_differs_in_one_word_does_not_hold_a_page_back(home, tmp_path):
    page = "<html><p>Contact person: Maria de los Angeles Brightwater</p></html>"
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok({("ted.europa.eu", "/en/notice/100-2026/html"): {"body": page, **HTML}}))
    _forget(home, "person", FIVE, with_gold=False)
    build(f, [A.Record("ted", "100-2026", TED_URL, "t", {"buyer_country": "Spain"})], out)
    assert pair_lines(out)["100-2026"]["sha256"]


def test_gold_a_name_listed_before_the_text_marks_is_still_found_and_any_length_once_forgotten_again(home):
    """A list written by an older version holds name marks only: those names are looked for as before (1 to 4 words), and
    forgetting the name again makes it found at any length and ends the older check."""
    conn = connect(home)
    try:
        fg = erase.Forgotten(conn)
        with conn:
            fg.add("person", fg.marks("person", ["Jane Quillfeather", FIVE]), NOW - 86400)
        two, five = b"<html><p>Jane Quillfeather</p></html>", f"<html><p>{FIVE}</p></html>".encode()
        assert fg._legacy() and pages.shows_forgotten_name(fg, two) and not pages.shows_forgotten_name(fg, five)
        for name in (FIVE, "Jane Quillfeather"):
            erase.forget(conn, erase.find(conn, "person", name), NOW)
        assert not fg._legacy()
        assert pages.shows_forgotten_name(fg, two) and pages.shows_forgotten_name(fg, five)
    finally:
        conn.close()


def test_gold_a_lifted_name_no_longer_holds_a_page_back(home):
    conn = connect(home)
    try:
        erase.forget(conn, erase.find(conn, "person", FIVE), NOW)
        fg, page = erase.Forgotten(conn), f"<html><p>{FIVE}</p></html>".encode()
        assert pages.shows_forgotten_name(fg, page)
        assert erase.lift(conn, "person", FIVE) == 1
        assert not pages.shows_forgotten_name(fg, page)
    finally:
        conn.close()


def test_gold_the_text_marks_stay_out_of_the_forgotten_counts(home):
    conn = connect(home)
    try:
        erase.forget(conn, erase.find(conn, "person", FIVE), NOW)
        assert erase.Forgotten(conn).counts() == {"person": 1}
    finally:
        conn.close()


# ------------------------------------------------------------------------- F2: the record is checked before any request

@pytest.mark.parametrize(("status", "body"), [(404, "gone"), (200, "<html><h1>Senior engineer</h1></html>")],
                         ids=["failed-fetch", "page-without-the-name"])
def test_gold_a_build_after_forget_asks_nothing_for_a_record_whose_address_names_the_forgotten_company(
        home, tmp_path, status, body):
    """Probes 1 and 2 of the review, turned around: no request, no fetch log line, no pair line, no page."""
    f, out, seen = app_and_fetcher(home, tmp_path, _board_routes(status, body))
    _forget(home, "company", COMPANY)
    called = _refuse_fetches(f)
    s = build(f, [board_record()], out)
    assert called == [] and seen.calls == []
    assert board_record().id not in _lines(out) and pages.page_files(out) == []
    log = home / "logs" / "fetch.jsonl"
    assert not log.exists() or "quillfeather" not in log.read_text().lower()
    assert s["not_asked_forgotten"] == 1
    assert "1 record(s) not asked for: their address or values name someone on the forgotten list" in B.format_summary(s)
    again = _forget(home, "company", COMPANY)       # a second forget finds nothing the build brought back
    assert again["gold_pages"] == 0 and again["gold_pairs"] == 0


def test_gold_a_build_asks_nothing_for_a_record_whose_values_name_a_forgotten_buyer(home, tmp_path):
    buyer = "Ayuntamiento de Villa Quillfeather de Abajo"
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    _forget(home, "company", buyer)
    called = _refuse_fetches(f)
    rec = A.Record("ted", "100-2026", TED_URL, "t", {"buyer_country": "Spain", "buyer_name": buyer})
    s = build(f, [rec], out)
    assert called == [] and seen.calls == [] and "100-2026" not in _lines(out) and s["not_asked_forgotten"] == 1


def test_gold_a_record_of_someone_else_is_still_asked_for(home, tmp_path):
    other = A.Record("ashby", "0a1b2c3d-0000-4000-8000-000000000002",
                     "https://jobs.ashbyhq.com/quillfeatherworkshop/0a1b2c3d-0000-4000-8000-000000000002", "t", {})
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok({
        ("jobs.ashbyhq.com", "/robots.txt"): ROBOTS_OK,
        ("jobs.ashbyhq.com", "/quillfeatherworkshop/0a1b2c3d-0000-4000-8000-000000000002"): {"body": "<html>x</html>", **HTML}}))
    _forget(home, "company", COMPANY)
    s = build(f, [other], out)
    assert pair_lines(out)[other.id]["sha256"] and s.get("not_asked_forgotten", 0) == 0


def test_gold_a_build_asks_nothing_for_an_address_that_writes_the_forgotten_name_as_one_word(home, tmp_path):
    joined = A.Record("ashby", "0a1b2c3d-0000-4000-8000-000000000004",
                      "https://jobs.ashbyhq.com/QuillfeatherWorks/0a1b2c3d-0000-4000-8000-000000000004", "t", {})
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    _forget(home, "company", COMPANY)
    called = _refuse_fetches(f)
    s = build(f, [joined], out)
    assert called == [] and seen.calls == [] and joined.id not in _lines(out) and s["not_asked_forgotten"] == 1


def test_gold_a_line_already_on_disk_for_a_named_record_loses_its_address_and_is_not_asked_for(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, _board_routes(404))
    pages.make_private_dirs(home, out)
    pages.write_pairs(out / "pairs.jsonl", [B._pair(board_record(), status=404, error="http 404")])
    _forget(home, "company", COMPANY, with_gold=False)     # forgotten without reaching gold/: the line still has the address
    called = _refuse_fetches(f)
    build(f, [board_record()], out)
    line = pair_lines(out)[board_record().id]
    assert called == [] and line["removed"] == "forget" and line["url"] is None and line["api"] == {}
    assert BOARD_URL not in (out / "pairs.jsonl").read_text()


def test_gold_a_record_named_by_a_forget_outside_gold_while_its_page_is_asked_for_is_not_saved(home, tmp_path):
    """The record is checked again under the gold lock: a forget that did not reach gold/ (no lock, no mark on disk) is seen."""
    f, out, _ = app_and_fetcher(home, tmp_path, _board_routes(200, "<html><h1>Senior engineer</h1></html>"))
    real = f.fetch

    async def forget_then_fetch(*a, **kw):
        _forget(home, "company", COMPANY, with_gold=False)
        return await real(*a, **kw)

    f.fetch = forget_then_fetch
    build(f, [board_record()], out)
    line = pair_lines(out)[board_record().id]
    assert line["removed"] == "forget" and line["url"] is None and line["sha256"] is None
    assert pages.page_files(out) == [] and BOARD_URL not in (out / "pairs.jsonl").read_text()


def test_gold_a_record_whose_check_fails_is_not_asked_for_and_the_summary_says_why(home, tmp_path, monkeypatch):
    f, out, seen = app_and_fetcher(home, tmp_path, _board_routes(404))
    _forget(home, "company", "Someone Else Entirely")

    def broken(fg, r):
        raise RuntimeError("the list could not be read")
    monkeypatch.setattr(B, "names_forgotten", broken)
    called = _refuse_fetches(f)
    s = build(f, [board_record()], out)
    assert called == [] and seen.calls == [] and s["not_asked_unchecked"] == 1 and "not_asked_forgotten" not in s
    assert "1 record(s) not asked for: the forgotten-name check of their address and values could not be made" in B.format_summary(s)


def test_gold_a_company_forgotten_while_its_page_is_asked_for_leaves_no_address_and_no_page(home, tmp_path):
    """The check is made again under the gold lock: a forget between the first check and the save is seen."""
    f, out, _ = app_and_fetcher(home, tmp_path, _board_routes(200, "<html><h1>Senior engineer</h1></html>"))
    real = f.fetch

    async def forget_then_fetch(*a, **kw):
        _forget(home, "company", COMPANY)
        return await real(*a, **kw)

    f.fetch = forget_then_fetch
    build(f, [board_record()], out)
    line = _lines(out).get(board_record().id)
    assert line is None or (line["url"] is None and line["sha256"] is None and line["removed"] == "forget")
    assert pages.page_files(out) == [] and BOARD_URL not in (out / "pairs.jsonl").read_text()


# --------------------------------------------------------------------------------- F3: a pairs file it can't fully read

def test_gold_forget_marks_the_lines_it_can_read_leaves_bad_ones_and_says_not_checked(home, capsys):
    """Probe 3 of the review, turned around."""
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    good = json.dumps(B._pair(board_record(), status=404, error="http 404", fetched_at=pages.iso(NOW)), sort_keys=True)
    later = '{"v": 2, "source": "ashby", "id": "later"}'
    torn = '{"v": 1, "source": "ash'
    f = out / "pairs.jsonl"
    f.write_text("\n".join([good, later, torn]) + "\n")
    write_config(home, sources={})
    code = main(["forget", "company", COMPANY, "--yes"])
    err = capsys.readouterr().err
    assert code == 1 and "NOT CHECKED" in err and str(f) in err and "lines 2, 3" in err
    text = f.read_text().splitlines()
    assert text[1:] == [later, torn]
    assert json.loads(text[0])["removed"] == "forget" and BOARD_URL not in f.read_text()


def test_gold_the_sweep_marks_the_lines_it_can_read_and_leaves_a_bad_line_as_it_was(home):
    out = seed(home, {"2001.00001": "<html>old</html>"}, age_days=400)
    torn = '{"v": 1, "source": "ar'
    with (out / "pairs.jsonl").open("a") as fh:
        fh.write(torn + "\n")
    assert pages.sweep(home, 90, NOW) == 1
    text = (out / "pairs.jsonl").read_text().splitlines()
    assert text[-1] == torn and json.loads(text[0])["removed"] == "retention" and pages.page_files(out) == []


@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="needs a file this user can't read")
def test_gold_forget_says_not_checked_for_a_pairs_file_it_cannot_read_at_all(home, capsys):
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    f = out / "pairs.jsonl"
    pages.write_pairs(f, [B._pair(board_record(), status=404, error="http 404")])
    write_config(home, sources={})
    f.chmod(0)
    try:
        code = main(["forget", "company", COMPANY, "--yes"])
    finally:
        f.chmod(0o600)
    err = capsys.readouterr().err
    assert code == 1 and "NOT CHECKED" in err and str(f) in err
    assert BOARD_URL in f.read_text()           # left as it was, and said so


# -------------------------------------------------------------------------------- F5: the sample WARNING reads addresses

def test_gold_a_sample_naming_the_company_only_by_its_address_gets_the_warning(home, capsys):
    """Probe 4 of the review, turned around."""
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    r = board_record()
    A.write_sample(out / "sample.jsonl", [r])
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=404, error="http 404", fetched_at=pages.iso(NOW))])
    write_config(home, sources={})
    main(["forget", "company", COMPANY, "--yes"])
    said = capsys.readouterr().out
    assert f"WARNING: the gold sample {out / 'sample.jsonl'} shows the name" in said
    assert pair_lines(out)[r.id]["removed"] == "forget"
    assert BOARD_URL in (out / "sample.jsonl").read_text()        # listed, never edited


# ------------------------------------------------------------------------------------ F6: a name typed with a legal form

def test_gold_forget_of_a_company_typed_with_its_legal_form_reaches_its_address_and_its_name_without_it(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    arx = recs()[0]
    sha = pages.store(out, b"<html><h1>Quillfeather Works</h1></html>")
    pages.write_pairs(out / "pairs.jsonl", [B._pair(arx, status=200, sha256=sha, fetched_at=pages.iso(NOW)),
                                            B._pair(board_record(), status=404, error="http 404")])
    write_config(home, sources={})
    assert main(["forget", "company", "Quillfeather Works Inc", "--yes"]) == 0
    lines = pair_lines(out)
    assert lines[board_record().id]["removed"] == "forget" and lines[board_record().id]["url"] is None
    assert lines[arx.id]["removed"] == "forget" and pages.page_files(out) == []


# ----------------------------------------------------------------------------------- F7: a sweep that meets a busy lock

def test_gold_a_sweep_that_meets_a_busy_gold_lock_says_so_and_is_not_stamped(home, monkeypatch):
    out = seed(home, {"2001.00001": "<html>old</html>"}, age_days=400)
    write_config(home, sources={})
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.2)
    from ninshubur.__main__ import App
    app = App()
    try:
        with pages.locked(home):
            rep = erase.sweep(app.conn, app.policy, NOW, app.ingestor.policy_log, home)
        at, _ = erase.last_sweep(app.conn)
    finally:
        app.conn.close()
    assert rep.get("gold_busy") == 1 and at is None and len(pages.page_files(out)) == 1
    logged = [json.loads(x) for x in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert [x for x in logged if x["event"] == "retention_sweep"][-1]["gold_busy"] == 1


def test_gold_the_hourly_sweep_meeting_a_busy_gold_lock_prints_one_line(home, monkeypatch, capsys):
    seed(home, {"2001.00001": "<html>old</html>"}, age_days=400)
    write_config(home, sources={})
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.2)
    with pages.locked(home):
        code = main(["run"])
    err = capsys.readouterr().err
    assert code == 0
    said = [x for x in err.splitlines() if "NOT SWEPT" in x]
    assert len(said) == 1 and "another gold command" in said[0] and "next sweep" in said[0]


def test_gold_build_whose_start_sweep_meets_a_busy_lock_says_so_and_asks_nothing(home, tmp_path, monkeypatch, capsys,
                                                                                 fake_fetcher):  # noqa: F811
    write_config(home, sources=page_sources())
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.2)
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    with pages.locked(home):
        code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(out)])
    err = capsys.readouterr().err
    assert code == 1 and "NOT SWEPT" in err and "another gold command" in err and "nothing was asked" in err
    assert fake_fetcher.calls == [] and not (out / "pairs.jsonl").exists()


# ------------------------------------------------------------------------- F10: the preview counts what goes by address

def test_gold_the_preview_counts_the_pages_and_lines_forget_removes_by_their_address(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    r2 = A.Record("ashby", "0a1b2c3d-0000-4000-8000-000000000003",
                  "https://jobs.ashbyhq.com/quillfeather-works/0a1b2c3d-0000-4000-8000-000000000003", "t", {})
    sha = pages.store(out, b"<html><h1>Senior engineer</h1></html>")
    pages.write_pairs(out / "pairs.jsonl", [B._pair(board_record(), status=200, sha256=sha, fetched_at=pages.iso(NOW)),
                                            B._pair(r2, status=404, error="http 404")])
    conn = connect(home)
    try:
        t = erase.find(conn, "company", COMPANY, home=home)
        assert t.gold_pages == 1 and t.gold_lines == 2 and t.stored
        done = erase.forget(conn, t, NOW, home=home)
    finally:
        conn.close()
    assert done["gold_pages"] == t.gold_pages and done["gold_pairs"] == t.gold_lines
