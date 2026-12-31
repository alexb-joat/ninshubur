# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The stop table: every code that stops the explorer, a site or a source, classed once.

``safety``      the code is about what was sent or asked, or it is Alex's own call. Nothing in Ninshubur clears it or tries
                again: only Alex's command does (``explore resume``, ``sites``, ``sources review --clear``).
``environment`` the code is about this machine or the network at that moment (no Wi-Fi after a wake, a lookup that failed,
                a clock that jumped, a robots.txt that did not answer). It resumes by itself, but only with a wait that
                grows (``backoff_s``) and a cap on tries (``cap``); past the cap it becomes a stop that waits for Alex.

A code that is unclear is ``safety``: ``classify`` answers ``unknown`` (safety) for a code with no row, so a new stop can
never resume by itself because someone forgot to class it. ``tests/test_stopcodes.py`` fails when a code in the code has no row.

What resumes, and where it runs:

* a **site** stopped by ``probe_no_answer`` (the site did not answer three probes) is reopened by ``resume_sites`` at the start of
  each explorer cycle once ``backoff_s[n]`` has passed since the stop, when the last cause was a transport fault (``ENV_CAUSES``);
  never when the site refused (robots.txt disallows, a denied address). After ``cap`` reopenings its reason becomes
  ``resume_cap: ...``, a safety code. Its dropped URLs go back in the queue.
* a **halt** of one cycle (offline, no sandbox, a jumped clock, a spent byte budget) writes nothing that needs clearing: the next
  timer run asks again. ``note_halt`` counts the runs in a row that ended on the same code, and at ``cap`` writes the explorer's STOP
  file (``by: "stopcodes"``): a stop that waits for Alex. A code with ``cap=None`` never does that: its halt costs no request and
  counts against no site.
* a **lock** left by a killed process is taken over by ``lockfile.held`` (its pid is gone, or it is older than ``STALE_S``).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

SAFETY, ENVIRONMENT = "safety", "environment"
HOUR, DAY = 3600.0, 86400.0


@dataclass(frozen=True)
class Row:
    code: str
    cls: str
    why: str                              # one sentence: what the code means and why it has this class
    where: str = ""                       # the module that raises or writes it
    backoff_s: tuple[float, ...] = ()     # environment: the wait before the 1st, 2nd, ... resume; the last repeats
    cap: int | None = None                # environment: tries before it waits for Alex; None: no cap, and why is in ``why``


def _s(code: str, where: str, why: str) -> Row:
    return Row(code, SAFETY, why, where)


def _e(code: str, where: str, why: str, backoff_s: tuple[float, ...], cap: int | None) -> Row:
    return Row(code, ENVIRONMENT, why, where, backoff_s, cap)


