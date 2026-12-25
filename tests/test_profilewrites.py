# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""profilewrites: one profile's qualify block changes, every other byte of profiles.yaml stays, undo is exact."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from ninshubur import lockfile
from ninshubur import profilewrites as pw
from ninshubur.profiles import Qualify, load_profiles

NOW = 1_790_000_000.0

TEXT = """\
# Demo profiles for tests. This comment must survive.
profiles:
  demo:   # the demo profile
    keywords: [kubernetes, platform]
    icp:
      size: 50-500   # a block this program doesn't know
    qualify:
      question: Is this company a fit for a platform engineering pilot?
      must:
        - It runs software in production.   # rule one
      labels: [fit, not_fit, unsure]

    # a comment between keys
    topics: [devops]
  other:
    keywords: [data]
    qualify:
      question: Does this company hire data engineers this quarter?
      labels: ["yes", "no"]
# trailing comment
"""

NEW = {"question": "Would this company take a two-week platform pilot?", "must": ["It has a platform team.", "It is hiring."],
       "must_not": ["It is a consultancy."], "labels": ["fit", "not_fit", "unsure"]}


@pytest.fixture
def pfile(home):
    p = home / "profiles.yaml"
    p.write_bytes(TEXT.encode("utf-8"))
    return p


def _snapshot(home):
    return {f.relative_to(home).as_posix(): f.read_bytes() for f in sorted(home.rglob("*")) if f.is_file()}


def _cut(text: str, profile: str) -> str:
    span = pw.locate(text, profile)
    return text[:span.start] + text[span.end:]


def test_profilewrites_preview_writes_nothing_and_shows_the_diff(home, pfile):
    before = _snapshot(home)
    out = pw.preview("demo", NEW, home=home)
    assert out.refusals == [] and out.code == 2 and not out.nothing
    assert _snapshot(home) == before
    assert "+      must_not:" in out.diff and "-      question: Is this company a fit" in out.diff
    assert out.before == pw.sha(TEXT.encode()) and out.after != out.before
    assert out.block == {"question": NEW["question"], "subject": "company", "must": NEW["must"], "must_not": NEW["must_not"],
                         "labels": NEW["labels"]}


def test_profilewrites_apply_loads_back_as_the_new_block_and_only_the_block_bytes_change(home, pfile):
    old = load_profiles(home)
    out = pw.apply("demo", NEW, home=home, now=NOW)
    assert out.code == 0 and out.record is not None, out.refusals
    new_text = pfile.read_text(encoding="utf-8")
    got = load_profiles(home)
    assert got["demo"].qualify == Qualify(question=NEW["question"], labels=("fit", "not_fit", "unsure"), subject="company",
                                          must=tuple(NEW["must"]), must_not=tuple(NEW["must_not"]))
    assert got["other"] == old["other"]
    assert got["demo"].unknown_keys == ("icp",) and got["demo"].topics == ["devops"]
    # Every byte outside the block is identical: cut the block out of both texts and compare.
    assert _cut(new_text, "demo") == _cut(TEXT, "demo")
    assert "# Demo profiles for tests. This comment must survive." in new_text
    assert "# a comment between keys" in new_text and "# trailing comment" in new_text and "# the demo profile" in new_text
    assert "size: 50-500   # a block this program doesn't know" in new_text


def test_profilewrites_audit_line_has_hashes_and_no_prompt_text(home, pfile):
    pw.apply("demo", NEW, home=home, now=NOW)
    lines = (home / pw.AUDIT).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["event"] == "apply" and rec["profile"] == "demo" and rec["id"] == 1 and rec["file"] == "profiles.yaml"
    assert rec["before"] == pw.sha(TEXT.encode()) and rec["after"] == pw.sha(pfile.read_bytes())
    assert "pilot" not in lines[0] and "platform" not in lines[0] and "consultancy" not in lines[0]
    assert (home / pw.BACKUPS / "1.yaml").read_bytes() == TEXT.encode()
    if os.name == "posix":
        assert (home / pw.BACKUPS / "1.yaml").stat().st_mode & 0o777 == 0o600


def test_profilewrites_undo_restores_the_file_byte_for_byte(home, pfile):
    pw.apply("demo", NEW, home=home, now=NOW)
    second = dict(NEW, question="Would this company take a one-week platform pilot instead?")
    pw.apply("demo", second, home=home, now=NOW + 1)
    after_first = (home / pw.BACKUPS / "2.yaml").read_bytes()
    out = pw.undo(home=home, now=NOW + 2)
    assert out.code == 0 and out.target == 2, out.refusals
    assert pfile.read_bytes() == after_first
    out = pw.undo(home=home, now=NOW + 3)
    assert out.code == 0 and out.target == 1
    assert pfile.read_bytes() == TEXT.encode()
    out = pw.undo(home=home, now=NOW + 4)
    assert out.refusals and "nothing to undo" in out.refusals[0]
    events = [json.loads(x)["event"] for x in (home / pw.AUDIT).read_text().splitlines()]
    assert events == ["apply", "apply", "undo", "undo"]


