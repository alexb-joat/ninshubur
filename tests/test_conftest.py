# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What tests/conftest.py puts under every test must give each test the same answer as without it."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import heartbeat
from tests.conftest import every_beat, remember_yaml

TEXT = "a: [1, 2.5, 2026-10-12]\nb: {c: null, d: x}\n"


def _counting():
    calls: list[str] = []

    def load(stream, loader):
        calls.append(stream)
        return yaml.SafeLoader(stream).get_single_data()
    return calls, load


def test_a_text_is_parsed_once_and_every_caller_gets_its_own_copy():
    calls, load = _counting()
    remembering = remember_yaml(load)
    first = remembering(TEXT, yaml.SafeLoader)
    first["a"].append("changed by a test")
    second = remembering(TEXT, yaml.SafeLoader)
    second["b"]["c"] = "changed too"
    assert remembering(TEXT, yaml.SafeLoader) == yaml.SafeLoader(TEXT).get_single_data()
    assert calls == [TEXT]
    remembering(TEXT + "e: 1", yaml.SafeLoader)
    remembering(TEXT, yaml.CSafeLoader if yaml.__with_libyaml__ else yaml.BaseLoader)
    assert len(calls) == 3, "another text, or another loader, is parsed for itself"


def test_a_refused_text_is_refused_each_time_and_only_so_many_are_kept():
    calls, load = _counting()
    remembering = remember_yaml(load, keep=2)
    for _ in range(2):
        with pytest.raises(yaml.YAMLError):
            remembering("a: [broken", yaml.SafeLoader)
    assert len(calls) == 2
    for text in ("a", "b", "c", "c", "b", "a"):
        assert remembering(text, yaml.SafeLoader) == text
    assert calls[2:] == ["a", "b", "c", "a"], "the oldest made room"


def test_every_beat_reads_each_day_that_has_a_file(tmp_path):
    assert every_beat(tmp_path, "daemon") == []
    days = [1_800_000_000.0 + n * 86400 for n in (0, 1, 5)]  # days 2 to 4 have no file
    for at in days:
        heartbeat.beat(tmp_path, "daemon", now=at, due=True, worked=True, period_s=30)
    heartbeat.beat(tmp_path, "explorer", now=days[1], due=True, worked=True, period_s=30)
    assert [b["at"] for b in every_beat(tmp_path, "daemon")] == days
    assert [b["at"] for b in every_beat(tmp_path, "explorer")] == days[1:2]