_ROWS = (
    # -- the explorer's STOP file ------------------------------------------------------------------------------
    _s("stop_alex", "explorer/killswitch",
       "the person running Ninshubur (by command, or with a click on its page) wrote the STOP file; only `explore resume` removes it."),
    _s("stop_file", "explorer/killswitch", "a STOP file with no note, or one written by something unknown, stops as much as any other."),
    _s("stop_global", "control", "the global STOP file stops all fetching; only `ninshubur resume` removes it."),
    _s("tripwire", "explorer/tripwire", "three attempts to reach a denied address in 24 h: what the explorer sent, not the network's state."),
    _e("tripwire_unreadable", "explorer/tripwire",
       "the explorer's log could not be read, so the tripwire cannot count and the run is refused; a read error is the disk's, and fails closed.",
       (HOUR,), 6),
    _s("stopcodes", "stopcodes", "an environment code reached its cap of tries in a row and wrote the STOP file; Alex looks first."),
    # -- a site the explorer found -------------------------------------------------------------------------------
    _s("soft_404", "explorer/frontier", "a random path answered like a page: the site answers anything, so none of its pages mean anything."),
    _s("near_duplicates", "explorer/frontier", "most of its recent pages that yielded nothing are near-identical: a generated maze or a tarpit."),
    _s("parked", "explorer/frontier", "a parked or for-sale lander, nothing to read."),
    _s("no_yield", "explorer/frontier", "30 pages in a row with no new record in them."),
    _e("probe_no_answer", "explorer/frontier",
       "three probes got no answer: the site was down, or this machine could not reach it (a failed lookup, a robots.txt that did not answer). "
       "It is reopened after 1, 3, then 7 days, only when the cause was a transport fault; a refusal (robots disallow, a denied address) never is.",
       (DAY, 3 * DAY, 7 * DAY), 3),
    _s("robots_crawl_delay", "fetch",
       "robots.txt asks for a Crawl-delay over 600 s, more than Ninshubur waits between two requests: the site's own answer, "
       "like a Disallow, so each request is refused and a site the explorer stopped for it is not reopened by itself."),
    _s("retry_after", "fetch",
       "the host's Retry-After asks to be left alone for more than 600 s: its requests are refused until that time, and no site is "
       "stopped or loses a try for it."),
    _s("waits_unreadable", "fetch",
       "the stored Retry-After waits (explorer/pace.db) can't be read, so no host is asked until they can; no host said to "
       "wait, and no site is stopped or loses a try for it."),
    _s("resume_cap", "stopcodes", "a site was reopened up to its cap and stopped again for the same reason: Alex decides."),
    _s("ssrf_connect", "explorer/gate", "a site's name resolved to a private or reserved address at connect time."),
    _s("ssrf_redirect", "explorer/gate", "a redirect pointed at a private address or a port other than 443."),
    _s("taint", "explorer/ladder",
       "a page carried high-severity content: hidden text, a login in a URL or mixed scripts anywhere on it, or a key, an "
       "instruction or active HTML in a text the explorer keeps; the site stops, its text is never kept. The same words in "
       "text it only scans are medium."),
    _s("cert_error", "explorer/ladder",
       "the certificate did not verify. A captive Wi-Fi page causes this too, but so does an interception; it is not told apart, so it stays."),
    _s("decompression_bomb", "explorer/ladder", "the answer expanded far past its size: an attack on the parser."),
    _s("body_too_large", "explorer/ladder", "the answer was larger than the byte cap. It refuses a feed; the explorer "
       "now refuses only the page, so an explorer site with this reason was stopped by an earlier version."),
    _s("invalid_utf8", "explorer/ladder", "the page was not valid UTF-8."),
    _s("parser_timeout", "explorer/ladder", "the page took the parser past its time limit."),
    _s("parser_memory", "explorer/ladder", "the page took the parser past its memory limit."),
    _s("parser_killed", "explorer/ladder", "the sandbox killed the parser while it read this page."),
    _s("parser_crashed", "explorer/ladder", "the parser crashed on this page."),
    _s("parser_output_too_large", "explorer/ladder", "the parser's answer for this page was larger than allowed."),
    _s("parser_output_invalid", "explorer/ladder", "the parser's answer for this page did not pass the re-check."),
    # -- halts of one cycle --------------------------------------------------------------------------------------
    _e("offline", "explorer/cycle",
       "no fixed host of an enabled source resolves with a route: the machine is offline. Nothing was counted against any site, and the "
       "halt costs no request, so there is no cap; the hours are excused, not stopped.", (HOUR,), None),
    _e("clock_jump", "explorer/cycle",
       "the clock moved by minutes during one URL's work (a suspend or a time sync): a request that failed then says nothing about its site.",
       (HOUR,), 3),
    _e("sandbox_unavailable", "explorer/cycle",
       "the parser sandbox cannot run (bubblewrap missing or blocked after an update); nothing is fetched without it. A fix is the owner's, "
       "so six runs in a row stop the explorer where its owner can see it.", (HOUR,), 6),
    _e("byte_budget", "explorer/cycle",
       "the 24-hour byte budget is spent; the queue waits and the window slides on by itself. The halt costs no request and the budget "
       "is the limit, so there is no cap on halts.", (HOUR,), None),
    _e("cycle_errors", "explorer/cycle",
       "three pages in one cycle failed with an exception of our own: a bug that would break the rest of the queue too, or a fault of this "
       "machine that passes. The queue waits and the next timer run tries again; three cycles in a row that end this way stop the "
       "explorer where its owner can see it, and only a cycle that reads a page with no error of ours starts the count again.", (HOUR,), 3),
    _s("cycle_error", "explorer/cycle", "one URL failed with an exception of our own: it leaves the queue and nothing retries it."),
    _s("disk_quota", "explorer/cli", "the explorer folder is over disk_quota_bytes; that limit is Alex's."),
    # -- locks and the hand-off ---------------------------------------------------------------------------------
    _e("lock_stale", "lockfile",
       "a lock left by a killed writer (its pid is gone, or it is older than STALE_S) is taken over by the next writer.", (0.0,), None),
    _e("lock_busy", "lockfile",
       "a live writer holds the lock; the other one waits for its next tick. A live holder renews its lock, a dead one is `lock_stale`.",
       (HOUR,), None),
    _e("handoff_torn", "explorer/handoff",
       "a hand-off file ends in half a line (a killed run): the writer ends that line before its next one, the reader takes whole lines only.",
       (0.0,), None),
    _e("handoff_write_failed", "explorer/handoff",
       "the hand-off file could not be written (disk full, a capped file); the run goes on and the next run tries again.", (HOUR,), None),
    # -- main daemon: a source's health ------------------------------------------------------------------------
    _s("quarantined", "ingest", "a source broke the integrity rules, its reputation fell, or it tainted too many items; `sources review --clear` only."),
    _s("broken", "schedule", "every address the source plans is gone (five answers in a row of 401/403/404/410 each), "
                              "or five runs in a row with a refused follow-up link."),
    _s("review_overdue", "schedule", "the trust review is overdue; Alex's review ends it."),
    _s("disabled", "schedule", "paused by Alex or removed from config."),
    _s("suspect", "ingest", "a source fetched but its items are held (high-taint item, schema drift, low reputation)."),
    _s("schema_drift", "ingest", "a source's page no longer fits its schema."),
)

