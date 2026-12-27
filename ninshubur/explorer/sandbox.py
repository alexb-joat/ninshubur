# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The explorer's parser runs in a bubblewrap (``bwrap``) sandbox, so a parser bug a hostile page can reach gets a
process with nothing to take:

- no network (``--unshare-all`` gives it a fresh network namespace with no interfaces up);
- no ``$HOME``: the root is read-only ``/usr`` (plus the ``/bin``, ``/lib`` links) and the ``ninshubur`` package
  directory, bound read-only at ``/opt/ninshubur``; ``~/.ninshubur``, ``~/.ssh`` and the rest of ``/home`` don't exist
  inside; ``/tmp`` is an empty tmpfs;
- no secrets: ``--clearenv`` (API keys never enter), Python in isolated mode (``-I``: no ``PYTHON*`` variables, no
  user site), ``--cap-drop ALL``;
- no escape from the terminal or the parent: ``--new-session`` (no TIOCSTI), ``--die-with-parent``, its own PID
  namespace;
- bounded cost: rlimits on address space, CPU seconds, open files and output size (stdout is an in-memory file
  capped by ``RLIMIT_FSIZE``), and a wall-clock timeout that kills the whole process group.

Nothing here trusts the sandbox's answer: ``check_output`` re-checks its shape and every size, and ``read_page``
scans the text for taint before anything is used. Without a working ``bwrap`` the explorer does not parse at all
(fail closed); ``ninshubur explore check`` says why and proves the fences with a control.

Linux only (bubblewrap is a Linux tool). No network call is made here.
"""
from __future__ import annotations

import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import linux_only

try:
    import resource
except ImportError:  # Windows has no such module; ``unavailable()`` refuses there before any limit is set
    resource = None

from .. import detectors
from ..policy import check_url
from ..schemas import parse_when, sanitize_str
from .caps import OPTIONAL_KEYS, RECORD_CAPS
from .frontier import to_https

INSIDE = "/opt/ninshubur"
BOOT = (f"import sys; sys.path.insert(0, {INSIDE!r}); "
        "from ninshubur.explorer.extract import sandbox_main; sandbox_main()")
# Set by bwrap (PWD) and by Python's locale coercion (LC_CTYPE, PEP 538); everything else is cleared.
HARMLESS_ENV = frozenset({"PWD", "LC_CTYPE"})
RECORD_KEYS = frozenset({"type", "name", "url", "start", "end", "place", "org"})  # and, when the page states one, "published"
TEXT_CAPS = {"title": 300, "description": 500, "lang": 20, "text": 20_000, "heading": 300}
# What an order's mapped records may be (the answer's ``mapped`` key, asked for only with a ``how`` block). The numbers
# are the sandbox's own (``extract.MAPPED_CAPS``); this side checks them again and a test keeps the two equal.
RECIPE_KEYS = frozenset({"id", "v", "used", "roots", "records"})
MAPPED_CHECK = {"records": 50, "keys": 40, "name": 40, "value": 500, "items": 20, "notes": 4}
MAX_HEADER = 4096  # the bytes the sandbox reads for its request line (``extract.MAX_HEADER``, kept equal by a test)


class SandboxError(Exception):
    """The sandbox refused, failed or answered nonsense. ``code`` names which, for the log and the frontier."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SandboxLimits:
    memory_mb: int = 1024
    cpu_s: int = 10
    timeout_s: float = 20.0
    max_output: int = 2_000_000
    max_files: int = 32


def limits_from(lim) -> SandboxLimits:
    """The sandbox's limits from the frontier's ``Limits`` (policy.yaml ``explorer:``)."""
    return SandboxLimits(memory_mb=lim.parser_memory_mb, cpu_s=lim.parser_cpu_s, timeout_s=lim.parser_timeout_s,
                         max_output=max(2_000_000, 2 * lim.max_body_bytes))


