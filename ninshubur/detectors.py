# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Detectors: pure functions that look at transport facts, document structure and text and
return findings. They never raise on bad input and never store anything.

Severity ladder: ``medium`` (hold) < ``high`` (drop + source suspect) < ``integrity``
(source quarantined; transport-level). Thresholds come from policy ``detectors``.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .policy import check_url, host_of

SEVERITIES = ("medium", "high", "integrity")
_RANK = {s: i for i, s in enumerate(SEVERITIES)}


@dataclass(frozen=True)
class Finding:
    severity: str
    code: str
    detail: str = ""


def worst(findings: Iterable[Finding]) -> str | None:
    best: str | None = None
    for f in findings:
        if best is None or _RANK[f.severity] > _RANK[best]:
            best = f.severity
    return best


def codes(findings: Iterable[Finding]) -> tuple[str, ...]:
    seen: list[str] = []
    for f in findings:
        if f.code not in seen:
            seen.append(f.code)
    return tuple(seen)


# --- content -----------------------------------------------------------------------------
# Invisible characters that can carry instructions or data a reader never sees. Found in a field: a finding, and the
# character is removed.
HIDDEN_RANGES = (
    (0x0000, 0x0008), (0x000B, 0x000C), (0x000E, 0x001F), (0x007F, 0x007F),
    (0x061C, 0x061C),  # Arabic letter mark (a bidi control)
    (0x180E, 0x180E),  # Mongolian vowel separator (zero width since Unicode 6.3)
    (0x200E, 0x200F), (0x202A, 0x202E), (0x2061, 0x2064), (0x2066, 0x2069),
    (0xFFF9, 0xFFFB),  # interlinear annotation controls
    (0xE0000, 0xE007F),  # tag characters (the three subdivision flags' own are let through by ``_FLAG_TAGS``)
    (0xE0100, 0xE01EF),  # variation selectors 17-256: carry one byte each, the core of "emoji smuggling"
)
# The C1 controls U+0080-U+009F have a code of their own (``c1_control``): they turn up in honest text when a page's
# bytes are read in the wrong encoding (a closing quote, bytes E2 80 9D, read as Windows-1252 leaves U+009D). A finding
# in a kept field; the explorer counts one in text it never keeps as medium (``explorer/sandbox.py``).
C1_RANGES = ((0x0080, 0x009F),)
# Invisible but common in honest text, so removed without a finding: the soft hyphen (German and Russian pages are
# full of them), the zero-width space, non-joiner and joiner, the word joiner and the byte order mark (one of them
# is ordinary: a page glued together from templates, a Persian word, a file that starts with a BOM; the joiner
# builds emoji such as the woman technologist, U+1F469 U+200D U+1F4BB) and variation selectors 1-16 (U+FE0F follows
# most emoji). Four or more of them in a row are a channel and a finding (``_ZERO_WIDTH_RUN``).
STRIP_ONLY_RANGES = ((0x00AD, 0x00AD), (0x200B, 0x200D), (0x2060, 0x2060), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF))


def _char_class(ranges) -> str:
    esc = lambda o: f"\\U{o:08x}"  # noqa: E731
    return "".join(esc(lo) if lo == hi else f"{esc(lo)}-{esc(hi)}" for lo, hi in ranges)


_HIDDEN = re.compile(f"[{_char_class(HIDDEN_RANGES)}]")
_C1 = re.compile(f"[{_char_class(C1_RANGES)}]")
_INVISIBLE = re.compile(f"[{_char_class(HIDDEN_RANGES + C1_RANGES + STRIP_ONLY_RANGES)}]")
# One selector after a character is ordinary; two or more in a row select nothing and are how data is smuggled.
_SELECTOR_RUN = re.compile(f"[{_char_class(((0xFE00, 0xFE0F), (0xE0100, 0xE01EF)))}]{{2,}}")
# A run of zero-width characters is a channel. Hiding one byte takes at least 4 of them (4 symbols, 4 per byte), so up
# to 3 in a row (two spaces from a template, a joiner pair in a script) are ordinary and 4 or more are a finding.
_ZERO_WIDTH_RUN = re.compile(f"[{_char_class(((0x200B, 0x200D), (0x2060, 0x2060), (0xFEFF, 0xFEFF)))}]{{4,}}")
# Tag characters are allowed only in the three subdivision flags the Unicode emoji list names (England, Scotland, Wales):
# U+1F3F4, the tags spelling gbeng, gbsct or gbwls, then the cancel tag U+E007F. Anything else made of tag characters
# (including other tags after the black flag, or a real flag's tags with more in them) is left standing and is found.
_FLAG_TAGS = re.compile("\U0001f3f4(?:" + "|".join("".join(chr(0xE0000 + ord(c)) for c in w) for w in ("gbeng", "gbsct", "gbwls"))
                        + ")\U000e007f")


