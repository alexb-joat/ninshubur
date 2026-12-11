# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The daemon follows profiles.yaml: a changed file is loaded again, a broken one keeps the old profiles."""
from __future__ import annotations

import asyncio
import os

from ninshubur import profilewrites as pw
from ninshubur.logs import read_jsonl
from ninshubur.profiles import load_profiles
from tests.conftest import NOW, SAMPLE_ROUTES, Env, write_config

TEXT = """\
profiles:
  demo:
    keywords: [platform]
    qualify:
      question: Is this company a fit for a platform engineering pilot?
      labels: [fit, not_fit]
"""
NEW = {"question": "Would this company take a two-week platform pilot?", "labels": ["fit", "not_fit"]}


def _env(home):
    write_config(home, {})
    (home / "profiles.yaml").write_text(TEXT, encoding="utf-8")
    env = Env(home, SAMPLE_ROUTES)
    profiles = load_profiles(home)
    calls = []
    env.scheduler.watch_profiles(profiles, on_change=lambda: calls.append(1))
    return env, profiles, calls


def _events(home):
    return [r for r in read_jsonl(home / "logs" / "policy.jsonl") if str(r.get("event", "")).startswith("profiles_")]


def test_profiles_reload_picks_up_a_changed_file_in_place(home):
    env, profiles, calls = _env(home)
    same = profiles
    assert env.scheduler.reload_profiles() is False and _events(home) == []
    assert pw.apply("demo", NEW, home=home, now=NOW).code == 0
    assert env.scheduler.reload_profiles() is True
    assert profiles is same and profiles["demo"].qualify.question == NEW["question"]
    assert calls == [1]
    assert _events(home)[-1] == {**_events(home)[-1], "event": "profiles_reloaded", "profiles": ["demo"]}
    assert env.scheduler.reload_profiles() is False  # nothing new: no second line
    assert len(_events(home)) == 1


def test_profiles_reload_failed_keeps_the_old_profiles(home):
    env, profiles, calls = _env(home)
    path = home / "profiles.yaml"
    path.write_text("profiles:\n  demo:\n    qualify:\n      question: short\n", encoding="utf-8")
    os.utime(path, ns=(1, 1))
    assert env.scheduler.reload_profiles() is False
    assert profiles["demo"].qualify.question == "Is this company a fit for a platform engineering pilot?"
    assert calls == []
    last = _events(home)[-1]
    assert last["event"] == "profiles_reload_failed" and "qualify.question must be 10 to 400 characters" in last["detail"]
    assert "short" not in last["detail"]  # the loader's message, not the prompt text
    path.write_text("profiles: [half, written", encoding="utf-8")
    os.utime(path, ns=(2, 2))
    assert env.scheduler.reload_profiles() is False
    assert _events(home)[-1]["event"] == "profiles_reload_failed" and "\n" not in _events(home)[-1]["detail"]
    path.write_text(TEXT, encoding="utf-8")
    os.utime(path, ns=(3, 3))
    assert env.scheduler.reload_profiles() is True and _events(home)[-1]["event"] == "profiles_reloaded"


def test_profiles_reload_a_touched_but_unchanged_file_is_not_reloaded(home):
    env, _, calls = _env(home)
    os.utime(home / "profiles.yaml", ns=(5, 5))
    assert env.scheduler.reload_profiles() is False and calls == [] and _events(home) == []


def test_profiles_reload_runs_on_every_daemon_tick(home):
    env, profiles, _ = _env(home)
    pw.apply("demo", NEW, home=home, now=NOW)
    stop = asyncio.Event()
    env.scheduler.after_tick = stop.set
    asyncio.run(env.scheduler.daemon(stop=stop, tick_s=0.01))
    assert profiles["demo"].qualify.question == NEW["question"]
    assert _events(home)[-1]["event"] == "profiles_reloaded"


def test_profiles_reload_does_nothing_until_the_daemon_hands_over_its_profiles(home):
    write_config(home, {})
    env = Env(home, SAMPLE_ROUTES)
    assert env.scheduler.reload_profiles() is False
