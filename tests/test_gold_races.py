# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Races between `gold build`, `forget` and the retention sweep (H1, M1, M2, M3), and the bound of the forgotten-name check
(M4). Two tests run two real processes (``tests/gold_proc.py``) ordered by files the test makes; nothing waits for a clock
to order a step. Synthetic names and pages only."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import pages
from tests.conftest import NOW, make_transport, public_resolver, write_config
from tests.test_gold_admission import _close  # noqa: F401 — the autouse fixture that closes the Apps these tests open
from tests.test_gold_build import Clock, app_and_fetcher, build, page_sources, recs, routes_ok
from tests.test_gold_pages import NAME, POSIX, pair_lines, sample_file, seed

ROOT = Path(__file__).resolve().parent.parent
PROC = Path(__file__).with_name("gold_proc.py")
WAIT_S = 120.0      # the longest a test waits for a file another process makes; reached only when that process hangs


# ------------------------------------------------------------------------------------------------------ two processes

def spawn(tmp_path: Path, name: str, *args) -> subprocess.Popen:
    log = (tmp_path / f"{name}.log").open("w", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.Popen([sys.executable, str(PROC), *map(str, args)], env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    log.close()
    return p


def output(tmp_path: Path, name: str) -> str:
    return (tmp_path / f"{name}.log").read_text(encoding="utf-8")


def reached(path: Path, *procs: subprocess.Popen) -> bool:
    """True once ``path`` exists, False when one of ``procs`` ended first. The poll only looks; the file sets the order."""
    deadline = time.monotonic() + WAIT_S
    while not path.exists():
        if any(p.poll() is not None for p in procs):
            return path.exists()
        if time.monotonic() > deadline:
            raise AssertionError(f"{path.name} never appeared")
        time.sleep(0.01)
    return True


def ended(p: subprocess.Popen) -> int:
    try:
        return p.wait(WAIT_S)
    except subprocess.TimeoutExpired:
        p.kill()
        raise


def test_gold_forget_during_a_builds_name_check_waits_for_it_and_deletes_the_page_it_saved(home, tmp_path):
    """H1. The build has read the forgotten list (nobody on it) and checked a page that shows the name; before it saves,
    a person runs `forget` in another process. Forget must not list the pages until the build lets go, then find the page."""
    write_config(home, sources=page_sources())
    out = home / "gold"
    sample = sample_file(tmp_path, [recs()[0]])
    gate = tmp_path / "gate"
    gate.mkdir()
    build_p = spawn(tmp_path, "build", "build", sample, out, gate, "--hold-check", "--only", "arxiv")
    assert reached(gate / "checked", build_p), output(tmp_path, "build")
    forget_p = spawn(tmp_path, "forget", "forget", NAME, gate)
    reached(gate / "waiting", forget_p)     # the fixed forget asks for the lock the build holds; the old one had ended by now
    (gate / "go").touch()
    assert ended(build_p) == 0, output(tmp_path, "build")
    assert ended(forget_p) == 0, output(tmp_path, "forget")
    left = [p.name for p in (out / "pages").iterdir() if NAME.encode() in p.read_bytes()]
    line = pair_lines(out)["2001.00001"]
    assert left == [], output(tmp_path, "forget")
    assert line["removed"] == "forget" and line["sha256"] is None and line["url"] is None
    assert "1 saved evaluation page(s) deleted" in output(tmp_path, "forget")


def test_gold_a_second_build_into_a_folder_where_one_runs_refuses_at_the_start_and_names_the_holder(home, tmp_path):
    """M3. Build 1 (arXiv) is waiting for its first page; build 2 (TED) into the same folder must refuse before it writes
    or asks anything, say which process holds the folder and what to do, and build 1's lines and pages must all stay."""
    write_config(home, sources=page_sources())
    out = home / "gold" / "set1"
    sample = sample_file(tmp_path)
    gate = tmp_path / "gate"
    gate.mkdir()
    first = spawn(tmp_path, "first", "build", sample, out, gate, "--hold-page", "--only", "arxiv")
    assert reached(gate / "fetching", first), output(tmp_path, "first")
    second = spawn(tmp_path, "second", "build", sample, out, gate, "--only", "ted")
    second_code = ended(second)
    (gate / "go").touch()
    assert ended(first) == 0, output(tmp_path, "first")
    said = output(tmp_path, "second")
    assert second_code == 2, said
    assert "another gold build" in said and f"pid {first.pid}" in said and str(out / ".build.lock") in said
    assert "when it ends" in said and "requests sent: 0" in said
    lines = pair_lines(out)
    assert lines["2001.00001"]["sha256"] and lines["2001.00002"]["sha256"]
    assert lines["100-2026"]["error"] == "not fetched yet"
    assert {p.stem for p in (out / "pages").iterdir()} == {v["sha256"] for v in lines.values() if v["sha256"]}
    assert not (out / ".build.lock").exists()


# ------------------------------------------------------------------------------------------------------- H1, in-process

def test_gold_the_build_checks_and_saves_each_page_while_it_holds_the_gold_lock(home, tmp_path, monkeypatch):
    lock = home / "gold" / pages.LOCK
    seen = []
    real_check, real_store = pages.shows_forgotten_name, pages.store
    monkeypatch.setattr(pages, "shows_forgotten_name", lambda fg, body: seen.append(("check", lock.exists())) or real_check(fg, body))
    monkeypatch.setattr(pages, "store", lambda out, body: seen.append(("store", lock.exists())) or real_store(out, body))
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    assert [w for w, _ in seen].count("store") == 3
    assert all(held for _, held in seen), seen


def test_gold_forget_lists_the_pages_only_once_it_holds_the_gold_lock(home, monkeypatch):
    seed(home, {"2001.00001": f"<html>{NAME}</html>"})
    lock = home / "gold" / pages.LOCK
    seen = []
    real = pages.page_files
    monkeypatch.setattr(pages, "page_files", lambda run, *a: seen.append(lock.exists()) or real(run, *a))
    done = pages.remove_showing(home, erase._name_re([NAME]))
    assert done["pages"] == 1 and seen and all(seen)


def test_gold_forget_and_the_sweep_never_wait_for_a_running_build(home, monkeypatch):
    out = seed(home, {"2001.00001": f"<html>{NAME}</html>", "2001.00002": "<html>old</html>"}, age_days=120)
    (out / ".build.lock").write_text(f"pid {os.getpid()}\n")       # a live build holds the folder
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.1)
    assert pages.remove_showing(home, erase._name_re([NAME]))["pages"] == 1
    assert pages.sweep(home, 90, NOW) == 1


# ---------------------------------------------------------------------------------------------------------------- M1

def test_gold_forget_meeting_a_busy_lock_exits_1_says_the_pages_may_show_the_name_and_what_to_do(home, monkeypatch, capsys):
    out = seed(home, {"2001.00001": f"<html>{NAME}</html>"})
    write_config(home, sources={})
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.2)
    with pages.locked(home):
        code = main(["forget", "person", NAME, "--yes"])
    err = capsys.readouterr().err
    assert code == 1, err
    assert "NOT CHECKED: 1 saved page(s)" in err and "may show the name" in err and "could not be read" not in err
    assert "run the same forget again" in err.lower() and str(home / "gold") in err
    assert sum(NAME.encode() in p.read_bytes() for p in (out / "pages").iterdir()) == 1      # nothing was deleted half-way
    assert main(["forget", "person", NAME, "--yes"]) == 0                                     # again, once the lock is free
    assert not [p for p in (out / "pages").iterdir() if NAME.encode() in p.read_bytes()]


