"""Regression tests for the findings of the review of ``worktree-gold-guardrails`` (F1 to F10, T1, T2, D1 to D5). Synthetic
pages and names only; every test name holds "gold" so ``-k gold`` runs them."""
from __future__ import annotations

import os

import pytest

from ninshubur import erase
from ninshubur.__main__ import App, main
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import pages
from tests.conftest import NOW, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import page_sources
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
    assert pages.remove_showing(home, erase._name_re([NAME])) == {"pages": 1, "pairs": 1, "unreadable": 0}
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