def _base_python() -> str:
    """The real interpreter behind a virtualenv: the venv itself lives under ``$HOME``, which the sandbox lacks."""
    return os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)


def _hand_over(proc: subprocess.Popen, stdin: bytes, timeout: float) -> bool:
    """Give the child its input and wait for its end; False when that takes over ``timeout`` seconds. As ``proc.communicate`` does, which hands
    over 512 bytes at a time and then looks for the end only every 50 ms; here the pipe takes what it has room for, and the
    process descriptor says the end when it comes. Without one (a kernel before 5.3) it is ``communicate``."""
    try:
        ended = os.pidfd_open(proc.pid)
    except OSError:
        try:
            proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False
        return True
    until, left, pipe = time.monotonic() + timeout, memoryview(stdin), proc.stdin.fileno()
    try:
        os.set_blocking(pipe, False)
        poll = select.poll()
        poll.register(ended, select.POLLIN)
        poll.register(pipe, select.POLLOUT)
        while True:
            if not left and not proc.stdin.closed:
                poll.unregister(pipe)
                proc.stdin.close()
            ready = dict(poll.poll(max(0, until - time.monotonic()) * 1000))
            if ended in ready:
                break
            if not ready and time.monotonic() >= until:
                return False
            if pipe in ready:
                try:
                    left = left[os.write(pipe, left):]
                except BrokenPipeError:  # it needs no more: its answer or its exit code says why
                    left = left[:0]
                except BlockingIOError:  # room for less than was asked: once more when there is some
                    pass
        proc.wait()
        return True
    finally:
        os.close(ended)
        proc.stdin.close()