def test_gold_forget_counts_pages_behind_a_busy_lock_apart_from_unreadable_ones(home, monkeypatch):
    out = seed(home, {"2001.00001": f"<html>{NAME}</html>", "2001.00002": "<html>other</html>"})
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.1)
    with pages.locked(home):
        done = pages.remove_showing(home, erase._name_re([NAME]))
    assert (done["busy"], done["unreadable"], done["pages"], done["pairs"]) == (2, 0, 0, 0)
    assert len(list((out / "pages").iterdir())) == 2 and pair_lines(out)["2001.00001"]["sha256"]


def test_gold_forget_meeting_a_busy_lock_with_no_page_saved_yet_still_says_so_and_exits_1(home, monkeypatch, capsys):
    """The command that holds the lock may be a build about to save a page that shows the name: that no page is on disk
    yet does not make the forget checked."""
    write_config(home, sources={})
    pages.make_private_dirs(home, home / "gold" / "set1")
    monkeypatch.setattr(pages, "LOCK_WAIT_S", 0.1)
    with pages.locked(home):
        done = pages.remove_showing(home, erase._name_re([NAME]))
        code = main(["forget", "person", NAME, "--yes"])
    err = capsys.readouterr().err
    assert done["locked_out"] == 1 and done["busy"] == 0
    assert code == 1, err
    assert "NOT CHECKED" in err and "no saved page" in err and "may show the name" in err
    assert "run the same forget again" in err.lower() and str(home / "gold") in err
    assert main(["forget", "person", NAME, "--yes"]) == 0                                     # again, once the lock is free