# The detectors' codes: a finding quarantines the item or the source. They are about what a page says, never about the network.
_DETECTORS = (
    "hidden_unicode", "c1_control", "prompt_injection", "active_html", "private_key", "api_key_like", "mixed_script", "url_ip_literal",
    "url_punycode", "url_userinfo", "lookalike_host", "binary_magic", "depth_exceeded", "shell_fragment", "base64_run",
    "repetition", "item_explosion", "off_host_redirect", "content_type_mismatch",
)

TABLE: dict[str, Row] = {r.code: r for r in _ROWS}
for _c in _DETECTORS:
    TABLE[_c] = Row(_c, SAFETY, "a detector found it in what a page said: a finding about content, not the network.", "detectors")

UNKNOWN = Row("unknown", SAFETY, "a code with no row in this table; it is treated as a stop that waits for Alex.", "")

# A probe or fetch that got no answer is the machine's or the network's fault only for these causes (``Fetched.error``: an
# exception class name, or the refusal code). Anything else (robots disallow, a denied host, a certificate) is the site's own answer.
ENV_CAUSES = frozenset({"robots_unreachable", "NameNotResolved", "ConnectTimeout", "ConnectError", "ReadTimeout", "ReadError",
                        "WriteTimeout", "PoolTimeout", "RemoteProtocolError", "DeadlineExceeded", "http_429", "http_503"})

_CODE = re.compile(r"[A-Za-z0-9_]+")


def code_of(reason: str | None) -> str:
    """The code a stop reason starts with: ``probe_no_answer: 3 probes ...`` is ``probe_no_answer``."""
    m = _CODE.match((reason or "").strip())
    return m.group(0) if m else ""


def classify(reason_or_code: str | None) -> Row:
    """The row for a stop reason or a code; ``UNKNOWN`` (safety) when there is none."""
    return TABLE.get(code_of(reason_or_code), UNKNOWN)


def stop_code(note: dict | None) -> str:
    """The code of a STOP file's note, by who wrote it."""
    by = str((note or {}).get("by", "?"))
    return {"alex": "stop_alex", "tripwire": "tripwire", "stopcodes": "stopcodes", "cycle": "stopcodes"}.get(
        by, "stop_alex" if by == "the web page" else "stop_file")


def cause_of(reason: str | None) -> str:
    """The cause named at the end of a ``probe_no_answer`` reason: ``(last: ConnectTimeout)``."""
    m = re.search(r"\(last: ([^)]*)\)", reason or "")
    return m.group(1).strip() if m else ""


# -- resume: sites ---------------------------------------------------------------------------------------------------------
def resume_sites(fr, now: float | None = None) -> list[str]:
    """Reopen the sites whose stop is an environment code, whose cause was a transport fault, and whose wait is over.

    Called at the start of every explorer cycle, with the frontier's clock (injectable). The wait is ``backoff_s[n]`` after the
    stop, ``n`` being the reopenings so far; at ``cap`` reopenings the reason becomes ``resume_cap: ...`` (safety, so nothing
    reopens it again). A site's dropped URLs go back in the queue and its candidate rows back to ``candidate``. Returns the sites reopened."""
    from .db import rows
    now = fr.now() if now is None else now
    opened: list[str] = []
    for s in rows(fr.conn, "SELECT site, status_reason, status_at, resumes FROM explorer_sites WHERE status='stopped'"):
        reason = s["status_reason"] or ""
        row = classify(reason)
        if row.cls != ENVIRONMENT or not row.backoff_s or s["status_at"] is None:
            continue
        if row.code == "probe_no_answer" and cause_of(reason) not in ENV_CAUSES:
            continue  # the site refused, or the cause is not known: that is the site's answer
        n = int(s["resumes"] or 0)
        if row.cap is not None and n >= row.cap:
            _cap(fr, s, row, n, now)
            continue
        if now - float(s["status_at"]) < row.backoff_s[min(n, len(row.backoff_s) - 1)]:
            continue
        _reopen(fr, s["site"], row, n, now)
        opened.append(s["site"])
    return opened


