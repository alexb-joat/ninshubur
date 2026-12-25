# SPDX-License-Identifier: Apache-2.0
"""Small faults of days two and three: settings written another way than the program expected."""
import os
from pathlib import Path

import pytest
import yaml

from ninshubur.__main__ import main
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
