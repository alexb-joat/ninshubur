# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Small faults of days two and three: settings written another way than the program expected."""
import os
from types import SimpleNamespace

import pytest
import yaml

from ninshubur.__main__ import main
from ninshubur.boardcmd import _watched_by
from ninshubur.demo import _point_at
from ninshubur.envvars import load_dotenv
from ninshubur.explorer.reach.boards import known_tokens
from ninshubur.profiles import ProfileError, load_profiles


@pytest.mark.parametrize("zone", ["", "/etc/localtime"])
def test_a_time_zone_that_is_no_name_means_utc_with_a_warning(home, capsys, zone):
    (home / "config.yaml").write_text(yaml.safe_dump({"timezone": zone}), encoding="utf-8")
    assert main(["status"]) == 0
    assert "using UTC" in capsys.readouterr().err


def test_example_texts_that_are_one_text_stay_one_example(home):
    (home / "profiles.yaml").write_text("profiles: {a: {example_texts: We need help}}\n", encoding="utf-8")
    assert load_profiles(home)["a"].example_texts == ["We need help"]


def test_example_texts_that_are_a_number_are_refused(home):
    (home / "profiles.yaml").write_text("profiles: {a: {example_texts: 5}}\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="example_texts"):
        load_profiles(home)


def test_one_board_written_as_text_counts_as_watched(home):
    src = SimpleNamespace(adapter="greenhouse", name="fernhill", enabled=True, params={"boards": "fernhill"})
    assert ("greenhouse", "fernhill") in known_tokens(SimpleNamespace(sources={"fernhill": src}), {})
    assert ("greenhouse", "fernhill") in _watched_by(SimpleNamespace(cfg=SimpleNamespace(sources={"fernhill": src})))


def test_the_demo_does_not_read_your_config_named_in_dotenv(tmp_path, monkeypatch):
    for k in ("NINSHUBUR_HOME", "NINSHUBUR_CONFIG", "NINSHUBUR_PROFILES"):
        monkeypatch.setenv(k, "mine")
    (tmp_path / ".env").write_text("NINSHUBUR_CONFIG=mine.yaml\nNINSHUBUR_PROFILES=mine2.yaml\n", encoding="utf-8")
    _point_at(tmp_path / "home")
    load_dotenv(tmp_path / ".env")
    assert not os.environ.get("NINSHUBUR_CONFIG") and not os.environ.get("NINSHUBUR_PROFILES")
