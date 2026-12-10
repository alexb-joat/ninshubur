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

Locks, always taken in this order: a build's mark ``<out>/.build.lock`` (``one_build``, one build per folder, held for the
whole run), then the gold lock ``<data folder>/gold/.lock`` (``locked``, short), then the database, which a build only reads
under the gold lock. ``forget`` commits the name before it takes the gold lock, and neither it nor the sweep ever waits
for a build's mark.
"""
from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from .. import lockfile
from ..erase import person_norm

PAIRS_VERSION = 1
GOLD, PAGES, PAIRS, LOCK = "gold", "pages", "pairs.jsonl", ".lock"
LOCK_WAIT_S = 30.0       # how long a writer waits for the gold folder's lock; each holder keeps it for one file write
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
    if PAGES in target.relative_to(want).parts:
        return (f"{where}, and each run keeps its pages in a folder called {PAGES!r}, so no folder of the path to a run may "
                f"have that name ({target}). Rename it: use --out {want / 'NAME'}, or move the sample into a folder with another name")
    return None


DISAGREEMENTS_END = "disagreements.jsonl"


def is_disagreements_name(name: str) -> bool:
    """A file name ``eval-extract`` may write its disagreements to: it ends in ``disagreements.jsonl``, so that ``forget`` and the
    sweep can tell the file from the others in the gold folder."""
    return name.removesuffix(".tmp").endswith(DISAGREEMENTS_END)


def pinned_file(home: Path, path: Path) -> str | None:
    """None when ``path`` (the disagreements file of ``eval-extract``, which holds values taken from page text) resolves, links
    followed, to a file inside ``<data folder>/gold``, outside any folder called ``pages``, with a name ``forget`` can find;
    else the refusal, which says what to do."""
    want = Path(home).resolve() / GOLD
    how = f"use --disagreements {want / ('NAME-' + DISAGREEMENTS_END)}, or --no-save to print without writing a file"
    try:
        gold = gold_dir(home).resolve()
        target = Path(path).resolve()
    except (OSError, RuntimeError) as e:
        return f"eval-extract can't tell where {path} is ({type(e).__name__}); {how}"
    if gold != want:
        return f"eval-extract writes only inside {want}, but that folder is a link to {gold}: replace it with a plain folder, then run it again"
    if want not in target.parents:
        return f"eval-extract writes its disagreements (they hold text taken from pages) only inside {want}, and {path} resolves to {target}: {how}"
    if PAGES in target.relative_to(want).parts[:-1]:
        return f"{path} is inside a folder called {PAGES!r}, where the sweep treats every file as a page: {how}"
    if not is_disagreements_name(target.name):
        return f"the file name must end in {DISAGREEMENTS_END!r}, so that `forget` and the sweep can find the file: {how}"
    return None


def pages_folder_problem(out: Path) -> str | None:
    """The refusal when ``<out>/pages`` is a link (a write would follow it out of the gold folder), else None."""
    d = Path(out) / PAGES
    if d.is_symlink():
        return (f"{d} is a link, and pages would be written through it to wherever it leads: remove the link (or replace it "
                f"with a plain folder), then run it again")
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
    """Write a file readable by this user only, through a temporary file renamed over the target. The temporary file is made
    with mode 0600 from the start, as a new file (a link or file left at that name is removed first, never written through),
    and is removed when the write fails."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    if isinstance(data, str):
        data = data.encode("utf-8")
    tmp.unlink(missing_ok=True)       # a link removes the link, not what it leads to; the one writer here is this process
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o600)          # Windows ignores the mode above
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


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
    if (why := pages_folder_problem(out)) is not None:
        raise ValueError(why)
    sha = hashlib.sha256(body).hexdigest()
    p = snapshot_path(out, sha)
    if not p.exists():
        if not p.parent.exists():
            p.parent.mkdir(mode=0o700)
        os.chmod(p.parent, 0o700)
        write_private(p, body)
    return sha


class Busy(Exception):
    """Another gold command holds the gold folder's lock."""


