# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``health`` says so when the shared pace file can't be written, because nothing is fetched then."""
import os

import pytest

from ninshubur import health
from ninshubur.pace import SharedPace, pace_path
from tests.conftest import NOW


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs permissions that bind")
@pytest.mark.parametrize("what", ["pace.db", "", "turns"])
def test_a_pace_file_that_cannot_be_written_is_said(home, what):
    pace = SharedPace(pace_path(home), lambda: NOW)
    pace.hold("a.example", NOW + 10)
    (pace_path(home).parent / "turns").mkdir(exist_ok=True)
    assert "waits_unwritable" not in [r.code for r in health.check(home, NOW).why]
    target = pace_path(home).parent / what if what else pace_path(home).parent
    mode = target.stat().st_mode & 0o777
    os.chmod(target, mode & 0o500)
    try:
        report = health.check(home, NOW)
    finally:
        os.chmod(target, mode)
    [reason] = [r for r in report.why if r.code == "waits_unwritable"]
    assert "no site is asked" in reason.text and str(home) not in reason.text and report.state != "ok"
