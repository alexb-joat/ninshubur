"""Rewrite one profile's ``qualify:`` block in ``profiles.yaml``, and nothing else, with a preview, an audit line and undo.

The page's prompt editor (and anything else that changes a question) goes through here:

* ``preview(profile, block)`` validates the block with the loader's own rules (``profiles._qualify``: unknown keys, an empty
  question, a wrong number of answers are refused with the loader's message) and returns the unified diff of the whole file.
  It writes nothing.
* ``apply(profile, block, ...)`` makes that change. Only the bytes of that profile's ``qualify:`` block change: comments,
  blank lines, key order, other profiles and keys this program doesn't know (an ``icp:`` block) stay byte for byte. The block
  is found in the YAML's own parse tree; when it cannot be found safely (a flow-style profile, an anchor shared with another
  key, a duplicated key, anything odd) the change is refused rather than the file rewritten by a YAML dumper. Comments
  inside the block itself go with it, and the diff shows them going. Before writing, the new text is loaded back: this
  profile must read as the asked block and every other profile exactly as before, or nothing is written.
* The file is replaced atomically (written beside it, then renamed), its previous bytes are kept in
  ``backups/profiles/<id>.yaml`` (mode 0600), and one line goes to ``logs/profiles.jsonl``: id, time, event, profile, file
  name and the SHA-256 of the file before and after. No prompt text is ever written to the log.
* ``undo()`` puts back the bytes the latest apply replaced, exactly, and is refused when the file changed since.

The daemon notices the new file by its modification time and hash (``Scheduler.reload_profiles``).
"""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import os
import re
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .home import data_home
from .logs import now_iso, read_jsonl
from .profiles import DEFAULT_LABELS, QUALIFY_KEYS, Profile, ProfileError, Qualify, _profile, _qualify, profiles_path
from .settings import _append_audit

AUDIT = "logs/profiles.jsonl"
BACKUPS = "backups/profiles"
LOCK = "profiles.lock"
LOCK_STALE_S = 600  # a write takes milliseconds: a lock this old was left by a process that hung or died


class Busy(Exception):
    """Another profile write holds the lock file. The message is the lock file's path."""


@dataclass
class Outcome:
    """What ``preview``, ``apply`` or ``undo`` found or did."""
    code: int = 0                                      # 0 done or nothing to do, 1 the write failed, 2 refused or only previewed
    refusals: list[str] = field(default_factory=list)  # one plain line each; nothing is written while there is one
    path: Path | None = None                           # the profiles file
    diff: str = ""                                     # unified diff of the whole file, old -> new
    block: dict | None = None                          # the block as it will be written (validated, whitespace tidied)
    before: str = ""                                   # SHA-256 of the file now
    after: str = ""                                    # SHA-256 of the file after the change
    nothing: bool = False                              # the file already holds exactly this block
    record: dict | None = None                         # the audit line written (None: nothing was written)
    error: str = ""                                    # the write failed, and nothing was changed
    target: int | None = None                          # undo: the apply that is (or would be) undone
    new_text: str = field(default="", repr=False)      # preview: the whole new file, for apply (never sent to the page)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- the block as data ----------------------------------------------------------------------------
def block_of(q: Qualify | None) -> dict | None:
    """A ``Qualify`` as the mapping it is written as: every key spelt out, empty rule lists left out."""
    if q is None:
        return None
    out: dict[str, Any] = {"question": q.question, "subject": q.subject}
    if q.must:
        out["must"] = list(q.must)
    if q.must_not:
        out["must_not"] = list(q.must_not)
    out["labels"] = list(q.labels)
    return out


def validate(profile: str, block: Any) -> Qualify:
    """The block through the loader's own check. Raises ProfileError with the loader's message."""
    if block is None:
        raise ProfileError(f"profile {profile}: qualify needs a question (one sentence: what is to be decided)")
    q = _qualify(profile, block)
    if q is None:  # _qualify reads None as "no block"; handled above, kept for the type checker
        raise ProfileError(f"profile {profile}: qualify needs a question")
    return q