# ---------------------------------------------------------------------------------------------------------------- M2

def test_gold_a_build_of_another_sample_keeps_every_line_outside_it_and_a_forgotten_record_stays_unasked(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)                                                    # sample 1: all three records saved
    rows = pages.read_pairs(out / "pairs.jsonl")
    for r in rows:
        if r["id"] == "2001.00001":
            pages.mark_removed(r, "forget")
    pages.write_pairs(out / "pairs.jsonl", rows)
    keys = ("removed", "sha256", "url", "error", "api", "fetched_at")
    before = {k: {x: v.get(x) for x in keys} for k, v in pair_lines(out).items()}
    f2, _, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f2, [recs()[2]], out)                                              # sample 2: only the TED record, same folder
    after = {k: {x: v.get(x) for x in keys} for k, v in pair_lines(out).items()}
    assert after["2001.00001"] == before["2001.00001"] and after["2001.00002"] == before["2001.00002"]
    todo, _ = B.plan(recs(), out, None, None)
    assert [r.id for rs in todo.values() for r in rs] == []


def test_gold_a_line_another_command_wrote_during_a_build_is_kept_by_the_builds_next_write(home, tmp_path):
    other = A.Record("arxiv", "1999.99999", "https://arxiv.org/abs/1999.99999", "t", {})
    out = home / "gold"

    def add_line(message):
        if message.startswith("arxiv 1/"):          # the build has written its first line and let go of the lock
            with pages.locked(home):
                rows = pages.read_pairs(out / "pairs.jsonl")
                pages.write_pairs(out / "pairs.jsonl", rows + [B._pair(other, error="written by hand")])
    f, _, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out, progress=add_line)
    lines = pair_lines(out)
    assert lines["1999.99999"]["error"] == "written by hand"
    assert all(lines[r.id]["sha256"] for r in recs())


# ---------------------------------------------------------------------------------------------------------------- M3

@pytest.fixture
def fake_fetcher(monkeypatch):
    """`gold build` through the real command, every request to a fake transport and a fake clock. Returns the requests."""
    from tests.conftest import Seen
    seen, clock, real = Seen(), Clock(), B.make_fetcher
    monkeypatch.setattr(B, "make_fetcher", lambda app, transport=None, **kw: real(
        app, transport=make_transport(routes_ok(), seen), resolve=public_resolver, sleep=clock.sleep, now=clock.now))
    return seen


def test_gold_build_refuses_while_a_live_build_holds_the_folder_and_writes_nothing(home, tmp_path, capsys, fake_fetcher):
    write_config(home, sources=page_sources())
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    mark = out / ".build.lock"
    mark.write_text(f"pid {os.getpid()}\n")
    code = main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(out)])
    err = capsys.readouterr().err
    assert code == 2, err
    assert "another gold build" in err and f"pid {os.getpid()}" in err and str(mark) in err and "when it ends" in err
    assert fake_fetcher.calls == [] and not (out / "pairs.jsonl").exists()
    assert mark.read_text() == f"pid {os.getpid()}\n"


@pytest.mark.skipif(not POSIX, reason="Windows: a holder's pid is not looked up, only the mark's age (the next test)")
def test_gold_build_takes_over_the_mark_of_a_build_that_died(home, tmp_path, fake_fetcher):
    write_config(home, sources=page_sources())
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True)
    (out / ".build.lock").write_text(f"pid {int(dead.stdout)}\n")
    assert main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(out)]) == 0
    assert all(v["sha256"] for v in pair_lines(out).values()) and not (out / ".build.lock").exists()


def test_gold_build_takes_over_a_mark_older_than_a_live_build_ever_leaves_it(home, tmp_path, fake_fetcher):
    write_config(home, sources=page_sources())
    out = home / "gold" / "set1"
    pages.make_private_dirs(home, out)
    mark = out / ".build.lock"
    mark.write_text("pid 1\n")
    old = time.time() - 3600
    os.utime(mark, (old, old))
    assert main(["gold", "build", "--sample", str(sample_file(tmp_path)), "--out", str(out)]) == 0
    assert not mark.exists()


# ---------------------------------------------------------------------------------------------------------------- M4

def minified_page(size: int) -> bytes:
    """Minified JSON in a script, as a page may carry its data: few spaces, many words to the name check's split."""
    parts, n = [], 0
    while n < size:
        s = f'"k":"v{len(parts)}",'
        parts.append(s)
        n += len(s)
    return ("<html><body><script>{" + "".join(parts) + "}</script><p>hello world</p></body></html>").encode()


