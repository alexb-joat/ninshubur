# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""``ninshubur explore`` commands of lane E1: offer, queue, frontier, step (dry runs and the STOP file)."""
from __future__ import annotations

import re

import pytest

from ninshubur.__main__ import main
from ninshubur.explorer import store
from ninshubur.explorer.store import Candidate
from tests.conftest import NOW, write_config, write_profiles


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No CLI test may reach the network, even when a refusal it checks for regresses."""
    async def refuse(self, *a, **k):
        raise AssertionError("a CLI test tried to fetch")
    monkeypatch.setattr("ninshubur.explorer.gate.ExplorerGate.fetch", refuse)
    monkeypatch.setattr("ninshubur.explorer.gate.ExplorerGate.probe_soft404", refuse)


@pytest.fixture
def cli(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, admit=False)  # the explorer never opens main's database
    write_profiles(home)

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


def test_offer_dry_run_writes_nothing(cli, home):
    code, out = cli("explore", "offer", "--dry-run", "https://ex.org/a", "https://127.0.0.1/")
    assert code == 0 and "would queue" in out and "refused: url_ip_literal" in out
    assert not (home / "explorer" / "logs" / "explorer.jsonl").exists()
    code, out = cli("explore", "frontier")
    assert "urls:  none" in out
    code, out = cli("explore", "offer", "https://ex.org/a")
    assert code == 0 and "queued" in out
    code, out = cli("explore", "offer", "https://127.0.0.1/")
    assert code == 1  # every URL refused


def test_queue_offers_candidates_once_and_skips_boards(cli, home):
    conn = store.connect(home)
    store.add_candidates(conn, [Candidate("https://one.example/", "logged_link", "src"),
                                Candidate("https://two.example/x", "hn", "hn-algolia"),
                                Candidate("https://boards-api.greenhouse.io/v1/boards/acme/jobs", "board", "probe")], NOW)
    conn.close()
    code, out = cli("explore", "queue", "--dry-run")
    assert "2 candidates would be offered: queued 2" in out
    code, out = cli("explore", "queue")
    assert "2 candidates were offered: queued 2" in out
    code, out = cli("explore", "queue")
    assert "0 candidates were offered" in out


def test_step_dry_run_sends_nothing_and_stop_refuses(cli, home):
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "step", "--dry-run")
    assert code == 0 and "would fetch https://ex.org/a" in out and "nothing was sent" in out
    (home / "explorer" / "STOP").write_text("")
    code, out = cli("explore", "step")
    assert code == 2 and "explorer is stopped" in out and "explore resume" in out


def test_frontier_lists_caps_and_stopped_sites(cli, home):
    from ninshubur.explorer.frontier import Frontier
    from ninshubur.policy import Policy
    conn = store.connect(home)
    Frontier(conn, Policy.load(home), home).stop_site("maze.example", "near_duplicates: 9 of the last 10 pages")
    conn.close()
    code, out = cli("explore", "frontier")
    assert "stopped maze.example: near_duplicates" in out and "caps: 4 hosts" in out


# -- lane E2: run, sites, check ------------------------------------------------------------------------------------
def test_run_dry_run_lists_pages_and_their_probes_and_sends_nothing(cli, home, monkeypatch):
    monkeypatch.setattr("ninshubur.explorer.sandbox.shutil.which", lambda name: "/usr/bin/bwrap")  # never started here
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "run", "--dry-run")
    assert code == 0 and "would fetch https://ex.org/a (+ soft-404 probe)" in out and "nothing was sent" in out
    (home / "explorer" / "STOP").write_text("test")
    code, out = cli("explore", "run")
    assert code == 2 and "explore resume" in out


def test_run_refuses_without_the_sandbox(cli, home, monkeypatch):
    monkeypatch.setattr("ninshubur.explorer.sandbox.shutil.which", lambda name: None)
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "run")
    assert code == 2 and "install bubblewrap" in out and "nothing is fetched" in out
    code, out = cli("explore", "check")
    assert code == 2 and "install bubblewrap" in out


def test_sites_counts_every_rung(cli, home):
    cli("explore", "offer", "https://ex.org/a", "https://two.example/b")
    code, out = cli("explore", "sites")
    assert code == 0 and "candidate 2" in out and "admitted 0" in out and "ex.org" in out
    code, out = cli("explore", "sites", "--stage", "stopped")
    assert code == 0 and "ex.org" not in out


def test_inbox_dry_run_counts_and_the_real_read_stores_held(cli, home):
    from ninshubur.explorer.handoff import Writer
    from ninshubur.logs import JsonlLog
    Writer(home, JsonlLog(home / "x.jsonl"), now=lambda: NOW).write([
        {"type": "event", "name": "PyDay", "url": "", "start": "2027-05-01", "end": "", "place": "", "org": "",
         "site": "one.example", "page": "https://one.example/", "stage": "trial", "taint": []}])
    code, out = cli("explore", "inbox", "--dry-run")
    assert code == 0 and "1 would be stored" in out
    code, out = cli("explore", "inbox")
    assert code == 0 and "1 stored (held, Tier 3" in out
    code, out = cli("explore", "inbox")
    assert "0 lines" in out


# -- lane E2: the kill switch and status ---------------------------------------------------------------------------
def test_stop_resume_and_status_round_trip(cli, home):
    from ninshubur.logs import read_jsonl
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "status")
    assert code == 0 and "running (no STOP file)" in out and "candidate 1" in out and "in the last 24 h" in out
    code, out = cli("explore", "stop", "--reason", "odd traffic")
    assert code == 0 and "stopped: odd traffic" in out and "systemctl --user stop" in out
    code, out = cli("explore", "stop", "--reason", "second")
    assert "already stopped" in out and "odd traffic" in out
    code, out = cli("explore", "run")
    assert code == 2 and "by alex" in out and "odd traffic" in out
    code, out = cli("explore", "status")
    assert "stopped (by alex" in out
    code, out = cli("explore", "resume", "--dry-run")
    assert "would start it again" in out and (home / "explorer" / "STOP").exists()
    code, out = cli("explore", "resume")
    assert code == 0 and "resumed; it was stopped by alex: odd traffic" in out and not (home / "explorer" / "STOP").exists()
    code, out = cli("explore", "resume")
    assert "isn't stopped" in out
    events = [e["event"] for e in read_jsonl(home / "explorer" / "logs" / "explorer.jsonl")]
    assert events.count("stopped") == 1 and events.count("resumed") == 1


def test_run_refuses_when_tripped(cli, home):
    import json

    from ninshubur.explorer.killswitch import read_stop
    from ninshubur.explorer.tripwire import log_path
    from tests.conftest import NOW
    p = log_path(home)
    p.parent.mkdir(parents=True)
    p.write_text("".join(json.dumps({"event": "ssrf_attempt", "via": "connect", "site": f"s{i}.example",
                                     "at": NOW - 60 * i}) + "\n" for i in range(3)))
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "status")
    assert "3 of 3 attempts" in out
    code, out = cli("explore", "run")
    assert code == 2 and "tripwire: 3 attempts" in out and read_stop(home)["by"] == "tripwire"


def test_the_main_status_says_the_explorer_is_stopped_until_it_resumes(cli, home):
    # 24 Nov to 1 Dec 2026 the tripwire held the explorer stopped while `ninshubur status` said nothing about it.
    from ninshubur.explorer.killswitch import stop
    code, out = cli("status")
    assert code == 0 and "explorer is stopped" not in out
    stop(home, "tripwire: 3 attempts to reach denied addresses in 24 h (a.example)", by="tripwire", now=NOW)
    code, out = cli("status")
    line = next(ln for ln in out.splitlines() if "explorer is stopped" in ln)
    assert code == 0 and "by tripwire" in line and "a.example" in line
    assert "`ninshubur explore resume`" in line and "`ninshubur explore status`" in line
    cli("explore", "resume")
    assert "explorer is stopped" not in cli("status")[1]


def test_status_lists_the_attempts_that_tripped_it(cli, home):
    import json

    from ninshubur.explorer.tripwire import log_path
    p = log_path(home)
    p.parent.mkdir(parents=True)
    urls = ["https://user:pw@a.example/login?token=s3cret", "https://b.example/go", "https://c.example/\x1b[2Jx"]
    p.write_text("".join(json.dumps({"event": "ssrf_attempt", "via": "redirect" if i == 1 else "connect", "url": u,
                                     "site": u.split("/")[2].rpartition("@")[2], "at": NOW - 600 + 60 * i}) + "\n"
                         for i, u in enumerate(urls)))
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "status")
    assert "tripped:" not in out  # not tripped yet: nothing to list
    cli("explore", "run")
    code, out = cli("explore", "status")
    lines = out.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith("tripped:"))
    assert lines[i] == "tripped:  these 3 attempts stopped it, oldest first:"
    assert [re.sub(" {2,}", "  ", line.strip()).split("  ", 1)[1] for line in lines[i + 1:i + 4]] == [
        "a.example  by connect  a.example/login?…", "b.example  by redirect  b.example/go", "c.example  by connect  c.example/ [2Jx"]
    assert "s3cret" not in out and "pw@" not in out and "\x1b" not in out
    cli("explore", "resume")
    code, out = cli("explore", "status")
    assert "tripped:" not in out  # closed again: the count line says where the next trip stands


def test_status_says_when_the_attempts_cannot_be_listed(cli, home):
    from ninshubur.explorer.killswitch import stop
    from ninshubur.explorer.tripwire import log_path
    cli("explore", "offer", "https://ex.org/a")
    stop(home, "tripwire: 3 attempts", by="tripwire", now=NOW)  # its log line written; the attempts never were
    code, out = cli("explore", "status")
    assert code == 0 and "tripped:  the attempts that stopped it are not in the log" in out
    log_path(home).chmod(0)
    try:
        code, out = cli("explore", "status")
        assert code == 0 and "the attempts that stopped it can't be listed (can't read" in out
    finally:
        log_path(home).chmod(0o600)


def test_run_refuses_over_the_disk_quota(cli, home):
    (home / "policy.yaml").write_text("explorer:\n  disk_quota_bytes: 4000\n")  # a user policy may tighten it
    cli("explore", "offer", "https://ex.org/a")
    (home / "explorer" / "big.bin").write_bytes(b"x" * 5000)
    code, out = cli("explore", "run")
    assert code == 2 and "over disk_quota_bytes 4,000" in out
    code, out = cli("explore", "status")
    assert "of 4,000 bytes in" in out


def test_the_first_run_over_the_disk_quota_writes_the_stop_file_and_a_dry_run_writes_nothing(cli, home):
    from ninshubur.explorer.killswitch import read_stop
    (home / "policy.yaml").write_text("explorer:\n  disk_quota_bytes: 4000\n")
    cli("explore", "offer", "https://ex.org/a")
    (home / "explorer" / "big.bin").write_bytes(b"x" * 5000)
    code, out = cli("explore", "run", "--dry-run")
    assert code == 2 and "over disk_quota_bytes 4,000" in out and read_stop(home) is None
    code, out = cli("explore", "run")
    note = read_stop(home)
    assert code == 2 and note["by"] == "stopcodes" and note["reason"].startswith("disk_quota: 1 run ended on it")
    assert "stopped for Alex: disk_quota" in out and "explore resume" in out


def test_the_explorers_own_commands_never_open_mains_database(cli, home):
    """Its service can write only the explorer folder: run, check, status, stop and resume must not need ninshubur.db."""
    for args in (("explore", "status"), ("explore", "stop"), ("explore", "resume"), ("explore", "run", "--dry-run")):
        cli(*args)
        assert not (home / "ninshubur.db").exists(), args
    cli("explore", "inbox", "--dry-run")  # main's side of the handoff does open it
    assert (home / "ninshubur.db").exists()


def test_check_names_the_interpreter_folder_under_home(cli, home, monkeypatch, tmp_path):
    """A uv or pyenv Python under $HOME: the home row says "interpreter only" and the bound folder is shown with ~."""
    fake_home = tmp_path / "u"
    prefix = str(fake_home / ".local/share/uv/python/cpython-3.12.7-linux-x86_64-gnu")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setattr("ninshubur.explorer.sandbox.shutil.which", lambda name: "/usr/bin/bwrap")  # never started here

    def canned(self, paths):
        inside = {str(p): "absent" for p in paths} | {str(fake_home): "interpreter only"}
        return {"inside": {"paths": inside, "loopback": "ConnectionRefusedError", "internet": "unreachable", "env": []},
                "control": {"paths": {str(p): "readable" for p in paths}, "loopback": "reached", "env": ["A"]},
                "fenced": True, "control_ok": True, "prefix": prefix}
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.self_test", canned)
    code, out = cli("explore", "check")
    row = next(line for line in out.splitlines() if line.startswith("~ "))
    assert row.split()[:4] == ["~", "interpreter", "only", "readable"], out  # inside the sandbox, then the control
    assert "interpreter: ~/.local/share/uv/python/cpython-3.12.7-linux-x86_64-gnu (its own folder, bound read-only)" in out
    assert code == 0 and "fenced: nothing of home but the interpreter's own folder" in out


# -- the three hooks of the stop follow-up --------------------------------------------------------------------------
def test_a_jumped_clock_exits_zero_like_an_offline_machine():
    from ninshubur.explorer.cli import run_exit
    from ninshubur.explorer.cycle import CLOCK_JUMP, NO_BUDGET, OFFLINE, CycleReport
    assert run_exit(CycleReport(halted=CLOCK_JUMP)) == 0 and run_exit(CycleReport(halted=OFFLINE)) == 0
    assert run_exit(CycleReport(halted=NO_BUDGET)) == 2  # the others still show as a failed unit


def test_the_run_whose_jumped_clock_wrote_the_stop_file_exits_2():
    """Review, 2 Dec: the capped clock_jump run is the only one that can show the stop; later ticks are skipped."""
    from ninshubur.explorer.cli import run_exit
    from ninshubur.explorer.cycle import CLOCK_JUMP, CycleReport
    assert run_exit(CycleReport(halted=CLOCK_JUMP, stopped_for_alex="clock_jump: 3 runs in a row")) == 2


def test_a_run_that_cannot_sandbox_counts_toward_the_cap_and_the_cap_writes_the_stop_file(cli, home, monkeypatch):
    import json

    from ninshubur import stopcodes
    from ninshubur.explorer.killswitch import read_stop
    monkeypatch.setattr("ninshubur.explorer.sandbox.shutil.which", lambda name: None)
    cap = stopcodes.TABLE["sandbox_unavailable"].cap
    streak = home / "explorer" / "halt-streak.json"
    cli("explore", "run", "--dry-run")  # a dry run counts nothing
    assert not streak.exists()
    for n in range(1, cap):
        code, out = cli("explore", "run")
        assert code == 2 and read_stop(home) is None
        assert json.loads(streak.read_text())["sandbox_unavailable"]["n"] == n
    code, out = cli("explore", "run")
    note = read_stop(home)
    assert code == 2 and note["by"] == "stopcodes" and "sandbox_unavailable" in note["reason"]
    assert "stopped for Alex" in out and "explore resume" in out
    assert "sandbox_unavailable" not in json.loads(streak.read_text())


def test_run_says_so_when_its_halt_wrote_the_stop_file(cli, home, monkeypatch):
    from ninshubur.explorer.cycle import CycleReport
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)

    async def cycle(*a, **k):
        return CycleReport(halted="made-up halt", stopped_for_alex="clock_jump: 3 runs in a row ended on it; stopped for Alex (x)")
    monkeypatch.setattr("ninshubur.explorer.cycle.run_cycle", cycle)
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "run")
    assert code == 2 and "stopped for Alex: clock_jump: 3 runs in a row" in out and "explore resume" in out


def test_a_run_that_cannot_count_the_tripwire_counts_one_halt_not_two(cli, home):
    import json

    from ninshubur.explorer.tripwire import log_path
    log_path(home).mkdir(parents=True)  # a directory where the log should be: unreadable
    code, out = cli("explore", "run")
    assert code == 2 and "tripwire can't count" in out
    assert json.loads((home / "explorer" / "halt-streak.json").read_text())["tripwire_unreadable"]["n"] == 1
