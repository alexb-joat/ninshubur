# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""A configured source is fetched only while it has a current admission record: every path refuses without one."""
from __future__ import annotations

import json

import pytest

from ninshubur import admission
from ninshubur.db import connect
from ninshubur.look import preflight
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, SAMPLES, Env, make_transport, public_resolver, write_config, write_profiles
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


def test_run_refuses_a_source_with_a_full_trust_block_and_no_record(cli, home):  # noqa: F811
    write_config(home, TWO, admit=False)
    code, out = cli("run")
    assert code == 0
    for name in TWO:
        line = next(ln for ln in out.splitlines() if ln.startswith(name))
        assert f"source {name} has no current admission record" in line and f"`ninshubur sources test {name}`" in line
        assert "fetched 0" in line
    conn = connect(home)
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    conn.close()
    assert not (home / "logs" / "fetch.jsonl").exists()  # nothing was asked of the network


def test_run_one_source_refuses_it_too(cli, home):  # noqa: F811
    write_config(home, TWO, admit=False)
    code, out = cli("run", "--source", "acme-jobs", "--force")
    assert "source acme-jobs has no current admission record" in out and not (home / "logs" / "fetch.jsonl").exists()


def test_a_source_whose_trust_block_changed_after_its_record_is_refused(cli, home):  # noqa: F811
    write_config(home, TWO)
    code, out = cli("run", "--force")
    assert code == 0 and "no current admission record" not in out
    changed = {**TWO, "acme-jobs": {**TWO["acme-jobs"], "trust": {**TWO["acme-jobs"]["trust"], "owner": "Another Owner"}}}
    write_config(home, changed, admit=False)
    code, out = cli("run", "--force")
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


def test_lookup_refuses_a_source_without_a_record(cli, home):  # noqa: F811
    write_config(home, {**TWO, "event-sites": DEFAULT_SOURCES["event-sites"]})
    assert cli("run", "--force")[0] == 0  # the events come from the confs source
    es = DEFAULT_SOURCES["event-sites"]
    reviewed_again = {**es, "trust": {**es["trust"], "owner": "Another Owner"}}  # the trust block changed after its record
    write_config(home, {**TWO, "event-sites": reviewed_again}, admit=False)
    code, out = cli("lookup", "PyCon", "--dry-run")
    assert code == 2 and "source event-sites has no current admission record" in out
    write_config(home, {**TWO, "event-sites": reviewed_again})
    code, out = cli("lookup", "PyCon", "--dry-run")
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


def test_a_replay_run_needs_no_record_and_writes_none(run, home):
    """The README's offline line: a replay serves local files and opens no connection, so the gate lets it through,
    and it admits nothing: the next live run is still refused."""
    write_config(home, TWO, admit=False)
    code, out = run("run", "--replay", str(SAMPLES))
    assert code == 0 and "no current admission record" not in out
    assert "fetched 1" in next(ln for ln in out.splitlines() if ln.startswith("acme-jobs"))
    conn = connect(home)
    assert conn.execute("SELECT COUNT(*) FROM admissions").fetchone()[0] == 0
    conn.close()
    assert policy_events(home, "source_not_admitted") == []


def test_a_live_fetcher_put_in_after_a_replay_is_gated_again(home):
    """The pass belongs to the replay fetcher itself, not to the scheduler: swap in a fetcher that can reach the
    network and the refusal is back."""
    from ninshubur.__main__ import use_replay
    write_config(home, TWO, admit=False)
    env = Env(home, SAMPLE_ROUTES, admit=False)
    live = env.fetcher
    app = type("A", (), {"conn": env.conn, "policy": env.policy, "cfg": env.cfg, "home": home, "scheduler": env.scheduler})()
    use_replay(app, make_transport(SAMPLE_ROUTES), public_resolver)
    assert env.scheduler.admission_refusal(env.cfg.sources["acme-jobs"]) is None
    env.scheduler.fetcher = live  # not marked offline
    assert env.scheduler.admission_refusal(env.cfg.sources["acme-jobs"]) == admission.refusal("acme-jobs")


def test_the_daemon_leaves_an_unadmitted_source_out_of_its_ticks_until_it_is_admitted(home):
    """An unadmitted source stayed due: every 30 s tick asked whether the network was up and ran it only to refuse it."""
    from tests.conftest import admit_sources
    from tests.test_schedule import one_tick
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]}, admit=False)
    env = Env(home, SAMPLE_ROUTES, admit=False)
    asked: list[str] = []
    ran: list[str] = []
    env.scheduler.reachable = lambda host: asked.append(host) or True
    real_run_source = env.scheduler.run_source

    async def run_source(name, **kw):
        ran.append(name)
        return await real_run_source(name, **kw)
    env.scheduler.run_source = run_source
    for _ in range(3):
        one_tick(env)
    assert asked == [] and ran == [] and env.seen.calls == []
    assert [e["source"] for e in policy_events(home, "source_not_admitted")] == ["confs"]  # said once, not once per tick
    assert env.source("confs")["fail_count"] == 0
    admit_sources(env.conn, env.cfg)  # `ninshubur sources test confs` passed
    one_tick(env)
    assert ran == ["confs"] and asked and env.seen.calls and env.source("confs")["last_run_at"] is not None