def render_block(block: dict, indent: int) -> list[str]:
    """The ``qualify:`` key and its block as lines (no line ending), the key at column ``indent``."""
    text = yaml.safe_dump({"qualify": block}, sort_keys=False, default_flow_style=False, allow_unicode=True, width=1_000_000)
    lines = text.rstrip("\n").split("\n")
    return [lines[0]] + [" " * indent + line for line in lines[1:]] if lines else []


# --- finding the block in the text -----------------------------------------------------------------
class Unsafe(Exception):
    """The block cannot be located with certainty; the file is left alone."""


def _key(mapping: yaml.MappingNode, name: str) -> tuple[yaml.Node, yaml.Node] | None:
    found = [(k, v) for k, v in mapping.value if isinstance(k, yaml.ScalarNode) and k.value == name]
    if len(found) > 1:
        raise Unsafe(f"the key {name!r} appears {len(found)} times in the same mapping")
    return found[0] if found else None


def _walk(node: yaml.Node, seen: set[int] | None = None) -> Iterator[yaml.Node]:
    seen = set() if seen is None else seen
    if id(node) in seen:
        return
    seen.add(id(node))
    yield node
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            yield from _walk(k, seen)
            yield from _walk(v, seen)
    elif isinstance(node, yaml.SequenceNode):
        for v in node.value:
            yield from _walk(v, seen)


def _uses(root: yaml.Node) -> dict[int, int]:
    """How many times each node is reached from the root (more than once: it is an anchor used through an alias)."""
    count: dict[int, int] = {}

    def visit(n: yaml.Node) -> None:
        count[id(n)] = count.get(id(n), 0) + 1
        if count[id(n)] > 1:
            return
        if isinstance(n, yaml.MappingNode):
            for k, v in n.value:
                visit(k)
                visit(v)
        elif isinstance(n, yaml.SequenceNode):
            for v in n.value:
                visit(v)
    visit(root)
    return count


def _last_char(text: str, node: yaml.Node) -> int:
    """The index just past the last character a node's text takes, trailing spaces and line breaks left out."""
    # A block mapping's or sequence's own end mark lies at the next token, past any comments and blank lines after it, so
    # only scalars and flow collections (whose end is their closing bracket) say where the text really stops.
    ends = [n.end_mark.index for n in _walk(node) if isinstance(n, yaml.ScalarNode) or getattr(n, "flow_style", False)]
    end = max(ends, default=node.start_mark.index)
    while end > node.start_mark.index and text[end - 1] in " \t\r\n":
        end -= 1
    return end


def _line_end(text: str, end: int) -> int:
    """From ``end`` to just past the line's break; refuse if anything but spaces or a comment follows on the line."""
    nl = text.find("\n", end)
    stop = len(text) if nl < 0 else nl + 1
    rest = text[end:stop].strip()
    if rest and not rest.startswith("#"):
        raise Unsafe("something other than a comment follows the block on its last line")
    return stop


def _only_indent_before(text: str, index: int) -> int:
    start = text.rfind("\n", 0, index) + 1
    if text[start:index].strip(" "):
        raise Unsafe("the key does not start its own line")
    return index - start


@dataclass
class Span:
    start: int        # where the replaced text starts (the ``qualify`` key, or the insertion point)
    end: int          # where it ends (past the line break of its last line)
    indent: int       # the column the ``qualify`` key sits at
    lead: str = ""    # text put before the block (a line break when inserting after a last line that has none)
    trail: bool = True  # the block ends with a line break


