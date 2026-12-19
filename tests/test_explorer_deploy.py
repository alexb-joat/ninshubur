# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""E2: the explorer's systemd unit. ``--print`` shows it without installing; the unit's limits and fences are the
ones the installer itself checks with a transient ``systemd-run --user`` before it installs (bwrap starts inside,
``explore check`` fenced, only ``explorer/`` written)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tests.test_explorer_sandbox import needs_bwrap

SCRIPT = Path(__file__).parents[1] / "deploy" / "linux" / "install-explorer.sh"


def printed(tmp_path) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "NINSHUBUR_HOME": str(tmp_path / "nh")}
    r = subprocess.run(["sh", str(SCRIPT), "--print"], capture_output=True, text=True, env=env, timeout=10)
    assert r.returncode == 0, r.stderr
    assert not (tmp_path / ".config").exists() and not (tmp_path / "nh").exists()  # --print installs nothing
    return r.stdout


def test_print_shows_a_fenced_oneshot_that_writes_only_its_folder(tmp_path):
    out = printed(tmp_path)
    lines = set(out.splitlines())
    nh = tmp_path / "nh"
    assert f"ConditionPathExists=!{nh}/explorer/STOP" in lines  # the kill switch stops the unit from starting
    assert f"ReadWritePaths={nh}/explorer" in lines and "ProtectHome=read-only" in lines
    assert {"Type=oneshot", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "MemoryMax=1536M", "CPUQuota=50%",
            "TasksMax=64", "SystemCallFilter=@system-service @mount"} <= lines
    assert "RestrictNamespaces=yes" not in lines  # bwrap needs them; see the comment in the script
    assert "explore run --limit 20" in out and "OnCalendar=hourly" in out


def test_the_timer_the_cli_the_quotas_and_the_score_agree_on_20_pages_a_run(tmp_path):
    """One number: what the hourly timer asks for, `explore run`'s default, the order quota's ceiling and the score's
    page budget all read 20 pages a run (Alex, 19 Dec 2026: raised from 10)."""
    import argparse

    from ninshubur import orders, score
    from ninshubur.explorer import cli
    p = argparse.ArgumentParser()
    cli.add_commands(p.add_subparsers(dest="cmd"))
    assert p.parse_args(["explore", "run"]).limit == orders.PAGES_PER_RUN == score.PAGES_PER_RUN == 20
    assert orders.MAX_PAGES_PER_DAY == 480
    assert f"explore run --limit {orders.PAGES_PER_RUN}" in printed(tmp_path)


def test_the_explorer_heartbeat_folder_is_inside_what_the_unit_may_write(tmp_path):
    from ninshubur import heartbeat
    nh = tmp_path / "nh"
    writable = [Path(x.split("=", 1)[1]) for x in printed(tmp_path).splitlines() if x.startswith("ReadWritePaths=")]
    folder = heartbeat.beat_dir(nh, "explorer")
    assert any(folder.is_relative_to(w) for w in writable), (folder, writable)
    assert not any(heartbeat.beat_dir(nh, "daemon").is_relative_to(w) for w in writable)  # why the folders differ


def test_a_run_missed_in_a_sleep_fires_once_after_the_wake_behind_the_same_checks(tmp_path):
    out = printed(tmp_path)
    timer = out.split("ninshubur-explorer.timer", 1)[1]
    assert "Persistent=true" in timer.splitlines() and "Persistent=false" not in out
    assert "OnCalendar=hourly" in timer  # one calendar entry: systemd fires a missed hourly run once, not once per missed hour
    service = out.split("ninshubur-explorer.timer", 1)[0]
    assert f"ConditionPathExists=!{tmp_path / 'nh'}/explorer/STOP" in service.splitlines()  # the kill switch still holds
    assert "After=network-online.target" in service.splitlines() and "explore run --limit" in service  # `explore run` asks the online check


def test_unknown_arguments_install_nothing(tmp_path):
    r = subprocess.run(["sh", str(SCRIPT), "--yes"], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)}, timeout=10)
    assert r.returncode == 2 and "usage" in r.stderr and not (tmp_path / ".config").exists()


