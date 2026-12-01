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
    _s("stop_alex", "explorer/killswitch", "Alex (or the page, at his click) wrote the STOP file; only `explore resume` removes it."),
    _s("stop_file", "explorer/killswitch", "a STOP file with no note, or one written by something unknown, stops as much as any other."),
    _s("stop_global", "control", "the global STOP file stops all fetching; only `ninshubur resume` removes it."),
    _s("tripwire", "explorer/tripwire", "three attempts to reach a denied address in 24 h: what the explorer sent, not the network's state."),
    _e("tripwire_unreadable", "explorer/tripwire",
       "the explorer's log could not be read, so the tripwire cannot count and the run is refused; a read error is the disk's, and fails closed.",
       (HOUR,), 6),
    _s("stopcodes", "stopcodes", "an environment code reached its cap of tries in a row and wrote the STOP file; Alex looks first."),
    # -- a site the explorer found -------------------------------------------------------------------------------
    _s("soft_404", "explorer/frontier", "a random path answered like a page: the site answers anything, so none of its pages mean anything."),
    _s("near_duplicates", "explorer/frontier", "most of its recent pages are near-identical: a generated maze or a tarpit."),
    _s("parked", "explorer/frontier", "a parked or for-sale lander, nothing to read."),
    _s("no_yield", "explorer/frontier", "30 pages with nothing useful in them."),
    _e("probe_no_answer", "explorer/frontier",
       "three probes got no answer: the site was down, or this machine could not reach it (a failed lookup, a robots.txt that did not answer). "
       "It is reopened after 1, 3, then 7 days, only when the cause was a transport fault; a refusal (robots disallow, a denied address) never is.",
       (DAY, 3 * DAY, 7 * DAY), 3),
    _s("resume_cap", "stopcodes", "a site was reopened up to its cap and stopped again for the same reason: Alex decides."),
    _s("ssrf_connect", "explorer/gate", "a site's name resolved to a private or reserved address at connect time."),
    _s("ssrf_redirect", "explorer/gate", "a redirect pointed at a private address or a port other than 443."),
    _s("taint", "explorer/ladder", "a page carried high-severity content (injection, hidden text, a key); the site stops, its text is never kept."),
    _s("cert_error", "explorer/ladder",
       "the certificate did not verify. A captive Wi-Fi page causes this too, but so does an interception; it is not told apart, so it stays."),
    _s("decompression_bomb", "explorer/ladder", "the answer expanded far past its size: an attack on the parser."),
    _s("body_too_large", "explorer/ladder", "the answer was larger than the byte cap."),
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
       "the parser sandbox cannot run (bubblewrap missing or blocked after an update); nothing is fetched without it. A fix is Alex's, "
       "so six runs in a row stop the explorer where he can see it.", (HOUR,), 6),
    _e("byte_budget", "explorer/cycle",
       "the 24-hour byte budget is spent; the queue waits and the window slides on by itself. The halt costs no request and the budget "
       "is the limit, so there is no cap on halts.", (HOUR,), None),
    _s("cycle_errors", "explorer/cycle",
       "three pages in one cycle failed with an exception of our own: a bug that would break the rest of the queue too; it stops until Alex."),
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
    _s("broken", "schedule", "five answers in a row of 401/403/404/410: the address or its access is gone."),
    _s("review_overdue", "schedule", "the trust review is overdue; Alex's review ends it."),
    _s("disabled", "schedule", "paused by Alex or removed from config."),
    _s("suspect", "ingest", "a source fetched but its items are held (high-taint item, schema drift, low reputation)."),
    _s("schema_drift", "ingest", "a source's page no longer fits its schema."),
)

# The detectors' codes: a finding quarantines the item or the source. They are about what a page says, never about the network.
_DETECTORS = (
    "hidden_unicode", "prompt_injection", "active_html", "private_key", "api_key_like", "mixed_script", "url_ip_literal",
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
    return {"alex": "stop_alex", "tripwire": "tripwire", "stopcodes": "stopcodes", "cycle": "cycle_errors"}.get(
        by, "stop_alex" if by == "the web page" else "stop_file")


def cause_of(reason: str | None) -> str:
    """The cause named at the end of a ``probe_no_answer`` reason: ``(last: ConnectTimeout)``."""
    m = re.search(r"\(last: ([^)]*)\)", reason or "")
    return m.group(1).strip() if m else ""