def test_profilewrites_undo_is_refused_after_a_hand_edit(home, pfile):
    pw.apply("demo", NEW, home=home, now=NOW)
    pfile.write_text(pfile.read_text() + "# a hand edit\n", encoding="utf-8")
    edited = pfile.read_bytes()
    out = pw.undo(home=home, now=NOW + 1)
    assert out.code == 2 and "changed since change #1" in out.refusals[0]
    assert pfile.read_bytes() == edited


@pytest.mark.parametrize(("block", "message"), [
    (dict(NEW, prompt="extra"), "qualify has unknown key(s) prompt; allowed: question, subject, must, must_not, labels"),
    (dict(NEW, question=""), "qualify.question must be 10 to 400 characters, got 0"),
    (dict(NEW, labels=["only"]), "qualify.labels must list 2 to 5 answers, the positive one first"),
    (dict(NEW, labels=["a", "b", "c", "d", "e", "f"]), "qualify.labels must list 2 to 5 answers"),
    ("not a mapping", "qualify must be a mapping"),
])
def test_profilewrites_refuses_what_the_loader_refuses_with_its_message(home, pfile, block, message):
    for out in (pw.preview("demo", block, home=home), pw.apply("demo", block, home=home, now=NOW)):
        assert out.code == 2 and out.record is None
        assert any(message in r for r in out.refusals), out.refusals
    assert pfile.read_bytes() == TEXT.encode()
    assert not (home / pw.AUDIT).exists()


def test_profilewrites_unknown_profile_and_missing_file_are_refused(home, pfile):
    assert "unknown profile 'nope'" in pw.preview("nope", NEW, home=home).refusals[0]
    pfile.unlink()
    assert "there is no profiles.yaml" in pw.preview("demo", NEW, home=home).refusals[0]


def test_profilewrites_a_stale_preview_is_refused(home, pfile):
    seen = pw.preview("demo", NEW, home=home).before
    pfile.write_text(TEXT.replace("[devops]", "[devops, sre]"), encoding="utf-8")
    out = pw.apply("demo", NEW, home=home, expect=seen, now=NOW)
    assert out.code == 2 and "changed since you previewed it" in out.refusals[0]
    assert "devops, sre" in pfile.read_text()


def test_profilewrites_the_same_block_again_is_nothing_to_do(home, pfile):
    pw.apply("demo", NEW, home=home, now=NOW)
    out = pw.apply("demo", NEW, home=home, now=NOW + 1)
    assert out.nothing and out.code == 0 and out.record is None
    assert len((home / pw.AUDIT).read_text().splitlines()) == 1


def test_profilewrites_adds_a_block_to_a_profile_without_one_and_keeps_the_rest(home):
    text = "profiles:\n  plain:\n    keywords: [a, b]  # keep me\n# after\n  next:\n    keywords: [c]\n"
    (home / "profiles.yaml").write_text(text, encoding="utf-8")
    out = pw.apply("plain", NEW, home=home, now=NOW)
    assert out.code == 0, out.refusals
    got = (home / "profiles.yaml").read_text()
    assert got.startswith("profiles:\n  plain:\n    keywords: [a, b]  # keep me\n    qualify:\n")
    assert got.endswith("# after\n  next:\n    keywords: [c]\n")
    assert load_profiles(home)["plain"].qualify.question == NEW["question"]


def test_profilewrites_keeps_windows_line_endings(home):
    text = TEXT.replace("\n", "\r\n")
    (home / "profiles.yaml").write_bytes(text.encode())
    assert pw.apply("demo", NEW, home=home, now=NOW).code == 0
    raw = (home / "profiles.yaml").read_bytes()
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert pw.undo(home=home, now=NOW + 1).code == 0
    assert (home / "profiles.yaml").read_bytes() == text.encode()


@pytest.mark.parametrize("text", [
    "profiles: {demo: {qualify: {question: Is this one a good fit for us?}}}\n",                      # flow style
    "base: &q\n  question: Is this one a good fit for us?\nprofiles:\n  demo:\n    qualify: *q\n",    # shared anchor
    "profiles:\n  demo:\n    qualify:\n      question: Is this one a good fit?\n    qualify:\n      question: Or is this one?\n",
])
def test_profilewrites_refuses_rather_than_rewrite_a_file_it_cannot_cut_safely(home, text):
    (home / "profiles.yaml").write_text(text, encoding="utf-8")
    out = pw.apply("demo", NEW, home=home, now=NOW)
    assert out.code == 2 and out.refusals
    assert (home / "profiles.yaml").read_text() == text


