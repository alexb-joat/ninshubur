# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an export does to the files that are there: a write that fails leaves the good file, and nothing else, behind."""
from __future__ import annotations

import json
import os
import stat
from zoneinfo import ZoneInfo

import pytest

from ninshubur.__main__ import main
from ninshubur.analyze.suggest import Suggester
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.export import weekly_digests
from ninshubur.export_facts import export_provider_facts
from ninshubur.logs import write_keeping_notes, write_private
from ninshubur.policy import Policy
from tests.conftest import NOW, write_config, write_profiles


@pytest.fixture
def small_disk():
    """No file may grow past 2,000 bytes while the test holds this open: a write fails half way, as on a full disk."""
    resource = pytest.importorskip("resource")   # not on Windows
    before = resource.getrlimit(resource.RLIMIT_FSIZE)

    class Limit:
        def __enter__(self):
            resource.setrlimit(resource.RLIMIT_FSIZE, (2000, before[1]))

        def __exit__(self, *_):
            resource.setrlimit(resource.RLIMIT_FSIZE, before)
    yield Limit()
    resource.setrlimit(resource.RLIMIT_FSIZE, before)


def test_a_full_disk_leaves_the_good_provider_facts_file(home, small_disk):
    conn = connect(home)
    path = export_provider_facts(conn, home, NOW)
    good = path.read_bytes()
    assert len(good) > 2000
    with small_disk, pytest.raises(OSError):
        export_provider_facts(conn, home, NOW + 86400)
    conn.close()
    assert path.read_bytes() == good and json.loads(good)["generatedBy"]
    assert [p.name for p in path.parent.iterdir()] == [path.name]


@pytest.mark.skipif(os.name != "posix", reason="Windows has no such file modes")
def test_provider_facts_are_yours_alone(home, tmp_path):
    conn = connect(home)
    old = tmp_path / "facts.json"
    old.write_text("{}")
    old.chmod(0o664)
    for path in (export_provider_facts(conn, home, NOW), export_provider_facts(conn, home, NOW, out=old)):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    conn.close()


def test_a_write_that_fails_leaves_no_file_beside_the_old_one(tmp_path):
    path = tmp_path / "digest.md"
    write_private(path, "good")
    with pytest.raises(UnicodeEncodeError):
        write_private(path, "half an emoji: \ud83d")
    (tmp_path / "folder").mkdir()
    with pytest.raises(OSError):
        write_private(tmp_path / "folder", "text")
    assert path.read_text(encoding="utf-8") == "good" and sorted(p.name for p in tmp_path.iterdir()) == ["digest.md", "folder"]


def test_two_writers_of_one_file_do_not_meet_in_one_temporary_file(tmp_path, monkeypatch):
    # the daemon rewrites the calendar while `accept` does: the first writer stops just before its file takes the name
    path, real = tmp_path / "timings.ics", os.replace
    seen = []

    def replace(src, dst):
        if not seen:
            seen.append(src)
            write_private(path, "second")
        real(src, dst)
    monkeypatch.setattr("ninshubur.logs.os.replace", replace)
    write_private(path, "first")
    assert seen and path.read_text(encoding="utf-8") == "first"
    assert [p.name for p in tmp_path.iterdir()] == ["timings.ics"]


@pytest.mark.skipif(os.name != "posix", reason="Windows has no such file modes")
def test_a_private_file_is_private_also_while_it_is_written(tmp_path, monkeypatch):
    modes, real = [], os.replace
    monkeypatch.setattr("ninshubur.logs.os.replace", lambda src, dst: (modes.append(stat.S_IMODE(os.stat(src).st_mode)), real(src, dst)))
    write_private(tmp_path / ("a" * 250), "text")   # a long name leaves little room for a temporary one
    assert modes == [0o600]


def test_line_ends_are_written_as_given(tmp_path):
    write_private(tmp_path / "a.ics", "a\r\nb\r\n", newline="")
    assert (tmp_path / "a.ics").read_bytes() == b"a\r\nb\r\n"


# -- the command ----------------------------------------------------------------------------------------------------------
@pytest.fixture
def cli(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, sources={})
    write_profiles(home)
    connect(home).close()

    def call(*args: str) -> tuple[int, str]:
        code = main(["export", *args])
        out = capsys.readouterr()
        return code, out.out + out.err
    return call


