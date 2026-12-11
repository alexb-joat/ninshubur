# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The explorer's tripwire: three attempts to reach a denied address in 24 hours stop the whole explorer.

An *attempt* is a request the explorer was about to make that would have reached this machine or its network:
a site whose name resolves to a private or reserved address (refused at connect time, ``via: "connect"``), or a
redirect that points at one, or at a port other than 443 (``via: "redirect"``). Each attempt also stops the site that
made it. A redirect to another scheme (``ftp:``, an app link) is refused without counting, unless it names an IP
address or localhost. Links a page
merely *mentions* (``http://localhost:8000`` in a tutorial) are refused by the frontier and logged as
``ssrf_attempt`` with ``via: "link"``, but they don't count here: nothing was asked for, and counting them would
let any blog post pause the explorer.

The count covers events since the latest of ``tripwire_window_s`` ago, the last ``resume`` and the tripwire's own
last stop, so starting again starts from zero, whether by ``explore resume`` or by deleting the STOP file by hand
(the kill switch allows both): the attempts that tripped it once don't trip it again. When the count reaches
``tripwire_ssrf`` the tripwire writes the STOP file (``by: "tripwire"``). It fails closed: a log that exists but
can't be read refuses the run.

``tripped_by`` reads the same log back to say which attempts tripped it last: the ones counted just before its
latest ``stopped`` event. It writes nothing and keeps no state of its own, so it still answers after a resume.
"""
from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .killswitch import stop
from .store import explorer_home

STRONG = frozenset({"connect", "redirect"})
TAIL_BYTES = 8_000_000  # the log's last 8 MB: far more than a day of events at the explorer's page caps
NOT_IN_TAIL = "not in the log's last 8 MB"
URL_LIMIT = 80


@dataclass
class Count:
    n: int = 0
    since: float = 0.0
    error: str | None = None
    last: list[dict] | None = None


@dataclass
class Tripped:
    """The attempts behind the tripwire's latest stop, oldest first. ``at`` is that stop's time (None when the log
    holds no tripwire stop); ``missing`` is ``NOT_IN_TAIL`` when the log is longer than its last 8 MB and the stop,
    or some of its attempts, may lie before them; ``error`` says why the log couldn't be read."""
    attempts: list[dict] = field(default_factory=list)
    at: float | None = None
    missing: str | None = None
    error: str | None = None


def log_path(home: Path) -> Path:
    return explorer_home(home) / "logs" / "explorer.jsonl"


def _tail(path: Path) -> tuple[bytes, int] | str | None:
    """The log's last ``TAIL_BYTES`` and the offset they start at; None when there's no log; the error when it can't
    be read (a symlink in its place included)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"can't read {path}: {e.strerror or e}"
    try:
        size = os.fstat(fd).st_size
        start = max(0, size - TAIL_BYTES)
        return os.pread(fd, size - start, start), start
    except OSError as e:
        return f"can't read {path}: {e.strerror or e}"
    finally:
        os.close(fd)


def _events(raw: bytes, start: int) -> Iterator[dict]:
    for line in raw.split(b"\n")[1 if start else 0:]:  # the first line of a tail may be cut
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and type(e.get("at")) in (int, float):
            yield e


def count(home: Path, *, now: float, window_s: float) -> Count:
    """Strong ``ssrf_attempt`` events since the latest of ``now - window_s``, the last ``resumed`` and the tripwire's
    last ``stopped``."""
    since = now - window_s
    tail = _tail(log_path(home))
    if tail is None:
        return Count(since=since)
    if isinstance(tail, str):
        return Count(since=since, error=tail)
    hits: list[dict] = []
    for e in _events(*tail):
        if e.get("event") == "resumed" and e["at"] > since:
            since, hits = e["at"], [h for h in hits if h["at"] >= e["at"]]
        elif e.get("event") == "stopped" and e.get("by") == "tripwire":
            since, hits = max(since, e["at"]), []  # these attempts have had their stop; the log's order says which
        elif e.get("event") == "ssrf_attempt" and e.get("via") in STRONG and e["at"] >= since:
            hits.append(e)
    return Count(n=len(hits), since=since, last=hits[-3:])


def short_url(url: str, limit: int = URL_LIMIT) -> str:
    """A URL as text to read, not to follow: no scheme, no user name or password, no query or fragment (they can
    carry tokens; ``?…`` marks that there was one), cut to ``limit`` characters."""
    bare = url.split("#", 1)[0]
    rest, query = bare.split("?", 1) if "?" in bare else (bare, "")
    try:
        u = urlsplit(rest)
        s = u.netloc.rpartition("@")[2] + u.path if u.netloc else rest
    except ValueError:
        s = rest
    s += "?…" if query else ""
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _site(e: dict) -> str:
    """The attempt's site; for an address written as numbers, the address itself (the logged registrable name of
    ``127.0.0.1`` is ``0.1``)."""
    try:
        host = (urlsplit(str(e.get("url", ""))).hostname or "").lower()
        ipaddress.ip_address(host)
        return host
    except ValueError:
        return str(e.get("site") or "")[:80]


def tripped_by(home: Path, *, limit: int, window_s: float) -> Tripped:
    """The (at most ``limit``) strong attempts the tripwire counted when it last stopped the explorer, oldest first,
    each as ``{"at", "site", "via", "url"}`` with the URL cut short (``short_url``). The same reading as ``count``:
    an attempt counts from the latest of the stop's time less ``window_s``, the ``resumed`` before the stop and the
    tripwire stop before that. Read only, and it fails closed like ``count``: an unreadable log is an ``error``."""
    tail = _tail(log_path(home))
    if tail is None:
        return Tripped()
    if isinstance(tail, str):
        return Tripped(error=tail)
    since = float("-inf")
    hits: list[dict] = []
    out = Tripped()
    for e in _events(*tail):
        if e.get("event") == "resumed" and e["at"] > since:
            since, hits = e["at"], [h for h in hits if h["at"] >= e["at"]]
        elif e.get("event") == "stopped" and e.get("by") == "tripwire":
            counted = [h for h in hits if h["at"] >= e["at"] - window_s][-limit:] if limit > 0 else []
            out = Tripped(attempts=[{"at": h["at"], "site": _site(h), "via": str(h.get("via"))[:20],
                                     "url": short_url(str(h.get("url", "")))} for h in counted], at=e["at"])
            since, hits = max(since, e["at"]), []
        elif e.get("event") == "ssrf_attempt" and e.get("via") in STRONG and e["at"] >= since:
            hits.append(e)
    if tail[1] and (out.at is None or len(out.attempts) < limit):
        out.missing = NOT_IN_TAIL
    return out


def check(home: Path, limits, *, now: float) -> str | None:
    """None when the explorer may run; otherwise why not (and, at the threshold, the STOP file is written)."""
    from .. import stopcodes
    c = count(home, now=now, window_s=limits.tripwire_window_s)
    if c.error:
        stopcodes.note_halt(home, "tripwire_unreadable", now)  # an unreadable log six runs in a row is Alex's to look at
        return f"tripwire can't count ({c.error}); refusing to run"
    stopcodes.note_ok(home, "tripwire_unreadable")
    if c.n >= limits.tripwire_ssrf:
        hosts = ", ".join(dict.fromkeys(str(h.get("site") or h.get("url", ""))[:80] for h in c.last or []))
        reason = f"tripwire: {c.n} attempts to reach denied addresses in {limits.tripwire_window_s / 3600:g} h ({hosts})"
        stop(home, reason, by="tripwire", now=now)
        return reason
    return None