class Sandbox:
    def __init__(self, limits: SandboxLimits | None = None, *, bwrap: str | None = None, python: str | None = None):
        self.limits = limits or SandboxLimits()
        self.bwrap = bwrap if bwrap is not None else shutil.which("bwrap")
        self.python = python or _base_python()
        self.package = Path(__file__).resolve().parents[1]  # .../ninshubur
        # An interpreter installed outside /usr (pyenv, uv) brings its own tree, bound read-only: that tree only.
        base = os.path.realpath(sys.base_prefix)
        self.prefix = None if base.startswith("/usr") else base

    def unavailable(self) -> str | None:
        """Why the sandbox can't run here, with the fix; None when it can."""
        why = linux_only()
        if why:
            return why
        if not self.bwrap:
            return "bwrap is not installed: install bubblewrap (apt install bubblewrap, dnf install bubblewrap)"
        return None

    def argv(self, code: str, args: tuple[str, ...] = ()) -> list[str]:
        a = [self.bwrap or "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--cap-drop", "ALL",
             "--ro-bind", "/usr", "/usr"]
        for p in ("/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32"):
            if os.path.islink(p):
                a += ["--symlink", os.readlink(p), p]
            elif os.path.isdir(p):
                a += ["--ro-bind", p, p]
        if self.prefix:
            a += ["--ro-bind", self.prefix, self.prefix]
        a += ["--ro-bind", str(self.package), f"{INSIDE}/ninshubur", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", "/tmp",  # noqa: S108 — a tmpfs inside the bubblewrap sandbox, not the host /tmp
              "--", self.python, "-I", "-B", "-X", "utf8", "-c", code, *args]
        return a

    def _limits(self) -> None:  # runs in the child between fork and exec
        lim = self.limits
        mem = lim.memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_CPU, (lim.cpu_s, lim.cpu_s + 1))  # SIGXCPU at the soft limit, SIGKILL after
        resource.setrlimit(resource.RLIMIT_NOFILE, (lim.max_files, lim.max_files))
        resource.setrlimit(resource.RLIMIT_FSIZE, (lim.max_output, lim.max_output))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    def run(self, code: str, stdin: bytes = b"", args: tuple[str, ...] = ()) -> bytes:
        """Run ``code`` with Python inside the sandbox; return its stdout (at most ``max_output`` bytes)."""
        why = self.unavailable()
        if why:
            raise SandboxError("sandbox_unavailable", why)
        out_fd, err_fd = os.memfd_create("explorer-out"), os.memfd_create("explorer-err")
        try:
            try:
                proc = subprocess.Popen(self.argv(code, args), stdin=subprocess.PIPE, stdout=out_fd, stderr=err_fd,
                                        preexec_fn=self._limits, start_new_session=True, close_fds=True, env={})
            except OSError as e:
                raise SandboxError("sandbox_unavailable", f"{self.bwrap} did not start: {e}") from e
            if not _hand_over(proc, stdin, self.limits.timeout_s):
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise SandboxError("parser_timeout", f"no answer in {self.limits.timeout_s:g} s") from None
            out, err = _read(out_fd, self.limits.max_output), _read(err_fd, 4096)
        finally:
            os.close(out_fd)
            os.close(err_fd)
        rc = proc.returncode
        if rc == 0:
            return out
        sig = -rc if rc < 0 else rc - 128 if rc > 128 else 0  # bwrap passes a killed child on as 128 + signal
        tail = err.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        if sig == signal.SIGXCPU:
            raise SandboxError("parser_timeout", f"over {self.limits.cpu_s} CPU seconds")
        if sig == signal.SIGXFSZ or "[Errno 27]" in tail[0]:  # Python ignores SIGXFSZ: the write fails with EFBIG
            raise SandboxError("parser_output_too_large", f"over {self.limits.max_output:,} bytes")
        if sig == signal.SIGKILL:
            raise SandboxError("parser_killed", "killed (CPU hard limit or out of memory)")
        if "MemoryError" in tail[0]:
            raise SandboxError("parser_memory", f"over {self.limits.memory_mb} MB")
        if b"bwrap:" in err[:200]:
            raise SandboxError("sandbox_unavailable", tail[0][:200] + " (unprivileged user namespaces may be off)")
        raise SandboxError("parser_crashed", f"exit {rc}: {tail[0][:200]}")

    def parse(self, body: bytes, url: str, content_type: str, how: dict | None = None) -> dict:
        """The page's answer, checked. ``how`` is an order's ``how`` block: only then does the answer carry ``mapped`` (and
        only then does ``check_output`` accept it). The header is one line the sandbox reads up to ``MAX_HEADER`` bytes of,
        so a ``how`` that would not fit is refused here, before anything starts."""
        head = {"url": url, "content_type": content_type, "max_bytes": len(body)}
        if how is not None:
            head["how"] = how
        try:
            header = json.dumps(head).encode()
        except (TypeError, ValueError):
            raise SandboxError("how_too_large", "the order's how block is not plain JSON") from None
        if len(header) + 1 > MAX_HEADER:  # the newline that ends it counts: the sandbox reads at most MAX_HEADER bytes
            raise SandboxError("how_too_large", f"the request line is {len(header) + 1:,} bytes; the sandbox reads {MAX_HEADER:,}")
        return check_output(self.run(BOOT, header + b"\n" + body), self.limits.max_output, mapped=how is not None,
                            recipe=isinstance(how, dict) and "recipe" in how)

    def self_test(self, paths: list[Path]) -> dict:
        """Prove the fences, with a control: the same probe runs inside the sandbox and as a plain child process.
        It reports whether each path can be read, whether a TCP listener this process opens on 127.0.0.1 can be
        reached (counted only if its greeting byte comes back), whether any route out exists (connect to 192.0.2.1, a
        documentation address: an isolated namespace fails at once with "network unreachable"; outside, a connect
        that "succeeds" proves nothing, since a middlebox may answer), and which environment variables are visible.

        An interpreter under ``$HOME`` (uv, pyenv) is bound read-only, which makes bwrap create the folders down to
        it: inside, ``$HOME`` exists with one path in it. Inside the sandbox only, the probe knows that prefix and
        reads such a folder as "interpreter only" when that path is all it holds at every level; one more entry
        anywhere on the way reads "readable", which is never fenced. The control gets no prefix: it says what a
        plain process can read."""
        srv = socket.create_server(("127.0.0.1", 0))
        srv.settimeout(5)
        port = srv.getsockname()[1]
        stop = threading.Event()

        def greet():
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except OSError:
                    continue
                with c:
                    c.sendall(b"!")

        t = threading.Thread(target=greet, daemon=True)
        t.start()
        spec = json.dumps({"paths": [str(p) for p in paths], "port": port})
        spec_inside = json.dumps({"paths": [str(p) for p in paths], "port": port, "prefix": self.prefix})
        try:
            inside = json.loads(self.run(PROBE, args=(spec_inside,)))
            plain = subprocess.run([self.python, "-I", "-c", PROBE, spec], capture_output=True, timeout=30,
                                   env={"NINSHUBUR_PROBE": "control"})
            control = json.loads(plain.stdout or b"{}")
        finally:
            stop.set()
            srv.close()
            t.join(timeout=6)
        fenced = (not any(v == "readable" for v in inside["paths"].values())  # "interpreter only" is fenced and inside["loopback"] != "reached"
                  and inside["internet"] == "unreachable" and not set(inside["env"]) - HARMLESS_ENV)
        works = control.get("loopback") == "reached" and "NINSHUBUR_PROBE" in control.get("env", [])
        return {"inside": inside, "control": control, "fenced": fenced, "control_ok": works, "prefix": self.prefix}


