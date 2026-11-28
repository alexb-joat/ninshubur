"""One writer at a time: a lock file made with O_EXCL (atomic on Linux, macOS and Windows), mode 0600, holding the writer's
pid, and removed when the writer ends, however it ends. ``settings.exclusive`` and ``profilewrites.exclusive`` use it.

A lock left behind by a writer that was killed (SIGKILL, the OOM killer, a power cut) is taken over: its pid is gone, or it
is older than ``STALE_S``, which no write comes near. A lock held by a live writer is never removed."""
from __future__ import annotations

import contextlib
import os
import re
import secrets
import time
from collections.abc import Iterator
from pathlib import Path

STALE_S = 600  # a write takes milliseconds: a lock this old was left by a process that hung or died


@contextlib.contextmanager
def held(path: Path, busy: type[Exception]) -> Iterator[None]:
    """Hold the lock file at ``path`` for the ``with`` block. Raises ``busy(str(path))`` while a live writer holds it."""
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
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:  # closed before the unlink below, which Windows needs
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            f.write(f"pid {os.getpid()}\n")
        yield
    finally:
        path.unlink(missing_ok=True)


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