RENEW_S = 60.0      # a long holder (forget, the sweep, a build's mark) touches its lock file this often: lockfile.STALE_S never comes


@contextlib.contextmanager
def locked(home: Path, wait_s: float | None = None, *, renew_s: float | None = None) -> Iterator[None]:
    """The one lock of the gold folder (``<data folder>/gold/.lock``, the house ``lockfile``). Not re-entrant. Held by
    ``gold build`` for each record from reading the forgotten list to writing that record's line, by every other write of
    a pairs file, by ``forget`` and the retention sweep from listing the pages until their marks are written, and by
    ``eval-extract`` while it writes its disagreements file. Waits up to ``wait_s`` (``LOCK_WAIT_S``), then raises ``Busy``
    saying what to do. ``renew_s``: for a holder that may keep it longer than ``lockfile.STALE_S``."""
    deadline = time.monotonic() + (LOCK_WAIT_S if wait_s is None else wait_s)
    path = gold_dir(home) / LOCK
    with contextlib.ExitStack() as stack:
        while True:
            try:
                stack.enter_context(lockfile.held(path, Busy, renew_s=renew_s))
                break
            except Busy:
                if time.monotonic() >= deadline:
                    raise Busy(f"another gold command is writing in {gold_dir(home)} (lock {path}); run this again when it ends, "
                               "or delete that lock file if no gold command is running") from None
                time.sleep(0.05)
        yield


BUILD_MARK = ".build.lock"


class BuildRunning(Exception):
    """Another ``gold build`` is writing into the same folder."""


@contextlib.contextmanager
def one_build(out: Path) -> Iterator[None]:
    """The mark that a ``gold build`` is writing into ``out`` (``<out>/.build.lock``), held for the whole run and renewed
    every ``RENEW_S``. A second build into the same folder raises ``BuildRunning`` at once, naming the holder and what to
    do. A mark left by a build that died is taken over (the house ``lockfile``: its pid is gone, or it was not renewed for
    ``lockfile.STALE_S``). It is apart from the gold lock: ``forget`` and the sweep never wait for it."""
    path = Path(out) / BUILD_MARK
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(lockfile.held(path, BuildRunning, renew_s=RENEW_S))
    except BuildRunning:
        try:
            holder = " ".join(path.read_text(encoding="utf-8", errors="replace").split())[:40] or "holder unknown"
        except OSError:
            holder = "holder unknown"
        raise BuildRunning(f"another gold build is writing into {out} ({holder}; its mark is {path}). Run this again when it "
                           f"ends; if no gold build is running, delete {path}") from None
    with stack:
        yield


def mark_removed(row: dict, by: str) -> dict:
    """The pair line of a page that is gone: no hash, the reason, nothing of the page. Removed by forget it also loses the
    API values and the page addresses, which can name the company that was forgotten; a hash of the address stays, so the
    line can still be told from another and the record is not asked for again."""
    row["sha256"] = None
    row["removed"] = by
    row["error"] = f"page removed by {by}"
    if by == "forget":
        row["api"] = {}
        url = row.get("url")
        if url:
            row["url_sha256"] = hashlib.sha256(str(url).encode("utf-8")).hexdigest()
        row["url"] = row["final_url"] = None
    return row


def runs(home: Path) -> list[Path]:
    """Every folder under ``<data folder>/gold`` that holds saved pages or a pairs file. Links are never followed."""
    gold = gold_dir(home)
    found: list[Path] = []
    if gold.is_symlink() or not gold.is_dir():
        return found
    for root, dirs, files in os.walk(gold, followlinks=False):      # a folder called pages is walked too (older versions, by hand)
        if PAGES in dirs or PAIRS in files:
            found.append(Path(root))
    return sorted(found)


# Files a run keeps beside its pages. One of them inside a pages folder (an ``--out`` that was itself called pages, made by an
# older version) is the run's file, not a page: it is never swept or deleted as one.
_RUN_FILES = {PAIRS, "build-summary.jsonl", "eval-extract-disagreements.jsonl"}
_PAGE_MAX_READ = 64 * 1024 * 1024    # a file bigger than this in a pages folder is not read for a name (counted unreadable)


