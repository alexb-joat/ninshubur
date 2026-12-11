# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""scripts/drill.py: the eight fault cases pass, each one on its own, and the script's exit code follows them."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ninshubur.explorer import linux_only

# The drill drives the explorer, which is Linux only (conftest skips tests/test_explorer_*.py the same way); on Windows
# its open explorer.db also stops the temporary folder from being removed (WinError 32).
pytestmark = pytest.mark.skipif(bool(linux_only()), reason=linux_only() or "")

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("drill", ROOT / "scripts" / "drill.py")
drill = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(drill)


def test_the_drill_has_the_eight_cases_of_the_plan():
    assert [name for name, _ in drill.CASES] == [
        "wake with no network", "a name that does not resolve", "the clock jumps across a suspend", "robots.txt unreachable",
        "a run killed halfway", "a stale lock", "a half-written hand-off file", "the byte budget spent"]


@pytest.mark.parametrize("name,fn", drill.CASES, ids=[n for n, _ in drill.CASES])
def test_each_case_ends_recovered_or_stopped_with_its_reason(name, fn, tmp_path, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "home"))  # restored after the test: the rig sets it for its own folder
    how = fn(tmp_path)
    assert how.startswith(("recovered", "stopped"))


def test_the_script_prints_a_line_per_case_and_exits_0_when_all_pass(tmp_path):
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "drill.py")], capture_output=True, text=True, cwd=tmp_path,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                            # Windows needs SYSTEMROOT, or asyncio's socket layer fails to load (WinError 10106)
                            **{k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}}, timeout=300)
    lines = [x for x in p.stdout.splitlines() if x.startswith("case ")]
    assert p.returncode == 0, p.stdout + p.stderr
    assert len(lines) == 8 and all(": passed" in x for x in lines)
    assert "all 8 cases passed" in p.stdout.splitlines()
    assert p.stdout.splitlines()[-1] == "all 3 uptime checks passed"


def test_a_failing_case_is_named_with_its_reason_and_the_exit_code_is_1(monkeypatch, capsys):
    def bad(tmp):
        drill.check(False, "the queue was lost")

    def crash(tmp):
        raise KeyError("boom")
    monkeypatch.setattr(drill, "CASES", (("bad", bad), ("crash", crash), ("fine", lambda tmp: "recovered: ok")))
    assert drill.main() == 1
    out = capsys.readouterr().out
    assert "case 1 bad: failed: the queue was lost" in out and "case 2 crash: failed: KeyError: 'boom'" in out
    assert "case 3 fine: passed" in out and "2 of 3 cases passed" not in out and "1 of 3 cases passed" in out


def test_the_drill_has_the_three_uptime_checks():
    assert [name for name, _ in drill.UPTIME_CASES] == [
        "offline hours are excused", "asleep hours are excused, a stand-still is not", "a stand-still up to now is counted"]


@pytest.mark.parametrize("name,fn", drill.UPTIME_CASES, ids=[n for n, _ in drill.UPTIME_CASES])
def test_each_uptime_check_passes_on_the_held_clock(name, fn, tmp_path):
    assert fn(tmp_path)


def test_the_uptime_checks_fail_when_uptime_stops_excusing_hours(tmp_path, monkeypatch, capsys):
    """Without excused hours, offline and asleep time would be counted as lost cycles: the checks must see that."""
    monkeypatch.setattr("ninshubur.heartbeat.excused", lambda beats, now: [])
    assert drill.run_cases(drill.UPTIME_CASES[:2], "uptime") == 2
    out = capsys.readouterr().out
    assert "uptime 1 offline hours are excused: failed: offline hours counted wrong" in out
    assert "uptime 2 asleep hours are excused, a stand-still is not: failed: a suspend counted wrong" in out


def test_a_stand_still_that_uptime_misses_fails_its_check(tmp_path, monkeypatch):
    monkeypatch.setattr("ninshubur.uptime._missing", lambda *a: 0)
    with pytest.raises(drill.Failed, match="stand-still"):
        drill.uptime_a_stand_still_up_to_now_is_counted(tmp_path)
