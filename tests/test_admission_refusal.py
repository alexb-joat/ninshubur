"""A configured source is fetched only while it has a current admission record: every path refuses without one."""
from __future__ import annotations

import json

import pytest

from ninshubur import admission
from ninshubur.db import connect
from ninshubur.look import preflight
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, SAMPLES, Env, write_config, write_profiles
from tests.test_admission_cli import cli  # noqa: F401  (the fixture: the real command line over the sample responses)

TWO = {k: DEFAULT_SOURCES[k] for k in ("confs", "acme-jobs")}


@pytest.fixture
def run(home, capsys, monkeypatch):
    """`ninshubur ...` over the replay samples, for the paths that don't need a source test first."""
    from ninshubur.__main__ import main
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_profiles(home)

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


def policy_events(home, name: str) -> list[dict]:
    path = home / "logs" / "policy.jsonl"
    lines = [json.loads(x) for x in path.read_text().splitlines()] if path.is_file() else []
    return [e for e in lines if e.get("event") == name]


def test_run_refuses_a_source_with_a_full_trust_block_and_no_record(run, home):
    write_config(home, TWO, admit=False)
    code, out = run("run", "--replay", str(SAMPLES))
    assert code == 0
    for name in TWO:
        line = next(ln for ln in out.splitlines() if ln.startswith(name))
        assert f"source {name} has no current admission record" in line and f"`ninshubur sources test {name}`" in line
        assert "fetched 0" in line
    conn = connect(home)
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    conn.close()
    assert not (home / "logs" / "fetch.jsonl").exists()  # nothing was asked of the network


def test_run_one_source_refuses_it_too(run, home):
    write_config(home, TWO, admit=False)
    code, out = run("run", "--source", "acme-jobs", "--force", "--replay", str(SAMPLES))
    assert "source acme-jobs has no current admission record" in out and not (home / "logs" / "fetch.jsonl").exists()


def test_a_source_whose_trust_block_changed_after_its_record_is_refused(run, home):
    write_config(home, TWO)
    code, out = run("run", "--force", "--replay", str(SAMPLES))
    assert code == 0 and "no current admission record" not in out
    changed = {**TWO, "acme-jobs": {**TWO["acme-jobs"], "trust": {**TWO["acme-jobs"]["trust"], "owner": "Another Owner"}}}
    write_config(home, changed, admit=False)
    code, out = run("run", "--force", "--replay", str(SAMPLES))
    assert "source acme-jobs has no current admission record" in out
    assert "source confs has no current admission record" not in out  # the untouched source goes on


def test_run_fetches_a_source_after_sources_test_passes(cli, home):  # noqa: F811
    write_config(home, TWO, admit=False)
    code, out = cli("run", "--force")
    assert "no current admission record" in out
    assert cli("sources", "test", "acme-jobs")[0] == 0
    code, out = cli("run", "--force")
    assert "source acme-jobs has no current admission record" not in out
    assert "source confs has no current admission record" in out  # only the tested one was let in
    acme = next(ln for ln in out.splitlines() if ln.startswith("acme-jobs"))
    assert "fetched 1" in acme


def test_the_daemon_and_run_once_say_it_once_in_the_log_not_once_per_tick(home):
    write_config(home, TWO, admit=False)
    env = Env(home, SAMPLE_ROUTES, admit=False)
    for _ in range(3):
        reports = env.run_once(force=True)
        assert all(r.unadmitted and r.fetched == 0 for r in reports)
    assert env.seen.calls == []
    logged = policy_events(home, "source_not_admitted")
    assert sorted(e["source"] for e in logged) == ["acme-jobs", "confs"]  # one line each, however many ticks
    from tests.conftest import admit_sources
    admit_sources(env.conn, env.cfg)
    assert all(not r.unadmitted and r.fetched >= 1 for r in env.run_once(force=True))


def test_look_now_refuses_before_any_request(home):
    write_config(home, TWO, admit=False)
    conn = connect(home)
    pf = preflight(home, Env(home, {}, admit=False).cfg, conn, "acme-jobs", NOW)
    assert pf.code == "no_admission" and pf.refusal == admission.refusal("acme-jobs")
    from tests.conftest import admit_sources
    admit_sources(conn, Env(home, {}, admit=False).cfg)
    assert preflight(home, Env(home, {}, admit=False).cfg, conn, "acme-jobs", NOW).refusal is None
    conn.close()


def test_the_look_command_refuses_with_exit_2_and_the_fix(run, home):
    write_config(home, TWO, admit=False)
    code, out = run("look", "acme-jobs", "--replay", str(SAMPLES))
    assert code == 2 and "`ninshubur sources test acme-jobs`" in out
    assert not (home / "logs" / "fetch.jsonl").exists()


def test_lookup_refuses_a_source_without_a_record(run, home):
    write_config(home, {**TWO, "event-sites": DEFAULT_SOURCES["event-sites"]})
    assert run("run", "--force", "--replay", str(SAMPLES))[0] == 0  # the events come from the confs source
    es = DEFAULT_SOURCES["event-sites"]
    reviewed_again = {**es, "trust": {**es["trust"], "owner": "Another Owner"}}  # the trust block changed after its record
    write_config(home, {**TWO, "event-sites": reviewed_again}, admit=False)
    code, out = run("lookup", "PyCon", "--dry-run", "--replay", str(SAMPLES))
    assert code == 2 and "source event-sites has no current admission record" in out
    write_config(home, {**TWO, "event-sites": reviewed_again})
    code, out = run("lookup", "PyCon", "--dry-run", "--replay", str(SAMPLES))
    assert code == 0 and "no current admission record" not in out


def test_status_and_check_name_the_unadmitted_source_and_check_still_passes(run, home):
    write_config(home, TWO, admit=False)
    code, out = run("status")
    assert code == 0 and "not admitted" in out and "acme-jobs" in out and "ninshubur sources test --all" in out
    code, out = run("check")
    assert code == 0 and out.rstrip().endswith("ok")  # a warning, like an overdue review; the exit code is as before
    line = next(ln for ln in out.splitlines() if "source acme-jobs" in ln)
    assert "NOT ADMITTED" in line and "`ninshubur sources test acme-jobs`" in line
    write_config(home, TWO)
    code, out = run("status")
    assert "not admitted" not in out
    assert "NOT ADMITTED" not in run("check")[1]
