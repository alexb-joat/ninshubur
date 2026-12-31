# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Saved evaluation pages (row G64): written only inside <data folder>/gold, 0600 in 0700 folders, swept by retention, deleted by
``forget``, and never saved again when they show a forgotten name. Synthetic names and pages only."""
from __future__ import annotations

import json
import os
import stat

import pytest

from ninshubur import erase
from ninshubur.__main__ import App, main
from ninshubur.db import connect
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import evalx, pages
from ninshubur.logs import read_jsonl
from ninshubur.policy import Policy
from tests.conftest import NOW, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import HTML, OPEN, app_and_fetcher, build, page_sources, recs, routes_ok

DAY = 86400.0
NAME = "Orla Quillfeather"      # made up for these tests
POSIX = os.name != "nt"


def sample_file(tmp_path, records=None):
    p = tmp_path / "sample.jsonl"
    A.write_sample(p, records or recs())
    return p


def seed(home, pages_by_id, *, age_days=0.0, now=NOW):
    """A finished gold run on disk without any request: {record id: page text} for the arXiv records of ``recs()``."""
    out = home / "gold"
    pages.make_private_dirs(home, out)
    rows = []
    for r in recs():
        row = B._pair(r, status=200, fetched_at=pages.iso(now - age_days * DAY))
        if r.id in pages_by_id:
            row["sha256"] = pages.store(out, pages_by_id[r.id].encode())
            row["bytes"] = len(pages_by_id[r.id])
        rows.append(row)
    pages.write_pairs(out / "pairs.jsonl", rows)
    return out


def pair_lines(out):
    return {p["id"]: p for p in pages.read_pairs(out / "pairs.jsonl")}


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


# ------------------------------------------------------------------------------------------------------- where pages go

def test_an_out_folder_outside_the_gold_folder_is_refused_before_any_request(home, tmp_path, capsys):
    write_config(home, sources=page_sources())
    elsewhere = tmp_path / "elsewhere"
    code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(elsewhere)])
    err = capsys.readouterr().err
    assert code == 2 and "saves pages only inside" in err and str(home / "gold") in err and "--out" in err
    assert not elsewhere.exists() and not (home / "logs" / "fetch.jsonl").exists()


def test_the_default_out_folder_is_the_samples_so_a_sample_outside_gold_is_refused(home, tmp_path, capsys):
    write_config(home, sources=page_sources())
    assert main(["gold", "build", "--sample", str(sample_file(tmp_path))]) == 2
    assert "saves pages only inside" in capsys.readouterr().err
    assert not (tmp_path / "pages").exists() and not (tmp_path / "pairs.jsonl").exists()


@pytest.mark.skipif(not POSIX, reason="symlinks need a POSIX file system here")
def test_an_out_folder_that_reaches_outside_through_a_symlink_is_refused(home, tmp_path, capsys):
    write_config(home, sources=page_sources())
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / "gold").mkdir(mode=0o700)
    (home / "gold" / "looks-inside").symlink_to(outside, target_is_directory=True)
    code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(home / "gold" / "looks-inside")])
    assert code == 2 and "saves pages only inside" in capsys.readouterr().err
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(not POSIX, reason="symlinks need a POSIX file system here")
def test_a_gold_folder_that_is_itself_a_link_out_of_the_data_folder_is_refused(home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / "gold").symlink_to(outside, target_is_directory=True)
    why = pages.pinned(home, home / "gold" / "set1")
    assert why and "link" in why


def test_build_itself_refuses_a_folder_outside_gold(home, tmp_path):
    f, _, seen = app_and_fetcher(home, tmp_path, routes_ok())
    with pytest.raises(ValueError, match="saves pages only inside"):
        build(f, recs(), tmp_path / "elsewhere")
    assert seen.calls == []


def test_a_folder_inside_gold_is_allowed_and_made_private(home, tmp_path):
    f, _, _ = app_and_fetcher(home, tmp_path, routes_ok())
    out = home / "gold" / "set1" / "run2"
    build(f, recs(), out)
    assert pages.pinned(home, out) is None and (out / "pairs.jsonl").exists()
    if POSIX:
        for d in (home / "gold", home / "gold" / "set1", out, out / "pages"):
            assert mode(d) == 0o700, d
        for p in [out / "pairs.jsonl", out / "build-summary.jsonl", *(out / "pages").iterdir()]:
            assert mode(p) == 0o600, p


# ------------------------------------------------------------------------------------------------------------- retention

def test_the_retention_key_is_a_min_key_with_a_default_of_ninety_days(home):
    assert Policy.load(home).get("retention", "gold_pages_days") == 90
    (home / "policy.yaml").write_text("retention:\n  gold_pages_days: 365\n")
    assert Policy.load(home).get("retention", "gold_pages_days") == 90          # a looser value is ignored
    (home / "policy.yaml").write_text("retention:\n  gold_pages_days: 30\n")
    assert Policy.load(home).get("retention", "gold_pages_days") == 30          # a stricter one is taken


def test_a_page_past_retention_is_deleted_and_its_pair_line_says_so(home):
    out = seed(home, {"2001.00001": "<html>old page</html>"}, age_days=91)
    fresh = pages.store(out, b"<html>fresh page</html>")
    rows = pages.read_pairs(out / "pairs.jsonl")
    rows[1].update(sha256=fresh, fetched_at=pages.iso(NOW - 10 * DAY))
    pages.write_pairs(out / "pairs.jsonl", rows)
    conn = connect(home)
    rep = erase.sweep(conn, Policy.load(home), NOW, home=home)
    conn.close()
    lines = pair_lines(out)
    assert rep["gold_pages"] == 1
    assert lines["2001.00001"]["removed"] == "retention" and lines["2001.00001"]["sha256"] is None
    assert lines["2001.00002"]["sha256"] == fresh and "removed" not in lines["2001.00002"]
    assert sorted(p.name for p in (out / "pages").iterdir()) == [f"{fresh}.html"]


def test_a_page_at_the_edge_of_retention_stays_and_one_second_past_it_goes(home):
    out = seed(home, {"2001.00001": "<html>edge</html>"})
    rows = pages.read_pairs(out / "pairs.jsonl")
    rows[0]["fetched_at"] = pages.iso(NOW - 90 * DAY)
    pages.write_pairs(out / "pairs.jsonl", rows)
    conn = connect(home)
    assert "gold_pages" not in erase.sweep(conn, Policy.load(home), NOW, home=home)
    assert "gold_pages" in erase.sweep(conn, Policy.load(home), NOW + 1, home=home)
    conn.close()


def test_a_page_no_pair_line_names_ages_from_its_file_time(home):
    out = seed(home, {})
    orphan = pages.store(out, b"<html>nobody names me</html>")
    young = pages.store(out, b"<html>recent orphan</html>")
    old_path = pages.snapshot_path(out, orphan)
    os.utime(old_path, (NOW - 200 * DAY, NOW - 200 * DAY))
    os.utime(pages.snapshot_path(out, young), (NOW - 1 * DAY, NOW - 1 * DAY))
    conn = connect(home)
    assert erase.sweep(conn, Policy.load(home), NOW, home=home)["gold_pages"] == 1
    conn.close()
    assert not old_path.exists() and pages.snapshot_path(out, young).exists()


def test_the_daemons_hourly_sweep_reaches_the_gold_folder(home):
    out = seed(home, {"2001.00001": "<html>old</html>"}, age_days=120)
    write_config(home, sources={})
    app = App()
    OPEN.append(app)
    app.now = lambda: NOW
    rep = app.scheduler.retention_sweep()
    assert rep["gold_pages"] == 1 and pair_lines(out)["2001.00001"]["removed"] == "retention"


def test_eval_extract_and_gold_check_count_the_missing_pages_and_do_not_crash(home, tmp_path, capsys):
    out = seed(home, {"2001.00001": "<html>old</html>", "2001.00002": "<html>new</html>"})
    rows = pages.read_pairs(out / "pairs.jsonl")
    rows[0]["fetched_at"] = pages.iso(NOW - 120 * DAY)
    pages.write_pairs(out / "pairs.jsonl", rows)
    conn = connect(home)
    erase.sweep(conn, Policy.load(home), NOW, home=home)
    conn.close()
    res = evalx.evaluate(pages.read_pairs(out / "pairs.jsonl"), out)
    assert res["gone"] == {"retention": 1} and res["loaded"] == {"arxiv": 1}
    assert "1 saved pages removed by retention" in evalx.format_table(res)
    sample = out / "sample.jsonl"
    A.write_sample(sample, recs())
    answers = tmp_path / "answers.csv"
    sheet = A.sheet_id(recs(), 7)
    answers.write_text(f"sheet,n,source,id,field,value,flag,at\n{sheet},1,arxiv,2001.00001,primary_category,cs.LG,,t\n")
    assert main(["gold", "check", "--sample", str(sample), "--answers", str(answers)]) == 0
    assert "1 saved pages are gone (1 removed by retention)" in capsys.readouterr().out
    assert main(["eval-extract", "--pairs", str(out / "pairs.jsonl"), "--no-save"]) == 0
    assert "removed by retention" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------------------------ forget

PAGES = {
    "2001.00001": f"<html><body><p>Contact: {NAME}</p></body></html>",                                   # raw text
    "2001.00002": "<html><table><tr><td>Orla</td><td>Quillfeather</td></tr></table></html>",             # split by cells
    "100-2026": "<html><body><p>Orl<b>a</b> Quill<i>feather</i></p><p>Notice of a tender</p></body></html>",   # split inside words
}


def test_forget_deletes_every_saved_page_that_shows_the_name_in_raw_or_split_markup(home, capsys):
    pages_by_id = dict(PAGES)
    pages_by_id["x-other"] = "<html>another page</html>"
    out = seed(home, {k: v for k, v in pages_by_id.items() if k != "x-other"})
    keep = pages.store(out, b"<html>a page that names nobody</html>")
    rows = pages.read_pairs(out / "pairs.jsonl")
    rows.append(B._pair(A.Record("arxiv", "2001.00099", "https://arxiv.org/abs/2001.00099", "t", {"primary_category": "cs.AI"}),
                        status=200, sha256=keep))
    pages.write_pairs(out / "pairs.jsonl", rows)
    write_config(home, sources={})
    code = main(["forget", "person", NAME, "--dry-run"])
    assert code == 0 and "3 saved evaluation page(s) under gold/ that show it" in capsys.readouterr().out
    assert len(list((out / "pages").iterdir())) == 4                                    # a dry run deletes nothing
    assert main(["forget", "person", NAME, "--yes"]) == 0
    said = capsys.readouterr().out
    assert "3 saved evaluation page(s) deleted" in said and NAME not in said.split("erased:")[1]
    lines = pair_lines(out)
    for rid in PAGES:
        assert lines[rid]["removed"] == "forget" and lines[rid]["sha256"] is None and lines[rid]["api"] == {}
    assert lines["2001.00099"]["sha256"] == keep and "removed" not in lines["2001.00099"]
    assert [p.name for p in (out / "pages").iterdir()] == [f"{keep}.html"]
    # the name is written nowhere: not in a pair line, not in the policy log (which holds a hash and counts)
    assert NAME not in (out / "pairs.jsonl").read_text()
    log = (home / "logs" / "policy.jsonl").read_text()
    assert NAME not in log and [d for d in read_jsonl(home / "logs" / "policy.jsonl") if d.get("event") == "forget"][-1]["gold_pages"] == 3


def test_forget_company_deletes_pages_that_show_the_company(home):
    out = seed(home, {"2001.00001": "<html><h1>Quillfeather Works Ltd</h1></html>", "2001.00002": "<html>other</html>"})
    write_config(home, sources={})
    assert main(["forget", "company", "Quillfeather Works", "--yes"]) == 0
    lines = pair_lines(out)
    assert lines["2001.00001"]["removed"] == "forget" and lines["2001.00002"]["sha256"]


def test_a_page_that_shows_an_entity_encoded_name_is_found_too(home):
    out = seed(home, {"2001.00001": "<html>Orla&nbsp;Quillfeather</html>"})
    write_config(home, sources={})
    assert main(["forget", "person", NAME, "--yes"]) == 0
    assert pair_lines(out)["2001.00001"]["removed"] == "forget"


def test_forget_never_follows_a_link_out_of_the_gold_folder(home, tmp_path):
    if not POSIX:
        pytest.skip("symlinks need a POSIX file system here")
    out = seed(home, {})
    outside = tmp_path / "outside"
    (outside / "pages").mkdir(parents=True)
    precious = outside / "pages" / "x.html"
    precious.write_text(NAME)
    (home / "gold" / "linked").symlink_to(outside, target_is_directory=True)
    write_config(home, sources={})
    assert main(["forget", "person", NAME, "--yes"]) == 0
    assert precious.exists() and out.exists()


def test_forget_lists_a_gold_file_that_still_shows_the_name_and_does_not_edit_it(home, capsys):
    out = seed(home, {})
    (out / "sheet-notes.html").write_text(json.dumps({"page_answer": NAME}) + "\n")     # a derived file that is not a disagreements file
    write_config(home, sources={})
    main(["forget", "person", NAME, "--dry-run"])
    assert "sheet-notes.html" in capsys.readouterr().out
    assert main(["forget", "person", NAME, "--yes"]) == 0
    assert (out / "sheet-notes.html").read_text() == json.dumps({"page_answer": NAME}) + "\n"      # listed, never edited or deleted


def test_a_record_removed_by_forget_is_not_fetched_again(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    pages_text = routes_ok()
    pages_text[("arxiv.org", "/abs/2001.00001")] = {"body": f"<html>{NAME}</html>", **HTML}
    f, out, seen = app_and_fetcher(home, tmp_path, pages_text)
    build(f, recs(), out)
    conn = connect(home)
    t = erase.find(conn, "person", NAME, home=home)
    assert t.gold_pages == 1
    erase.forget(conn, t, NOW, home=home)
    conn.close()
    before = pair_lines(out)["2001.00001"]
    f2, _, seen2 = app_and_fetcher(home, tmp_path, pages_text)
    s = build(f2, recs(), out)
    assert [c[1] for c in seen2.calls if c[1].startswith("/abs")] == []          # forgotten: asked for no more
    assert pair_lines(out)["2001.00001"] == before and s["hosts"] == {}
    todo, _ = B.plan(recs(), out, None, None)
    assert [r.id for rs in todo.values() for r in rs] == []


# ------------------------------------------------------------------------------------------------ a forgotten name is not saved

def forget_name(home, name=NAME):
    conn = connect(home)
    erase.forget(conn, erase.find(conn, "person", name), NOW)
    conn.close()


@pytest.mark.parametrize("page", [
    f"<html><p>Contact: {NAME}</p></html>",
    "<html><td>Orla</td><td>Quillfeather</td></html>",
    "<html>Orl<b>a</b> Quill<i>feather</i></html>",
    f"<html><p>Prepared by {NAME.upper()}, Ltd.</p></html>",
])
def test_a_page_that_shows_a_forgotten_name_is_not_saved_and_its_line_says_so_without_the_name(home, tmp_path, page):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok({("arxiv.org", "/abs/2001.00001"): {"body": page, **HTML}}))
    forget_name(home)
    s = build(f, recs(), out)
    lines = pair_lines(out)
    assert lines["2001.00001"]["sha256"] is None and lines["2001.00001"]["removed"] == "forget"
    assert "forgotten list" in lines["2001.00001"]["error"] and NAME.split()[0].lower() not in json.dumps(lines).lower()
    assert lines["2001.00002"]["sha256"] and lines["100-2026"]["sha256"]                # the other pages are saved
    assert len(list((out / "pages").iterdir())) == 2
    assert s["hosts"]["arxiv.org"]["failed"] == {"withheld_forgotten_name": 1}
    assert NAME not in (out / "build-summary.jsonl").read_text()


def test_the_scan_runs_only_when_the_forgotten_list_is_not_empty(home, tmp_path, monkeypatch):
    calls = []
    real = erase.Forgotten.names_in
    monkeypatch.setattr(erase.Forgotten, "names_in", lambda self, *texts, **kw: calls.append(1) or real(self, *texts, **kw))
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    assert calls == []
    forget_name(home)
    f2, out2, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f2, recs(), home / "gold" / "second")
    assert calls


def test_a_one_word_name_is_looked_for_as_forget_looks_for_it(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok({("arxiv.org", "/abs/2001.00001"): {"body": "<html>Quillfeather</html>", **HTML}}))
    conn = connect(home)
    erase.forget(conn, erase.find(conn, "person", "Quillfeather"), NOW)
    conn.close()
    build(f, recs(), out)
    assert pair_lines(out)["2001.00001"]["sha256"] is None                               # withheld: forget would delete it
    assert pair_lines(out)["2001.00002"]["sha256"]                                       # a page without the word is saved


def test_a_check_that_cannot_be_made_saves_nothing(home, tmp_path, monkeypatch):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    monkeypatch.setattr(pages, "shows_forgotten_name", lambda fg, body: (_ for _ in ()).throw(RuntimeError("broken")))
    s = build(f, recs(), out)
    assert not (out / "pages").exists() and all(p["sha256"] is None for p in pair_lines(out).values())
    assert s["hosts"]["arxiv.org"]["failed"] == {"forgotten_name_unchecked": 2}
    assert all("removed" not in p for p in pair_lines(out).values())                      # a failed check is retried next run


def test_a_lifted_name_lets_the_page_be_saved_again(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok({("arxiv.org", "/abs/2001.00001"): {"body": f"<html>{NAME}</html>", **HTML}}))
    forget_name(home)
    conn = connect(home)
    erase.lift(conn, "person", NAME)
    conn.close()
    build(f, recs(), out)
    assert pair_lines(out)["2001.00001"]["sha256"]


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85"])
def test_a_line_separator_inside_a_value_does_not_cut_a_line(tmp_path, sep):
    value = f"Journal of Quillfeathers{sep}vol 3"
    path = tmp_path / "pairs.jsonl"
    pages.write_pairs(path, [{"v": pages.PAIRS_VERSION, "api": {"journal_ref": value}}])
    assert [p["api"]["journal_ref"] for p in pages.read_pairs(path)] == [value]
    lines, bad = pages._pairs_of(tmp_path)
    assert bad == [] and [x["api"]["journal_ref"] for x in lines] == [value]
    sample = tmp_path / "sample.jsonl"
    sample.write_text(json.dumps({"v": A.SAMPLE_VERSION, "source": "arxiv", "id": "1", "url": "https://a.example/1",
                                  "frozen_at": "x", "api": {"journal_ref": value}}, ensure_ascii=False) + "\n", encoding="utf-8")
    assert len(A.read_sample(sample)) == 1