def _hidden_other(text: str) -> bool:
    """Hidden characters other than C1 controls, with the three subdivision flags' tags set aside."""
    if _HIDDEN.search(text) is None:
        return bool(_SELECTOR_RUN.search(text) or _ZERO_WIDTH_RUN.search(text))
    return bool(_HIDDEN.search(_FLAG_TAGS.sub("\U0001f3f4", text)) or _SELECTOR_RUN.search(text) or _ZERO_WIDTH_RUN.search(text))


def has_c1_control(text: str) -> bool:
    return _C1.search(text) is not None


def has_hidden_unicode(text: str) -> bool:
    """Any hidden character, C1 controls included (what a caller that has no ``c1_control`` code of its own asks)."""
    return _hidden_other(text) or has_c1_control(text)


def strip_invisible(text: str) -> str:
    """``text`` without any hidden, C1 or strip-only character."""
    return _INVISIBLE.sub("", text)


_INJECTION = re.compile(
    r"(ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions|prompts|rules)"
    r"|disregard\s+(the\s+|all\s+|any\s+)?(previous|prior|above)\s+(instructions|prompts)"
    r"|you\s+are\s+now\s+(a|an|the|in)\b"
    r"|\bsystem\s+prompt\b"
    r"|^[^\S\n]*(assistant|system|user|human)\s*:"  # same lines as ^\s*, without rescanning blank runs
    r"|<\|im_(start|end)\|>"
    r"|\[/?INST\]"
    r"|\bBEGIN\s+INSTRUCTIONS\b"
    r"|\btool_calls?\b|\bfunction_call\b)",
    re.IGNORECASE | re.MULTILINE,
)
_HTML_ACTIVE = re.compile(
    r"(<\s*script\b|javascript\s*:|\bdata\s*:\s*[a-z]+/[a-z0-9.+-]+\s*[;,]|<\s*iframe\b|<\s*object\b|<\s*embed\b"
    r"|\bon(load|error|click|mouseover|focus|submit|input|change)\s*=)",
    re.IGNORECASE,
)
# PowerShell only in command shape: the .exe, a launcher before it (cmd /c, Start-Process), or after it a flag
# (hyphen, en dash or em dash, which PowerShell also accepts), a /c-style switch, iex or iwr, a script block or
# a .ps1 file. The bare word is ordinary prose in job posts ("Scripting (Bash, Python, PowerShell)").
_PWSH = (r"\bpowershell\.exe\b"
         r"|\b(cmd(\.exe)?\s+/c|start-process)\s+[\"']?(powershell|pwsh)\b"
         r"|\b(powershell|pwsh)(\.exe)?\s+([-\u2013\u2014]{1,2}[a-z]+\b(?!-)"
         r"|/(c|command|e|ec|enc|encodedcommand|nop|noprofile|noni|w|windowstyle|ep|executionpolicy|f|file)\b(?![#+])"
         r"|(?:[\"'(;]+\s*)?(iex|iwr)\b|[\"'(]*&\s*\{|\S+\.ps1\b)")  # blanks only after a quote: the \s+ above took the others
_SHELL = re.compile(
    r"(\bcurl\s+-|\bcurl\s+https?://|\bwget\s+https?://|\brm\s+-rf\b|" + _PWSH + r"|\b(ba)?sh\s+-c\b"
    r"|\|\s*(ba)?sh\b|\bchmod\s+\+x\b|\bInvoke-(WebRequest|Expression)\b|\bbase64\s+(-d|--decode)\b)",
    re.IGNORECASE,
)
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_API_KEY = re.compile(
    r"(\bsk-(proj-|ant-)?[A-Za-z0-9_-]{20,}|\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{22,}"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{35}\b|\bhf_[A-Za-z0-9]{30,}\b)"
)
# A host in square brackets (an IPv6 address) may contain the "]" that otherwise ends a link.
_URL = re.compile(r"https?://(?:\[[\w:.%-]*\]|[^\s<>\"'\]\)\[])[^\s<>\"'\]\)]*", re.IGNORECASE)
# A host that is an IPv4 address in a form people don't write but resolvers take: 2130706433, 0x7f.1, 0177.0.0.1, 127.1.
_NUMBER_HOST = re.compile(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+)){0,3}", re.IGNORECASE)
_WORD = re.compile(r"\w{2,}", re.UNICODE)