# -- the check under the unit's own limits (review finding 7) -----------------------------------------------------------
@pytest.fixture
def in_unit(tmp_path):
    """A folder a transient user unit can see (the unit has a private /tmp), and the script's environment; skipped
    where `systemd-run --user` can't run."""
    if not shutil.which("systemd-run") or subprocess.run(
            ["systemd-run", "--user", "--wait", "--collect", "--quiet", "true"], capture_output=True, timeout=30).returncode:
        pytest.skip("no systemd user session to run a transient unit in")
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    cache.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(prefix="ninshubur-test-", dir=cache))
    env = {k: os.environ[k] for k in ("PATH", "HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS") if k in os.environ}
    env |= {"NINSHUBUR_HOME": str(d / "nh"), "XDG_CONFIG_HOME": str(tmp_path / "config")}
    try:
        # Some user sessions run a plain unit but can't fence one (GitHub's Linux runners: no unprivileged mount
        # namespace for the user manager). The script names that case; anything else it reports stays a failure.
        r = script(env, "--check", py=stub(d, "exit 0\n"))
        if r.returncode and "systemd could not start a process under the service's limits" in r.stderr:
            pytest.skip("this systemd user session can't fence a unit: " + r.stderr.split(";")[0].split("(")[-1])
        yield d, env
    finally:
        shutil.rmtree(d, ignore_errors=True)


def stub(d: Path, body: str) -> str:
    p = d / "python-stub"
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o700)
    return str(p)


def script(env: dict, *args: str, py: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, env={**env, "NINSHUBUR_PYTHON": py},
                          timeout=120)


@needs_bwrap
def test_check_runs_under_the_units_limits_and_installs_nothing(in_unit, tmp_path):
    """The installer used to run `explore check` in the caller's shell, so a sandbox the unit's limits break still
    installed. The stub can tell where it runs: under the unit only explorer/ is writable."""
    d, env = in_unit
    fenced = stub(d, 'touch "$NINSHUBUR_HOME/explorer/yes" || exit 3\n'
                     'touch "$NINSHUBUR_HOME/logs/no" 2>/dev/null && exit 4\nexit 0\n')
    r = script(env, "--check", py=fenced)
    assert r.returncode == 0 and "nothing was installed" in r.stdout, r.stderr
    assert (d / "nh" / "explorer" / "yes").exists() and not (d / "nh" / "logs" / "no").exists()
    assert not (tmp_path / "config").exists()


@needs_bwrap
def test_a_check_that_fails_under_the_unit_installs_nothing(in_unit, tmp_path):
    d, env = in_unit
    broken = stub(d, 'echo "explore check: the sandbox did not run" >&2\nexit 2\n')
    r = script(env, "--check", py=broken)
    assert r.returncode == 1 and "the sandbox did not run" in r.stderr and "under the service's limits (exit code 2;" in r.stderr
    r = script(env, py=broken)
    assert r.returncode == 1 and "not installing" in r.stderr and "--check shows" in r.stderr


def test_a_unit_systemd_cannot_fence_is_named_as_such(tmp_path):
    """On a machine where systemd can't apply the limits the check never starts, so there is nothing "above" to
    read: the script has to say it was systemd, with the code. Stand-ins: a systemd-run that answers 226
    (NAMESPACE) and a bwrap that is only there to be found, so this runs on any Linux."""
    fake = tmp_path / "bin"
    fake.mkdir()
    for name, body in (("systemd-run", "exit 226\n"), ("bwrap", "exit 0\n")):
        (fake / name).write_text("#!/bin/sh\n" + body)
        (fake / name).chmod(0o700)
    env = {"PATH": f"{fake}:{os.environ['PATH']}", "HOME": str(tmp_path), "NINSHUBUR_HOME": str(tmp_path / "nh"),
           "XDG_CONFIG_HOME": str(tmp_path / "config")}
    for args in (("--check",), ()):
        r = script(env, *args, py=stub(tmp_path, "exit 0\n"))
        assert r.returncode == 1 and "systemd could not start a process" in r.stderr and "exit code 226" in r.stderr
        assert "never ran" in r.stderr
    assert not (tmp_path / "config").exists()  # nothing installed


@needs_bwrap
def test_the_real_check_is_fenced_under_the_units_limits(in_unit):
    _, env = in_unit
    r = script(env, "--check", py=sys.executable)
    assert r.returncode == 0 and "verdict: fenced" in r.stdout, r.stdout + r.stderr
