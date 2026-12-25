# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Job boards found in crawled text, and the boards a person chose to watch.

Hiring-thread comments often link the employer's job board on a service Ninshubur already reads (Greenhouse, Ashby,
Lever). :func:`board_links` finds those links in plain text; ingest stores them as *board candidates*, which are never
fetched. A person looks at them with ``ninshubur sources boards`` and adds one with ``--watch``, which writes
``boards.yaml`` in the data folder. :func:`merge_watched` adds that file's boards to the matching source's
``params.boards`` when the config loads, so ``config.yaml`` itself is never rewritten.
"""
from __future__ import annotations

import copy
import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .adapters import ashby, greenhouse, lever
from .home import not_utf8
from .logs import JsonlLog, now_iso, write_private

OVERLAY = "boards.yaml"
AUDIT = "logs/boards.jsonl"

# platform -> (adapter name, the adapter's own token check, host pattern). The host pattern is anchored on both
# sides: nothing may come before the host but a scheme or a non-host character, and the host must be followed by "/".
# Only hosts the adapters' fixed API hosts serve are listed; other spellings (EU hosts, for one) are left out.
_NOT_HOST = r"(?<![\w.-])(?:https?://)?"
PLATFORMS: dict[str, tuple[str, re.Pattern, re.Pattern]] = {
    "greenhouse": ("greenhouse", greenhouse.BOARD_RE, re.compile(_NOT_HOST + r"(?:job-boards|boards)\.greenhouse\.io/", re.I)),
    "ashby": ("ashby", ashby.BOARD_RE, re.compile(_NOT_HOST + r"jobs\.ashbyhq\.com/", re.I)),
    "lever": ("lever", lever.BOARD_RE, re.compile(_NOT_HOST + r"jobs\.lever\.co/", re.I)),
}
ADAPTER_PLATFORM = {adapter: platform for platform, (adapter, _, _) in PLATFORMS.items()}
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TRUNCATED = ("...", "…")       # HN shortens long link text; a token cut short there is not a board name
_NOT_BOARDS = frozenset({"embed", "api", "jobs", "v1"})  # path words on these hosts that are not a company's board
_GH_EMBED = "embed/job_board?for="                       # Greenhouse's embedded board: the token follows "for="


@dataclass(frozen=True)
class BoardRef:
    platform: str
    board: str
    url: str

    @property
    def adapter(self) -> str:
        return PLATFORMS[self.platform][0]


def normalise(platform: str, board: str) -> str | None:
    """The board token as the adapter would fetch it, or None when the adapter would drop it. Greenhouse's adapter
    takes lowercase tokens only, so Greenhouse tokens are lowercased; Ashby and Lever keep their case."""
    if platform not in PLATFORMS:
        return None
    _, board_re, _ = PLATFORMS[platform]
    token = board.lower() if platform == "greenhouse" else board
    if token.lower() in _NOT_BOARDS or not board_re.match(token):
        return None
    return token


def names_board(company: str | None, board: str) -> bool:
    """Whether a company name and a board token look like the same name ("K2 Space" and ``k2spacecorporation``):
    one is the start of the other once case and punctuation are dropped, and the shorter has 3 characters or more."""
    a, b = (re.sub(r"[^a-z0-9]", "", s.lower()) for s in (company or "", board))
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 3 and long_.startswith(short)


def board_links(text: str) -> list[BoardRef]:
    """Every Greenhouse, Ashby or Lever board linked in ``text``, once each, in order of first appearance."""
    if not text:
        return []
    text = html.unescape(text)
    found: dict[tuple[str, str], BoardRef] = {}
    for platform, (_, _, host_re) in PLATFORMS.items():
        for m in host_re.finditer(text):
            at = m.end()
            if platform == "greenhouse" and text.startswith(_GH_EMBED, at):
                at += len(_GH_EMBED)
            t = _TOKEN.match(text, at)
            if not t:
                continue
            rest = text[t.end():t.end() + 3]
            if rest.startswith(_TRUNCATED) or rest[:1].isalnum() or rest[:1] == "%" or (rest[:1] == "." and rest[1:2].isalnum()):
                continue  # cut short by "...", longer than any board name, or running on ("acme.io", "acme%20")
            token = normalise(platform, t.group(0))
            if token is None:
                continue
            key = (platform, token.lower())
            if key not in found:
                found[key] = BoardRef(platform, token, text[m.start():t.end()])
    return sorted(found.values(), key=lambda r: text.find(r.url))


# --- boards.yaml: the boards a person chose to watch ------------------------------------------------------------
@dataclass
class Watched:
    by_source: dict[str, list[dict]]
    problems: list[str]


def read_watched(home: Path) -> Watched:
    """``boards.yaml`` as ``{source: [{board, added_at, from}, ...]}``; a missing file is empty, a broken one is empty
    with a problem (never a crash: the config still loads, without the overlay)."""
    path = Path(home) / OVERLAY
    if not path.is_file():
        return Watched({}, [])
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except UnicodeDecodeError as e:
        return Watched({}, [f"cannot read {OVERLAY}: {not_utf8(e)}"])
    except (OSError, yaml.YAMLError) as e:
        return Watched({}, [f"cannot read {OVERLAY}: {str(e)[:160]}"])
    if not isinstance(raw, dict):
        return Watched({}, [f"{OVERLAY} is not a mapping of source names to board lists"])
    out: dict[str, list[dict]] = {}
    problems: list[str] = []
    for source, entries in raw.items():
        if not isinstance(entries, list):
            problems.append(f"{source}: not a list")
            continue
        for e in entries:
            e = e if isinstance(e, dict) else {"board": e}
            if not isinstance(e.get("board"), str) or not _TOKEN.fullmatch(e["board"]):
                problems.append(f"{source}: {str(e.get('board'))[:40]!r} is not a board name")
                continue
            out.setdefault(str(source), []).append({k: e[k] for k in ("board", "added_at", "from") if k in e})
    return Watched(out, problems)


def merge_watched(data: dict, home: Path) -> tuple[dict, dict[str, list[str]], list[str]]:
    """``config.load_config``'s hook: ``data`` with each watched board added to its source's ``params.boards``,
    the boards added per source, and a warning for each entry that could not be used (ignored, never applied)."""
    w = read_watched(home)
    warnings = [f"{OVERLAY}: {p}; ignored" for p in w.problems]
    if not w.by_source:
        return data, {}, warnings
    data = copy.deepcopy(data)
    sources = data.get("sources") or {}
    added: dict[str, list[str]] = {}
    for name, entries in w.by_source.items():
        s = sources.get(name)
        if not isinstance(s, dict):
            warnings.append(f"{OVERLAY}: no source named {name!r} in config.yaml; its boards are ignored")
            continue
        platform = ADAPTER_PLATFORM.get(str(s.get("adapter")))
        if platform is None:
            warnings.append(f"{OVERLAY}: source {name!r} uses adapter {s.get('adapter')!r}, which reads no job boards; ignored")
            continue
        params = s.setdefault("params", {}) if isinstance(s.get("params", {}), dict) else None
        if params is None:
            warnings.append(f"{OVERLAY}: source {name!r} has params that are not a mapping; ignored")
            continue
        boards = params.get("boards")
        if boards is None:
            boards = [params["board"]] if params.get("board") else []
        boards = [boards] if isinstance(boards, str) else boards
        boards = [str(b) for b in boards] if isinstance(boards, list) else []
        have = {b.lower() for b in boards}
        for e in entries:
            token = normalise(platform, e["board"])
            if token is None:
                warnings.append(f"{OVERLAY}: {e['board']!r} is not a {platform} board name; ignored")
                continue
            if token.lower() not in have:
                boards.append(token)
                have.add(token.lower())
                added.setdefault(name, []).append(token)
        params["boards"] = boards
    return data, added, warnings


def write_watched(home: Path, by_source: dict[str, list[dict]], audit: dict[str, Any]) -> None:
    """Append the audit line first, then replace ``boards.yaml`` (the settings overlay's order: a write is never
    without its record)."""
    JsonlLog(Path(home) / AUDIT).write(audit)
    clean = {s: v for s, v in sorted(by_source.items()) if v}
    head = ("# Boards added with `ninshubur sources boards --watch`; merged into each source's params.boards.\n"
            "# Remove one with `ninshubur sources boards --unwatch BOARD`.\n")
    write_private(Path(home) / OVERLAY, head + (yaml.safe_dump(clean, sort_keys=False, allow_unicode=True) if clean else "{}\n"))


def watch_entry(board: str, origin: str | None, ts: float) -> dict:
    return {"board": board, "added_at": now_iso(ts), **({"from": origin} if origin else {})}
