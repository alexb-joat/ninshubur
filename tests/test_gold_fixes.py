# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Regression tests for the findings of the review of ``worktree-gold-guardrails`` (F1 to F10, T1, T2, D1 to D5). Synthetic
pages and names only; every test name holds "gold" so ``-k gold`` runs them."""
from __future__ import annotations

import os

import pytest

from ninshubur import erase
from ninshubur.__main__ import App, main
from ninshubur.db import connect
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import pages
from tests.conftest import NOW, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import HTML, app_and_fetcher, build, page_sources, recs, routes_ok
from tests.test_gold_pages import DAY, NAME, POSIX, mode, pair_lines, sample_file, seed

# ------------------------------------------------------------------------------------- where pages may go (F1, F6, F7)


def test_gold_an_out_with_a_folder_named_pages_in_its_path_is_refused_and_says_which_name_to_change(home, tmp_path, capsys):
    write_config(home, sources=page_sources())
    bad = home / "gold" / "set1" / "pages"
    why = pages.pinned(home, bad)
    assert why and "pages" in why and "--out" in why and str(home / "gold" / "NAME") in why
    assert pages.pinned(home, home / "gold" / "set1" / "pages" / "deeper") is not None
    assert pages.pinned(home, home / "gold" / "set1") is None and pages.pinned(home, home / "gold" / "pagesx") is None
    code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(bad)])
    assert code == 2 and "pages" in capsys.readouterr().err and not bad.exists()
    with pytest.raises(ValueError):
        B.build(None, [], bad, app=App())


def legacy_run(home, texts, *, age_days=0.0):
    """What an older version made for ``--out <gold>/set1/pages``: pairs at set1/pages, pages at set1/pages/pages."""
    out = home / "gold" / "set1" / "pages"
    pages.make_private_dirs(home, out)
    rows = []
    for rid, text in texts.items():
        r = A.Record("arxiv", rid, f"https://arxiv.org/abs/{rid}", "t", {"primary_category": "cs.AI"})
        rows.append(B._pair(r, status=200, fetched_at=pages.iso(NOW - age_days * DAY), sha256=pages.store(out, text.encode())))
    pages.write_pairs(out / "pairs.jsonl", rows)
    return out


def test_gold_the_sweep_and_forget_reach_pages_under_a_folder_named_pages_made_by_an_older_version(home):
    out = legacy_run(home, {"2001.00001": f"<html>{NAME}</html>", "2001.00002": "<html>old</html>"})
    rows = pages.read_pairs(out / "pairs.jsonl")
    rows[1]["fetched_at"] = pages.iso(NOW - 120 * DAY)
    pages.write_pairs(out / "pairs.jsonl", rows)
    assert len(list((out / "pages").iterdir())) == 2
    assert pages.sweep(home, 90, NOW) == 1
    assert pair_lines(out)["2001.00002"]["removed"] == "retention"
    assert pages.remove_showing(home, erase._name_re([NAME])) == {"pages": 1, "pairs": 1, "unreadable": 0, "busy": 0, "unreadable_folders": 0, "locked_out": 0,
                                                                     "pairs_unreadable": 0}
    assert list((out / "pages").iterdir()) == [] and pair_lines(out)["2001.00001"]["removed"] == "forget"
    assert (out / "pairs.jsonl").exists()                                       # the run's own file is never taken for a page


def test_gold_the_sweep_and_forget_reach_every_regular_file_under_any_pages_folder_at_any_depth(home):
    out = seed(home, {})
    deep = out / "a" / "pages" / "b" / "c"
    deep.mkdir(parents=True)
    named = deep / "note.txt"
    named.write_text(f"<p>{NAME}</p>")
    left_by_a_kill = out / "pages" / ("0" * 64 + ".html.tmp")
    left_by_a_kill.parent.mkdir(exist_ok=True)
    left_by_a_kill.write_text("half a page")
    old = out / "a" / "pages" / "old.html"
    old.write_text("<p>other</p>")
    for p in (left_by_a_kill, old):
        os.utime(p, (NOW - 200 * DAY, NOW - 200 * DAY))
    os.utime(named, (NOW, NOW))
    assert pages.remove_showing(home, erase._name_re([NAME]))["pages"] == 1 and not named.exists()
    assert pages.sweep(home, 90, NOW) == 2
    assert not left_by_a_kill.exists() and not old.exists() and (out / "pairs.jsonl").exists()


@pytest.mark.skipif(not POSIX, reason="symlinks need a POSIX file system here")
def test_gold_a_link_inside_a_pages_folder_is_never_followed_or_removed(home, tmp_path):
    out = seed(home, {})
    outside = tmp_path / "outside.html"
    outside.write_text(NAME)
    (out / "pages").mkdir(exist_ok=True)
    (out / "pages" / "link.html").symlink_to(outside)
    assert pages.remove_showing(home, erase._name_re([NAME]))["pages"] == 0 and outside.exists()
    assert pages.sweep(home, 0, NOW + 400 * DAY) == 0 and outside.exists()


def test_gold_write_private_makes_its_temporary_file_private_from_the_start_and_removes_it_when_the_write_fails(tmp_path, monkeypatch):
    target = tmp_path / "x.html"

    def boom(src, dst):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(pages.os, "replace", boom)
        with pytest.raises(OSError):
            pages.write_private(target, b"page")
    assert list(tmp_path.iterdir()) == []
    if POSIX:
        old = os.umask(0)
        try:
            with monkeypatch.context() as m:
                m.setattr(pages.os, "chmod", lambda *a, **k: None)      # only the mode it was born with counts
                pages.write_private(target, b"page")
        finally:
            os.umask(old)
        assert mode(target) == 0o600


@pytest.mark.skipif(not POSIX, reason="symlinks need a POSIX file system here")
def test_gold_write_private_does_not_write_through_a_link_sitting_at_the_temporary_name(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    target = tmp_path / "x.html"
    (tmp_path / "x.html.tmp").symlink_to(victim)
    pages.write_private(target, b"page")
    assert victim.read_text() == "keep me" and target.read_bytes() == b"page" and not (tmp_path / "x.html.tmp").exists()


@pytest.mark.skipif(not POSIX, reason="symlinks need a POSIX file system here")
def test_gold_a_pages_folder_that_is_a_link_is_refused_and_nothing_is_written_through_it(home, tmp_path, capsys):
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (out / "pages").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError, match="link"):
        pages.store(out, b"<html>page</html>")
    assert list(elsewhere.iterdir()) == []
    write_config(home, sources=page_sources())
    code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(out)])
    assert code == 2 and "link" in capsys.readouterr().err and list(elsewhere.iterdir()) == []
    with pytest.raises(ValueError, match="link"):
        B.build(None, [], out, app=App())


# ------------------------------------------------------------------------------------- what forget leaves behind (F2, F10)

def run_with_hook(home, tmp_path, hook_on_store, routes=None):
    """A real build of ``recs()`` in which ``hook_on_store(n, out)`` runs right after the n-th page is saved and its line
    written (n from 1), once the build has let go of the gold lock: where another process can first act on that page."""
    f, out, seen = app_and_fetcher(home, tmp_path, routes or routes_ok())
    calls = []

    def progress(message):
        if message.endswith(" ok"):
            calls.append(message)
            hook_on_store(len(calls), out)
    s = build(f, recs(), out, progress=progress)
    return s, out, seen


def test_gold_a_removal_mark_made_by_forget_while_a_build_runs_is_not_undone_by_its_next_flush(home, tmp_path):
    name_page = {("arxiv.org", "/abs/2001.00001"): {"body": f"<html>{NAME}</html>", **HTML}}

    def forget_after_second_page(n, out):
        if n == 2:      # record 1 is on disk with its hash; now a person forgets the name its page shows
            conn = connect(home)
            erase.forget(conn, erase.find(conn, "person", NAME, home=home), NOW, home=home)
            conn.close()
    s, out, _ = run_with_hook(home, tmp_path, forget_after_second_page, routes_ok(name_page))
    one = pair_lines(out)["2001.00001"]
    assert one["removed"] == "forget" and one["sha256"] is None and one["api"] == {} and one["url"] is None
    assert not list(p for p in (out / "pages").iterdir() if p.read_bytes() == f"<html>{NAME}</html>".encode())
    assert pair_lines(out)["2001.00002"]["sha256"]                                  # the others were saved and kept
    assert NAME not in (out / "pairs.jsonl").read_text()


def test_gold_a_record_marked_removed_by_forget_during_a_build_is_not_requested_by_that_build(home, tmp_path):
    def mark_record_two(n, out):
        if n == 1:
            with pages.locked(home):
                rows = pages.read_pairs(out / "pairs.jsonl")
                for r in rows:
                    if r["id"] == "2001.00002":
                        pages.mark_removed(r, "forget")
                pages.write_pairs(out / "pairs.jsonl", rows)
    _, out, seen = run_with_hook(home, tmp_path, mark_record_two)
    assert [c[1] for c in seen.calls if c[1] == "/abs/2001.00002"] == []
    assert pair_lines(out)["2001.00002"]["removed"] == "forget" and pair_lines(out)["2001.00002"]["sha256"] is None
    assert pair_lines(out)["2001.00001"]["sha256"]


def test_gold_a_retention_mark_made_while_a_build_runs_is_not_undone_by_its_next_flush(home, tmp_path):
    def sweep_record_one(n, out):
        if n == 2:
            with pages.locked(home):
                rows = pages.read_pairs(out / "pairs.jsonl")
                for r in rows:
                    if r["id"] == "2001.00001":
                        pages.mark_removed(r, "retention")
                pages.write_pairs(out / "pairs.jsonl", rows)
    _, out, _ = run_with_hook(home, tmp_path, sweep_record_one)
    assert pair_lines(out)["2001.00001"]["removed"] == "retention" and pair_lines(out)["2001.00001"]["sha256"] is None
    assert pair_lines(out)["2001.00002"]["sha256"] and "removed" not in pair_lines(out)["2001.00002"]


def test_gold_a_record_whose_page_the_sweep_removed_earlier_is_fetched_again_and_the_fresh_page_wins(home, tmp_path):
    out = seed(home, {"2001.00001": "<html>old</html>"}, age_days=120)
    assert pages.sweep(home, 90, NOW) == 1 and pair_lines(out)["2001.00001"]["removed"] == "retention"
    f, _, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)              # a retention mark is asked for again: the fresh page wins over the old mark
    again = pair_lines(out)["2001.00001"]
    assert again["sha256"] and "removed" not in again


def test_gold_the_lock_is_one_file_in_the_gold_folder_released_after_each_write_and_waited_for(home, monkeypatch):
    out = seed(home, {"2001.00001": f"<html>{NAME}</html>"})
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.1)
    lock = home / "gold" / ".lock"
    assert not lock.exists()
    with pages.locked(home):
        assert lock.exists()
        with pytest.raises(pages.Busy, match="gold command"):
            with pages.locked(home, wait_s=0.1):
                pass
        # forget meeting a held lock deletes and marks nothing, and says the page was not checked
        done = pages.remove_showing(home, erase._name_re([NAME]))
        assert done["busy"] == 1 and done["pages"] == 0 and len(pages.page_files(out)) == 1
    assert not lock.exists()
    assert pages.remove_showing(home, erase._name_re([NAME]))["pages"] == 1     # and once it is let go, forget reaches the page


def test_gold_forget_meeting_a_held_lock_changes_nothing_and_counts_the_page_as_not_checked(home, monkeypatch):
    out = seed(home, {"2001.00001": f"<html>{NAME}</html>"})
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.1)
    with pages.locked(home):
        done = pages.remove_showing(home, erase._name_re([NAME]))
        with pytest.raises(pages.Busy):          # the sweep says so (F7): its callers print it and don't stamp it as made
            pages.sweep(home, 0, NOW + 400 * DAY)
    assert done == {"pages": 0, "pairs": 0, "unreadable": 0, "busy": 1, "unreadable_folders": 0, "locked_out": 1,
                    "pairs_unreadable": 0}
    assert pair_lines(out)["2001.00001"]["sha256"] and len(list((out / "pages").iterdir())) == 1


COMPANY = "Quillfeather Works"
BOARD_URL = "https://jobs.ashbyhq.com/quillfeather-works/0a1b2c3d-0000-4000-8000-000000000001"


def board_record():
    return A.Record("ashby", "0a1b2c3d-0000-4000-8000-000000000001", BOARD_URL, "t", {"employment_type": "FullTime"})


def test_gold_a_line_removed_by_forget_names_nothing_that_was_forgotten_and_the_record_is_still_not_asked_for(home):
    out = home / "gold"
    pages.make_private_dirs(home, out)
    r = board_record()
    sha = pages.store(out, f"<html><h1>{COMPANY}</h1></html>".encode())
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, final_url=BOARD_URL, sha256=sha, fetched_at=pages.iso(NOW))])
    assert pages.remove_showing(home, erase._name_re([COMPANY])) == {"pages": 1, "pairs": 1, "unreadable": 0, "busy": 0,
                                                                     "unreadable_folders": 0, "locked_out": 0,
                                                                     "pairs_unreadable": 0}
    text = (out / "pairs.jsonl").read_text()
    assert "quillfeather" not in text.lower() and BOARD_URL not in text
    line = pair_lines(out)[r.id]
    assert line["url"] is None and line["final_url"] is None and "url_sha256" not in line
    assert line["removed"] == "forget" and line["sha256"] is None and line["api"] == {}
    todo, _ = B.plan([r], out, None, None)
    assert todo == {}


def test_gold_a_forget_line_an_older_version_left_with_its_address_is_scrubbed_by_the_next_build(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    pages.make_private_dirs(home, out)
    r = board_record()
    old = B._pair(r, status=200, final_url=BOARD_URL)
    old.update(removed="forget", error="page removed by forget", api={})
    pages.write_pairs(out / "pairs.jsonl", [old])
    build(f, [r], out)
    assert BOARD_URL not in (out / "pairs.jsonl").read_text() and seen.calls == []
    assert "url_sha256" not in pair_lines(out)[r.id]


# ------------------------------------------------------------------------------------- scoring, exit code (F3, F4, F5)

@pytest.mark.parametrize("page, api", [
    ("Bosnia and Herzegovina", ("Bosnia and Herzegovina",)),
    ("Research & Development", ["Research & Development"]),
    ("Bosnia and Herzegovina; Serbia", ["Bosnia and Herzegovina", "Serbia"]),
    ("Serbia | Research & Development", ("Serbia", "Research & Development")),
    ("Bosnia and Herzegovina", ["Bosnia", "Herzegovina"]),            # what agreed by splitting still agrees
    ("Remote; Berlin", ["Remote", "Berlin"]),
    ("remote and berlin", ["Remote", "Berlin"]),
])
def test_gold_a_page_answer_that_is_one_api_item_as_a_whole_agrees_and_splitting_never_breaks_an_agreement(page, api):
    assert A.agrees("text", page, api)


@pytest.mark.parametrize("page, api", [
    ("Bosnia", ["Bosnia and Herzegovina"]),                                # a piece of an item is not the item
    ("Bosnia and Herzegovina", ["Bosnia and Herzegovina", "Serbia"]),      # a missing item still disagrees
    ("Serbia; Bosnia and Herzegovina", ["Bosnia and Herzegovina", "Serbia"]),      # the API's order counts
    ("Research & Development", ["Research", "Sales"]),
    ("", ["Serbia"]),
])
def test_gold_a_list_from_the_api_still_disagrees_where_the_answer_is_not_its_items_in_order(page, api):
    assert not A.agrees("text", page, api)


@pytest.mark.parametrize("page, api", [
    ("2024-12-03", "2024-12-03+01:00"), ("2024-12-03", "2024-12-03Z"), ("2024-12-03", "2024-12-03-0500"),
    ("2024-12-03+01:00", "2024-12-03"), ("2024-12-03", "2024-12-03T10:00:00+01:00"), ("2024-12-03", "2024-12-03T10:00:00Z"),
])
def test_gold_a_date_followed_directly_by_z_or_an_offset_compares_as_that_date(page, api):
    assert A.agrees("date", page, api)


@pytest.mark.parametrize("page, api", [
    ("2024-12", "2024-12-03+01:00"), ("2024-12-03", "2024-12-04Z"), ("2024-12-03", "2024-12-03 and 2025-01-01"),
    ("2024-12-03", "2024-12-03 (revised)"), ("2024-12", "2024-12-03"), ("2024-12-03", "2024-12-03+1"),
])
def test_gold_dates_stay_whole_no_partial_match_comes_back(page, api):
    assert not A.agrees("date", page, api)


# ------------------------------------------------------------------------------------- the disagreements file (F8)

def pairs_with_one_disagreement(home):
    """A pairs file with one loaded page whose extractor answer disagrees with the API (so a disagreements line is written)."""
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    r = A.Record("arxiv", "2001.00001", "https://arxiv.org/abs/2001.00001", "t", {"doi": "10.1000/xyz"})
    sha = pages.store(out, b"<html><body>nothing here</body></html>")
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, sha256=sha, fetched_at=pages.iso(NOW))])
    return out


def test_gold_eval_extract_writes_its_disagreements_only_inside_the_gold_folder_mode_0600(home, tmp_path, capsys):
    out = pairs_with_one_disagreement(home)
    assert main(["eval-extract", "--pairs", str(out / "pairs.jsonl")]) == 0
    written = out / "eval-extract-disagreements.jsonl"
    assert written.read_text().count("\n") == 1
    if POSIX:
        assert mode(written) == 0o600
    elsewhere = tmp_path / "elsewhere-disagreements.jsonl"
    capsys.readouterr()
    assert main(["eval-extract", "--pairs", str(out / "pairs.jsonl"), "--disagreements", str(elsewhere)]) == 2
    err = capsys.readouterr().err
    assert "refused" in err and str(home / "gold") in err and "--no-save" in err and not elsewhere.exists()


def test_gold_eval_extract_on_a_pairs_file_outside_gold_writes_nothing_and_says_what_to_do_but_prints_with_no_save(home, tmp_path, capsys):
    out = pairs_with_one_disagreement(home)
    moved = tmp_path / "loose"
    moved.mkdir()
    (moved / "pairs.jsonl").write_bytes((out / "pairs.jsonl").read_bytes())
    (moved / "pages").mkdir()
    for p in (out / "pages").iterdir():
        (moved / "pages" / p.name).write_bytes(p.read_bytes())
    assert main(["eval-extract", "--pairs", str(moved / "pairs.jsonl")]) == 2
    captured = capsys.readouterr()
    assert "refused" in captured.err and "--disagreements" in captured.err and captured.out == ""
    assert sorted(p.name for p in moved.iterdir()) == ["pages", "pairs.jsonl"]
    assert main(["eval-extract", "--pairs", str(moved / "pairs.jsonl"), "--no-save"]) == 0
    assert "1 pairs" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["gold/set1/notes.jsonl", "gold/set1/pages/x-disagreements.jsonl", "gold/x-disagreements.txt"])
def test_gold_eval_extract_refuses_a_name_forget_could_not_find_and_a_pages_folder(home, where, capsys):
    out = pairs_with_one_disagreement(home)
    target = home / where
    assert main(["eval-extract", "--pairs", str(out / "pairs.jsonl"), "--disagreements", str(target)]) == 2
    assert "refused" in capsys.readouterr().err and not target.exists()


def test_gold_forget_deletes_a_disagreements_file_that_shows_the_name_and_keeps_one_that_does_not(home, capsys):
    out = seed(home, {})
    shows_it = out / "eval-extract-disagreements.jsonl"
    other = out / "other-disagreements.jsonl"
    shows_it.write_text(f'{{"page_answer": "{NAME}"}}\n')
    other.write_text('{"page_answer": "somebody else"}\n')
    write_config(home, sources={})
    assert main(["forget", "person", NAME, "--dry-run"]) == 0
    assert "1 saved evaluation page(s) under gold/ that show it" in capsys.readouterr().out and shows_it.exists()
    assert main(["forget", "person", NAME, "--yes"]) == 0
    assert "1 saved evaluation page(s) deleted" in capsys.readouterr().out
    assert not shows_it.exists() and other.exists()


def test_gold_the_sweep_deletes_a_disagreements_file_older_than_the_retention_and_keeps_a_younger_one(home):
    out = seed(home, {})
    old, young = out / "old-disagreements.jsonl", out / "young-disagreements.jsonl"
    old.write_text("{}\n")
    young.write_text("{}\n")
    os.utime(old, (NOW - 120 * DAY, NOW - 120 * DAY))
    os.utime(young, (NOW - 10 * DAY, NOW - 10 * DAY))
    assert pages.sweep(home, 90, NOW) == 1
    assert not old.exists() and young.exists() and (out / "pairs.jsonl").exists()


# ------------------------------------------------------------------------------------- the sweep before a build (D3)

def test_gold_a_build_sweeps_old_pages_before_it_saves_anything_and_a_dry_run_does_not(home, tmp_path, capsys):
    import time
    write_config(home, sources=page_sources())
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    r = A.Record("arxiv", "2001.00001", "https://arxiv.org/abs/2001.00001", "t", {"doi": ""})
    sha = pages.store(out, b"<html>an old page</html>")
    pages.write_pairs(out / "pairs.jsonl", [B._pair(r, status=200, sha256=sha, fetched_at=pages.iso(time.time() - 120 * DAY))])
    A.write_sample(out / "sample.jsonl", [r])
    args = ["gold", "build", "--sample", str(out / "sample.jsonl"), "--only", "nothing-of-this-name"]
    assert main([*args, "--dry-run"]) == 0
    assert pages.snapshot_path(out, sha).exists()
    assert main(args) == 0
    cap = capsys.readouterr()
    assert not pages.snapshot_path(out, sha).exists() and pair_lines(out)["2001.00001"]["removed"] == "retention"
    assert "swept 1" in cap.err and "90 days" in cap.err


def test_gold_a_page_longer_than_the_name_check_reads_is_not_saved_while_a_name_is_forgotten_and_is_saved_when_none_is(home, tmp_path, monkeypatch):
    long_page = {("arxiv.org", "/abs/2001.00001"): {"body": "<html>" + " ".join(f"word{i}" for i in range(40)) + "</html>", **HTML}}
    monkeypatch.setattr(pages, "NAME_CHECK_MAX_WORDS", 10)
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok(long_page))
    build(f, recs(), out)                                           # nobody is forgotten yet: the check is not made, the page is saved
    assert pair_lines(out)["2001.00001"]["sha256"]
    conn = connect(home)
    erase.forget(conn, erase.find(conn, "person", NAME), NOW)
    conn.close()
    f2, out2, _ = app_and_fetcher(home, tmp_path, routes_ok(long_page))
    s = build(f2, recs(), home / "gold" / "second")
    line = pair_lines(home / "gold" / "second")["2001.00001"]
    assert line["sha256"] is None and "forgotten-name check could not be made" in line["error"]
    assert s["hosts"]["arxiv.org"]["failed"] == {"forgotten_name_unchecked": 1}
    assert pair_lines(home / "gold" / "second")["2001.00002"]["sha256"]          # a short page is still checked and saved
    with pytest.raises(pages.CheckTooLarge):
        class One:
            def any(self):
                return True
        pages.shows_forgotten_name(One(), long_page[("arxiv.org", "/abs/2001.00001")]["body"].encode())


def stop_after_first_page(home):
    def hook(n, out):
        if n == 1:
            (home / "STOP").write_text("by test\n")
    return hook


def test_gold_a_stop_file_that_appears_during_a_run_exits_2_and_the_summary_says_it_was_cut_short(home, tmp_path):
    s, out, seen = run_with_hook(home, tmp_path, stop_after_first_page(home))
    assert B.exit_code(s) == 2
    text = B.format_summary(s)
    assert "CUT SHORT by the STOP file" in text.splitlines()[0]
    assert any(h["stopped"] for h in s["hosts"].values())
    assert pair_lines(out)["2001.00001"]["sha256"] and pair_lines(out)["2001.00002"]["error"] == "stopped"


def test_gold_a_run_without_a_stop_file_still_exits_0_and_does_not_say_cut_short(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    s = build(f, recs(), out)
    assert B.exit_code(s) == 0 and "CUT SHORT" not in B.format_summary(s)