def locate(text: str, profile: str) -> Span:
    """Where ``profile``'s ``qualify:`` block is in ``text`` (or where a new one goes). Raises Unsafe or ProfileError."""
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as e:
        raise ProfileError(f"the profiles file is not valid YAML ({e})") from None
    if not isinstance(root, yaml.MappingNode) or root.flow_style:
        raise Unsafe("the file's top level is not a block mapping")
    top = _key(root, "profiles")
    if top is None or not isinstance(top[1], yaml.MappingNode) or top[1].flow_style:
        raise Unsafe("`profiles:` is missing or not a block mapping")
    found = _key(top[1], profile)
    if found is None:
        raise ProfileError(f"unknown profile {profile!r}")
    pnode = found[1]
    if not isinstance(pnode, yaml.MappingNode) or pnode.flow_style or not pnode.value:
        raise Unsafe(f"profile {profile} is not a block mapping with at least one key")
    if _key(pnode, "<<") is not None:
        raise Unsafe(f"profile {profile} merges keys from an anchor (`<<:`)")
    uses = _uses(root)
    if any(uses.get(id(n), 0) > 1 for n in _walk(pnode)):
        raise Unsafe(f"profile {profile} shares part of itself with another key through an anchor")
    indent = pnode.value[0][0].start_mark.column
    q = _key(pnode, "qualify")
    if q is None:  # a new block goes after the profile's last line
        end = _line_end(text, _last_char(text, pnode))
        return Span(start=end, end=end, indent=indent, lead="" if end == 0 or text[end - 1] == "\n" else _nl(text))
    knode, vnode = q
    if isinstance(vnode, yaml.ScalarNode) and vnode.value == "":
        raise Unsafe(f"profile {profile} has an empty `qualify:` key; remove it or fill it in by hand once")
    start = knode.start_mark.index
    if text[start:start + len("qualify")] != "qualify" or knode.style is not None:
        raise Unsafe("the `qualify` key is not where the parser says it is")
    _only_indent_before(text, start)
    end = _line_end(text, _last_char(text, vnode))
    return Span(start=start, end=end, indent=knode.start_mark.column, trail=text[end - 1:end] == "\n")


def _nl(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _load_all(text: str) -> dict[str, Profile]:
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ProfileError(f"the profiles file is not valid YAML ({e})") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("profiles") or {}, dict):
        raise ProfileError("the profiles file needs a top-level `profiles:` mapping")
    return {str(n): _profile(str(n), p or {}) for n, p in (raw.get("profiles") or {}).items()}


def rewrite(text: str, profile: str, q: Qualify) -> str:
    """``text`` with ``profile``'s qualify block set to ``q``. Raises Unsafe, ProfileError."""
    old = _load_all(text)
    if profile not in old:
        raise ProfileError(f"unknown profile {profile!r}")
    span = locate(text, profile)
    nl = _nl(text)
    lines = render_block(block_of(q) or {}, span.indent)
    body = nl.join(lines) + (nl if span.trail else "")
    if span.lead:  # inserting after a last line with no break: the break goes first, the key on its own line
        body = span.lead + " " * span.indent + body
    elif span.start == span.end:
        body = " " * span.indent + body
    new = text[:span.start] + body + text[span.end:]
    # The proof: the new text loads, this profile reads as asked, and every other profile and key reads as before.
    try:
        got = _load_all(new)
    except (yaml.YAMLError, ProfileError, AttributeError, TypeError, ValueError) as e:
        raise Unsafe(f"the rewritten file would not load ({type(e).__name__})") from None
    want = dict(old)
    want[profile] = Profile(**{**old[profile].__dict__, "qualify": q})
    if got != want:
        raise Unsafe("the rewritten file would read differently outside the qualify block")
    return new


# --- reading the file -------------------------------------------------------------------------------
def _file(home: Path, path: Path | None) -> Path:
    p = path or profiles_path(home)
    if p is None:
        raise ProfileError(f"there is no profiles.yaml in {home}; copy profiles.example.yaml there first")
    return p


def _read(p: Path) -> tuple[bytes, str]:
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise ProfileError(f"cannot read {p.name}: {e.strerror or e}") from None
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ProfileError(f"{p.name} is not UTF-8 text") from None


def current(profile: str, *, home: Path | None = None, path: Path | None = None) -> tuple[dict | None, str]:
    """The profile's qualify block as written today (None when it has none) and the file's SHA-256."""
    home = home or data_home()
    raw, text = _read(_file(home, path))
    profiles = _load_all(text)
    if profile not in profiles:
        raise ProfileError(f"unknown profile {profile!r}")
    return block_of(profiles[profile].qualify), sha(raw)