@pytest.mark.parametrize("what", ["digest", "suggestions", "items", "prospects", "provider-facts", "run-report"])
def test_an_output_that_cannot_be_written_is_named_in_one_line(cli, tmp_path, what):
    folder = tmp_path / "mine"
    folder.mkdir()
    (tmp_path / "file").write_text("x")
    before = sorted(tmp_path.rglob("*"))
    for target in (folder, tmp_path / "file" / "under.csv"):
        code, out = cli(what, "-o", str(target))
        assert code == 2 and len(out.splitlines()) == 1 and str(target) in out and "cannot write" in out, out
    assert [p for p in sorted(tmp_path.rglob("*")) if p.name.endswith(".tmp")] == [] and set(before) <= set(tmp_path.rglob("*"))


def test_suggestions_are_a_csv_unless_you_name_a_format(cli, home):
    code, out = cli("suggestions")
    [path] = (home / "feeds").iterdir()
    assert code == 0 and path.suffix == ".csv" and str(path) in out
    assert path.read_text(encoding="utf-8-sig").startswith("id,kind,profile,status,")
    assert cli("suggestions", "--format", "md")[1].rstrip().endswith(".md")
    assert cli("digest")[1].rstrip().endswith(".md") and cli("items")[1].rstrip().endswith(".csv")


def test_items_for_one_profile_are_refused_because_they_are_everybodys(cli, home):
    code, out = cli("items", "--profile", "agency-eu")
    assert code == 2 and len(out.splitlines()) == 1 and "--profile" in out and "written" not in out
    assert not (home / "feeds").exists() or not list((home / "feeds").iterdir())


@pytest.mark.parametrize("status, bad", [("acepted", "acepted"), ("new,helt", "helt"), ("", "none"), (" , ", "none")])
def test_a_status_that_does_not_exist_is_refused_with_the_ones_that_do(cli, home, status, bad):
    code, out = cli("suggestions", "--status", status)
    assert code == 2 and bad in out and "new, accepted, held, done, dismissed, expired" in out and "written" not in out
    assert not (home / "feeds").exists() or not list((home / "feeds").iterdir())


def test_every_status_there_is_can_be_asked_for(cli):
    assert cli("suggestions", "--status", "new, accepted,held,done,dismissed,expired")[0] == 0


# -- a file someone wrote in ------------------------------------------------------------------------------------------------
def feeds(home) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted((home / "feeds").iterdir())}


@pytest.mark.parametrize("args", [("digest",), ("digest", "--format", "html"), ("suggestions",), ("items",), ("prospects",),
                                  ("run-report",), ("run-report", "--format", "json"), ("provider-facts",)])
def test_an_export_someone_wrote_notes_into_is_kept_beside_the_new_one(cli, home, args):
    assert cli(*args)[0] == 0
    [(name, first)] = feeds(home).items()
    stem, ext = name.rsplit(".", 1)
    for n in (1, 2):
        with open(home / "feeds" / name, "a", encoding="utf-8") as f:
            f.write(f"\nMY NOTE {n}\n")
        code, out = cli(*args)
        assert code == 0 and f"{stem}-kept-{n}.{ext}" in out and str(home / "feeds" / name) in out
        now = feeds(home)
        assert f"MY NOTE {n}" in now[f"{stem}-kept-{n}.{ext}"] and now[name] == first and len(now) == n + 1


@pytest.mark.parametrize("what", ["digest", "items", "run-report", "provider-facts"])
def test_an_export_nobody_touched_is_replaced_without_a_copy(cli, home, what):
    for _ in range(3):
        code, out = cli(what)
        assert code == 0 and "kept" not in out
    assert len(feeds(home)) == 1


def test_a_digest_of_an_earlier_version_is_kept_once_because_nobody_can_tell_whether_it_was_changed(cli, home):
    cli("digest")
    (home / "exports.json").unlink()
    [name] = feeds(home)
    (home / "feeds" / name).write_text("# an older digest\n", encoding="utf-8")
    assert "-kept-1.md" in cli("digest")[1] and "kept" not in cli("digest")[1]
    assert feeds(home)[name.replace(".md", "-kept-1.md")] == "# an older digest\n"


def test_the_daemons_weekly_digest_keeps_your_notes_too(home):
    write_config(home, sources={})
    conn = connect(home)
    policy = Policy.load(home)
    sug = Suggester(conn, policy, load_config(home, policy=policy), {}, now=lambda: NOW)
    [path] = weekly_digests(conn, sug, home, [], NOW, ZoneInfo("UTC"))
    path.write_text("MY NOTE", encoding="utf-8")
    conn.execute("DELETE FROM meta WHERE key='last_digest_week'")
    kept: list = []
    assert weekly_digests(conn, sug, home, [], NOW, ZoneInfo("UTC"), kept=kept) == [path]
    conn.close()
    assert [p.read_text(encoding="utf-8") for p in kept] == ["MY NOTE"] and "digest" in path.read_text(encoding="utf-8")