def _is_run_file(name: str) -> bool:
    return name.removesuffix(".tmp") in _RUN_FILES or is_disagreements_name(name)


def disagreement_files(home: Path) -> list[Path]:
    """The disagreements files ``eval-extract`` wrote anywhere under ``<data folder>/gold`` (and a ``.tmp`` left by a kill).
    Links are never followed or listed."""
    gold = gold_dir(home)
    if gold.is_symlink() or not gold.is_dir():
        return []
    found = [p for root, _, files in os.walk(gold, followlinks=False) for p in (Path(root) / f for f in files)
             if is_disagreements_name(p.name) and p.is_file() and not p.is_symlink()]
    return sorted(found)


def page_files(run: Path) -> list[Path]:
    """Every regular file, at any depth, under the run's ``pages`` folder (a link is neither followed nor listed), except the
    files of a run of its own that sits inside it: a folder there with a pairs file owns its own ``pages`` folder."""
    d = Path(run) / PAGES
    if d.is_symlink() or not d.is_dir():
        return []
    found: list[Path] = []
    for root, dirs, files in os.walk(d, followlinks=False):
        if PAIRS in files:
            dirs[:] = [x for x in dirs if x != PAGES]
        found += [p for p in (Path(root) / f for f in files) if not _is_run_file(p.name) and p.is_file() and not p.is_symlink()]
    return sorted(found)


def _sha_of(p: Path) -> str:
    return p.name.split(".", 1)[0]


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
    forgotten list is not empty. A one-word name is not looked for.

    Bounded: each reading of the text the check reads (script text included) may be at most ``NAME_CHECK_MAX_BYTES`` long
    and hold at most ``NAME_CHECK_MAX_WORDS`` words, counted with the split the check itself uses (``person_norm``, which
    splits on punctuation too). A page over either raises ``CheckTooLarge`` before any word is compared."""
    if not forgotten.any():
        return False
    texts = visible_texts(body)
    for t in texts:     # a character is at least one byte, so a text longer in characters is over the cap without encoding it
        if len(t) > NAME_CHECK_MAX_BYTES or len(t.encode("utf-8")) > NAME_CHECK_MAX_BYTES:
            raise CheckTooLarge(f"the page's text is more than {NAME_CHECK_MAX_BYTES} bytes, more than the forgotten-name check reads")
    for t in texts:
        if (words := len(person_norm(t).split())) > NAME_CHECK_MAX_WORDS:
            raise CheckTooLarge(f"the page has {words} words, more than the {NAME_CHECK_MAX_WORDS} the forgotten-name check reads")
    return any(forgotten.names_in(t) for t in texts)


NAME_CHECK_MAX_WORDS = 60_000    # measured 10 Dec 2026: ~11 µs per word run, so two readings of 60 000 words take about 4 s
NAME_CHECK_MAX_BYTES = 1_000_000  # measured 10 Dec 2026: the word count reads ~4 MB of text a second, so 1 MB costs ~0.26 s


class CheckTooLarge(Exception):
    """The page is longer than the forgotten-name check reads in a bounded time: it can't be judged, so it is not saved."""


# ------------------------------------------------------------------------------------------------------ forget, retention

def count_showing(home: Path, rx: re.Pattern[str] | None) -> int:
    """How many saved pages show the name (for the preview). A page that can't be read counts as nothing."""
    if rx is None:
        return 0
    n = 0
    for run in runs(home):
        for p in page_files(run):
            try:
                n += p.stat().st_size <= _PAGE_MAX_READ and shows(rx, p.read_bytes())
            except OSError:
                continue
    for p in disagreement_files(home):
        try:
            n += p.stat().st_size <= _PAGE_MAX_READ and shows(rx, p.read_bytes())
        except OSError:
            continue
    return n


