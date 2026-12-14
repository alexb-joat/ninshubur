# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Round 4 of ``gold build`` and ``forget`` parity (row G64), from the round-3 review of 13 Dec 2026.

F6, as decided on 14 Dec 2026 (rule (b)): a company typed with a legal form is scrubbed from the operator's own texts by
the full name only, while gold pages, pair lines, the build's withholding and its check before any request also use the
name without its legal form. Then one test per low finding: one normalisation on both sides (2), address forms (3),
lift by the name without its legal form (5), a busy sweep (6) and legal forms written with "&" or "." (7).
Made-up names only; "O'Brien" and "İnci" are there only as the name shapes the review named."""
from __future__ import annotations

import json

import pytest

from ninshubur import erase
from ninshubur.__main__ import App, main
from ninshubur.db import connect
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import pages
from tests.conftest import NOW, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import app_and_fetcher, build, routes_ok
from tests.test_gold_pages import pair_lines, seed
from tests.test_gold_parity import _forget, _refuse_fetches

DAY = 86400.0


def _board(slug: str, n: int) -> A.Record:
    rid = f"0a1b2c3d-0000-4000-8000-{n:012d}"
    return A.Record("ashby", rid, f"https://jobs.ashbyhq.com/{slug}/{rid}", "t", {})


def _add_lines(out, records):
    lines = pages.read_pairs(out / "pairs.jsonl")
    pages.write_pairs(out / "pairs.jsonl", lines + [_pair(r) for r in records])


def _pair(r):
    return B._pair(r, status=404, error="http 404", fetched_at=pages.iso(NOW))


def _feedback(home, reasons):
    conn = connect(home)
    try:
        with conn:
            for i, reason in enumerate(reasons, 1):
                conn.execute("INSERT INTO feedback(suggestion_id, at, status, reason) VALUES (?,?,?,?)",
                             (i, NOW, "accepted", reason))
    finally:
        conn.close()


def _reasons(home):
    conn = connect(home)
    try:
        return [r["reason"] for r in conn.execute("SELECT reason FROM feedback ORDER BY id")]
    finally:
        conn.close()


def _withheld(home, body: bytes) -> bool:
    conn = connect(home)
    try:
        return pages.shows_forgotten_name(erase.Forgotten(conn), body)
    finally:
        conn.close()


# ----------------------------------------------------------------------- F6 as (b): two name lists for a legal form

@pytest.mark.parametrize("word", ["Quillfeather", "Global"])
def test_gold_r4_forget_with_a_legal_form_scrubs_your_texts_by_the_full_name_and_gold_by_the_bare_word(home, tmp_path, word):
    """The Done-when case of round 4: forgetting "<word> Ltd" leaves the bare word in the operator's own texts, while a
    gold page showing the bare word, a /<word>/ record and its pair line are still removed or skipped."""
    low = word.lower()
    texts = [f"the {low} summit", f"{word} Labs replied", f"{word} Ltd said no"]
    _feedback(home, texts)
    out = seed(home, {"2001.00001": f"<html><h1>{word}</h1><p>newsletter</p></html>",
                      "2001.00002": "<html><p>nobody</p></html>"})
    named = _board(low, 1)
    _add_lines(out, [named])
    write_config(home, sources={})
    assert main(["forget", "company", f"{word} Ltd", "--yes"]) == 0
    assert _reasons(home) == [texts[0], texts[1], f"{erase.REMOVED} said no"]     # the full name only
    left = pages.page_files(out)
    assert len(left) == 1 and b"nobody" in left[0].read_bytes()                   # the page showing the bare word went
    lines = pair_lines(out)
    assert lines["2001.00001"]["removed"] == "forget"
    assert lines[named.id]["removed"] == "forget" and lines[named.id]["url"] is None
    assert _withheld(home, f"<html><p>{word}</p></html>".encode())                # the build withholds the bare word
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    called = _refuse_fetches(f)
    s = build(f, [_board(low, 2)], out)                                           # and asks nothing for a /<word>/ record
    assert called == [] and seen.calls == [] and s["not_asked_forgotten"] == 1


def test_gold_r4_the_preview_counts_only_the_texts_forget_changes(home):
    _feedback(home, ["the quillfeather summit", "Quillfeather Labs replied", "Quillfeather Ltd said no"])
    conn = connect(home)
    try:
        assert erase.find(conn, "company", "Quillfeather Ltd").texts == 1
    finally:
        conn.close()


# --------------------------------------------------------------------- 2: one normalisation, so both sides agree

PARITY = [
    pytest.param("person", "İnci Quillroe", "<p>inci quillroe</p>", id="dotted-capital-i-written-plain"),
    pytest.param("person", "İnci Quillroe", "<p>İNCI QUILLROE</p>", id="dotted-capital-i-upper"),
    pytest.param("company", "Straße Quillfeather AG", "<p>STRASSE QUILLFEATHER AG</p>", id="sharp-s"),
    pytest.param("person", "Ann Quillroe", "<p>Ann​Quillroe</p>", id="zero-width-space"),
    pytest.param("company", "Quill.io", "<p>Quill io</p>", id="dot-or-space"),
    pytest.param("company", "C++ Quill", "<p>C++ Quill</p>", id="symbols-inside"),
    pytest.param("person", "José Quillroe", "<p>José Quillroe</p>", id="decomposed-accent"),
]


@pytest.mark.parametrize(("etype", "name", "html"), PARITY)
def test_gold_r4_forget_deletes_a_page_exactly_when_the_build_would_withhold_it(home, etype, name, html):
    out = seed(home, {"2001.00001": f"<html><body>{html}</body></html>"})
    _forget(home, etype, name)
    deleted = pages.page_files(out) == []
    assert deleted == _withheld(home, f"<html><body>{html}</body></html>".encode())


def test_gold_r4_a_name_typed_with_a_dotted_capital_i_is_found_written_with_a_plain_i_on_both_sides(home):
    out = seed(home, {"2001.00001": "<html><p>inci quillroe</p></html>"})
    _forget(home, "person", "İnci Quillroe")
    assert pages.page_files(out) == [] and _withheld(home, b"<p>inci quillroe</p>")


def test_gold_r4_forget_refuses_a_name_with_no_letter_or_digit(home, capsys):
    write_config(home, sources={})
    assert main(["forget", "company", "+++", "--yes"]) == 2
    assert "letter or digit" in capsys.readouterr().err
    conn = connect(home)
    try:
        assert not erase.Forgotten(conn).any()
    finally:
        conn.close()


# ----------------------------------------------------------------------------------------------- 3: address forms

@pytest.mark.parametrize(("name", "slug"), [("O'Brien Works", "obrien-works"),
                                            ("Quillfeather Works Group", "quillfeatherworks-group"),
                                            ("Quillfeather Works Group", "quillfeather-worksgroup")])
def test_gold_r4_the_build_skips_a_record_whose_address_forget_marks(home, tmp_path, name, slug):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    pages.make_private_dirs(home, out)
    on_disk = _board(slug, 1)
    pages.write_pairs(out / "pairs.jsonl", [_pair(on_disk)])
    _forget(home, "company", name)
    assert pair_lines(out)[on_disk.id]["removed"] == "forget"          # forget marks it
    called = _refuse_fetches(f)
    s = build(f, [_board(slug, 2)], out)
    assert called == [] and seen.calls == [] and s["not_asked_forgotten"] == 1      # and the build asks nothing for it


def test_gold_r4_an_address_of_someone_else_is_still_asked_for_and_left(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    pages.make_private_dirs(home, out)
    other = _board("quillfeatherworkshop-group", 1)
    pages.write_pairs(out / "pairs.jsonl", [_pair(other)])
    _forget(home, "company", "Quillfeather Works Group")
    assert pair_lines(out)[other.id].get("removed") is None
    conn = connect(home)
    try:
        assert not B.names_forgotten(erase.Forgotten(conn), _board("quillfeatherworkshop-group", 2))
    finally:
        conn.close()


# ---------------------------------------------------------------------------- 5: lift by the name without its form

@pytest.mark.parametrize("forgotten", ["Quillfeather Works Inc", "Quillfeather Works GmbH & Co. KG"])
def test_gold_r4_lift_by_the_name_without_its_legal_form_lifts_the_name_with_it_and_says_which(home, capsys, forgotten):
    write_config(home, sources={})
    assert main(["forget", "company", forgotten, "--yes"]) == 0
    page = f"<html><p>{forgotten}</p></html>".encode()
    assert _withheld(home, page)
    capsys.readouterr()
    assert main(["forget", "company", "Quillfeather Works", "--lift"]) == 0
    said = capsys.readouterr().out
    assert not _withheld(home, page)
    assert erase.person_norm(forgotten) in said or "other form" in said
    assert "quillfeather works" in said


def test_gold_r4_lift_names_the_form_it_can_write_back(home, capsys):
    write_config(home, sources={})
    assert main(["forget", "company", "Quillfeather Works Inc", "--yes"]) == 0
    capsys.readouterr()
    assert main(["forget", "company", "Quillfeather Works", "--lift"]) == 0
    assert "quillfeather works inc" in capsys.readouterr().out


def test_gold_r4_lift_by_the_name_with_a_legal_form_lifts_the_name_without_it(home):
    _forget(home, "company", "Quillfeather Works", with_gold=False)
    conn = connect(home)
    try:
        assert erase.lift(conn, "company", "Quillfeather Works Inc") >= 1
    finally:
        conn.close()
    assert not _withheld(home, b"<p>Quillfeather Works</p>")


# -------------------------------------------------------------------------------------------- 6: a busy sweep

def _quarantine(conn, ts):
    with conn:
        conn.execute("INSERT INTO quarantine(ts, source, detector_codes, severity, action) VALUES (?,?,?,?,?)",
                     (ts, "s", "[]", "low", "held"))


def test_gold_r4_a_busy_sweep_is_logged_once_tried_again_after_5_minutes_and_its_deletions_are_counted(home, monkeypatch):
    write_config(home, sources={})
    real, tried = pages.sweep, []

    def busy(home, days, now, unreadable=None):
        tried.append(now)
        raise pages.Busy("held by a test")

    monkeypatch.setattr(pages, "sweep", busy)
    app = App()
    try:
        log = app.ingestor.policy_log
        _quarantine(app.conn, NOW - 200 * DAY)
        assert erase.sweep_if_due(app.conn, app.policy, NOW, log, home)["gold_busy"] == 1
        for later in (60, 299):     # within 5 minutes: not tried again, so not waited for
            assert erase.sweep_if_due(app.conn, app.policy, NOW + later, log, home) is None
        _quarantine(app.conn, NOW - 200 * DAY)
        assert erase.sweep_if_due(app.conn, app.policy, NOW + 300, log, home)["gold_busy"] == 1
        assert tried == [NOW, NOW + 300]
        monkeypatch.setattr(pages, "sweep", real)
        rep = erase.sweep_if_due(app.conn, app.policy, NOW + 600, log, home)
        at, stored = erase.last_sweep(app.conn)
    finally:
        app.conn.close()
    assert "gold_busy" not in rep and at == NOW + 600
    assert stored["quarantine"] == 2            # the two rows the busy passes deleted are in the report of the sweep made
    logged = [json.loads(x) for x in (home / "logs" / "policy.jsonl").read_text().splitlines()]
    assert sum(1 for x in logged if x.get("gold_busy")) == 1        # one line for the busy streak


# ---------------------------------------------------------------------------------- 7: legal forms with "&" or "."

@pytest.mark.parametrize(("typed", "bare"), [("Quillfeather Works GmbH & Co. KG", "Quillfeather Works"),
                                             ("Quillfeather Works GmbH & Co KG", "Quillfeather Works"),
                                             ("Quillfeather Co., Ltd.", "Quillfeather"),
                                             ("Quillfeather & Brightwater Ltd", "Quillfeather & Brightwater"),
                                             ("Quillfeather & Co", "Quillfeather & Co")])
def test_gold_r4_a_legal_form_written_with_an_ampersand_or_dots_is_taken_off(typed, bare):
    assert erase.without_legal_form(typed) == bare


def test_gold_r4_forget_of_a_gmbh_and_co_kg_reaches_the_bare_name_on_both_sides(home):
    out = seed(home, {"2001.00001": "<html><h1>Quillfeather Works</h1></html>"})
    _forget(home, "company", "Quillfeather Works GmbH & Co. KG")
    assert pages.page_files(out) == [] and _withheld(home, b"<p>Quillfeather Works</p>")


def test_gold_r4_lift_takes_off_a_form_it_cannot_name_back_and_counts_it(home, capsys):
    write_config(home, sources={})
    assert main(["forget", "company", "Quillfeather Works S.A.R.L.", "--yes"]) == 0
    page = b"<html><p>Quillfeather Works S.A.R.L.</p></html>"
    assert _withheld(home, page)
    capsys.readouterr()
    assert main(["forget", "company", "Quillfeather Works", "--lift"]) == 0
    assert "1 other form(s) with a legal form" in capsys.readouterr().out and not _withheld(home, page)


# ---------------------------------------------------------------------------------------- 4: the start-of-name marks

def test_gold_r4_a_list_written_before_the_start_of_name_marks_still_finds_a_long_name_and_forget_again_renews_it(home):
    name = "Maria de los Angeles Quillfeather"
    page = f"<html><p>Contact person: {name}</p></html>".encode()
    conn = connect(home)
    try:
        erase.forget(conn, erase.find(conn, "person", name), NOW)
        fg = erase.Forgotten(conn)
        words = erase.match_norm(name).split()
        with conn:      # the list as the round-3 version wrote it: no "pre:" marks, no forget_pre_since
            for k in range(2, len(words)):
                conn.execute("DELETE FROM forgotten WHERE mark=?", (fg._mark("seq", f"pre:{' '.join(words[:k])}"),))
            conn.execute("DELETE FROM meta WHERE key='forget_pre_since'")
        assert not fg._prefixed() and pages.shows_forgotten_name(fg, page)
        erase.forget(conn, erase.find(conn, "person", name), NOW + 60)
        assert fg._prefixed() and pages.shows_forgotten_name(fg, page)
        assert not pages.shows_forgotten_name(fg, b"<p>Maria de los Angeles Brightwater</p>")
    finally:
        conn.close()


@pytest.mark.parametrize("text", ["https://x.example/quillfeather-labs/jobs/1", "Quillfeather Labs replied", "quillfeather"])
def test_gold_r4_a_text_with_only_the_first_word_of_a_long_name_is_no_match_when_joined_forms_are_searched_too(home, text):
    # the joined search set the name lengths, so the word-run search skipped the line that set its other helpers and the
    # first text whose word starts a forgotten name (but holds no joined form of one) raised UnboundLocalError
    assert erase.Names(["Quillfeather Works"]).in_text(text, joined=True) is False
    conn = connect(home)
    try:
        erase.forget(conn, erase.find(conn, "company", "Quillfeather Works"), NOW)
        fg = erase.Forgotten(conn)
        assert fg.names_in(text, joined=True) is False
        assert fg.names_in("https://x.example/quillfeather-works/jobs/1", joined=True) is True
        assert fg.names_in("https://x.example/quillfeatherworks-group", joined=True) is True
    finally:
        conn.close()