def preview(profile: str, block: Any, *, home: Path | None = None, path: Path | None = None) -> Outcome:
    """What ``apply`` would write: the diff, the validated block and the hashes. Writes nothing."""
    home = home or data_home()
    out = Outcome(code=2)
    try:
        out.path = p = _file(home, path)
        raw, text = _read(p)
        q = validate(profile, block)
        new = rewrite(text, profile, q)
    except ProfileError as e:
        out.refusals.append(str(e))
        return out
    except Unsafe as e:
        out.refusals.append(f"the qualify block of {profile} cannot be rewritten safely ({e}); edit {out.path.name if out.path else 'profiles.yaml'} by hand")
        return out
    out.block, out.before = block_of(q), sha(raw)
    out.after = sha(new.encode("utf-8"))
    out.nothing = new == text
    out.diff = "".join(difflib.unified_diff(text.splitlines(keepends=True), new.splitlines(keepends=True),
                                            fromfile=f"{p.name} (now)", tofile=f"{p.name} (after)"))
    if out.nothing:
        out.code = 0
    out.new_text = new
    return out


# --- writing ---------------------------------------------------------------------------------------
@contextlib.contextmanager
def exclusive(home: Path) -> Iterator[None]:
    """Hold ``profiles.lock`` (O_EXCL, mode 0600) while a write reads, numbers its line and writes. Raises Busy.

    A lock left behind (its process is gone, or it is older than ``LOCK_STALE_S``) is taken over, so a killed server or a
    power cut can't refuse every later save and undo."""
    lock = home / LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        st = _stale_lock(lock, time.time())
        if st is None or not _take_over(lock, st):
            raise Busy(str(lock)) from None
        try:  # the stale file is gone; O_EXCL still decides between two takers, so only one of them gets here
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise Busy(str(lock)) from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"pid {os.getpid()}\n")
        yield
    finally:
        lock.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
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


def _stale_lock(lock: Path, now: float) -> os.stat_result | None:
    """The lock file's stat when it was left behind: the pid it names is gone, or it is older than LOCK_STALE_S."""
    try:
        st = os.stat(lock)
        text = lock.read_text(encoding="utf-8", errors="replace")[:64]
    except OSError:
        return None
    m = re.fullmatch(r"pid (\d+)\s*", text)
    return st if now - st.st_mtime > LOCK_STALE_S or (m is not None and not _alive(int(m.group(1)))) else None


def _take_over(lock: Path, st: os.stat_result) -> bool:
    """Move a stale lock aside. True when the file moved is the one judged stale: of two takers only one can move it, and
    one that finds it moved a lock taken in the meantime puts it back (never over another) and gives way."""
    grave = lock.with_name(f"{lock.name}.stale-{os.getpid()}-{secrets.token_hex(4)}")
    try:
        os.rename(lock, grave)
    except OSError:
        return False  # gone: another taker moved it first
    try:
        moved = os.stat(grave)
        if (moved.st_ino, moved.st_mtime_ns) == (st.st_ino, st.st_mtime_ns):
            return True
        try:
            os.link(grave, lock)
        except OSError:
            pass
        return False
    finally:
        grave.unlink(missing_ok=True)


def read_audit(home: Path) -> list[dict]:
    return [r for r in read_jsonl(home / AUDIT) if isinstance(r, dict)]


def _next_id(records: list[dict]) -> int:
    return 1 + max((r["id"] for r in records if type(r.get("id")) is int), default=0)


def history(records: list[dict]) -> tuple[list[dict], dict[int, int]]:
    """The apply and undo lines that took effect, in order, and which apply each undo undid (apply id -> undo id)."""
    failed = {r.get("id") for r in records if r.get("event") == "failed"}
    acts = [r for r in records if r.get("event") in ("apply", "undo") and type(r.get("id")) is int and r["id"] not in failed]
    return acts, {r["undoes"]: r["id"] for r in acts if r["event"] == "undo" and type(r.get("undoes")) is int}


def _private_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, mode)


