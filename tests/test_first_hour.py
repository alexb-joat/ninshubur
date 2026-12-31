# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a person meets in the first hour: a message names the real reason and the next step, a mistyped option is told
apart from a crash, an installer asked for help installs nothing, and the docs name commands, tabs and numbers the code has."""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import httpx
import pytest

from ninshubur import score
from ninshubur.__main__ import build_parser, main, use_replay
from ninshubur.config import DEFAULTS, load_config
from ninshubur.schedule import BROKEN_AFTER
from tests.conftest import NOW, SAMPLES, Seen, make_transport, needs_linux, public_resolver, trust, write_config, write_profiles

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
USAGE = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")


@pytest.fixture
def cli(home, capsys, monkeypatch):
    monkeypatch.chdir(home)  # config.yaml of the folder the tests run in must not be found
    for k in ("NINSHUBUR_CONFIG", "NINSHUBUR_PROFILES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)  # the replay samples' own week

    def call(*args: str) -> tuple[int, str]:
        try:
            code = main(list(args))
        except SystemExit as e:  # argparse: a mistyped option
            code = e.code
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


@pytest.fixture
def ran(cli, home):
    write_config(home)
    write_profiles(home)
    assert cli("run", "--replay", str(SAMPLES))[0] == 0
    return cli


# --- suggest -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["soon", "", "h", "-5m", "0", "nan", "infh", "1h30m"])
def test_a_plan_that_is_no_length_of_time_is_refused_in_one_line(cli, home, bad):
    write_config(home)
    code, out = cli("suggest", f"--plan={bad}")
    assert code == 2 and "45m" in out and "2h" in out and "Traceback" not in out


@pytest.mark.parametrize("text, minutes", [("45m", 45), ("45", 45), ("2h", 120), ("1.5h", 90), (" 30M ", 30)])
def test_a_plan_takes_minutes_and_hours(text, minutes):
    assert build_parser().parse_args(["suggest", "--plan", text]).plan == minutes


@pytest.mark.parametrize("bad", ["0", "-1", "x"])
def test_a_list_of_no_places_is_refused(cli, home, bad):
    write_config(home)
    code, out = cli("suggest", f"--top={bad}")
    assert code == 2 and "1 or more" in out


def test_before_any_run_suggest_says_what_to_do_first(cli, home):
    write_config(home)
    assert cli("suggest") == (0, "no suggestions yet; run `ninshubur run` first\n")


def test_sources_waiting_for_admission_are_named_as_the_reason_there_is_nothing(cli, home):
    write_config(home, admit=False)
    code, out = cli("suggest")
    assert code == 0 and "ninshubur sources test --all" in out and "then `ninshubur run`" in out


def test_an_unknown_profile_is_refused_as_export_refuses_it(ran):
    code, out = ran("suggest", "--profile", "nope")
    assert code == 2 and out == "unknown profile 'nope'; known: agency-eu\n"
    assert ran("suggest", "--profile", "nope", "--json")[0] == 2


def test_an_empty_list_after_a_run_names_its_real_reason(ran):
    code, out = ran("suggest", "--plan", "1m", "--kind", "conference_prospecting")
    assert code == 0 and re.search(r"no suggestion fits in 1 min; the shortest takes \d+ min", out)
    code, out = ran("suggest", "--kind", "nope")
    assert code == 0 and re.search(r"no new suggestions of kind nope; \d+ new without that filter", out)
    assert "ninshubur run" not in out


def test_an_empty_held_list_does_not_ask_for_a_run(cli, home):
    write_config(home)
    assert cli("suggest", "--held") == (0, "no suggestions held\n")


def test_a_queue_that_was_decided_says_so(ran, home):
    from ninshubur.db import connect
    conn = connect(home)
    conn.execute("UPDATE suggestions SET status='dismissed'")
    conn.commit()
    conn.close()
    code, out = ran("suggest")
    assert code == 0 and re.search(r"no new suggestions; the others are: dismissed \d+", out)


def test_a_run_that_matched_no_profile_points_to_the_profile_check(cli, home):
    write_config(home)
    assert cli("run", "--replay", str(SAMPLES))[0] == 0
    code, out = cli("suggest")
    assert code == 0 and "ninshubur profiles check" in out and "run` first" not in out


# --- nothing configured ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("args", [("run",), ("sources", "list")])
def test_an_empty_configuration_is_named(cli, args):
    code, out = cli(*args)
    assert code == 0 and "no sources configured" in out and "https://github.com/alexb-joat/ninshubur/blob/main/config.example.yaml" in out
    assert "nothing due" not in out


@pytest.mark.parametrize("args", [("profiles",), ("profiles", "check")])
def test_no_profiles_says_where_the_example_file_is(cli, args):
    code, out = cli(*args)
    assert code == 1 and "https://github.com/alexb-joat/ninshubur/blob/main/profiles.example.yaml" in out


def test_an_unknown_source_is_named_without_stray_quotes(cli, home):
    write_config(home)
    assert cli("run", "--source", "nope") == (2, "unknown source 'nope'\n")


def test_an_unknown_adapter_is_named_without_stray_quotes(cli, home):
    write_config(home)
    code, out = cli("sources", "add", "x", "--adapter", "nope", "--tier", "1", "--owner", "o", "--owner-url", "https://o.example/",
                    "--terms-url", "https://o.example/t", "--licence", "l", "--rate-limit", "1/s", "--reviewed-by", "me")
    assert code == 2 and out.startswith("unknown adapter 'nope'; known: ")


# --- the installers ----------------------------------------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize("system", ["linux", "macos"])
@pytest.mark.parametrize("args, code", [(["--help"], 0), (["-h"], 0), (["--remvoe"], 2), (["--remove", "now"], 2)])
def test_an_installer_asked_for_help_or_mistyped_installs_and_removes_nothing(tmp_path, system, args, code):
    """Run on a copy that has a venv, with stand-ins for the service managers: nothing of this machine is touched."""
    repo, bin_, home = tmp_path / "repo", tmp_path / "bin", tmp_path / "home"
    script = repo / "deploy" / system / "install.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / "deploy" / system / "install.sh", script)
    home.mkdir()
    bin_.mkdir()
    python = repo / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    for stub in (python, bin_ / "systemctl", bin_ / "launchctl"):
        stub.write_text(f"#!/bin/sh\necho \"$0 $*\" >> '{tmp_path}/called'\n")
        stub.chmod(0o755)
    r = subprocess.run(["sh", str(script), *args], capture_output=True, text=True, timeout=10,
                       env={"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "HOME": str(home)})
    assert r.returncode == code, r.stderr
    assert "[--remove]" in (r.stdout if code == 0 else r.stderr)
    assert not list(home.iterdir()) and not (tmp_path / "called").exists()


# --- the docs ----------------------------------------------------------------------------------------------------------
def shell_lines(text: str) -> list[str]:
    blocks = re.findall(r"```bash\n(.*?)```", text, re.S)
    return [re.sub(r"\s+#.*$", "", x).strip() for b in blocks for x in b.splitlines() if x.strip()]


@pytest.mark.parametrize("name, text", [("README", README[README.index("## Quick start"):README.index("## The page")]),
                                        ("USAGE", USAGE[USAGE.index("## 1. Install"):USAGE.index("## 3. ")])])
def test_the_first_steps_admit_every_source_before_the_first_run(name, text):
    lines = shell_lines(text)
    assert "python3 -m venv" in "\n".join(lines) and "git@" not in text, name
    assert lines.index("ninshubur sources test --all") < lines.index("ninshubur run"), name
    assert "event-sites" in text, f"{name} says why one example source is refused the first time"


def test_every_command_the_docs_name_in_backticks_exists():
    known = next(a for a in build_parser()._actions if a.dest == "cmd").choices
    for rel, text in (("README.md", README), ("docs/USAGE.md", USAGE)):
        named = set(re.findall(r"`ninshubur ([a-z][a-z-]*)", text)) | {
            m.group(1) for x in shell_lines(text) if (m := re.match(r"ninshubur ([a-z][a-z-]*)", x))}
        assert named and not named - set(known), rel


def test_the_docs_name_every_tab_of_the_page():
    html = (ROOT / "ninshubur" / "static" / "index.html").read_text(encoding="utf-8")
    tabs = re.findall(r'<section class="[^"]*"[^>]* data-page="([a-z]+)"', html)
    words = {4: "four", 5: "five", 6: "six", 7: "seven"}
    tabs = ["overview", *tabs]  # the page itself: it has no section of its own
    for rel, text in (("README.md", README), ("docs/USAGE.md", USAGE)):
        line = text[text.index(f"The page has {words[len(tabs)]} tabs"):][:900]
        for tab in tabs:
            assert f"`#{tab}`" in line, f"{rel}: {tab}"


def test_the_guides_numbers_are_the_codes():
    assert f"| `timezone` | displayed times and the day they fall on | {DEFAULTS['timezone']} |" in USAGE
    assert f"times {score.PAGES_PER_RUN} (the pages a timer run may read" in USAGE


def test_the_readme_says_bench_needs_the_clone():
    quick = README[README.index("## Quick start"):README.index("## The page")]
    assert "after 0.3.1" not in quick
    assert "`bench` runs only from the clone" in quick


def test_no_list_item_of_the_readme_starts_twice():
    items = [x[:40] for x in README.splitlines() if x.startswith("- ")]
    assert len(items) == len(set(items))


# --- run and its sources -----------------------------------------------------------------------------------------------
def feed_source(url: str = "https://blog.example.com/feed.xml", **over) -> dict:
    return {"adapter": "feed", "params": {"feeds": [url]}, "trust": trust(2, "feed_entry.v1", "xml"), **over}


@pytest.fixture
def served(monkeypatch):
    """What invented sites answer to ``run --replay DIR``: (host, path) to a reply of ``make_transport``."""
    routes, seen = {("blog.example.com", "/robots.txt"): {"status": 404, "body": ""}}, Seen()
    monkeypatch.setattr("ninshubur.replay.replay_transport", lambda folder: make_transport(routes, seen))
    monkeypatch.setattr("ninshubur.replay.replay_resolver", public_resolver)
    return routes, seen


def test_a_paused_source_named_in_a_run_is_refused_and_nothing_is_asked(cli, home, served):
    write_config(home, sources={"studio-notes": feed_source(enabled=False)})
    code, out = cli("run", "--replay", "x", "--force", "--source", "studio-notes")
    assert code == 2 and out == ("refused: source studio-notes is paused; `ninshubur sources enable studio-notes` "
                                 "resumes it\n")
    assert served[1].calls == []


@pytest.mark.parametrize("answer, cause, step", [
    ({"status": 404, "body": ""}, "HTTP 404 from https://blog.example.com/feed.xml",
     "if the address is wrong, correct the source in config.yaml, then `ninshubur sources test x7`"),
    ({"status": 500, "body": ""}, "HTTP 500 from https://blog.example.com/feed.xml", "a run after the next date asks again")])
def test_the_run_line_names_the_answer_that_failed_and_the_next_step(cli, home, served, answer, cause, step):
    write_config(home, sources={"x7": feed_source()})
    served[0][("blog.example.com", "/feed.xml")] = answer
    code, out = cli("run", "--replay", "x")
    line = next(x for x in out.splitlines() if x.startswith("x7 "))
    assert code == 0 and "errors 1" in line and line.endswith(f" | {cause}; {step}")


def test_the_run_line_names_an_address_that_gave_no_answer(cli, home, served):
    def cut(request):
        raise httpx.ConnectError("no route")
    write_config(home, sources={"x7": feed_source()})
    served[0][("blog.example.com", "/feed.xml")] = cut
    line = next(x for x in cli("run", "--replay", "x")[1].splitlines() if x.startswith("x7 "))
    assert line.endswith(" | no answer from https://blog.example.com/feed.xml (ConnectError); a run after the next date asks again")


def test_an_address_that_failed_until_the_source_stopped_names_the_command_that_starts_it(cli, home, served, monkeypatch):
    write_config(home, sources={"x7": feed_source()})
    served[0][("blog.example.com", "/feed.xml")] = {"status": 404, "body": ""}

    def live(app, *answers):  # answers of the live site: unlike a replay's, they count
        use_replay(app, *answers)
        app.scheduler.replayed, app.scheduler.ingestor.replaying = None, False
    monkeypatch.setattr("ninshubur.__main__.use_replay", live)
    lines = []
    for n in range(BROKEN_AFTER):  # each run after the address's own wait has ended
        monkeypatch.setattr("ninshubur.__main__.time.time", lambda n=n: NOW + n * 8 * 86400)
        lines.append(cli("run", "--replay", "x", "--force")[1])
    assert "`ninshubur sources test x7`" in lines[0] and "health broken" in lines[-1]
    assert "then `ninshubur sources review x7 --clear`" in lines[-1]


def test_the_run_line_counts_the_failures_it_does_not_name(cli, home, served):
    source = feed_source()
    source["params"]["feeds"].append("https://blog.example.com/two.xml")
    write_config(home, sources={"x7": source})
    served[0][("blog.example.com", "*")] = {"status": 404, "body": ""}
    line = next(x for x in cli("run", "--replay", "x")[1].splitlines() if x.startswith("x7 "))
    assert "errors 2" in line and " | HTTP 404 from https://blog.example.com/feed.xml and 1 more; " in line


@pytest.mark.parametrize("value", [0, -5, "fast", True, "0", "nan", "", 0.001, float("nan"), float("inf"), [30]])
def test_a_tick_that_is_no_length_of_time_is_refused_in_one_line(cli, home, value):
    write_config(home, extra={"scheduler": {"tick_s": value}})
    for command in (("check",), ("run", "--daemon")):
        code, out = cli(*command)
        assert code == 3 and "Traceback" not in out and out.count("\n") == 1
        assert out.startswith("refusing to run: scheduler.tick_s in config.yaml must be a number of seconds, 1 or more, got ")
        assert "write for example `tick_s: 30`" in out


@pytest.mark.parametrize("value", [1, 2.5, 30, 86400, "30", " 2.5 "])
def test_a_tick_of_a_second_or_more_is_taken(cli, home, value):
    write_config(home, extra={"scheduler": {"tick_s": value}})
    assert cli("check")[0] == 0
    assert load_config(home).get("scheduler", "tick_s") == float(value)


def test_a_blank_tick_is_the_default(cli, home):
    (home / "config.yaml").write_text("scheduler:\n  tick_s:\n", encoding="utf-8")
    assert cli("check")[0] == 0 and cli("status", "--json")[0] == 0
    assert load_config(home).get("scheduler", "tick_s") == DEFAULTS["scheduler"]["tick_s"]


# --- files and folders that can't be used ------------------------------------------------------------------------------
def refused(got: tuple[int, str], *parts: str) -> None:
    """One plain line, exit code 3, and never a Python traceback."""
    code, out = got
    assert code == 3 and out.startswith("refusing to run: ") and out.count("\n") == 1 and "Traceback" not in out, out
    assert all(p in out for p in parts), out


@pytest.mark.parametrize("name", ["config.yaml", "profiles.yaml"])
@pytest.mark.parametrize("encoding", ["cp1252", "utf-16"])
def test_a_file_in_another_character_set_is_named_with_how_to_save_it(cli, home, name, encoding):
    (home / name).write_bytes("# written by André\n".encode(encoding))
    refused(cli("check"), str(home / name), "is not saved as UTF-8 (line 1 holds a character in another encoding)",
            "Save the file again as UTF-8")


UNREADABLE = {"cp1252": ("corroboration_value_usd: 0  # André\n".encode("cp1252"), "is not saved as UTF-8 (line 1 "),
              "utf-16": ("corroboration_value_usd: 0\n".encode("utf-16"), "is not saved as UTF-8 (line 1 "),
              "broken YAML": (b"corroboration_value_usd: 0\na: [1, 2\n", "cannot be read as YAML (line "),
              "a list": (b"- corroboration_value_usd\n", "must be a mapping")}


@pytest.mark.parametrize("damage", UNREADABLE)
def test_settings_that_cannot_be_read_are_refused_and_not_replaced_by_the_defaults(cli, home, damage):
    """With the file left out, a value the owner set to 0 would be the default 300 again."""
    data, said = UNREADABLE[damage]
    (home / "settings.yaml").write_bytes(data)
    for args in (("check",), ("status",), ("run", "--replay", "x"), ("settings", "list"),
                 ("settings", "apply", "base_value_usd.cfp_submit=900", "--yes"), ("settings", "undo")):
        refused(cli(*args), str(home / "settings.yaml"), said, "Save the file again as UTF-8" if "UTF-8" in said else "Correct")
    assert (home / "settings.yaml").read_bytes() == data
    code, out = cli("health")
    assert code == 1 and "settings_unreadable: settings.yaml " in out and said in out and "Traceback" not in out


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file rights that bind this user")
def test_settings_this_user_may_not_read_are_refused(cli, home):
    (home / "settings.yaml").write_text("corroboration_value_usd: 0\n", encoding="utf-8")
    (home / "settings.yaml").chmod(0)
    refused(cli("check"), str(home / "settings.yaml"), "Permission denied", "make the file readable")


@pytest.mark.parametrize("empty", ["", "# nothing yet\n", "{}", "[]"])
def test_empty_settings_are_none(cli, home, empty):
    (home / "settings.yaml").write_text(empty, encoding="utf-8")
    assert cli("check")[0] == 0 and cli("health")[0] == 0


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file rights that bind this user")
def test_an_env_file_this_user_may_not_read_gets_advice_about_that_file(cli, home, tmp_path, monkeypatch):
    here = tmp_path / "project"
    here.mkdir()
    monkeypatch.chdir(here)
    (here / ".env").write_text("SOME_KEY=1\n", encoding="utf-8")
    (here / ".env").chmod(0)
    got = cli("check")
    refused(got, f"cannot read {here / '.env'}: Permission denied", "make the file readable for you, or run ninshubur from another folder")
    assert "NINSHUBUR_HOME" not in got[1] and str(home) not in got[1]


@pytest.mark.parametrize("encoding", ["cp1252", "utf-16"])
def test_an_env_file_in_another_character_set_is_named_without_its_values(cli, home, encoding):
    (home / ".env").write_bytes("SOME_KEY=hunter2é\n".encode(encoding))
    (home / ".env").chmod(0o600)
    got = cli("check")
    refused(got, f"cannot read {home / '.env'}: it is not saved as UTF-8 (line 1 ", "Save the file again as UTF-8")
    assert "hunter2" not in got[1]


def test_a_file_outside_the_data_folder_gets_no_advice_about_the_folder(home, tmp_path):
    from ninshubur.__main__ import cannot_open
    assert "NINSHUBUR_HOME" in cannot_open(PermissionError(13, "Permission denied", str(home / "logs")), home)
    assert "NINSHUBUR_HOME" in cannot_open(PermissionError(13, "Permission denied", str(home.parent)), home)
    said = cannot_open(PermissionError(13, "Permission denied", str(tmp_path / "other" / "x")), home)
    assert "NINSHUBUR_HOME" not in said and str(tmp_path / "other" / "x") in said and "you may read and write it" in said


@pytest.mark.parametrize("encoding", ["cp1252", "utf-16"])
def test_boards_in_another_character_set_are_named_and_left_out(cli, home, encoding):
    """Left out, they only mean fewer fetches; the commands that write the file refuse (tests/test_boards.py)."""
    (home / "boards.yaml").write_bytes("# written by André\n".encode(encoding))
    code, out = cli("check")
    assert code == 0 and "Traceback" not in out and "boards.yaml" in out
    assert "it is not saved as UTF-8 (line 1 holds a character in another encoding). Save the file again as UTF-8" in out


@pytest.mark.parametrize("text, said", [
    ("sources: [a]", "sources must be a mapping (names with their settings under them), not a list"),
    ("sources: feed", "sources must be a mapping (names with their settings under them), not a line of text"),
    ("sources: {x7: {adapter: feed, trust: [a]}}", "source 'x7': trust must be a mapping (names with their settings under them), not a list")])
def test_a_list_where_names_belong_is_refused_in_config(cli, home, text, said):
    (home / "config.yaml").write_text(text, encoding="utf-8")
    refused(cli("check"), said)


@pytest.mark.parametrize("text", ["[a]", "profiles: [a]"])
def test_a_list_where_names_belong_is_refused_in_profiles(cli, home, text):
    (home / "profiles.yaml").write_text(text, encoding="utf-8")
    refused(cli("check"), "must be a mapping (names with their settings under them), not a list")


@pytest.mark.parametrize("empty", ["[]", "", "{}", "''", "false"])
def test_an_empty_list_of_sources_or_profiles_is_none_of_them(cli, home, monkeypatch, empty):
    """``sources: []`` is how a person writes "none yet"; the command that adds the first one works on it too."""
    (home / "config.yaml").write_text(f"sources: {empty}\n", encoding="utf-8")
    (home / "profiles.yaml").write_text(f"profiles: {empty}\n", encoding="utf-8")
    code, out = cli("check")
    assert code == 0 and "Traceback" not in out, out
    monkeypatch.setattr("ninshubur.__main__._test_source", lambda *a, **k: ([], None))
    monkeypatch.setattr("ninshubur.__main__.Policy.admitted", lambda checks: True)
    code, out = cli(*ADD)
    assert code == 0 and "admitted: x7" in out
    assert "x7" in cli("sources", "list")[1]


@pytest.mark.parametrize("where", ["taken", "taken/below"])
def test_a_data_folder_that_is_a_file_is_named(cli, tmp_path, monkeypatch, where):
    (tmp_path / "taken").write_text("a file", encoding="utf-8")
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / where))
    refused(cli("check"), str(tmp_path / where), "set NINSHUBUR_HOME to a folder you can write to")


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs folder rights that bind this user")
def test_a_data_folder_that_cannot_be_made_or_written_is_named(cli, home, tmp_path, monkeypatch):
    shut = tmp_path / "shut"
    shut.mkdir(mode=0o500)
    monkeypatch.setenv("NINSHUBUR_HOME", str(shut / "data"))
    refused(cli("check"), str(shut / "data"), "set NINSHUBUR_HOME to a folder you can write to")
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    assert cli("status")[0] == 0
    (home / "ninshubur.db").chmod(0o400)
    home.chmod(0o500)
    try:
        refused(cli("status"), str(home / "ninshubur.db"), "make the file and its folder writable")
    finally:
        home.chmod(0o700)


def test_a_file_that_is_no_database_is_named(cli, home):
    (home / "ninshubur.db").write_text("not a database at all, sorry", encoding="utf-8")
    refused(cli("status"), str(home / "ninshubur.db"), "file is not a database", "move the file away")


EXPLORE = ("status", "queue", "frontier", "yield", "candidates", "sites", "step --dry-run", "run --dry-run", "reopen a.example", "reach --dry-run")


def damage(path: Path) -> None:
    for f in path.parent.glob(path.name + "-*"):
        f.unlink()
    path.write_bytes(b"not a database, sorry " * 300)


@needs_linux
@pytest.mark.parametrize("command", EXPLORE)
def test_a_damaged_explorer_database_is_named_and_the_healthy_one_is_not(ran, home, command):
    from ninshubur.explorer import store
    store.connect(home).close()
    damage(home / "explorer" / "explorer.db")
    got = ran("explore", *command.split())
    refused(got, f"cannot read the database {home / 'explorer' / 'explorer.db'}: file is not a database", "move the file away")
    assert "ninshubur.db" not in got[1]
    assert ran("status")[0] == 0


@pytest.mark.parametrize("command", [("status",), ("suggest",), ("sources", "list")])
def test_a_damaged_main_database_is_named_beside_a_damaged_explorer_one(ran, home, command):
    (home / "explorer").mkdir(exist_ok=True)
    damage(home / "explorer" / "explorer.db")
    assert ran("status")[0] == 0  # the explorer's file is no concern of these commands
    damage(home / "ninshubur.db")
    got = ran(*command)
    refused(got, f"cannot read the database {home / 'ninshubur.db'}: file is not a database", "move the file away")
    assert "explorer.db" not in got[1]


@needs_linux
def test_with_both_databases_damaged_each_is_named(ran, home):
    from ninshubur.explorer import store
    store.connect(home).close()
    damage(home / "explorer" / "explorer.db")
    damage(home / "ninshubur.db")
    code, out = ran("explore", "status")  # it does not open ninshubur.db up front
    assert code == 3 and "Traceback" not in out and out.count("\n") == 2
    assert all(f"cannot read the database {p}: " in out for p in (home / "ninshubur.db", home / "explorer" / "explorer.db"))


def test_damage_no_database_shows_keeps_its_traceback(ran, home, monkeypatch):
    def fails(*a):
        e = sqlite3.DatabaseError("database disk image is malformed")
        e.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        raise e
    monkeypatch.setattr("ninshubur.__main__.status_summary", fails)
    with pytest.raises(sqlite3.DatabaseError):
        ran("status")


@pytest.mark.parametrize("code, step", [("SQLITE_FULL", "check that the disk has room"), ("SQLITE_BUSY", "try again when it has finished")])
def test_a_full_disk_or_a_busy_database_is_named(cli, home, monkeypatch, code, step):
    def fails(folder):
        e = sqlite3.OperationalError("no")
        e.sqlite_errorcode = getattr(sqlite3, code)
        raise e
    monkeypatch.setattr("ninshubur.__main__.connect", fails)
    refused(cli("status"), str(home / "ninshubur.db"), step)


def test_a_bug_in_opening_the_database_still_shows_where_it_is(cli, home, monkeypatch):
    def fails(folder):
        raise sqlite3.OperationalError("no such column: x")
    monkeypatch.setattr("ninshubur.__main__.connect", fails)
    with pytest.raises(sqlite3.OperationalError):
        cli("status")


# --- sources add and the config's place --------------------------------------------------------------------------------
ADD = ("sources", "add", "x7", "--adapter", "feed", "--tier", "2", "--owner", "Studio Notes", "--owner-url", "https://blog.example.com/about",
       "--terms-url", "https://blog.example.com/terms", "--licence", "MIT", "--rate-limit", "1 req/s", "--reviewed-by", "sam",
       "--param", "feeds=[https://blog.example.com/feed.xml]")


@pytest.mark.parametrize("extra, said", [
    (("--schema", "nope"), "--schema nope is not one adapter feed writes; use feed_entry.v1, or leave --schema out"),
    (("--review-every-days", "0"), "--review-every-days must be 1 or more, got 0; leave it out for the tier's own 90 days"),
    (("--review-every-days", "-3"), "--review-every-days must be 1 or more, got -3")])
def test_what_check_would_reject_is_refused_when_the_source_is_added(cli, home, monkeypatch, extra, said):
    monkeypatch.setattr("ninshubur.__main__._test_source", lambda *a, **k: pytest.fail("the site was asked"))
    code, out = cli(*ADD, *extra)
    assert code == 2 and said in out and not (home / "config.yaml").exists()


def test_a_config_named_in_the_environment_that_is_not_there_is_refused(cli, home, tmp_path, monkeypatch):
    write_config(home)
    monkeypatch.setenv("NINSHUBUR_CONFIG", str(tmp_path / "sub" / "config.yaml"))
    for command in (("check",), ADD):
        refused(cli(*command), f"NINSHUBUR_CONFIG names {tmp_path / 'sub' / 'config.yaml'}, and there is no such file",
                "correct the path, or unset NINSHUBUR_CONFIG")
    monkeypatch.setenv("NINSHUBUR_CONFIG", "")
    assert cli("check")[0] == 0


# --- nothing to run ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("args", [("run",), ("run", "--force")])
def test_a_run_with_every_source_paused_says_so(cli, home, args):
    write_config(home, sources={"x7": feed_source(enabled=False), "x8": feed_source(enabled=False)})
    code, out = cli(*args)
    assert code == 0 and "every source is paused; `ninshubur sources enable NAME` resumes one" in out and "nothing due" not in out


def test_a_forced_run_with_nothing_to_ask_does_not_advise_force(cli, home, served):
    from ninshubur.db import connect
    write_config(home, sources={"x7": feed_source()})
    assert cli("run", "--replay", "x")[0] == 0
    conn = connect(home)
    conn.execute("UPDATE sources SET health='quarantined' WHERE name='x7'")
    conn.close()
    code, out = cli("run", "--force")
    assert code == 0 and "--force" not in out and "no source can run now; `ninshubur status` says why for each" in out
    assert "quarantined" in cli("status")[1]


def test_health_does_not_say_ok_while_policy_yaml_is_refused(cli, home):
    """The page and ``/healthz`` carry this line too, so it names neither the folder nor anything in the file."""
    for text in ("fetch:\n  hosts: [invented-client.example\n", "fetch: {denied_hosts: ['my invented client']}\n"):
        (home / "policy.yaml").write_text(text, encoding="utf-8")
        assert cli("check")[0] == 3
        code, out = cli("health")
        assert code == 1 and "policy_unreadable: policy.yaml is refused" in out and "`ninshubur check`" in out and "Traceback" not in out
        assert str(home) not in out and "invented" not in out


SHAPES = {"a company as a bare name": ("target_companies: [Acme]", "target_companies must be a list of {name: ...} entries"),
          "a tool as a bare name": ("tools_in_use: [claude]", "tools_in_use must be a list of {provider: ...} entries"),
          "a threshold in words": ("thresholds: {relevance: high}", "thresholds.relevance must be a number"),
          "a weight in words": ("weights: {cfp_submit: high}", "weights.cfp_submit must be a number"),
          "thresholds as a list": ("thresholds: [0.5]", "thresholds must be a mapping"),
          "places as a list": ("geos: [Lisbon]", "geos must be a mapping"),
          "tiers as a word": ("tiers: b", "tiers must be a mapping")}


def test_health_does_not_say_ok_while_config_yaml_is_refused(cli, home):
    (home / "config.yaml").write_text("budgets: {daily_human_minutes: invented}\n", encoding="utf-8")
    assert cli("check")[0] == 3
    code, out = cli("health")
    assert code == 1 and "config_unreadable: config.yaml is refused" in out and "policy_unreadable" not in out
    assert str(home) not in out and "invented" not in out


def test_a_broken_settings_file_gets_its_own_line_only(cli, home):
    (home / "settings.yaml").write_text("relevance: [1, 2\n", encoding="utf-8")
    code, out = cli("health")
    assert code == 1 and "settings_unreadable" in out and "config_unreadable" not in out


def test_an_empty_profile_entry_is_empty_whatever_its_shape(cli, home):
    lines = "".join(f"    {k}\n" for k in ("geos: []", "tiers: []", "thresholds: []", "weights: ''", "target_companies: {}", "tools_in_use: {}"))
    (home / "profiles.yaml").write_text(f"profiles:\n  me:\n{lines}", encoding="utf-8")
    code, out = cli("profiles", "check")
    assert code == 0 and "must be" not in out, out


@pytest.mark.parametrize("shape", SHAPES)
def test_a_profile_entry_of_the_wrong_shape_is_named_in_one_line(cli, home, shape):
    line, said = SHAPES[shape]
    (home / "profiles.yaml").write_text(f"profiles:\n  me:\n    {line}\n", encoding="utf-8")
    refused(cli("profiles", "check"), "profile me: ", said)


@pytest.mark.parametrize("value", ["lots", "-5", ".nan", "true", "[45]"])
def test_a_daily_review_budget_that_is_no_number_of_minutes_is_refused(cli, home, value):
    (home / "config.yaml").write_text(f"budgets: {{daily_human_minutes: {value}}}\n", encoding="utf-8")
    refused(cli("check"), "budgets.daily_human_minutes in config.yaml must be a number of minutes, 0 or more")


@pytest.mark.parametrize("line", ["budgets: {daily_human_minutes: '45'}", "budgets: {daily_human_minutes:}", "budgets: {daily_human_minutes: 0}"])
def test_a_daily_review_budget_written_another_way_is_still_taken(cli, home, line):
    (home / "config.yaml").write_text(line + "\n", encoding="utf-8")
    code, out = cli("budget")
    assert code == 0 and "None" not in out, out


def test_check_names_a_key_of_config_yaml_that_nothing_reads(cli, home):
    (home / "config.yaml").write_text("budgtes: {daily_human_minutes: 5}\nserve: {port: 8791}\nretention_months: 12\n", encoding="utf-8")
    code, out = cli("check")
    assert code == 0 and "  note: ignored budgtes: not a key of config.yaml\n" in out and out.count("note: ignored") == 1, out
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    (home / "config.yaml").write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    assert "note: ignored" not in cli("check")[1]
