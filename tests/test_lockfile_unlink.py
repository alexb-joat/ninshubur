# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A holder that lost its lock while it slept (its lock grew older than STALE_S and another process took it over) must not remove,
at its own end, the lock of the one that has it now: a third process would walk in beside the second."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ninshubur import lockfile

ROOT = Path(__file__).resolve().parents[1]


class Busy(Exception):
    pass


def age(path: Path) -> None:
    """As if the holder had slept (a closed laptop) for longer than a lock may go without a touch."""
    os.utime(path, (time.time() - 2 * lockfile.STALE_S,) * 2)


def test_a_holder_whose_lock_was_taken_over_leaves_the_new_holder_s_lock(tmp_path):
    path = tmp_path / "write.lock"
    first, second = lockfile.held(path, Busy), lockfile.held(path, Busy)
    first.__enter__()
    age(path)
    second.__enter__()
    first.__exit__(None, None, None)
    assert path.exists()   # the second is still at work
    with pytest.raises(Busy), lockfile.held(path, Busy):
        pass
    second.__exit__(None, None, None)
    assert not path.exists()


def test_the_same_between_two_processes(tmp_path):
    path = tmp_path / "write.lock"
    code = ("import sys\nfrom pathlib import Path\nfrom ninshubur import lockfile\n"
            "with lockfile.held(Path(sys.argv[1]), RuntimeError):\n    print('held', flush=True)\n    sys.stdin.readline()\n")

    def holder() -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=ROOT)
        assert p.stdout.readline() == "held\n"
        return p

    first = holder()
    age(path)
    second = holder()
    first.communicate("\n", timeout=30)
    assert first.returncode == 0
    assert path.exists() and path.read_text() == f"pid {second.pid}\n"
    second.communicate("\n", timeout=30)
    assert second.returncode == 0 and not path.exists()


def test_the_renewer_of_a_lost_lock_does_not_keep_the_new_one_fresh(tmp_path):
    path = tmp_path / "crawl.lock"
    first = lockfile.held(path, Busy, renew_s=0.05)
    first.__enter__()
    os.replace(path, tmp_path / "aside")   # as a take-over does
    path.write_text(f"pid {os.getpid()}\n")
    age(path)
    time.sleep(0.4)
    assert lockfile.stale(path, time.time()) is not None
    first.__exit__(None, None, None)
    assert path.exists()


def test_a_lock_removed_by_hand_ends_quietly(tmp_path):
    path = tmp_path / "write.lock"
    with lockfile.held(path, Busy):
        path.unlink()
    assert not path.exists()
