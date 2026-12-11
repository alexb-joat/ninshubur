# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Tests for the low findings of the review of ``worktree-gold-fixes`` (L2 to L11; L4 is fixed in ``test_gold_fixes.py``).
Synthetic pages and made-up names only; every test name holds "gold" so ``-k gold`` runs them."""
from __future__ import annotations

import json
import os

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import evalx, pages
from ninshubur.policy import Policy
from tests import test_gold_races
from tests.conftest import NOW, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import HTML, app_and_fetcher, build, page_sources, recs, routes_ok
from tests.test_gold_fixes import BOARD_URL, COMPANY, board_record
from tests.test_gold_pages import NAME, POSIX, pair_lines, sample_file, seed

fake_fetcher = test_gold_races.fake_fetcher     # the fixture: `gold build` through the real command, a fake transport


# ------------------------------------------------------------------------------------------------- L2: a real offset only

@pytest.mark.parametrize("api", ["2024-12-03-2025", "2024-12-03+2500", "2024-12-03-01:75", "2024-12-03T10:00:00+25:00",
                                 "2024-12-03T10:00:00-99", "2024-12-03 10:00+1999"])
def test_gold_digits_after_a_date_that_are_no_offset_do_not_make_it_that_date(api):
    assert not A.agrees("date", "2024-12-03", api)


@pytest.mark.parametrize("api", ["2024-12-03Z", "2024-12-03+01:00", "2024-12-03-0500", "2024-12-03+14:00", "2024-12-03-0930",
                                 "2024-12-03T10:00:00+05:45", "2024-12-03T10:00:00-03", "2024-12-03T10:00:00+0000"])
def test_gold_a_real_offset_after_a_date_still_compares_as_that_date(api):
    assert A.agrees("date", "2024-12-03", api)


# ------------------------------------------------------------------------------------------ L3: no hash of the address

def test_gold_a_line_removed_by_forget_keeps_no_hash_of_its_address(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    r = board_record()
    sha = pages.store(out, f"<html><h1>{COMPANY}</h1></html>".encode())
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, sha256=sha, fetched_at=pages.iso(NOW))])
    assert pages.remove_showing(home, erase._name_re([COMPANY]))["pages"] == 1
    line = pair_lines(out)[r.id]
    assert "url_sha256" not in line and line["removed"] == "forget"
    assert B.plan([r], out, None, None)[0] == {}                        # still never asked for again


def test_gold_the_next_build_drops_the_address_hash_an_earlier_version_left(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    pages.make_private_dirs(home, out)
    r = board_record()
    old = B._pair(r, url=None, final_url=None, api={}, removed="forget", error="page removed by forget")
    old["url_sha256"] = "0" * 64
    pages.write_pairs(out / "pairs.jsonl", [old])
    build(f, [r], out)
    assert "url_sha256" not in (out / "pairs.jsonl").read_text() and seen.calls == []


# ----------------------------------------------------------------------------- L5: every request of a redirect chain

def test_gold_each_request_of_a_redirect_chain_is_counted(home, tmp_path):
    r = routes_ok({("arxiv.org", "/abs/2001.00001"): {"status": 301, "headers": {"Location": "https://arxiv.org/abs/2001.00001v2"},
                                                      "body": ""},
                   ("arxiv.org", "/abs/2001.00001v2"): {"body": "<html><title>one</title></html>", **HTML}})
    f, out, seen = app_and_fetcher(home, tmp_path, r)
    s = build(f, recs(), out)
    sent = sorted(c[1] for c in seen.calls if c[1].startswith("/abs"))
    assert sent == ["/abs/2001.00001", "/abs/2001.00001v2", "/abs/2001.00002"]          # what really went out
    assert s["hosts"]["arxiv.org"]["requests"] == 3 and s["hosts"]["arxiv.org"]["loaded"] == 2
    assert s["hosts"]["ted.europa.eu"]["requests"] == 1                                 # robots.txt is not a page request


# --------------------------------------------------------------------- L6: eval-extract writes under the gold lock

def test_gold_eval_extract_writes_nothing_from_a_page_forget_removed_while_it_ran(home, monkeypatch):
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    r = A.Record("arxiv", "2001.00001", "https://arxiv.org/abs/2001.00001", "t", {"journal_ref": "Other Journal 3"})
    sha = pages.store(out, f"<html><body><p>Journal reference: {NAME} Review 12</p></body></html>".encode())
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, sha256=sha, fetched_at=pages.iso(NOW))])
    real, ran = evalx.evaluate, []

    def evaluate(pairs, folder):
        got = real(pairs, folder)
        if not ran:     # forget runs to its end after eval-extract read the page and before it writes
            ran.append(pages.remove_showing(home, erase._name_re([NAME])))
        return got
    monkeypatch.setattr(evalx, "evaluate", evaluate)
    assert main(["eval-extract", "--pairs", str(out / "pairs.jsonl")]) == 0
    assert ran[0]["pages"] == 1
    written = out / "eval-extract-disagreements.jsonl"
    assert written.exists() and NAME not in written.read_text()


def test_gold_eval_extract_meeting_a_busy_lock_writes_nothing_and_exits_1(home, monkeypatch, capsys):
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    r = A.Record("arxiv", "2001.00001", "https://arxiv.org/abs/2001.00001", "t", {"journal_ref": "Other Journal 3"})
    sha = pages.store(out, b"<html><body><p>Journal reference: Some Review 12</p></body></html>")
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, sha256=sha, fetched_at=pages.iso(NOW))])
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.1)
    with pages.locked(home):
        code = main(["eval-extract", "--pairs", str(out / "pairs.jsonl")])
    err = capsys.readouterr().err
    assert code == 1 and "nothing was written" in err and "run this again" in err
    assert not (out / "eval-extract-disagreements.jsonl").exists()


# ------------------------------------------------------------------- L7: lines that name the company by their address

def forget_company(home):
    conn = connect(home)
    try:
        return erase.forget(conn, erase.find(conn, "company", COMPANY), NOW, home=home)
    finally:
        conn.close()


def test_gold_forget_marks_the_line_of_a_failed_fetch_whose_address_names_the_company(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    r = board_record()
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=404, error="http 404", fetched_at=pages.iso(NOW))])
    done = forget_company(home)
    text = (out / "pairs.jsonl").read_text()
    assert "quillfeather" not in text.lower() and BOARD_URL not in text
    line = pair_lines(out)[r.id]
    assert line["removed"] == "forget" and line["url"] is None and line["api"] == {}
    assert done["gold_pairs"] == 1 and B.plan([r], out, None, None)[0] == {}


def test_gold_forget_deletes_the_page_of_a_line_whose_address_names_the_company_though_the_page_does_not_show_it(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    r = board_record()
    sha = pages.store(out, b"<html><h1>Senior engineer</h1></html>")
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, sha256=sha, fetched_at=pages.iso(NOW))])
    done = forget_company(home)
    assert not pages.snapshot_path(out, sha).exists() and pair_lines(out)[r.id]["removed"] == "forget"
    assert done["gold_pages"] == 1 and done["gold_pairs"] == 1


def test_gold_forget_deletes_a_disagreements_file_whose_address_names_the_company(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    f = out / "eval-extract-disagreements.jsonl"
    pages.write_private(f, json.dumps({"id": "x", "url": BOARD_URL, "field": "employment_type"}) + "\n")
    forget_company(home)
    assert not f.exists()


def test_gold_forget_leaves_a_line_whose_address_names_someone_else(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    r = A.Record("ashby", "0a1b2c3d-0000-4000-8000-000000000002",
                 "https://jobs.ashbyhq.com/quillfeatherworkshop/0a1b2c3d-0000-4000-8000-000000000002", "t", {})
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=404, error="http 404")])
    forget_company(home)
    assert pair_lines(out)[r.id].get("removed") is None and pair_lines(out)[r.id]["url"] == r.url


# -------------------------------------------------------------------------------------- L8: a one-word name is withheld

@pytest.mark.parametrize("etype", ["person", "company"])
def test_gold_the_build_withholds_a_page_showing_a_forgotten_one_word_name_as_forget_would_delete_it(home, tmp_path, etype):
    word = "Quillfeather"
    page = f"<html><p>{word}</p></html>"
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok({("arxiv.org", "/abs/2001.00001"): {"body": page, **HTML}}))
    conn = connect(home)
    erase.forget(conn, erase.find(conn, etype, word), NOW)
    conn.close()
    assert pages.shows(erase._name_re([word]), page.encode())            # what forget deletes by
    s = build(f, recs(), out)
    line = pair_lines(out)["2001.00001"]
    assert line["sha256"] is None and line["removed"] == "forget" and s["hosts"]["arxiv.org"]["loaded"] == 1


# --------------------------------------------------------------- L9: the sweep's gold part is outside the database lock

def test_gold_the_retention_sweep_takes_the_gold_lock_outside_the_database_write_transaction(home, monkeypatch):
    seed(home, {"2001.00001": "<html>old</html>"}, age_days=400)
    conn = connect(home)
    real, inside = pages.locked, []

    def spy(h, *a, **kw):
        inside.append(conn.in_transaction)
        return real(h, *a, **kw)
    monkeypatch.setattr(pages, "locked", spy)
    try:
        rep = erase.sweep(conn, Policy.load(home), NOW, home=home)
    finally:
        conn.close()
    assert inside == [False] and rep["gold_pages"] == 1


# --------------------------------------------------------------------- L11: a folder that can't be read is named

@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="needs a folder this user can't read")
def test_gold_forget_names_a_folder_it_could_not_read_counts_it_as_not_checked_and_exits_1(home, capsys):
    out = seed(home, {"2001.00001": f"<html>{NAME}</html>"})
    hidden = home / "gold" / "set2"
    (hidden / "pages").mkdir(parents=True)
    hidden.chmod(0)
    try:
        code = main(["forget", "person", NAME, "--yes"])
    finally:
        hidden.chmod(0o700)
    err = capsys.readouterr().err
    assert code == 1 and "NOT CHECKED: 1 folder(s)" in err and str(hidden) in err and "may show the name" in err
    assert pages.page_files(out) == []                                  # the page it could read was still deleted
    assert "set2" not in (home / "logs" / "policy.jsonl").read_text()   # the log keeps counts, never a path


@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="needs a folder this user can't read")
def test_gold_the_hourly_sweep_names_a_folder_it_could_not_read_and_never_says_it_removed_it(home, capsys):
    write_config(home, sources={})
    seed(home, {"2001.00001": "<html>old</html>"}, age_days=400)
    hidden = home / "gold" / "old"
    (hidden / "pages").mkdir(parents=True)
    hidden.chmod(0)
    try:
        code = main(["run"])
    finally:
        hidden.chmod(0o700)
    out, err = capsys.readouterr()
    assert code == 0, err
    assert "retention sweep: removed" in out and "1 gold_pages" in out and "folders" not in out
    assert "NOT SWEPT: 1 folder(s)" in err and str(hidden) in err and "delete them by hand" in err
    conn = connect(home)
    try:
        _, stored = erase.last_sweep(conn)          # `status` and the page list every key of it as removed
    finally:
        conn.close()
    assert stored["gold_pages"] == 1 and not [k for k in stored if "folders" in k]
    logged = [json.loads(x) for x in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert [x for x in logged if x["event"] == "retention_sweep"][-1]["gold_unreadable_folders"] == 1
    assert str(hidden) not in json.dumps(logged)    # a count, never a folder's name


@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="needs a folder this user can't read")
def test_gold_the_sweep_names_a_folder_it_could_not_read_and_still_sweeps_the_rest(home):
    out = seed(home, {"2001.00001": "<html>old</html>"}, age_days=400)
    hidden = home / "gold" / "set2"
    (hidden / "pages").mkdir(parents=True)
    hidden.chmod(0)
    not_read: list[str] = []
    try:
        assert pages.sweep(home, 90, NOW, unreadable=not_read) == 1
    finally:
        hidden.chmod(0o700)
    assert not_read == [str(hidden)] and pages.page_files(out) == []


@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="needs a folder this user can't read")
def test_gold_build_names_a_folder_its_sweep_could_not_read_and_asks_for_nothing(home, tmp_path, capsys, fake_fetcher):
    write_config(home, sources=page_sources())
    hidden, out = home / "gold" / "old", home / "gold" / "set1"
    (hidden / "pages").mkdir(parents=True)
    hidden.chmod(0)
    try:
        code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(out)])
    finally:
        hidden.chmod(0o700)
    err = capsys.readouterr().err
    assert "NOT SWEPT: 1 folder(s)" in err and str(hidden) in err and "delete them by hand" in err
    assert "run this again" in err and "nothing was asked" in err
    assert code == 2, err
    assert fake_fetcher.calls == [] and not (out / "pairs.jsonl").exists()