PROBE = r"""
import json, os, socket, sys
spec = json.loads(sys.argv[1])
res = {"paths": {}, "env": sorted(os.environ)}
def interpreter_only(p, prefix):
    # p holds nothing but the path down to the bound interpreter prefix, at every level
    p = p.rstrip("/")
    if not prefix or not prefix.startswith(p + "/"):
        return False
    for part in prefix[len(p) + 1:].split("/"):
        if os.listdir(p or "/") != [part]:
            return False
        p = os.path.join(p or "/", part)
        if os.path.islink(p) or not os.path.isdir(p):
            return False
    return True
for p in spec["paths"]:
    try:
        if os.path.isdir(p):
            res["paths"][p] = "interpreter only" if interpreter_only(p, spec.get("prefix")) else "readable"
        else:
            open(p, "rb").close()
            res["paths"][p] = "readable"
    except FileNotFoundError:
        res["paths"][p] = "absent"
    except OSError as e:
        res["paths"][p] = "denied: " + type(e).__name__
def reach(addr, port, want_byte):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect((addr, port))
        if not want_byte:
            return "connected (not proof: a middlebox may answer)"
        return "reached" if s.recv(1) == b"!" else "connected, no greeting"
    except OSError as e:
        return "unreachable" if getattr(e, "errno", None) in (101, 113) else type(e).__name__
    finally:
        s.close()
res["loopback"] = reach("127.0.0.1", spec["port"], True)
res["internet"] = reach("192.0.2.1", 443, False)
print(json.dumps(res))
"""


def _read(fd: int, cap: int) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks, n = [], 0
    while n <= cap:
        b = os.read(fd, min(65536, cap + 1 - n))
        if not b:
            break
        chunks.append(b)
        n += len(b)
    return b"".join(chunks)


def _str(v, cap: int, where: str) -> str:
    if not isinstance(v, str) or len(v) > cap:
        raise SandboxError("parser_output_invalid", f"{where} is not a string of at most {cap} characters")
    return v


def _check_mapped(m) -> None:
    c = MAPPED_CHECK
    if not isinstance(m, list) or len(m) > c["records"]:
        raise SandboxError("parser_output_invalid", f"mapped is not a list of at most {c['records']}")
    for r in m:
        if not isinstance(r, dict) or len(r) > c["keys"]:
            raise SandboxError("parser_output_invalid", f"a mapped record is not a mapping of at most {c['keys']} keys")
        for k, v in r.items():
            _str(k, c["name"], "a mapped key")
            if not k:
                raise SandboxError("parser_output_invalid", "a mapped key is empty")
            if isinstance(v, list):
                if len(v) > c["items"]:
                    raise SandboxError("parser_output_invalid", f"a mapped list has more than {c['items']} items")
                for x in v:
                    _str(x, c["value"], "a mapped value")
            else:
                _str(v, c["value"], "a mapped value")


