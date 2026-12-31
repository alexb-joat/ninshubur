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


@pytest.mark.skipif(sys.platform == "win32", reason="there is no such limit to set on Windows")
def test_a_process_with_one_descriptor_free_gets_the_lock_and_leaves_none(tmp_path):
    """In a process of its own, because the limit holds for the whole process."""
    path = tmp_path / "orders.lock"
    code = ("import os, resource, sys\nfrom pathlib import Path\nfrom ninshubur import lockfile\n"
            "resource.setrlimit(resource.RLIMIT_NOFILE, (40, 40))\nhog = []\n"
            "while True:\n    try:\n        hog.append(os.open(os.devnull, os.O_RDONLY))\n    except OSError:\n        break\n"
            "os.close(hog.pop())\n"
            "with lockfile.held(Path(sys.argv[1]), RuntimeError):\n    os.write(1, b'held')\n")
    p = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, cwd=ROOT, timeout=30)
    assert not path.exists()
    assert (p.returncode, p.stdout) == (0, "held"), p.stderr


class FakeOs:
    """The os module as ``lockfile`` sees it, with some names replaced: ``name="nt"`` runs the Windows branch here."""
    def __init__(self, **other):
        self.__dict__.update(other)

    def __getattr__(self, name):
        return getattr(os, name)


def broken(*_, **__):
    raise OSError(28, "No space left on device")


posix = pytest.mark.skipif(sys.platform == "win32", reason="this branch removes an open file, which Windows can't")


@pytest.mark.parametrize("other", [
    pytest.param({"fstat": broken}, id="fstat", marks=posix), pytest.param({"fchmod": broken}, id="fchmod", marks=posix),
    pytest.param({"write": broken}, id="write", marks=posix),
    pytest.param({"name": "nt", "stat": broken}, id="windows-stat"), pytest.param({"name": "nt", "write": broken}, id="windows-write")])
def test_whatever_fails_after_the_file_is_made_no_lock_and_no_open_file_stays(tmp_path, monkeypatch, other):
    path, opened = tmp_path / "write.lock", []

    def create(p):
        opened.append(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return opened[-1]

    monkeypatch.setattr(lockfile, "_create", create)
    monkeypatch.setattr(lockfile, "os", FakeOs(**other))
    with pytest.raises(OSError, match="No space left"), lockfile.held(path, Busy):
        pytest.fail("the block ran without a lock")
    assert not path.exists()
    with pytest.raises(OSError):
        os.fstat(opened[0])


def test_on_windows_the_file_is_closed_while_held_and_removed_at_the_end(tmp_path, monkeypatch):
    path, opened, create = tmp_path / "write.lock", [], lockfile._create
    monkeypatch.setattr(lockfile, "_create", lambda p: opened.append(create(p)) or opened[-1])
    monkeypatch.setattr(lockfile, "os", FakeOs(name="nt"))
    with lockfile.held(path, Busy):
        with pytest.raises(OSError):   # Windows can't remove an open file
            os.fstat(opened[0])
        assert path.read_text() == f"pid {os.getpid()}\n"
    assert not path.exists()


def test_on_windows_a_file_number_of_0_does_not_pass_another_process_s_lock_for_ours(tmp_path, monkeypatch):
    """A disk without file numbers says 0 for every file, and FAT may use a number again: then the pid in the file decides."""
    path = tmp_path / "write.lock"

    def numberless(p):
        st = list(os.stat(p))
        st[1] = 0
        return os.stat_result(st)

    monkeypatch.setattr(lockfile, "os", FakeOs(name="nt", stat=numberless))
    with lockfile.held(path, Busy):
        path.write_text(f"pid {os.getpid() + 1}\n")
    assert path.exists()
    path.unlink()
    with lockfile.held(path, Busy):
        pass
    assert not path.exists()