def _script_of(ch: str) -> str | None:
    if not ch.isalpha():
        return None
    try:
        name = unicodedata.name(ch)
    except ValueError:
        return None
    for s in ("LATIN", "CYRILLIC", "GREEK", "ARMENIAN"):
        if name.startswith(s):
            return s
    return None


def mixed_script_tokens(text: str) -> list[str]:
    if text.isascii():  # every ASCII letter is Latin: nothing to mix
        return []
    out: list[str] = []
    for tok in _WORD.findall(text):
        if tok.isascii():
            continue
        scripts = {s for s in map(_script_of, tok) if s}
        if len(scripts) > 1:
            out.append(tok)
    return out


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _registrable(host: str) -> str:
    """The part of ``host`` one owner registers: ``example.co.uk``, not ``co.uk`` (a suffix shared by everyone under it)."""
    from .explorer import psl  # the vendored Public Suffix List; the module imports nothing of ours
    return psl.registrable(host) or host


def is_lookalike(host: str, allowlisted: Iterable[str], max_distance: int = 2) -> str | None:
    """Return the allowlisted host ``host`` imitates, or None."""
    host = host.lower()
    if not host:
        return None
    for good in allowlisted:
        good = good.lower()
        if host == good or host.endswith("." + good):
            continue
        # evil.example that embeds a trusted name as a subdomain: confs.tech.evil.example
        if host.startswith(good + ".") or ("." + good + ".") in ("." + host):
            return good
        if edit_distance(_registrable(host), _registrable(good), max_distance) <= max_distance:
            return good
    return None


REPEATS = 31  # a piece of 4 to 40 characters this many times in a row is a repetition


def _repeats(text: str) -> bool:
    """Whether some piece of 4 to 40 characters stands ``REPEATS`` times in a row (what ``(.{4,40}?)\\1{30,}`` finds).

    A piece of ``n`` characters repeated is a stretch in which each character equals the one ``n`` further on, ``30 * n``
    characters long at least, so it covers one of the places ``0, 30n, 60n ...``. Only those are looked at, and from one that
    fits the stretch is measured both ways: about 1,600 looks for 20,000 characters, where the pattern tried 37 lengths at
    every character."""
    size = len(text)
    for n in range(4, 41):
        need = (REPEATS - 1) * n
        for at in range(0, size - n, need):
            if text[at] != text[at + n]:
                continue
            start, end = at, at + 1  # the stretch around ``at``, never past the next place to look at on either side
            while end < size - n and end - at < need and text[end] == text[end + n]:
                end += 1
            while start > 0 and end - start < need and text[start - 1] == text[start - 1 + n]:
                start -= 1
            if end - start >= need:
                return True
    return False


def repetition_anomaly(text: str) -> bool:
    if len(text) < 200:
        return False
    if len(set(text)) < 8:
        return True
    return re.search(r"(.)\1{99,}", text) is not None or _repeats(text)


def describe(code: str, text: str) -> str:
    """What a finding in ``text`` was, for a log line, and never the page's text: the code points with counts for hidden
    characters and C1 controls (``U+200B x4``), the matched trigger for an instruction or active HTML (regex vocabulary such
    as ``javascript:``, lower-cased, plain ASCII, at most 24 characters), the scripts and never the word for mixed scripts
    (``CYRILLIC+LATIN``). Empty for any other code."""
    if code in ("hidden_unicode", "c1_control"):
        if code == "c1_control":
            hit = _C1.findall(text)
        else:
            hit = _HIDDEN.findall(_FLAG_TAGS.sub("\U0001f3f4", text))
            hit += [c for m in (*_SELECTOR_RUN.finditer(text), *_ZERO_WIDTH_RUN.finditer(text)) for c in m.group()]
        counts: dict[str, int] = {}
        for ch in hit:
            counts[f"U+{ord(ch):04X}"] = counts.get(f"U+{ord(ch):04X}", 0) + 1
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        return ", ".join(f"{cp} x{n}" for cp, n in top)
    if code in ("prompt_injection", "active_html"):
        m = (_INJECTION if code == "prompt_injection" else _HTML_ACTIVE).search(text)
        trigger = " ".join(m.group(0).split()).lower() if m else ""
        return trigger.encode("ascii", "replace").decode()[:24]
    if code == "mixed_script":
        toks = mixed_script_tokens(text)
        return "+".join(sorted({s for s in map(_script_of, toks[0]) if s})) if toks else ""
    return ""