def test_your_notes_stay_under_their_name_when_the_new_file_cannot_be_written(cli, home, monkeypatch):
    cli("digest")
    [name] = feeds(home)
    (home / "feeds" / name).write_text("MY NOTE", encoding="utf-8")

    def full(path, *a, **k):
        if path.parent.name == "feeds":
            raise OSError(28, "No space left on device")
        write_private(path, *a, **k)
    monkeypatch.setattr("ninshubur.logs.write_private", full)
    code, out = cli("digest")
    assert code == 2 and "No space left" in out and feeds(home) == {name: "MY NOTE"}


def test_a_file_you_name_yourself_is_replaced_as_before(cli, home, tmp_path):
    mine = tmp_path / "mine.md"
    mine.write_text("old", encoding="utf-8")
    code, out = cli("digest", "-o", str(mine))
    assert code == 0 and "kept" not in out and mine.read_text(encoding="utf-8").startswith("# Ninshubur digest")
    assert [p.name for p in tmp_path.glob("mine*")] == ["mine.md"]


@pytest.mark.parametrize("other", ["exports", "only moves the file"])
def test_a_second_export_at_the_same_instant_neither_stops_the_first_nor_costs_the_note(home, monkeypatch, other):
    path = write_keeping_notes(home, "d.md", "old")
    path.write_text("MY NOTE", encoding="utf-8")
    moves, met = {"rename": os.rename, "replace": os.replace}, []

    def meet(real):
        def move(src, dst, **k):   # the other program comes just before the first one moves the file with the note
            if os.fspath(src) == str(path) and not met:
                met.append(dst)
                if other == "exports":
                    write_keeping_notes(home, "d.md", "second")
                else:
                    moves["rename"](path, path.with_name("elsewhere.md"))
            return real(src, dst, **k)
        return move
    for name, real in moves.items():
        monkeypatch.setattr(os, name, meet(real))
    kept: list = []
    assert write_keeping_notes(home, "d.md", "first", kept) == path and met
    files = feeds(home)
    assert files["d.md"] == "first" and list(files.values()).count("MY NOTE") == 1 and "" not in files.values()
    assert all(p.exists() for p in kept)


def test_a_list_that_cannot_be_written_gets_one_line_and_no_copy_with_every_export(cli, home):
    (home / "exports.json").mkdir()
    assert cli("digest")[0] == 0
    [name] = feeds(home)
    (home / "feeds" / name).write_text("MY NOTE", encoding="utf-8")
    for _ in range(3):
        code, out = cli("digest")
        assert code == 2 and "exports.json" in out and name in out and out.count("\n") == 1
    assert feeds(home) == {name: "MY NOTE"}


def test_the_daemon_leaves_a_digest_it_cannot_judge_and_says_so_once(home, capsys):
    write_config(home, sources={})
    conn = connect(home)
    policy = Policy.load(home)
    sug = Suggester(conn, policy, load_config(home, policy=policy), {}, now=lambda: NOW)
    (home / "exports.json").mkdir()
    [path] = weekly_digests(conn, sug, home, [], NOW, ZoneInfo("UTC"))
    path.write_text("MY NOTE", encoding="utf-8")
    conn.execute("DELETE FROM meta WHERE key='last_digest_week'")
    for _ in range(2):
        assert weekly_digests(conn, sug, home, [], NOW, ZoneInfo("UTC")) == []
    conn.close()
    err = capsys.readouterr().err
    assert "exports.json" in err and err.count("\n") == 1 and feeds(home) == {path.name: "MY NOTE"}


@pytest.mark.parametrize("damaged", ["", "[1]", "{\"digest", "null", "[" * 200_000, "{\"a\":" * 200_000, "{\"digest\": {\"a\": [1]}}",
                                     "{\"" + "x" * 5000 + "\": \"1\", \"\\u0000\": \"1\", \"\\ud83d\": \"1\"}"],
                         ids=["empty", "list", "cut", "null", "nested lists", "nested tables", "a table inside", "odd names"])
def test_a_damaged_list_of_written_exports_costs_a_copy_and_nothing_else(cli, home, damaged):
    cli("digest")
    (home / "exports.json").write_text(damaged, encoding="utf-8")
    assert "-kept-1.md" in cli("digest")[1] and "kept" not in cli("digest")[1]