def _remove(run: Path, gone: list[Path], by: str) -> int:
    """Delete the page files ``gone`` and mark the run's pair lines that name them. Returns pairs marked."""
    for p in gone:
        p.unlink(missing_ok=True)
    rows = _pairs_of(run)
    if rows is None:
        return 0
    shas = {_sha_of(p) for p in gone}
    n = 0
    for r in rows:
        if r.get("sha256") in shas:
            mark_removed(r, by)
            n += 1
    if n:
        write_pairs(Path(run) / PAIRS, rows)
    return n


def remove_showing(home: Path, rx: re.Pattern[str] | None) -> dict[str, int]:
    """``forget``: delete every saved page that shows the name and mark its pair lines removed by forget. The gold lock is
    held from listing the pages until the marks are written, so a ``gold build`` that checked a page before the name was
    listed has saved it and written its line before the pages are listed here. A page that can't be read can't be judged:
    it stays and is counted as ``unreadable``. When another gold command keeps the lock past ``LOCK_WAIT_S`` nothing is
    read, deleted or marked, and every saved file is counted as ``busy`` (not checked; it may show the name)."""
    done = {"pages": 0, "pairs": 0, "unreadable": 0, "busy": 0}
    if rx is None:
        return done
    try:
        with locked(home, renew_s=RENEW_S):
            _remove_showing_locked(home, rx, done)
    except Busy:                # can't be done now: nothing is deleted or marked, and the person is told (``forget`` exits 1)
        done["busy"] = sum(len(page_files(run)) for run in runs(home)) + len(disagreement_files(home))
    return done


def _remove_showing_locked(home: Path, rx: re.Pattern[str], done: dict[str, int]) -> None:
    for run in runs(home):
        gone: list[Path] = []
        for p in page_files(run):
            try:
                if p.stat().st_size > _PAGE_MAX_READ:
                    done["unreadable"] += 1
                elif shows(rx, p.read_bytes()):
                    gone.append(p)
            except OSError:
                done["unreadable"] += 1
        if gone:
            done["pairs"] += _remove(run, gone, "forget")
            done["pages"] += len(gone)
    for p in disagreement_files(home):      # a disagreements file holds text taken from pages: deleted whole, counted with the pages
        try:
            if p.stat().st_size > _PAGE_MAX_READ:
                done["unreadable"] += 1
            elif shows(rx, p.read_bytes()):
                p.unlink()
                done["pages"] += 1
        except OSError:
            done["unreadable"] += 1


def sweep(home: Path, days: int, now: float) -> int:
    """``retention.gold_pages_days``: delete every saved page older than that and mark its pair lines removed by retention.
    A page's age is that of the earliest fetch a pair line records for it; a page no pair line names ages from its file.
    The gold lock is held from listing the pages until the marks are written; when another gold command keeps it past
    ``LOCK_WAIT_S``, nothing is deleted and the next sweep tries again."""
    cutoff = now - days * DAY
    try:
        with locked(home, renew_s=RENEW_S):
            return _sweep_locked(home, cutoff)
    except Busy:
        return 0


def _sweep_locked(home: Path, cutoff: float) -> int:
    deleted = 0
    for run in runs(home):
        rows = _pairs_of(run)
        first: dict[str, float] = {}
        for r in rows or []:
            ts = _since(r.get("fetched_at"))
            if r.get("sha256") and ts is not None:
                first[r["sha256"]] = min(ts, first.get(r["sha256"], ts))
        gone: list[Path] = []
        for p in page_files(run):
            try:
                ts = first.get(_sha_of(p))
                if (ts if ts is not None else p.stat().st_mtime) < cutoff:
                    gone.append(p)
            except OSError:
                continue
        _remove(run, gone, "retention")
        deleted += len(gone)
    for p in disagreement_files(home):      # a disagreements file ages from its own file time
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                deleted += 1
        except OSError:
            continue
    return deleted


def removed_counts(rows: list[dict]) -> dict[str, int]:
    """Pair lines whose page is gone, by reason."""
    out = {by: sum(1 for r in rows if r.get("removed") == by) for by in REMOVED_BY}
    return {k: v for k, v in out.items() if v}