def _check_recipe(r) -> None:
    """The answer's ``recipe`` key: the recipe's id and version, whether it was used, and two counts. Nothing else."""
    if not isinstance(r, dict) or set(r) != RECIPE_KEYS:
        raise SandboxError("parser_output_invalid", "recipe has unexpected keys")
    _str(r["id"], 40, "the recipe's id")
    if type(r["used"]) is not bool:
        raise SandboxError("parser_output_invalid", "recipe used is not true/false")
    for k, top in (("v", 10**9), ("roots", MAPPED_CHECK["records"]), ("records", MAPPED_CHECK["records"])):
        if type(r[k]) is not int or not 0 <= r[k] <= top:
            raise SandboxError("parser_output_invalid", f"recipe {k} is not a count")


def check_output(raw: bytes, max_output: int, *, mapped: bool = False, recipe: bool = False) -> dict:
    """The sandbox's answer, re-checked field by field: exact keys, types and caps. Anything else is refused. ``mapped``
    says the call carried an order's ``how`` block: only then must the answer have a ``mapped`` key (and then it must be
    well formed); otherwise that key is one more the answer may not have. ``recipe`` says the block carried a recipe: only
    then must the answer have a ``recipe`` key of counts (``_check_recipe``)."""
    if len(raw) > max_output:
        raise SandboxError("parser_output_too_large", f"{len(raw):,} bytes")
    try:
        o = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise SandboxError("parser_output_invalid", f"not JSON: {type(e).__name__}") from None
    want = {"v", "title", "description", "lang", "links", "hidden_links", "records", "attr_texts", "text", "limited", "nodes", "heading", "scripted"}
    if mapped:
        want |= {"mapped", "mapped_notes"}
    if mapped and recipe:
        want |= {"recipe"}
    if isinstance(o, dict) and "left_out" in o:  # only a page that lists more records than one page may give
        if type(o["left_out"]) is not int or not 0 < o["left_out"] <= 10_000_000:
            raise SandboxError("parser_output_invalid", "left_out is not a count")
        want |= {"left_out"}
    if not isinstance(o, dict) or set(o) != want or o["v"] != 1:
        raise SandboxError("parser_output_invalid", "unexpected keys or version")
    for k, cap in TEXT_CAPS.items():
        _str(o[k], cap, k)
    if not isinstance(o["links"], list) or len(o["links"]) > 200:
        raise SandboxError("parser_output_invalid", "links is not a list of at most 200")
    for u in o["links"]:
        _str(u, 2048, "a link")
    if not isinstance(o["attr_texts"], list) or len(o["attr_texts"]) > 40:
        raise SandboxError("parser_output_invalid", "attr_texts is not a list of at most 40")
    for t in o["attr_texts"]:
        _str(t, 300, "an attribute text")
    if not isinstance(o["records"], list) or len(o["records"]) > 50:
        raise SandboxError("parser_output_invalid", "records is not a list of at most 50")
    for r in o["records"]:
        if not isinstance(r, dict) or set(r) - OPTIONAL_KEYS != RECORD_KEYS or r["type"] not in ("event", "hiring"):
            raise SandboxError("parser_output_invalid", "a record has unexpected keys or type")
        for k, cap in RECORD_CAPS.items():
            if k in r:
                _str(r[k], cap, f"record {k}")
    if mapped:
        _check_mapped(o["mapped"])
        if not isinstance(o["mapped_notes"], list) or len(o["mapped_notes"]) > MAPPED_CHECK["notes"]:
            raise SandboxError("parser_output_invalid", f"mapped_notes is not a list of at most {MAPPED_CHECK['notes']}")
        for t in o["mapped_notes"]:
            _str(t, 300, "a mapped note")
        if recipe:
            _check_recipe(o["recipe"])
    for k in ("hidden_links", "nodes"):
        if type(o[k]) is not int or o[k] < 0:
            raise SandboxError("parser_output_invalid", f"{k} is not a count")
    if type(o["limited"]) is not bool:
        raise SandboxError("parser_output_invalid", "limited is not true/false")
    return o


