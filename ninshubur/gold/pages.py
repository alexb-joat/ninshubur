"""Saved evaluation pages: where they may go, how long they stay, and how a forgotten name takes them out (row G64).

``gold build`` saves each page it fetched whole, so an extractor can be scored against it. That is the one place a page's
other text reaches the disk (the named exception to row G29), and a page may hold a person's name (a notice's contact
person). So:

* pages are written only inside ``<data folder>/gold/`` (``pinned``), as files readable by the user alone (0600 in folders
  of 0700);
* the retention sweep deletes a saved page older than ``retention.gold_pages_days`` (``sweep``);
* ``forget person`` and ``forget company`` delete every saved page that shows the name (``remove_showing``), and a page
  that shows a forgotten name is not saved again (``Forgotten.names_in``, called by ``gold build`` before it saves).

A pair line (``pairs.jsonl``) whose page is gone says so in ``removed`` (``retention`` or ``forget``) and never holds the
name; ``gold build`` does not ask again for a record removed by forget.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

PAIRS_VERSION = 1
GOLD, PAGES, PAIRS = "gold", "pages", "pairs.jsonl"
DAY = 86400.0
REMOVED_BY = ("retention", "forget")
_TAG = re.compile(r"<[^>]*>")
_BLOCK = re.compile(r"</?(?:p|div|br|hr|li|ul|ol|dl|dt|dd|tr|td|th|table|tbody|thead|tfoot|caption|h[1-6]|section|article|header|"
                    r"footer|main|nav|aside|blockquote|figure|figcaption|title|body|head|html|form|label|option|select|summary|"
                    r"details|pre)(?![\w-])[^>]*>", re.I)


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def gold_dir(home: Path) -> Path:
    return Path(home) / GOLD


# ----------------------------------------------------------------------------------------------------------- where

def pinned(home: Path, out: Path) -> str | None:
    """None when ``out`` resolves, symlinks followed, to ``<data folder>/gold`` or a folder inside it; else the refusal, which
    says where pages may go. A ``gold`` folder that is itself a link leading out of the data folder is refused too."""
    want = Path(home).resolve() / GOLD
    try:
        gold = gold_dir(home).resolve()
        target = Path(out).resolve()
    except (OSError, RuntimeError) as e:
        return f"gold build can't tell where {out} is ({type(e).__name__}); pages are saved only inside {want}"
    where = f"gold build saves pages only inside {want} (the data folder's gold folder)"
    if gold != want:
        return f"{where}, but that folder is a link to {gold}: replace it with a plain folder, then run it again"
    if target != want and want not in target.parents:
        return f"{where}, and {out} resolves to {target}. Use --out {want / 'NAME'}, or move the sample into that folder"
    return None


def make_private_dirs(home: Path, out: Path) -> Path:
    """Make ``out`` (which ``pinned`` accepted) and every folder from ``<data folder>/gold`` down to it, mode 0700."""
    gold = gold_dir(home).resolve()
    target = Path(out).resolve()
    chain = [gold, *reversed([p for p in target.parents if gold in p.parents]), target] if target != gold else [gold]
    for d in chain:
        if not d.exists():
            d.mkdir(mode=0o700)
        os.chmod(d, 0o700)
    return target


def write_private(path: Path, data: bytes | str) -> None:
    """Write a file readable by this user only, through a temporary file renamed over the target."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    if isinstance(data, str):
        tmp.write_text(data, encoding="utf-8")
    else:
        tmp.write_bytes(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ------------------------------------------------------------------------------------------------------ pairs and pages

def read_pairs(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    out = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{i}: not JSON ({e.msg}); each line is one pair") from None
        if d.get("v") != PAIRS_VERSION:
            raise ValueError(f"{path}:{i}: pairs version {d.get('v')!r}, this reader knows {PAIRS_VERSION}")
        out.append(d)
    return out


def write_pairs(path: Path, rows: list[dict]) -> None:
    write_private(path, "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows))


def snapshot_path(out: Path, sha: str) -> Path:
    return Path(out) / PAGES / f"{sha}.html"


def store(out: Path, body: bytes) -> str:
    """Save one page by its hash (0600, in a 0700 folder). The caller has checked ``pinned``."""
    sha = hashlib.sha256(body).hexdigest()
    p = snapshot_path(out, sha)
    if not p.exists():
        if not p.parent.exists():
            p.parent.mkdir(mode=0o700)
        os.chmod(p.parent, 0o700)
        write_private(p, body)
    return sha


def mark_removed(row: dict, by: str) -> dict:
    """The pair line of a page that is gone: no hash, the reason, nothing of the page. Removed by forget it also loses the
    API values, which can name the company that was forgotten."""
    row["sha256"] = None
    row["removed"] = by
    row["error"] = f"page removed by {by}"
    if by == "forget":
        row["api"] = {}
    return row


def runs(home: Path) -> list[Path]:
    """Every folder under ``<data folder>/gold`` that holds saved pages or a pairs file. Links are never followed."""
    gold = gold_dir(home)
    found: list[Path] = []
    if gold.is_symlink() or not gold.is_dir():
        return found
    for root, dirs, files in os.walk(gold, followlinks=False):
        if Path(root).name == PAGES:
            dirs[:] = []
            continue
        if PAGES in dirs or PAIRS in files:
            found.append(Path(root))
    return sorted(found)


def page_files(run: Path) -> list[Path]:
    d = Path(run) / PAGES
    if d.is_symlink() or not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.html") if p.is_file() and not p.is_symlink())


def _pairs_of(run: Path) -> list[dict] | None:
    """The run's pair lines, or None when the file can't be read (a page is then judged by its own file)."""
    try:
        return read_pairs(Path(run) / PAIRS)
    except (OSError, ValueError):
        return None


def _since(fetched_at: str | None) -> float | None:
    try:
        return datetime.strptime(fetched_at or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


# --------------------------------------------------------------------------------------------------------------- text

def visible_texts(body: bytes) -> list[str]:
    """The page's text as a reader sees it: tags removed, entities decoded, spaces collapsed. Two readings: one turns every
    tag into a space, the other only the tags that start a new line on screen (``td``, ``p``, ``br`` ...) and removes the
    rest, so a name split by ``<td>Jane</td><td>Roe</td>`` and one split inside a word by ``Ja<b>ne</b> Roe`` are both found."""
    raw = body.decode("utf-8", errors="replace")
    return [" ".join(html.unescape(_TAG.sub(" ", raw)).split()),
            " ".join(html.unescape(_TAG.sub("", _BLOCK.sub(" ", raw))).split())]


def shows(rx: re.Pattern[str], body: bytes) -> bool:
    """Whether the name pattern matches the page's raw text or either reading of its visible text."""
    raw = body.decode("utf-8", errors="replace")
    return bool(rx.search(raw)) or any(rx.search(t) for t in visible_texts(body))


def shows_forgotten_name(forgotten, body: bytes) -> bool:
    """True when a run of 2 to 4 consecutive words of the page's visible text is a forgotten name. Checked only when the
    forgotten list is not empty. A one-word name is not looked for."""
    if not forgotten.any():
        return False
    return any(forgotten.names_in(t) for t in visible_texts(body))


# ------------------------------------------------------------------------------------------------------ forget, retention

def count_showing(home: Path, rx: re.Pattern[str] | None) -> int:
    """How many saved pages show the name (for the preview). A page that can't be read counts as nothing."""
    if rx is None:
        return 0
    n = 0
    for run in runs(home):
        for p in page_files(run):
            try:
                n += shows(rx, p.read_bytes())
            except OSError:
                continue
    return n


def _remove(run: Path, gone: dict[str, Path], by: str) -> int:
    """Delete the page files ``gone`` (sha -> file) and mark the run's pair lines that name them. Returns pairs marked."""
    for p in gone.values():
        p.unlink(missing_ok=True)
    rows = _pairs_of(run)
    if rows is None:
        return 0
    n = 0
    for r in rows:
        if r.get("sha256") in gone:
            mark_removed(r, by)
            n += 1
    if n:
        write_pairs(Path(run) / PAIRS, rows)
    return n


def remove_showing(home: Path, rx: re.Pattern[str] | None) -> dict[str, int]:
    """``forget``: delete every saved page that shows the name and mark its pair lines removed by forget. A page that can't
    be read can't be judged: it stays and is counted as ``unreadable``."""
    done = {"pages": 0, "pairs": 0, "unreadable": 0}
    if rx is None:
        return done
    for run in runs(home):
        gone: dict[str, Path] = {}
        for p in page_files(run):
            try:
                if shows(rx, p.read_bytes()):
                    gone[p.stem] = p
            except OSError:
                done["unreadable"] += 1
        done["pages"] += len(gone)
        done["pairs"] += _remove(run, gone, "forget")
    return done


def sweep(home: Path, days: int, now: float) -> int:
    """``retention.gold_pages_days``: delete every saved page older than that and mark its pair lines removed by retention.
    A page's age is that of the earliest fetch a pair line records for it; a page no pair line names ages from its file."""
    cutoff = now - days * DAY
    deleted = 0
    for run in runs(home):
        rows = _pairs_of(run)
        first: dict[str, float] = {}
        for r in rows or []:
            ts = _since(r.get("fetched_at"))
            if r.get("sha256") and ts is not None:
                first[r["sha256"]] = min(ts, first.get(r["sha256"], ts))
        gone: dict[str, Path] = {}
        for p in page_files(run):
            try:
                ts = first.get(p.stem)
                if (ts if ts is not None else p.stat().st_mtime) < cutoff:
                    gone[p.stem] = p
            except OSError:
                continue
        deleted += len(gone)
        _remove(run, gone, "retention")
    return deleted


def removed_counts(rows: list[dict]) -> dict[str, int]:
    """Pair lines whose page is gone, by reason."""
    out = {by: sum(1 for r in rows if r.get("removed") == by) for by in REMOVED_BY}
    return {k: v for k, v in out.items() if v}