def test_profilewrites_a_failed_rename_changes_nothing_and_is_withdrawn(home, pfile, monkeypatch):
    def boom(*a, **k):
        raise OSError(5, "disk went away")
    monkeypatch.setattr(pw.os, "replace", boom)
    out = pw.apply("demo", NEW, home=home, now=NOW)
    assert out.code == 1 and "nothing was changed" in out.error
    assert pfile.read_bytes() == TEXT.encode()
    events = [json.loads(x)["event"] for x in (home / pw.AUDIT).read_text().splitlines()]
    assert events == ["apply", "failed"]
    monkeypatch.undo()
    assert "nothing to undo" in pw.undo(home=home, now=NOW).refusals[0]


def test_profilewrites_lock_refuses_a_second_writer(home):
    with pw.exclusive(home), pytest.raises(pw.Busy), pw.exclusive(home):
        pass
    assert not (home / pw.LOCK).exists()


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 - this interpreter, no shell
    p.wait()
    return p.pid


@pytest.mark.skipif(os.name == "nt", reason="os.kill(pid, 0) ends a process on Windows: there only the age bound decides")
def test_profilewrites_a_lock_left_by_a_dead_process_is_taken_over(home):
    lock = home / pw.LOCK
    lock.write_text(f"pid {_dead_pid()}\n")
    with pw.exclusive(home):
        assert lock.read_text() == f"pid {os.getpid()}\n"
    assert not lock.exists() and list(home.glob("profiles.lock*")) == []  # nothing left aside either


def test_profilewrites_a_lock_older_than_ten_minutes_is_taken_over(home):
    lock = home / pw.LOCK
    lock.write_text(f"pid {os.getpid()}\n")  # alive, but hung: no write takes ten minutes
    old = time.time() - lockfile.STALE_S - 5
    os.utime(lock, (old, old))
    with pw.exclusive(home):
        assert lock.read_text() == f"pid {os.getpid()}\n" and lock.stat().st_mtime > old + 60
    assert not lock.exists()


def test_profilewrites_a_lock_held_by_a_live_process_is_refused_and_named(home):
    lock = home / pw.LOCK
    lock.write_text(f"pid {os.getpid()}\n")
    with pytest.raises(pw.Busy) as busy, pw.exclusive(home):
        pass
    assert str(busy.value) == str(lock) and lock.read_text() == f"pid {os.getpid()}\n"


def test_profilewrites_two_takers_of_one_stale_lock_never_both_win(home, monkeypatch):
    lock = home / pw.LOCK
    lock.write_text("pid 0\n")
    st = os.stat(lock)
    assert lockfile.take_over(lock, st) is True and not lock.exists()
    assert lockfile.take_over(lock, st) is False  # the second taker finds it gone
    with pw.exclusive(home):  # the first taker's lock, taken with O_EXCL
        before = lock.read_text(), os.stat(lock).st_ino
        assert lockfile.take_over(lock, st) is False, "a live lock that replaced the stale one is put back, not taken"
        assert (lock.read_text(), os.stat(lock).st_ino) == before
        with pytest.raises(pw.Busy), pw.exclusive(home):
            pass


def test_profilewrites_a_block_that_reads_the_same_is_nothing_to_change(home, pfile):
    block, digest = pw.current("demo", home=home)  # spelt out by the loader: block lists, defaults filled in
    out = pw.preview("demo", block, home=home)
    assert out.nothing and out.code == 0 and out.diff == "" and out.after == out.before == digest
    assert pw.apply("demo", block, home=home, now=NOW).record is None
    reordered = {"labels": block["labels"], **{k: v for k, v in block.items() if k != "labels"}}
    assert pw.preview("demo", reordered, home=home).nothing
    assert pfile.read_bytes() == TEXT.encode("utf-8")  # byte for byte, comments and all
    edited = pw.preview("demo", {**block, "question": block["question"] + " Now?"}, home=home)
    assert not edited.nothing and edited.code == 2 and "+      question:" in edited.diff


@pytest.mark.parametrize("damage", [TEXT.replace("Demo", "André").encode("cp1252"), TEXT.encode("utf-16"), b"profiles: [1, 2\n", b"- a\n"],
                         ids=["cp1252", "UTF-16", "broken YAML", "a list"])
def test_a_profiles_file_that_cannot_be_read_is_never_written_over(home, pfile, damage):
    assert pw.apply("demo", NEW, home=home, now=NOW).code == 0  # so that there is something to undo
    pfile.write_bytes(damage)
    before = _snapshot(home)
    for write in (lambda: pw.apply("demo", NEW, home=home, now=NOW + 1), lambda: pw.undo(home=home, now=NOW + 2)):
        try:
            out = write()
        except pw.ProfileError:
            continue
        assert out.error or out.refusals, out
    assert {k: v for k, v in _snapshot(home).items() if not k.endswith(".lock")} == {k: v for k, v in before.items() if not k.endswith(".lock")}
