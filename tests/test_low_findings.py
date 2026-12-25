# SPDX-License-Identifier: Apache-2.0
"""Small faults of days two and three: settings written another way than the program expected."""
import os
from pathlib import Path

import pytest
import yaml

from ninshubur.__main__ import main


@pytest.mark.parametrize("zone", ["", "/etc/localtime"])
def test_a_time_zone_that_is_no_name_means_utc_with_a_warning(home, capsys, zone):
    (home / "config.yaml").write_text(yaml.safe_dump({"timezone": zone}), encoding="utf-8")
    assert main(["status"]) == 0
    assert "using UTC" in capsys.readouterr().err