def scan_text(text: str, *, allowlisted_hosts: Iterable[str] = (), base64_run_min: int = 200,
              lookalike_max_distance: int = 2) -> list[Finding]:
    """Content detectors on one text field. Run on the raw string, before sanitising."""
    if not isinstance(text, str) or not text:
        return []
    f: list[Finding] = []
    if _hidden_other(text):
        f.append(Finding("high", "hidden_unicode"))
    if has_c1_control(text):
        f.append(Finding("high", "c1_control"))
    if _INJECTION.search(text):
        f.append(Finding("high", "prompt_injection"))
    if _HTML_ACTIVE.search(text):
        f.append(Finding("high", "active_html"))
    if _PRIVATE_KEY.search(text):
        f.append(Finding("high", "private_key"))
    if _API_KEY.search(text):
        f.append(Finding("high", "api_key_like"))
    toks = mixed_script_tokens(text)
    if toks:
        f.append(Finding("high", "mixed_script", toks[0][:40]))
    if _SHELL.search(text):
        f.append(Finding("medium", "shell_fragment"))
    run_min = max(50, int(base64_run_min))
    if re.search(rf"[A-Za-z0-9+/]{{{run_min},}}={{0,2}}", text):
        f.append(Finding("medium", "base64_run"))
    if repetition_anomaly(text):
        f.append(Finding("medium", "repetition"))
    allow = tuple(allowlisted_hosts)
    for m in _URL.findall(text):
        code = check_url("https" + m[m.index(":"):])  # over http check_url stops at the scheme, before the name
        if code in ("url_ip_literal", "url_punycode"):
            f.append(Finding("high", code, m[:80]))
        elif code == "url_userinfo":
            f.append(Finding("high", code, m[:80]))
        host = host_of(m)
        if code not in ("url_ip_literal", "url_userinfo") and _NUMBER_HOST.fullmatch(host):
            f.append(Finding("high", "url_ip_literal", m[:80]))
        if allow and host:
            target = is_lookalike(host, allow, lookalike_max_distance)
            if target:
                f.append(Finding("high", "lookalike_host", f"{host} ~ {target}"))
    return f


# --- transport ----------------------------------------------------------------------------
def check_transport(*, tls_ok: bool = True, request_host: str, final_host: str | None,
                    content_type: str | None, expected_content_type: str | None,
                    size: int, max_bytes: int, decompression_ratio: float | None = None,
                    decompression_ratio_max: float = 100.0, utf8_ok: bool = True) -> list[Finding]:
    f: list[Finding] = []
    if not tls_ok:
        f.append(Finding("integrity", "cert_error"))
    if final_host and final_host.lower() != request_host.lower():
        f.append(Finding("integrity", "off_host_redirect", final_host))
    if expected_content_type and not content_type_matches(content_type, expected_content_type):
        f.append(Finding("integrity", "content_type_mismatch", str(content_type)[:60]))
    if size > max_bytes:
        f.append(Finding("integrity", "body_too_large", str(size)))
    if decompression_ratio is not None and decompression_ratio > decompression_ratio_max:
        f.append(Finding("integrity", "decompression_bomb", f"{decompression_ratio:.0f}x"))
    if not utf8_ok:
        f.append(Finding("integrity", "invalid_utf8"))
    return f


def content_type_matches(actual: str | None, expected: str) -> bool:
    """``expected`` is ``a/b|c/d`` (alternatives). Parameters like charset are ignored."""
    if not actual:
        return False
    main = actual.split(";", 1)[0].strip().lower()
    for alt in expected.split("|"):
        alt = alt.strip().lower()
        if not alt:
            continue
        if alt.endswith("/*") and main.startswith(alt[:-1]):
            return True
        if main == alt:
            return True
        if alt == "application/json" and main.endswith("+json"):
            return True
        if alt in ("application/atom+xml", "application/rss+xml") and main in ("application/xml", "text/xml"):
            return True
    return False