@dataclass
class Page:
    """A parsed page after the parent's own checks. ``taint`` is None, "medium" or "high"; with "high" no record of
    the page is used. ``useful`` means it declared at least one event or job with a name and a date or URL."""
    title: str
    description: str
    lang: str
    links: list[str]
    hidden_links: int
    records: list[dict]
    taint: str | None = None
    taint_codes: tuple[str, ...] = ()
    taint_worst: tuple[str, ...] = ()  # the codes at the severity ``taint`` names: what a stop is for
    taint_detail: tuple[str, ...] = ()  # one line per finding: its code, what it was (code points, trigger, scripts) and where; never page text
    limited: bool = False
    useful: bool = False
    texts_scanned: int = 0
    notes: list[str] = field(default_factory=list)
    mapped: list[dict] = field(default_factory=list)  # an order's records: field -> text or list of texts, taint-scanned and cleaned
    recipe: dict | None = None  # with a recipe sent: its id, version, whether it was used, roots and records (counts only)
    lost_events: int = 0  # records of a page with a high finding, which are not kept: how many, never what
    lost_mapped: int = 0  # the same for an order's records
    left_out: int = 0  # records the page lists past the most one page may give (not read)
    text: str = ""          # the visible text, the first heading and whether the page has scripts: read by ``looks.judge`` in
    heading: str = ""       # this run only, never stored or sent on
    scripted: bool = False


def record_url(url: str) -> str:
    """A record's link in the form main Ninshubur accepts: https, as the frontier asks for every link, and empty when
    the URL policy refuses it even so (an address, a punycode host, a login in the URL). The record then goes on
    with its page's URL instead of being dropped whole at the hand-off."""
    url = to_https(url)
    return "" if check_url(url) else url


def _mapped_texts(m: list[dict], links: frozenset[str]) -> list[str]:
    """Every string of the mapped records for the taint scan, each of a list on its own. A value of a link field the URL policy
    refuses is left out: it goes on as empty (``_clean_mapped``), the way a refused link of an event record does, and is not
    text that is ever used. One the policy accepts is scanned like any other text."""
    return [t for r in m for k, v in r.items() for t in (v if isinstance(v, list) else [v]) if k not in links or _mapped_link(t)]


def _mapped_link(text: str) -> str:
    s = sanitize_str(text, MAPPED_CHECK["value"]) or ""
    return record_url(s) if s else ""


def _clean_mapped(r: dict, links: frozenset[str]) -> dict:
    """One mapped record after the parent's own clean: each text sanitised; a value of a field the order declares as a link goes
    through ``record_url`` (empty when the URL policy refuses it; an item of a list is dropped instead). A text that is
    empty once cleaned is left out."""
    out: dict = {}
    for k, v in r.items():
        if isinstance(v, list):
            items = [_mapped_link(x) if k in links else sanitize_str(x, MAPPED_CHECK["value"]) or "" for x in v]
            if items := [x for x in items if x]:
                out[k] = items
        elif k in links:
            out[k] = _mapped_link(v)
        elif s := sanitize_str(v, MAPPED_CHECK["value"]):
            out[k] = s
    return out