def _commit(home: Path, p: Path, new: bytes, keep: bytes | None, rec: dict) -> None:
    """Write ``new`` beside ``p``, keep ``keep`` as the backup of this apply, log ``rec``, then rename into place. The line
    goes down before the rename, so a change never happens without its line; a rename that fails is withdrawn by a
    ``failed`` line. Raises OSError."""
    tmp = p.with_name(p.name + ".tmp")
    try:
        mode = p.stat().st_mode & 0o777
    except OSError:
        mode = 0o600
    _private_write(tmp, new, mode)
    try:
        if keep is not None:
            _private_write(home / BACKUPS / f"{rec['id']}.yaml", keep)
        _append_audit(home / AUDIT, rec)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    try:
        os.replace(tmp, p)
    except OSError:
        tmp.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            _append_audit(home / AUDIT, {"id": rec["id"], "ts": rec["ts"], "event": "failed", "of": rec["event"]})
        raise


def apply(profile: str, block: Any, *, home: Path | None = None, path: Path | None = None, expect: str | None = None,
          now: float) -> Outcome:
    """Write the block. ``expect`` is the file's SHA-256 the preview showed: if the file changed since, nothing is written."""
    home = home or data_home()
    out = preview(profile, block, home=home, path=path)
    if out.refusals or out.nothing:
        return out
    if expect is not None and expect != out.before:
        out.refusals.append(f"{out.path.name if out.path else 'profiles.yaml'} changed since you previewed it; preview again")
        return out
    if out.path is None:
        return out
    raw = out.path.read_bytes()
    if sha(raw) != out.before:
        out.refusals.append("the profiles file changed while this was being written; preview again")
        return out
    rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "apply", "profile": profile, "file": out.path.name,
           "before": out.before, "after": out.after}
    try:
        _commit(home, out.path, out.new_text.encode("utf-8"), raw, rec)
    except OSError as e:
        out.code, out.error = 1, f"could not write {out.path.name}, its backup or {AUDIT} ({e.strerror or type(e).__name__}); nothing was changed"
        return out
    out.code, out.record = 0, rec
    return out


def undo(*, home: Path | None = None, path: Path | None = None, write: bool = True, now: float) -> Outcome:
    """Put back the bytes the latest apply that is not undone yet replaced. Refused if the file changed since that apply."""
    home = home or data_home()
    out = Outcome(code=2)
    try:
        out.path = p = _file(home, path)
        raw, _ = _read(p)
    except ProfileError as e:
        out.refusals.append(str(e))
        return out
    acts, undone = history(read_audit(home))
    pending = [r for r in acts if r["event"] == "apply" and r["id"] not in undone]
    if not pending:
        out.refusals.append(f"nothing to undo: no qualify change is logged in {AUDIT}")
        return out
    target = pending[-1]
    out.target, out.before = target["id"], sha(raw)
    if out.before != target.get("after"):
        out.refusals.append(f"{p.name} changed since change #{target['id']} (by hand or by another tool), so it is not put back; "
                            "edit it by hand instead")
        return out
    try:
        keep = (home / BACKUPS / f"{target['id']}.yaml").read_bytes()
    except OSError:
        out.refusals.append(f"the backup of change #{target['id']} is missing from {BACKUPS}; nothing can be put back")
        return out
    if sha(keep) != target.get("before"):
        out.refusals.append(f"the backup of change #{target['id']} does not match its logged hash; nothing is put back")
        return out
    out.after = target["before"]
    out.diff = "".join(difflib.unified_diff(raw.decode("utf-8", "replace").splitlines(keepends=True),
                                            keep.decode("utf-8", "replace").splitlines(keepends=True),
                                            fromfile=f"{p.name} (now)", tofile=f"{p.name} (after undo)"))
    if not write:
        return out
    rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "undo", "undoes": target["id"],
           "profile": target.get("profile"), "file": p.name, "before": out.before, "after": out.after}
    try:
        _commit(home, p, keep, None, rec)
    except OSError as e:
        out.code, out.error = 1, f"could not write {p.name} or {AUDIT} ({e.strerror or type(e).__name__}); nothing was changed"
        return out
    out.code, out.record = 0, rec
    return out


__all__ = ["AUDIT", "BACKUPS", "DEFAULT_LABELS", "QUALIFY_KEYS", "Busy", "Outcome", "apply", "block_of", "current", "exclusive",
           "preview", "undo", "validate"]