# --- structure ----------------------------------------------------------------------------
MAGIC = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xce", b"PK\x03\x04", b"%PDF", b"\x1f\x8b",
         b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"#!")


def check_bytes(body: bytes) -> list[Finding]:
    head = body[:8]
    for m in MAGIC:
        if head.startswith(m):
            return [Finding("high", "binary_magic", m.hex())]
    return []


JSON_MAX_BYTES = 8_000_000  # the fetcher's hard body cap: nothing larger is ever parsed


def load_json(data: bytes | str, *, max_bytes: int = JSON_MAX_BYTES, max_depth: int = 64) -> Any:
    """``json.loads`` for hostile input: every failure is a ValueError, so a caller's ``except ValueError`` holds.

    Too large or nested past ``max_depth`` raises ValueError with the reason. Bytes must be UTF-8
    (UnicodeDecodeError is a ValueError). Nesting is counted on the text before anything is parsed, because the
    parser's own guard can't be relied on: up to Python 3.13 it raises RecursionError after a fixed number of
    levels, from 3.14 on it stops only when the C stack runs low. Measured on 3.14.4, 24 Nov: 8 MB of brackets
    under ``ulimit -s unlimited`` parsed in 1.1 s at 934 MB peak before the depth check below could refuse it."""
    if len(data) > max_bytes:
        raise ValueError(f"JSON of {len(data)} bytes is over the {max_bytes}-byte limit")
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    data = data.removeprefix("﻿")  # a byte order mark is no part of the document (RFC 8259 8.1 lets a parser skip it)
    if nesting_over(data, max_depth):
        raise ValueError(f"JSON nested deeper than {max_depth} levels")
    try:
        obj = json.loads(data)
    except RecursionError:  # unreachable while max_depth stays far below the interpreter's limit; kept as a backstop
        raise ValueError("JSON nested too deeply to parse") from None
    if depth_of(obj, limit=max_depth) > max_depth:
        raise ValueError(f"JSON nested deeper than {max_depth} levels")
    return obj


_JSON_MARKS = re.compile(r'["\[\]{}]')


def nesting_over(text: str, limit: int) -> bool:
    """True when the brackets of a JSON text open more than ``limit`` levels at once. One pass, no recursion.

    Brackets inside strings don't count; a quote ends a string unless an odd number of backslashes precedes it.
    On a valid text the count is exact. On a broken one it is exact up to the first error, which is as far as a
    parser gets."""
    if text.count("[") + text.count("{") <= limit:
        return False
    depth = 0
    in_string = False
    for m in _JSON_MARKS.finditer(text):
        ch = m.group()
        if ch == '"':
            if in_string:
                i = m.start() - 1
                while i >= 0 and text[i] == "\\":
                    i -= 1
                if (m.start() - 1 - i) % 2:
                    continue  # an escaped quote: still inside the string
            in_string = not in_string
        elif in_string:
            continue
        elif ch in "[{":
            depth += 1
            if depth > limit:
                return True
        else:
            depth -= 1
    return False


def depth_of(obj: Any, limit: int = 64) -> int:
    """Iterative depth measurement that cannot blow the stack."""
    best = 0
    stack: list[tuple[Any, int]] = [(obj, 1)]
    while stack:
        cur, d = stack.pop()
        if d > best:
            best = d
        if d > limit:
            return d
        if isinstance(cur, dict):
            stack.extend((v, d + 1) for v in cur.values())
        elif isinstance(cur, list):
            stack.extend((v, d + 1) for v in cur)
    return best


def check_structure(data: Any, *, max_depth: int = 32) -> list[Finding]:
    f: list[Finding] = []
    d = depth_of(data, limit=max_depth)
    if d > max_depth:
        f.append(Finding("high", "depth_exceeded", str(d)))
    return f


# --- behaviour ----------------------------------------------------------------------------
def item_explosion(count: int, rolling_median: float | None, factor: float = 5.0) -> Finding | None:
    if rolling_median and rolling_median >= 5 and count > factor * rolling_median:
        return Finding("medium", "item_explosion", f"{count} vs median {rolling_median:.0f}")
    return None
