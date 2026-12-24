# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One source with a setting it can't use stops that source only, and the person is told which setting."""
from __future__ import annotations

import asyncio
import errno

import pytest
import yaml

from ninshubur import health
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, Env, write_config
from tests.test_schedule import routes_with_hn


def set_params(home, name: str, **params) -> None:
    path = home / "config.yaml"
    cfg = yaml.safe_load(path.read_text())
    cfg["sources"][name].setdefault("params", {}).update(params)
    path.write_text(yaml.safe_dump(cfg))


@pytest.mark.parametrize("name,key,value", [("hn", "queries", None), ("hn", "show_hn_queries", 5), ("confs", "topics", 7),
                                            ("event-sites", "events_per_day", "secret-twenty")])
def test_a_wrong_setting_stops_its_source_only(home, name, key, value):
    write_config(home)
    set_params(home, name, **{key: value})
    env = Env(home, routes_with_hn())
    by = {r.source: r for r in env.run_once()}
    assert set(by) == {"confs", "acme-jobs", "hn", "claude-status", "event-sites"}
    assert by["claude-status"].stored == 4 and by["acme-jobs"].stored == 3
    assert by[name].errors == 1 and f"params.{key}" in by[name].note
    row = env.source(name)
    assert row["fail_count"] == 1 and row["next_due_at"] > NOW
    said = health.check(home, NOW)
    text = " ".join(r.text for r in said.why)
    assert said.state == "degraded" and name in text and f"params.{key}" in text
    logged = read_jsonl(home / "logs" / "policy.jsonl")
    assert [e for e in logged if e["event"] == "source_failed" and e["source"] == name]
    assert "secret-twenty" not in text + by[name].note + str(logged)


def test_the_daemon_tick_goes_on_and_the_reason_goes_once_the_setting_is_right(home):
    write_config(home)
    set_params(home, "hn", queries=None)
    env = Env(home, routes_with_hn())
    stop = asyncio.Event()
    env.scheduler.after_tick = stop.set  # reached only when the tick gets past the crawl
    asyncio.run(asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=0.01), 30))
    logged = read_jsonl(home / "logs" / "policy.jsonl")
    assert not [e for e in logged if e["event"] == "tick_error"]
    assert env.source("claude-status")["last_run_at"]
    set_params(home, "hn", queries=[])
    env = Env(home, routes_with_hn(), admit=False)
    env.run_once(only="hn")
    assert not [r for r in health.check(home, NOW).why if r.code == "source_failed"]


@pytest.mark.parametrize("change,setting", [({"adapter": "greenhose"}, "adapter"), ({"params": {"boards": ["acme"], 2026: "x"}}, "params"),
                                            ({"trust": {"owner": ["Acme"]}}, "trust.owner"),
                                            ({"trust": {"licence": {"a": "b"}}}, "trust.licence")])
def test_a_source_that_cannot_be_set_up_is_left_out_and_named(home, change, setting):
    write_config(home)
    env = Env(home, routes_with_hn())  # admitted while its config was right
    path = home / "config.yaml"
    cfg = yaml.safe_load(path.read_text())
    for key, value in change.items():
        if key == "trust":
            cfg["sources"]["acme-jobs"]["trust"].update(value)
        else:
            cfg["sources"]["acme-jobs"][key] = value
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    env = Env(home, routes_with_hn(), admit=False)
    stop = asyncio.Event()
    env.scheduler.after_tick = stop.set
    asyncio.run(asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=0.01), 30))
    logged = read_jsonl(home / "logs" / "policy.jsonl")
    assert not [e for e in logged if e["event"] == "tick_error"]
    assert env.source("claude-status")["last_run_at"]
    assert [e["setting"] for e in logged if e["event"] == "source_unusable"] == [setting]
    for reports in (env.run_once(), env.run_once(only="acme-jobs")):
        note = next(r for r in reports if r.source == "acme-jobs").note
        assert f"its {setting}" in note
    text = " ".join(r.text for r in health.check(home, NOW, unusable=health.unusable(env.cfg)).why)
    assert "acme-jobs" in text and f"its {setting}" in text
    assert "greenhose" not in text


def test_an_error_of_this_computer_backs_no_source_off(home, monkeypatch):
    write_config(home)
    env = Env(home, routes_with_hn())

    async def full(*a, **kw):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(env.fetcher, "fetch", full)
    with pytest.raises(OSError):
        env.run_once(only="claude-status")
    row = env.source("claude-status")
    assert row["fail_count"] == 0 and row["next_due_at"] == 0


def test_a_failure_after_the_setup_does_not_blame_the_settings(home, monkeypatch):
    write_config(home)
    env = Env(home, routes_with_hn())

    async def bug(*a, **kw):
        raise KeyError("ours")
    monkeypatch.setattr(env.fetcher, "fetch", bug)
    note = env.run_once(only="claude-status")[0].note
    assert "it failed (KeyError" in note and "config.yaml" not in note and "params" not in note
