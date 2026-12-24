# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One writer at a time: a lock file made with O_EXCL (atomic on Linux, macOS and Windows), mode 0600, holding the writer's
pid, and removed when the writer ends, however it ends. ``settings.exclusive`` and ``profilewrites.exclusive`` use it, and
so does a crawl (``schedule.Scheduler.run_once``), which holds ``crawl.lock`` for minutes and so renews it (``renew_s``).

A lock left behind by a writer that was killed (SIGKILL, the OOM killer, a power cut) is taken over: its pid is gone, or it
is older than ``STALE_S``, which no write comes near and a renewed lock never reaches. A writer that slept for longer than
that (a laptop closed in the middle of a write) may find its lock taken over when it wakes: it then renews and removes only
its own file, never the lock of the writer that has it now."""
from __future__ import annotations

import contextlib
import os
import re
import secrets
import threading
import time
from collections.abc import Iterator
from pathlib import Path

STALE_S = 600  # a write takes milliseconds: a lock this old was left by a process that hung or died


@contextlib.contextmanager
def held(path: Path, busy: type[Exception], *, renew_s: float | None = None) -> Iterator[None]:
    """Hold the lock file at ``path`` for the ``with`` block. Raises ``busy(str(path))`` while a live writer holds it.
    ``renew_s``: touch the file this often while held, for a holder that may outlast ``STALE_S``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = _create(path)
    except FileExistsError:
        st = stale(path, time.time())
        if st is None or not take_over(path, st):
            raise busy(str(path)) from None
        try:  # the stale file is gone; O_EXCL still decides between two takers, so only one of them gets here
            fd = _create(path)
        except FileExistsError:
            raise busy(str(path)) from None
    # The file stays open while held: an inode in use is never given to another file, so the lock of a later writer can't pass for
    # this one. Windows can't remove an open file, so there it is closed before the block runs, and _still looks at the pid too.
    windows, mine = os.name == "nt", None
    try:
        try:
            if not windows:
                mine = os.fstat(fd)
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            os.write(fd, _text())
            if windows:  # asked while open, when nobody can move the file away: the path is surely this one
                mine = os.stat(path)
        finally:
            if windows:
                os.close(fd)
        done = threading.Event()
        renewer = threading.Thread(target=_renew, args=(path, mine, renew_s, done), name=f"renew {path.name}", daemon=True) \
            if renew_s else None
        if renewer:
            renewer.start()
        try:
            yield
        finally:
            done.set()
            if renewer:  # stopped before the unlink, so it never touches a lock someone takes after us
                renewer.join()
    finally:
        try:
            if mine is None or _still(path, mine):  # None: it failed a moment after the file was made, so the file is ours
                path.unlink(missing_ok=True)
        finally:
            if not windows:
                os.close(fd)


def _text() -> bytes:
    return f"pid {os.getpid()}\n".encode()


def _still(path: Path, mine: os.stat_result) -> bool:
    """Whether the lock file at ``path`` is the one this writer made, and not that of a writer that took over. Between this look and
    the unlink a take-over still fits in, but only of a lock that is stale at that very moment. On Windows the file number may
    be 0 or used again (FAT), so there the file must also name this process; in doubt the lock stays, until its age frees it."""
    try:
        return os.path.samestat(os.stat(path), mine) and (os.name != "nt" or path.read_bytes().strip() == _text().strip())
    except OSError:
        return False


def _renew(path: Path, mine: os.stat_result, every: float, done: threading.Event) -> None:
    while not done.wait(every):
        with contextlib.suppress(OSError):
            if _still(path, mine):
                os.utime(path)


def _create(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def alive(pid: int) -> bool:
    """False only when no process has this pid. On Windows os.kill(pid, 0) would end the process, so the age bound decides."""
    if os.name == "nt":
        return True
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # it exists, and belongs to someone else
    return True


def stale(path: Path, now: float) -> os.stat_result | None:
    """The lock file's stat when it was left behind: the pid it names is gone, or it is older than STALE_S."""
    try:
        st = os.stat(path)
        text = path.read_text(encoding="utf-8", errors="replace")[:64]
    except OSError:
        return None
    m = re.fullmatch(r"pid (\d+)\s*", text)
    return st if now - st.st_mtime > STALE_S or (m is not None and not alive(int(m.group(1)))) else None


def take_over(path: Path, st: os.stat_result) -> bool:
    """Move a stale lock aside. True when the file moved is the one judged stale: of two takers only one can move it, and
    one that finds it moved a lock taken in the meantime puts it back (never over another) and gives way."""
    grave = path.with_name(f"{path.name}.stale-{os.getpid()}-{secrets.token_hex(4)}")
    try:
        os.rename(path, grave)
    except OSError:
        return False  # gone: another taker moved it first
    try:
        moved = os.stat(grave)
        if (moved.st_ino, moved.st_mtime_ns) == (st.st_ino, st.st_mtime_ns):
            return True
        with contextlib.suppress(OSError):
            os.link(grave, path)
        return False
    finally:
        grave.unlink(missing_ok=True)