@pytest.fixture
def forgotten(home):
    conn = connect(home)
    fg = erase.Forgotten(conn)
    fg.add("person", fg.marks("person", [NAME]), NOW)
    yield erase.Forgotten(conn)
    conn.close()


@pytest.fixture
def names_in_unread(monkeypatch):
    def refuse(self, *texts, **kw):
        raise AssertionError(f"the bound let the check read {sum(map(len, texts))} characters")
    monkeypatch.setattr(erase.Forgotten, "names_in", refuse)


def test_gold_a_4_mb_minified_page_is_refused_by_the_bound_before_the_check_reads_it(forgotten, names_in_unread):
    body = minified_page(4_000_000)
    t0 = time.monotonic()
    with pytest.raises(pages.CheckTooLarge):
        pages.shows_forgotten_name(forgotten, body)
    assert time.monotonic() - t0 < 30        # measured in REVIEW.md; this only catches a check that reads the whole page


def test_gold_the_bound_counts_words_with_the_split_the_name_check_uses(forgotten, names_in_unread):
    body = ("<html><p>" + ",".join(f"w{i}" for i in range(pages.NAME_CHECK_MAX_WORDS + 1)) + "</p></html>").encode()
    assert body.count(b" ") == 0
    with pytest.raises(pages.CheckTooLarge, match="words"):
        pages.shows_forgotten_name(forgotten, body)


def test_gold_the_bound_counts_script_text_which_the_name_check_reads(forgotten, names_in_unread):
    words = " ".join(f"w{i}" for i in range(pages.NAME_CHECK_MAX_WORDS + 1))
    body = f"<html><script>var s = '{words}';</script><p>short</p></html>".encode()
    with pytest.raises(pages.CheckTooLarge):
        pages.shows_forgotten_name(forgotten, body)


def test_gold_a_page_whose_text_is_over_the_byte_cap_is_refused_whatever_its_word_count(forgotten, names_in_unread):
    body = ("<html><p>" + "x" * (pages.NAME_CHECK_MAX_BYTES + 1) + "</p></html>").encode()
    with pytest.raises(pages.CheckTooLarge, match="bytes"):
        pages.shows_forgotten_name(forgotten, body)


def test_gold_a_page_under_both_bounds_is_still_checked_and_a_name_in_its_script_found(forgotten):
    body = f"<html><script>{{\"contact\":\"{NAME}\"}}</script><p>hello</p></html>".encode()
    assert pages.shows_forgotten_name(forgotten, body) is True
    assert pages.shows_forgotten_name(forgotten, b"<html><p>hello world</p></html>") is False


# ------------------------------------------------------------------------- Alex's picks, 11 Dec: L8 (b) and L7 (c)

@pytest.mark.parametrize("tag", ['<img alt="{n}" src="a.png">', '<a title="{n}" href="/jobs/1">Apply</a>',
                                 '<meta name="author" content="{n}">'])
def test_gold_the_build_withholds_a_page_whose_forgotten_name_sits_only_inside_a_tag(forgotten, tag):
    body = f"<html><head>{tag.format(n=NAME)}</head><body><p>A posting that names nobody</p></body></html>".encode()
    assert not any(forgotten.names_in(t) for t in pages.visible_texts(body))      # the visible text alone misses it
    assert pages.shows_forgotten_name(forgotten, body)                            # forget reads the raw text: so does the build


def test_gold_a_tag_that_names_nobody_forgotten_does_not_hold_the_page_back(forgotten):
    assert not pages.shows_forgotten_name(forgotten, b'<html><img alt="Ada Brightwater" src="a.png"><p>A posting</p></html>')


def test_forget_warns_by_name_about_a_gold_sample_that_shows_the_name_and_leaves_it_as_it_is(home, capsys):
    out = seed(home, {})
    sample = out / "sample.jsonl"
    line = __import__("json").dumps({"v": A.SAMPLE_VERSION, "source": "arxiv", "id": "2001.00001",
                                     "url": "https://arxiv.org/abs/2001.00001", "frozen_at": "2026-12-07T13:50:00Z",
                                     "api": {"authors": [NAME]}}) + "\n"
    sample.write_text(line)
    assert A.is_sample(sample) and not A.is_sample(out / "pairs.jsonl")
    write_config(home, sources={})
    main(["forget", "person", NAME, "--dry-run"])
    said = capsys.readouterr().out
    assert f"WARNING: the gold sample {sample} shows the name" in said
    assert f"  {sample}\n" not in said                  # said once, in the warning, not again in the plain list
    assert main(["forget", "person", NAME, "--yes"]) == 0
    assert sample.read_text() == line                   # warned about, never edited