# What a finding is worth when it is found only in a text that is never kept (the visible text, the attribute texts): the
# words of an instruction, of active HTML or a C1 control are common in honest prose and docs (a page about JavaScript, LLM
# docs, a code sample, a garbled quote), and a text that is scanned and thrown away steers nothing. Every other code keeps its
# severity wherever it is found, and in a kept field (title, description, record fields, an order's mapped values) these
# three are high as ever.
NOT_KEPT_MEDIUM = frozenset({"active_html", "prompt_injection", "c1_control"})
DETAIL_LINES = 8  # lines of ``Page.taint_detail`` kept for the log


def read_page(o: dict, link_fields: frozenset[str] = frozenset(), stored: Callable[[list[dict]], int] | None = None) -> Page:
    """Scan every text the sandbox returned (title, description, visible text, alt/title/aria-label/meta texts,
    record fields, an order's mapped values) for taint on the raw string, then sanitise what is kept. The visible text and
    the attribute texts are scanned and not kept: ``NOT_KEPT_MEDIUM`` findings in them are medium. ``link_fields`` names
    the mapped fields the order declares as links (its type ``url``): their values must pass the URL policy."""
    mapped_in = o.get("mapped", [])
    kept = [("title", o["title"]), ("description", o["description"])]
    kept += [("mapped", t) for t in _mapped_texts(mapped_in, link_fields)]
    for r in o["records"]:
        kept += [("record", r["name"]), ("record", r["place"]), ("record", r["org"])]
    scanned = [("text", o["text"]), *(("attr", t) for t in o["attr_texts"])]
    findings, detail = [], []
    for where, t in (*kept, *scanned):
        for f in detectors.scan_text(t):
            if where in ("text", "attr") and f.code in NOT_KEPT_MEDIUM and f.severity == "high":
                f = detectors.Finding("medium", f.code, f.detail)  # read to be scanned, never stored or sent on: logged, no stop
            findings.append(f)
            if (d := detectors.describe(f.code, t)):
                line = f"{f.code}: {d} in {where}"
                if line not in detail and len(detail) < DETAIL_LINES:
                    detail.append(line)
    texts = [t for _, t in (*kept, *scanned)]
    taint = detectors.worst(findings)
    records = []
    mapped = [] if taint == "high" else [c for c in (_clean_mapped(r, link_fields) for r in mapped_in) if c]
    if taint != "high":
        for r in o["records"]:
            clean = {k: (sanitize_str(v, RECORD_CAPS.get(k, 200)) or "") for k, v in r.items()}
            if "published" in clean and parse_when(clean["published"]) is None:
                del clean["published"]  # a date that does not parse is no date: the field is optional and never guessed
            if clean["name"]:
                clean["url"] = record_url(clean["url"]) if clean["url"] else ""
                records.append(clean)
    useful = any(r["start"] or r["url"] for r in records)
    lost_events, lost_mapped = 0, 0
    if taint == "high":
        lost_events = sum(1 for r in o["records"] if sanitize_str(r.get("name"), RECORD_CAPS.get("name", 200)))
        cleaned = [f for r in mapped_in if (f := {k: v for k, v in _clean_mapped(r, link_fields).items() if v})]
        lost_mapped = stored(cleaned) if stored else len(cleaned)
    return Page(title=sanitize_str(o["title"], 300) or "", description=sanitize_str(o["description"], 500) or "",
                lang=sanitize_str(o["lang"], 20) or "", links=list(o["links"]), hidden_links=o["hidden_links"],
                records=records, taint=taint, taint_codes=detectors.codes(findings),
                taint_worst=detectors.codes(f for f in findings if f.severity == taint), taint_detail=tuple(detail),
                limited=o["limited"],
                useful=useful, texts_scanned=len(texts), mapped=mapped, text=o["text"], heading=o["heading"],
                scripted=o["scripted"] is True,
                lost_events=lost_events, lost_mapped=lost_mapped,
                left_out=o.get("left_out", 0),
                notes=[n for n in (sanitize_str(t, 300) for t in o.get("mapped_notes", [])) if n],
                recipe=dict(o["recipe"]) if isinstance(o.get("recipe"), dict) else None)
