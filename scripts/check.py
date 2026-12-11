# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Run CI's test and lint steps on this machine, in one command, before a push.

    python scripts/check.py            # tests, smoke test, example-config check, lint
    python scripts/check.py --online   # also the dependency audit (needs the network)
    python scripts/check.py --dry-run  # list the steps and their commands, run nothing

One line per step: ok or FAIL with its duration. A failed step prints the end of
its output. The exit code is the number of failed steps, so 0 means all passed. A default
step that cannot run (its program or module is missing) counts as failed; a --full or
--online step that cannot run is skipped.

The steps mirror .github/workflows/ci.yml. tests/test_check_matches_ci.py fails when
CI gains a step that is neither here nor listed in CI_ONLY with a reason.
The pre-push hook in .githooks runs this file: `git config core.hooksPath .githooks`.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import venv
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAIL_LINES = 40
FROZEN = "{installed}"  # in an audit step: the packages installed in this interpreter, pinned (pip freeze)


@dataclass(frozen=True)
class Step:
    name: str
    argv: list[str]  # "python" = this interpreter; "audit" = pip-audit from requirements-audit.txt in a throwaway venv
    ci: str  # the ci.yml command this step stands for (kept equal by the test)
    when: str = "always"  # always | full | online
    env: dict[str, str] = field(default_factory=dict)
    modules: list[str] = field(default_factory=list)  # must import in this interpreter, else the step is skipped
    hint: str = ""  # how to get what a skipped step needs


STEPS = [
    Step("tests", ["python", "-m", "pytest", "-q", "-rs"], ci="python -m pytest -q -rs"),
    Step("smoke", ["python", "scripts/smoke.py"], ci="python scripts/smoke.py"),
    Step("config", ["python", "-m", "ninshubur", "check"], ci="python -m ninshubur check",
         env={"NINSHUBUR_CONFIG": "config.example.yaml"}),
    Step("lint", ["ruff", "check", "."], ci="ruff check --output-format=github ."),
    Step("audit", ["audit", "-r", FROZEN, "--no-deps", "--strict"], ci="pip-audit -r /tmp/installed.txt --no-deps --strict",
         when="online"),
]

# CI commands that are deliberately not run here, each with its reason.
CI_ONLY = {
    "pip install": "environment setup: done once in your own virtualenv (CONTRIBUTING.md)",
    "python -m venv /tmp/audit": "part of the audit step, which builds its own throwaway environment here",
    "pip freeze --exclude-editable": "part of the audit step, which freezes this interpreter's packages here",
}


def find_program(name: str) -> str | None:
    """A program next to this interpreter first (an unactivated .venv), then on PATH."""
    return shutil.which(name, path=os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")]))


def run_audit(args: list[str]) -> subprocess.CompletedProcess[str]:
    """pip-audit from its own hash-pinned lockfile, in a throwaway environment, as CI does."""
    with tempfile.TemporaryDirectory(prefix="check-audit-") as tmp:
        if FROZEN in args:
            frozen = subprocess.run([sys.executable, "-m", "pip", "freeze", "--exclude-editable"], cwd=ROOT,
                                    capture_output=True, text=True)
            if frozen.returncode:
                return frozen
            installed = Path(tmp) / "installed.txt"
            installed.write_text(frozen.stdout, encoding="utf-8")
            args = [str(installed) if a == FROZEN else a for a in args]
        env_dir = Path(tmp) / "venv"
        venv.create(env_dir, with_pip=True)
        py = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        install = subprocess.run([str(py), "-m", "pip", "install", "-q", "--require-hashes", "--no-deps",
                                  "-r", "requirements-audit.txt"], cwd=ROOT, capture_output=True, text=True)
        if install.returncode:
            return install
        return subprocess.run([str(py), "-m", "pip_audit", *args], cwd=ROOT, capture_output=True, text=True)


def run_step(step: Step) -> tuple[str, float, str]:
    """Return (status, seconds, output tail); status is ok, FAIL or skip."""
    missing = [m for m in step.modules if importlib.util.find_spec(m) is None]
    if missing:
        return "skip", 0.0, f"{', '.join(missing)} not installed in {sys.executable}" + (f"; {step.hint}" if step.hint else "")
    start = time.monotonic()
    if step.argv[0] == "audit":
        proc = run_audit(step.argv[1:])
    else:
        program = sys.executable if step.argv[0] == "python" else find_program(step.argv[0])
        if program is None:
            return "skip", 0.0, f"{step.argv[0]} not found next to {sys.executable} or on PATH" + (f"; {step.hint}" if step.hint else "")
        proc = subprocess.run([program, *step.argv[1:]], cwd=ROOT, capture_output=True, text=True,
                              env={**os.environ, **step.env})
    took = time.monotonic() - start
    out = (proc.stdout + proc.stderr).rstrip().splitlines()
    return ("ok" if proc.returncode == 0 else "FAIL"), took, "\n".join(out[-TAIL_LINES:])


def selected(steps: list[Step], full: bool, online: bool) -> list[Step]:
    return [s for s in steps if s.when == "always" or (s.when == "full" and full) or (s.when == "online" and online)]


def main(argv: list[str] | None = None, steps: list[Step] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run CI's test and lint steps locally.")
    ap.add_argument("--full", action="store_true", help="also run the slow steps (none in this repo yet)")
    ap.add_argument("--online", action="store_true", help="also run steps that need the network (dependency audit)")
    ap.add_argument("--dry-run", action="store_true", help="list the steps and commands; run nothing")
    args = ap.parse_args(argv)
    every = steps if steps is not None else STEPS
    todo = selected(every, args.full, args.online)
    if args.dry_run:
        for s in todo:
            env = "".join(f"{k}={v} " for k, v in s.env.items())
            print(f"{s.name:<8} {env}{' '.join(s.argv)}")
        return 0
    failed = 0
    for s in todo:
        status, took, tail = run_step(s)
        if status == "skip" and s.when == "always":
            status = "FAIL"  # a default step that cannot run would let a push through untested
        print(f"{status:<5} {s.name:<8} {took:6.1f} s" + (f"  ({tail})" if status == "skip" else ""), flush=True)
        if status == "FAIL":
            failed += 1
            print("      " + tail.replace("\n", "\n      "), flush=True)
    skipped = [s.name for s in every if s not in todo]
    if skipped:
        print(f"not run: {', '.join(skipped)} (see --full, --online)")
    return min(failed, 125)


if __name__ == "__main__":
    sys.exit(main())