def requeue_site(fr, site: str, code: str, resumes: int, now: float) -> int:
    """Open ``site`` again at the rung it stopped on and queue the URLs its stop dropped (and their candidate rows) again.
    Returns how many URLs went back in the queue. The caller writes the log line that says who asked and why."""
    with fr.conn:
        fr.conn.execute("UPDATE explorer_sites SET status='open', status_reason=NULL, status_at=NULL, probe_misses=0, resumes=?, "
                        "day=NULL, pages_day=0 WHERE site=?", (resumes, site))
        n = fr.conn.execute("UPDATE explorer_frontier SET status='queued', outcome=CASE WHEN instr(outcome, ' | busy ') > 0 "  # its busy tries count on
                            "THEN substr(outcome, instr(outcome, ' | busy ') + 3) END WHERE site=? AND status='dropped' AND outcome LIKE ?",
                            (site, f"site stopped: {code}%")).rowcount
        if fr.conn.execute("SELECT 1 FROM sqlite_master WHERE name='explorer_candidates'").fetchone():
            fr.conn.execute("UPDATE explorer_candidates SET status='candidate', status_reason=?, status_at=? WHERE status='rejected' "
                            "AND id IN (SELECT candidate_id FROM explorer_frontier WHERE site=? AND status='queued' "
                            "AND candidate_id IS NOT NULL)", (f"reopened after {code}", now, site))
    return n


def _reopen(fr, site: str, row: Row, n: int, now: float) -> None:
    requeue_site(fr, site, row.code, n + 1, now)
    fr.log.write({"event": "site_resumed", "site": site, "code": row.code, "resumes": n + 1, "at": round(now, 3)})


def _cap(fr, s: dict, row: Row, n: int, now: float) -> None:
    reason = f"resume_cap: reopened {n} times and stopped again ({s['status_reason']})"[:200]
    with fr.conn:
        fr.conn.execute("UPDATE explorer_sites SET status_reason=? WHERE site=?", (reason, s["site"]))
    fr.log.write({"event": "resume_cap", "site": s["site"], "code": row.code, "resumes": n, "at": round(now, 3)})


# -- resume: the halts of one cycle ----------------------------------------------------------------------------------------
STREAK = "halt-streak.json"


def _streak_path(home: Path) -> Path:
    from .explorer.store import explorer_home
    return explorer_home(home) / STREAK


def _load(home: Path) -> dict:
    try:
        data = json.loads((Path(home) / "explorer" / STREAK).read_text())  # a read makes no folder
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(home: Path, data: dict) -> None:
    p = _streak_path(home)
    tmp = p.with_name(f".{STREAK}.{os.getpid()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, p)
    except OSError:
        tmp.unlink(missing_ok=True)  # the count is a convenience: a disk that can't take it must not end the run


def note_halt(home: Path, code: str, now: float, *, by: str = "stopcodes") -> str | None:
    """A cycle ended on ``code``. Counts the runs in a row that did, and at the row's cap (a safety code: at the first) writes the
    explorer's STOP file. Returns the reason written, else None. A code with no cap is not counted at all."""
    from .explorer import killswitch
    row = TABLE.get(code, UNKNOWN)
    limit = row.cap if row.cls == ENVIRONMENT else 1
    if limit is None:
        return None
    data = _load(home)
    entry = data.get(code) if isinstance(data.get(code), dict) else {}
    n = entry.get("n", 0) + 1 if isinstance(entry.get("n", 0), int) else 1
    if n < limit:
        data[code] = {"n": n, "first": entry.get("first", round(now, 3)), "last": round(now, 3)}
        _save(home, data)
        return None
    data.pop(code, None)
    _save(home, data)
    reason = f"{code}: {n} {'run' if n == 1 else 'runs in a row'} ended on it; stopped for Alex ({row.why})"[:300]
    killswitch.stop(home, reason, by=by, now=now)
    return reason


def note_ok(home: Path, *codes: str) -> None:
    """A run got past these checks: their counts start again."""
    data = _load(home)
    if any(c in data for c in codes):
        for c in codes:
            data.pop(c, None)
        _save(home, data)
