# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Erasure: ``ninshubur forget person|company`` and the retention sweep.

``forget`` deletes the stored record and everything that points at it, takes the name out of the texts
Ninshubur wrote (suggestions, feedback notes, qualify reasons), and puts a salted hash of the name on the
``forgotten`` list, so the next crawl does not collect it again. The list holds hashes only; the log line
holds a hash and counts, never the name.

What it does not do, and says so in its preview: it does not rewrite the operator's own files (exported
digests, CSVs and label sheets, config and profiles; they are listed), it does not edit crawled text that
mentions a person's name (the count is shown), and forgetting a company leaves the records of people who
name it as their employer (counted; each is a person to forget by name). A person is matched by name, so
a namesake is forgotten and blocked too.

The sweep enforces policy ``retention``: person rows past ``retention_until``, snapshots past
``snapshots_days`` (the newest of each source stays), quarantine rows past ``quarantine_days``. Stored self-offer comments
(``selfoffer``) are not a matter of age: the hourly sweep leaves them, and only the ``sweep`` command, which lists them
first, or ``forget person`` deletes them.
"""
from __future__ import annotations

import hashlib
import html
import re
import secrets
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import forget_orders
from .companies import _DOTTED_FORM, AMBIGUOUS_FORMS, LEGAL_FORMS, Resolver, _clean, company_domain, domain_key, name_key, normalise_name, split_name
from .db import j, one, rows, uj
from .logs import JsonlLog
from .person_forms import differ, likeness, without_address
from .selfoffer import is_self_offer

REMOVED = "[removed]"
TYPES = ("person", "company")
DAY = 86400.0
# Texts Ninshubur wrote that can carry a name: (table, column, holds JSON).
_TEXTS = (("suggestions", "title", False), ("suggestions", "steps", True), ("suggestions", "reasons", True),
          ("suggestions", "evidence", True), ("feedback", "reason", False), ("feedback", "outcome", False),
          ("qualifications", "reason", False))
# Crawled text, searched for a person's name and counted, never changed.
_CRAWLED = (("items", "title"), ("items", "text"), ("items", "attrs"), ("item_changes", "old"), ("item_changes", "new"),
            ("snapshots", "items_json"))
_EXPORT_SCAN_MAX = 20_000_000
FLUSH_WAIT_S = 5.0      # how long emptying the write-ahead log waits for other readers; other writers wait meanwhile
SWEEP_BUSY_RETRY_S = 300.0      # a sweep whose gold part met a busy gold lock is tried again after this long, not every tick


@contextmanager
def _tx(conn: sqlite3.Connection) -> Iterator[None]:
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


class _Separators(dict):
    """``str.translate`` table: a punctuation, symbol, separator or control character becomes a space, any other stays.
    Filled as characters are met; characters above U+2FFF are looked up each time, so the table stays small."""

    def __missing__(self, code: int) -> str | int:
        out = " " if unicodedata.category(chr(code))[0] in "PSZC" else code
        if code < 0x3000:
            self[code] = out
        return out


_SEPARATORS = _Separators()


def person_norm(name: object) -> str:
    """Casefold + NFKC, punctuation and symbols to spaces, whitespace collapsed: "  Jane  DOE-Smith " and
    "jane doe smith" are one name."""
    s = unicodedata.normalize("NFKC", str(name or "")).casefold()
    return " ".join(s.translate(_SEPARATORS).split())


# Forms ``forget`` also takes off. Kept here: adding them to ``LEGAL_FORMS`` would change how crawled companies are joined.
_MORE_FORMS = frozenset({"kgaa", "mbh", "ohg", "gbr"})


def _form_kind(word: str) -> str | None:
    """"sure" for a legal form ("Inc", "Ltd.", "S.A."), "maybe" for a word that is one only beside a sure one ("Co", "KG",
    "AG", and the "&" of "GmbH & Co. KG"), else None."""
    w = unicodedata.normalize("NFKC", word).casefold().strip(",;")
    if _clean(w) in LEGAL_FORMS or _clean(w) in _MORE_FORMS or _DOTTED_FORM.match(w):
        return "sure"
    if _clean(w) in AMBIGUOUS_FORMS or w == "&":
        return "maybe"
    return None


def _in_compound(words: list[str], i: int) -> bool:
    """Whether ``words[i]`` is surely part of a legal form and not of the name. "Spa", "AS" or "SA" before a form may be
    the name's own word, "GBR" is a country, and "& Co" after a name is the name's: none of these is."""
    kind = _form_kind(words[i])
    w = _clean(unicodedata.normalize("NFKC", words[i]).casefold().strip(",;"))
    if words[i] == "&":
        return _form_kind(words[i - 1]) is not None  # "GmbH &"
    if w in ("gbr", "mbh"):
        return words[i].strip(".,;") in ("GbR", "mbH")
    if kind == "sure" or w == "kg":
        return True
    if w == "co":
        return not (words[i - 1] == "&" and _form_kind(words[i - 2]) is None)
    return w in ("ag", "se") and words[i + 1 : i + 2] == ["&"]


def _cut_form(name: str, takes: Callable[[list[str], int], bool]) -> str:
    words = str(name or "").split()
    start, sure = len(words), False
    while start > 1 and takes(words, start - 1):
        start -= 1
        sure = sure or _form_kind(words[start]) == "sure"
    # "AG & Co. KG": a form, then "& Co KG", is one compound form. "Sam & Co. KG" has a name before the "&" and stays.
    run = [_clean(unicodedata.normalize("NFKC", w).casefold().strip(",;")) for w in words[start:]]
    sure = sure or (len(run) >= 4 and run[-2:] == ["co", "kg"])
    # A name that is itself a form word ("Ab Co Ltd") is left whole.
    if sure and not (takes is _in_compound and start == 1 and _form_kind(words[0]) is not None):
        words = words[:start]
    return " ".join(words).rstrip(",;")


def without_legal_form(name: str) -> str:
    """The name as typed with its trailing legal form taken off ("Quillfeather Works, Inc." gives "Quillfeather Works"); the
    name itself when it has none, and never empty. Only words that are surely the form go (``_in_compound``): "GmbH & Co.
    KG" and "Co., Ltd." do, while "Quillfeather & Co" and the "Spa" of "Quillfeather Spa Ltd" stay."""
    return _cut_form(name, _in_compound)


def company_norms(name: object) -> set[str]:
    """What a company's name is compared by: ``normalise_name``, also of the name without a compound legal form, so "Acme
    Rockets GmbH & Co. KG" and "Acme Rockets" are one company. "Acme Rockets Bank" and "Acme & Co" are others."""
    return {normalise_name(name), normalise_name(without_legal_form(split_name(name)[0]))} - {""}


def _maybe_norms(name: object) -> set[str]:
    """``company_norms`` with every word that could be a legal form taken off: for listing a company that may be the typed
    one, never for deleting it or keeping it out."""
    return company_norms(name) | {normalise_name(_cut_form(str(name or ""), lambda words, i: _form_kind(words[i]) is not None))} - {""}


def match_norm(text: object) -> str:
    """The one normalisation ``forget`` and ``gold build`` find a name in text by (row G64): ``person_norm``, with a dotted
    capital I's casefold (i and U+0307) read as a plain i, so "İnci" is also found written "Inci" or "inci"."""
    return person_norm(text).replace("i\u0307", "i")


def _runs_hit(split: list[list[str]], *, lead, name, lens, joined=None, prefix=None) -> bool:
    """The one search of row G64, made by ``forget`` on clear names (``Names``) and by ``gold build`` on salted hashes
    (``Forgotten.names_in``), so the two find the same: True when a run of consecutive words of one of ``split`` (word
    lists of ``match_norm``), of a listed number of words, is a name. ``lead(w)``: a name starts with the word ``w``;
    ``lens()``: the listed numbers of words, ascending, asked for once; ``name(run)``: the run is a name. With
    ``joined(s)``, also True when 1 to max(lens) consecutive words written together are a name's words written together,
    as an address can write them (quillfeatherworks, quillfeatherworks-group, obrien-works). With ``prefix(run)`` (the
    run of 2 or more words starts a longer name), a run is not made longer once it starts no name, so a text where many
    words start a forgotten name costs about the same whatever the number of name lengths listed. Each distinct run or
    joined string is looked up once."""
    ks: list[int] | None = None
    if joined is not None:
        ks = lens()
        span = ks[-1] if ks else 0
        tried: set[str] = set()
        for words in split:
            for i in range(len(words)):
                s = ""
                for w in words[i:i + span]:
                    s += w
                    if s not in tried:
                        tried.add(s)
                        if joined(s):
                            return True
    leads: dict[str, bool] = {}
    seen: set[str] = set()
    kset: set[int] | None = None
    starts: dict = {}
    for words in split:
        for i, w in enumerate(words):
            if (hit := leads.get(w)) is None:
                hit = leads[w] = lead(w)
            if not hit:
                continue
            if ks is None:
                ks = lens()
            if kset is None:  # set here, not with ``ks``: the joined search above may have set ``ks`` already
                kset, starts = set(ks), {}
            if prefix is None:
                for k in ks:
                    if i + k > len(words):
                        break
                    run = " ".join(words[i:i + k])
                    if run not in seen:
                        seen.add(run)
                        if name(run):
                            return True
                continue
            run = w
            for k in range(1, (ks[-1] if ks else 0) + 1):
                if k > 1:
                    if i + k > len(words):
                        break
                    run = f"{run} {words[i + k - 1]}"
                if k in kset and run not in seen:
                    seen.add(run)
                    if name(run):
                        return True
                if k > 1:
                    if (more := starts.get(run)) is None:
                        more = starts[run] = prefix(run)
                    if not more:
                        break
    return False


class Names:
    """Clear names searched the way ``gold build`` searches their salted hashes (``_runs_hit`` on ``match_norm`` words):
    what ``forget`` deletes and marks in gold, so it never removes what the build would keep, or the other way round.
    ``names`` is the list already widened (``Target.wide``); a name under 3 characters, or with no letter or digit, is
    left out, as ``Forgotten.add_names`` leaves it out."""

    def __init__(self, names: Any):
        runs = [w for w in (match_norm(n).split() for n in match_names("person", names)) if w]
        self.runs = {" ".join(w) for w in runs}
        self.leads = {w[0] for w in runs}
        self.lens = sorted({len(w) for w in runs})
        self.joined = {"".join(w) for w in runs}
        self.starts = {" ".join(w[:k]) for w in runs for k in range(2, len(w))}

    def __bool__(self) -> bool:
        return bool(self.runs)

    def in_text(self, *texts: str, joined: bool = False) -> bool:
        """``Forgotten.names_in`` for these names: a run of words of a text is one, or with ``joined`` also a few
        consecutive words written together are one's words written together."""
        if not self.runs:
            return False
        return _runs_hit([match_norm(t).split() for t in texts], lead=self.leads.__contains__, name=self.runs.__contains__,
                         lens=lambda: self.lens, joined=self.joined.__contains__ if joined else None,
                         prefix=self.starts.__contains__)


def _joined(text: object) -> str:
    """The words of a text written together, the way an address can write a name: "Quillfeather Works" is quillfeatherworks."""
    return "".join(match_norm(text).split())


def board_key(platform: str, board: str) -> str:
    """What stands for one job board on the forgotten list. A board's token ignores case, as ``board_candidates`` does."""
    return f"board:{platform}:{str(board).lower()}"


def _gram_norm(gram: str) -> str:
    """``normalise_name`` of a run of ``person_norm`` words. An ASCII run has no punctuation left, so all that function would
    still change is a trailing legal form: taken off here without its slower steps. Any other run goes through it."""
    if not gram.isascii():
        return normalise_name(gram)
    if gram.rpartition(" ")[2] not in LEGAL_FORMS:
        return gram
    words = gram.split()
    while len(words) > 1 and words[-1] in LEGAL_FORMS:
        words.pop()
    return " ".join(words)


def match_names(etype: str, names: Any) -> list[str]:
    """The names gold is searched by, the same list on both sides of row G64 (``Target.wide`` for the pages and pair lines
    forget removes, ``Forgotten.add_names`` for what ``gold build`` withholds and does not ask for): each name of 3
    characters or more, and a company's name also without its legal form ("Quillfeather Works Inc" also as "Quillfeather
    Works"). The texts Ninshubur wrote for you are searched by the names alone (``Target.names``)."""
    out = set()
    for n in names:
        n = " ".join(str(n or "").split())
        for v in (n, without_legal_form(n)) if etype == "company" else (n,):
            if len(v) >= 3:
                out.add(v)
    return sorted(out)


class Forgotten:
    """The do-not-collect list: salted hashes of forgotten names. The salt is made once per database."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._salt: str | None = None

    def _mark(self, etype: str, value: str) -> str:
        if self._salt is None:
            row = one(self.conn, "SELECT value FROM meta WHERE key='forget_salt'")
            if row is None:
                self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('forget_salt', ?)", (secrets.token_hex(16),))
                row = one(self.conn, "SELECT value FROM meta WHERE key='forget_salt'")
            self._salt = str(row["value"])
        return hashlib.sha256(f"{self._salt}|{etype}|{value}".encode()).hexdigest()[:32]

    def marks(self, etype: str, names: Any = (), domains: Any = (), keys: Any = (), *, met: bool = False) -> list[str]:
        """``met``: the name is one a crawl has just met, so "DR MAX WEBER" is also looked up as "MAX WEBER". Never so for
        what goes on the list, where "MS" may be a person's initials."""
        if etype == "person":
            both = [y for x in names for y in (x, without_address(x), without_address(x, capitals=met))]      # a title makes no second person
            values = {f"name:{n}" for n in (person_norm(x) for x in both) if n}
        else:
            values = {f"name:{n}" for x in names for n in company_norms(x)}
            values |= {f"domain:{d}" for d in (company_domain(x) for x in domains) if d}
            values |= {f"key:{k}" for k in keys if k}
        return sorted(self._mark(etype, v) for v in values)

    def any(self) -> bool:
        return one(self.conn, "SELECT 1 AS x FROM forgotten LIMIT 1") is not None

    def has(self, etype: str, *, name: object = None, domain: object = None, key: object = None) -> bool:
        if not self.any():  # the usual case: one cheap read, no hashing
            return False
        marks = self.marks(etype, [name] if name else (), [domain] if domain else (), [key] if key else (), met=True)
        if not marks:
            return False
        return one(self.conn, f"SELECT 1 AS x FROM forgotten WHERE mark IN ({','.join('?' * len(marks))}) LIMIT 1", marks) is not None  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters

    def persons_of(self, names: Any) -> list[str]:
        """Those of ``names`` that are, in exactly these words and in two words or more, a forgotten person's name; ``has`` also looks
        behind a title ("Dr")."""
        marks: dict[str, list[str]] = {}
        for n in names:
            if " " in (norm := person_norm(n)):
                marks.setdefault(self._mark("person", f"name:{norm}"), []).append(n)
        listed, out = list(marks), []
        for i in range(0, len(listed), 500):
            chunk = listed[i:i + 500]
            for r in rows(self.conn, f"SELECT mark FROM forgotten WHERE mark IN ({','.join('?' * len(chunk))})", chunk):  # noqa: S608 — '?' marks only
                out += marks[r["mark"]]
        return out

    def blocks(self, item: Any) -> bool:
        """True for a hiring item whose company is forgotten: the item is the company's record, so it is not stored. The company
        is read where ``Resolver.resolve`` reads it: ``company``, ``org`` (a job the explorer found), else the board's name."""
        if getattr(item, "kind", None) != "hiring":
            return False
        attrs = getattr(item, "attrs", None) or {}
        raw = str(attrs.get("company") or attrs.get("org") or attrs.get("board") or "").strip()
        display, own = split_name(raw)
        if raw and self.any() and (self.has("company", name=raw, domain=attrs.get("domain") or own) or self.has("company", name=display)):
            return True
        return any(e.type == "company" and self.has("company", name=e.name, domain=e.domain, key=e.key)
                   for e in getattr(item, "entities", ()))

    def blocks_board(self, platform: str, board: str, company: str | None) -> bool:
        """True for a found job board of a forgotten company: the page names the company, the board is one ``forget`` took
        away, or it shows no company and its token is a forgotten company's name written as an address writes it
        (quillfeather-works, quillfeatherworks). A board that shows another company is that company's."""
        if not self.any():
            return False
        if self.has("company", name=company, domain=split_name(company)[1] if company else None, key=board_key(platform, board)):
            return True
        token = _joined(board)
        if company or not token:
            return False
        # the second mark is what lists written before ``_board_mark`` hold; its type says whether a company's name made it
        return one(self.conn, "SELECT 1 AS x FROM forgotten WHERE mark=? OR (mark=? AND type='company-seq')",
                   (self._board_mark(token), self._mark("seq", f"joined:{token}"))) is not None

    def _board_mark(self, joined: str) -> str:
        """A company name's words written together, as a board's token can write them. The "joined:" mark of the text check is
        one for people and companies, and a person's name must keep no board out."""
        return self._mark("company-seq", f"joined:{joined}")

    # --- the text check of ``gold build`` (row G64): any forgotten name, at any number of words ---------------------------
    # ``add_names`` puts five kinds of salted hash on the list for each name ``match_names`` gives, under the type
    # "<type>-seq" (``counts`` leaves them out): the name's words (``match_norm``), the same written together, its first
    # word, each longer start of it ("pre:"), and its number of words. ``names_in`` looks up each word of the text as a
    # first word and, only where one is, makes the run longer while it is the start of a name, checking each listed
    # number of words, so it hashes each distinct word once instead of every run of words. For a company name with a legal
    # form it also lists links from the name without it to the name's marks (``lift``).

    def add_names(self, etype: str, names: Any, now: float) -> int:
        """List the text marks of ``match_names(etype, names)``, and for each company name with a legal form the links
        ``linked`` follows. Returns how many marks were new."""
        marks = set()
        for n in match_names(etype, names):
            words = match_norm(n).split()
            if words:
                marks |= {self._mark("seq", f"name:{' '.join(words)}"), self._mark("seq", f"lead:{words[0]}"),
                          self._mark("seq", f"len:{len(words)}"), self._mark("seq", f"joined:{''.join(words)}"),
                          *(self._mark("seq", f"pre:{' '.join(words[:k])}") for k in range(2, len(words)))}
                if etype == "company":
                    marks.add(self._board_mark("".join(words)))
        self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('forget_seq_since', ?)", (repr(float(now)),))
        self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('forget_pre_since', ?)", (repr(float(now)),))
        links = set()
        for n in (names if etype == "company" else ()):
            n = " ".join(str(n or "").split())
            stem = " ".join(match_norm(without_legal_form(n)).split())
            if stem and stem != " ".join(match_norm(n).split()):
                key = self._stem_key(stem)
                own = self.seq_marks(etype, [n], exact=True)
                links |= {f"{key}>n>{own[0]}", *(f"{key}>x>{m}" for m in own[1:])}
                nn = normalise_name(n)
                links |= {f"{key}>x>{m}" for m in self.marks("company", [n], keys=[name_key(nn)] if nn else ())}
        self.add(f"{etype}-seq", sorted(links), now)
        new = self.add(f"{etype}-seq", sorted(marks), now)
        self.renew(sorted(marks), now)      # a name listed before the "pre:" marks has them now (``_prefixed``)
        return new

    def link_marks(self, names: Any, marks: list[str], now: float) -> None:
        """Tie ``marks`` to the company names ``names``, so ``lift`` of the name takes them off too: a board's mark can't be
        made again from the name."""
        keys = {self._stem_key(s) for s in (" ".join(match_norm(without_legal_form(n)).split()) for n in names) if s}
        self.add("company-seq", sorted(f"{k}>x>{m}" for k in keys for m in marks), now)

    def _prefixed(self) -> bool:
        """True when every text mark on the list was written with the "pre:" marks (``forget_pre_since``): only then may
        ``names_in`` stop making a run longer where no name starts with it. A list with a name from before keeps the
        slower search until that name is forgotten again; the first-word and length marks a lifted name leaves behind keep
        it too (slower, never less found)."""
        since = one(self.conn, "SELECT value FROM meta WHERE key='forget_pre_since'")
        if since is None:
            return False
        return one(self.conn, "SELECT 1 AS x FROM forgotten WHERE type LIKE '%-seq' AND at < ? LIMIT 1",
                   (float(since["value"]),)) is None

    def _stem_key(self, stem: str) -> str:
        return self._mark("seq", f"stem:{stem}")

    def seq_marks(self, etype: str, names: Any, *, exact: bool = False) -> list[str]:
        """The name marks ``add_names`` lists for ``names`` (what ``lift`` takes off; first-word and length marks stay,
        as other names may share them, and only make the check look a little further). With ``exact``, for the one name
        as given: its name mark first, then its joined mark and, for a company, its board mark."""
        def of(name: str) -> list[str]:
            words = match_norm(name).split()
            if not words:
                return []
            return [self._mark("seq", f"name:{' '.join(words)}"), self._mark("seq", f"joined:{''.join(words)}"),
                    *([self._board_mark("".join(words))] if etype == "company" else [])]

        if exact:
            return of(" ".join(names))
        return sorted({m for n in match_names(etype, names) for m in of(n)})

    def linked(self, name: str) -> tuple[list[str], list[str], list[str]]:
        """What ``add_names`` linked to the company name ``name`` without its legal form: (link rows, the name marks of
        the forgotten names with a legal form, every other mark of theirs)."""
        stem = " ".join(match_norm(without_legal_form(name)).split())
        if not stem:
            return [], [], []
        key = self._stem_key(stem)
        found = [str(r["mark"]) for r in rows(self.conn, "SELECT mark FROM forgotten WHERE substr(mark, 1, ?) = ?",
                                               (len(key) + 1, key + ">"))]
        return (found, [m.split(">", 2)[2] for m in found if m.split(">", 2)[1] == "n"],
                [m.split(">", 2)[2] for m in found if m.split(">", 2)[1] != "n"])

    def _legacy(self) -> bool:
        """True when the list holds a name forgotten before the text marks existed (no ``add_names`` for it): such a name
        is looked for only as a run of 1 to 4 words (``_legacy_names_in``), as it was then. ``forget`` of the name again
        gives it text marks."""
        since = one(self.conn, "SELECT value FROM meta WHERE key='forget_seq_since'")
        sql = "SELECT 1 AS x FROM forgotten WHERE type IN ('person', 'company')"
        if since is None:
            return one(self.conn, sql + " LIMIT 1") is not None
        return one(self.conn, sql + " AND at < ? LIMIT 1", (float(since["value"]),)) is not None

    def names_in(self, *texts: str, joined: bool = False) -> bool:
        """True when a run of consecutive words of one of ``texts`` (``match_norm``), of any length, is a name gold is
        searched by (``match_names``): a one-word name, a five-word name and "H&M" (the words "h m") alike. With
        ``joined``, also a few consecutive words written together that are a name's words written together, as an address
        can write them (quillfeatherworks-group, obrien-works). The same search as ``Names.in_text``, which ``forget`` makes
        (``_runs_hit``). Reads the list once and compares salted hashes; a run met in an earlier text is not hashed again.
        The words are written nowhere."""
        listed = {r["mark"]: r["type"] for r in rows(self.conn, "SELECT mark, type FROM forgotten")}
        if not listed:
            return False
        if any(t.endswith("-seq") for t in listed.values()):
            split = [match_norm(t).split() for t in texts]
            top, mark = max(map(len, split), default=0), self._mark
            if _runs_hit(split, lead=lambda w: mark("seq", f"lead:{w}") in listed,
                         name=lambda run: mark("seq", f"name:{run}") in listed,
                         lens=lambda: [k for k in range(1, top + 1) if mark("seq", f"len:{k}") in listed],
                         joined=(lambda s: mark("seq", f"joined:{s}") in listed) if joined else None,
                         prefix=(lambda run: mark("seq", f"pre:{run}") in listed) if self._prefixed() else None):
                return True
        return self._legacy() and self._legacy_names_in([person_norm(t).split() for t in texts], listed)

    def _legacy_names_in(self, split: list[list[str]], listed: dict[str, str]) -> bool:
        """The check made before the text marks: a run of 2 to 4 words, or one word of 3 letters or more, compared with the
        name marks (a company's as ``normalise_name`` gives it)."""
        kinds = set(listed.values())
        person, company = "person" in kinds, "company" in kinds
        seen: set[str] = set()
        for words in split:
            for n in range(1, 5):
                for i in range(len(words) - n + 1):
                    gram = " ".join(words[i:i + n])
                    if gram in seen or (n == 1 and len(gram) < 3):
                        continue
                    seen.add(gram)
                    if person and self._mark("person", f"name:{gram}") in listed:
                        return True
                    if company and (norm := _gram_norm(gram)) and self._mark("company", f"name:{norm}") in listed:
                        return True
        return False

    def add(self, etype: str, marks: list[str], now: float) -> int:
        n = 0
        for m in marks:
            n += self.conn.execute("INSERT OR IGNORE INTO forgotten(mark, type, at) VALUES (?,?,?)", (m, etype, now)).rowcount
        return n

    def renew(self, marks: list[str], now: float) -> None:
        """A name forgotten again: its marks take today's time, so a name listed before the text marks is no longer one
        (``_legacy``) once it is forgotten again."""
        for i in range(0, len(marks), 500):
            chunk = marks[i:i + 500]
            self.conn.execute(f"UPDATE forgotten SET at=? WHERE at < ? AND mark IN ({','.join('?' * len(chunk))})",  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                              (now, now, *chunk))

    def lift(self, marks: list[str]) -> int:
        if not marks:
            return 0
        return self.conn.execute(f"DELETE FROM forgotten WHERE mark IN ({','.join('?' * len(marks))})", marks).rowcount  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters

    def counts(self) -> dict[str, int]:
        sql = "SELECT type, COUNT(*) AS n FROM forgotten WHERE type IN ('person', 'company') GROUP BY type"   # text marks left out
        return {r["type"]: int(r["n"]) for r in rows(self.conn, sql)}


@dataclass
class Rehearsal:
    """What :func:`rehearse` found."""
    leaving: list[tuple[str, str]]                   # (feed, title) of every result feed entry that is handed out no more
    feeds: dict[str, list[dict]]                     # each result feed as it will be
    in_address: list[tuple[str, str, list]]          # (order, title, [(field, value)]): kept rows naming it in a web address


@dataclass
class Target:
    """What one ``forget`` would remove. Built by :func:`find`, shown as the preview, applied by :func:`forget`."""
    etype: str
    query: str
    names: list[str] = field(default_factory=list)          # every stored spelling, plus the query: what your texts lose
    entities: list[dict] = field(default_factory=list)
    near: list[str] = field(default_factory=list)           # names like the typed one: listed, never deleted
    keys: list[str] = field(default_factory=list)           # company keys (canonical and per entity)
    domains: list[str] = field(default_factory=list)
    item_ids: list[int] = field(default_factory=list)       # a company's hiring items
    sources: list[str] = field(default_factory=list)        # where those items came from
    links: int = 0
    suggestions: list[int] = field(default_factory=list)    # about the company itself: become 'redacted'
    signals: int = 0
    aliases: int = 0
    qualifications: int = 0
    texts: int = 0                                          # written texts that name it
    boards: list[dict] = field(default_factory=list)        # found job boards: a company's go, a person's name comes off them
    snapshots: int = 0                                      # company only: kept snapshots that list its postings (trimmed)
    gold_pages: int = 0                                     # saved evaluation pages that show it or that a named line names (deleted; row G64)
    gold_lines: int = 0                                     # their pair lines, and lines whose address or values name it (marked)
    candidates: list[int] = field(default_factory=list)     # a company's own hosts among the hosts found in content
    crawled_mentions: int = 0                               # crawled text naming it that stays as it is
    staff_rows: int = 0                                     # company only: person records naming it as employer, left
    already_forgotten: bool = False
    robots: list[str] = field(default_factory=list)         # hosts whose stored robots.txt answer names it (deleted)
    orders: Any = None                                      # person only: what orders hold (``forget_orders.plan``)
    also: list[str] = field(default_factory=list)           # company only: other companies' names that go too (one spelling each)
    by_name: bool = True                                    # a name was typed, not a domain or key: ``also`` is then other companies
    resolver: Resolver | None = field(default=None, repr=False, compare=False)     # what ``find`` was given
    offers: list[dict] = field(default_factory=list)        # stored self-offer comments that name the person: deleted

    @property
    def wide(self) -> list[str]:
        """The names gold is searched by (``match_names``): ``names``, and a company's names also without their legal form.
        Saved pages, pair lines and ``gold build`` use this list; the texts Ninshubur wrote for you use ``names`` alone, so
        forgetting "Quillfeather Ltd" takes "Quillfeather" out of gold but leaves "the quillfeather summit" in a note."""
        return match_names(self.etype, self.names)

    @property
    def stored(self) -> bool:
        return bool(self.entities or self.item_ids or self.suggestions or self.signals or self.aliases
                    or self.qualifications or self.texts or self.gold_pages or self.gold_lines or self.robots
                    or self.boards or self.snapshots or self.candidates or self.offers)


_WORD = re.compile(r"\w+")


def _fold(text: str) -> str:
    return text.casefold().replace("i\u0307", "i").replace("\u0131", "i")      # re.I reads a dotted I and a dotless i as i


def _loose(word: str) -> str:
    """The pattern of one word of a name: a straight or a curly apostrophe, and ß or ss, are read as the same."""
    return re.sub("ss|[ß\u1e9e]", "(?:ss|[ß\u1e9e])", re.sub("['\u2018\u2019]", "['\u2018\u2019]", re.escape(word)), flags=re.I)


class _Written:
    """The names as written text shows them: whole words, in any case and with any whitespace between them, an accented letter
    written as one character or as a letter and its accent, an apostrophe straight or curly, ß also as ss.
    A text is searched only for the names whose first word is one of its words, so thousands of people expiring together cost little more than one."""

    def __init__(self, names: list[str]):
        usable = {" ".join(n.split()) for n in names if len(n.strip()) >= 3}
        self.by_word: dict[str | None, set[str]] = {}
        for n in usable | {unicodedata.normalize(form, n) for n in usable for form in ("NFC", "NFD")}:
            first = _WORD.search(_fold(n))
            self.by_word.setdefault(first.group() if first else None, set()).add(n)
        self._made: dict[frozenset, re.Pattern[str]] = {}

    def __bool__(self) -> bool:
        return bool(self.by_word)

    def _pattern(self, text: str) -> re.Pattern[str] | None:
        words = frozenset(self.by_word.keys() & {*_WORD.findall(_fold(text)), None})
        if not words:
            return None
        if words not in self._made:
            names = sorted({n for w in words for n in self.by_word[w]}, key=lambda n: (-len(n), n))
            self._made[words] = re.compile(r"(?<!\w)(?:" + "|".join(r"\s+".join(map(_loose, n.split())) for n in names) + r")(?!\w)", re.I)
        return self._made[words]

    def search(self, text: str) -> bool:
        rx = self._pattern(text)
        return rx is not None and rx.search(text) is not None

    def remove(self, text: str) -> str:
        rx = self._pattern(text)
        return text if rx is None else rx.sub(REMOVED, text)


def _values(conn: sqlite3.Connection, table: str, col: str, id_col: str = "id") -> Iterator[tuple[int, str]]:
    """(row id, value) of every row that has one. The names are looked for in Python, by ``_Written``: SQL's
    LIKE ignores the case of A to Z only, sees a quotation mark in a JSON column as it is escaped there, and refuses more than
    about 1,000 names at once. One row is held at a time: the crawled texts can be large."""
    for r in conn.execute(f"SELECT {id_col} AS id, {col} AS v FROM {table} WHERE {col} IS NOT NULL"):  # noqa: S608 — table and column are this module's constants
        yield int(r["id"]), str(r["v"])


def _mentions(value: Any, rx: _Written) -> bool:
    if isinstance(value, dict):
        return any(_mentions(v, rx) for v in value.values())
    if isinstance(value, list):
        return any(_mentions(v, rx) for v in value)
    return isinstance(value, str) and rx.search(value)


def _scrub(value: Any, rx: _Written) -> Any:
    if isinstance(value, str):
        return rx.remove(value)
    if isinstance(value, list):
        return [_scrub(v, rx) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, rx) for k, v in value.items()}
    return value


def _named_texts(conn: sqlite3.Connection, names: list[str], skip_suggestions: set[int]) -> list[tuple[str, str, bool, int, str]]:
    """(table, column, is_json, row id, new value) for each written text that names one of ``names``."""
    rx = _Written(names)
    if not rx:
        return []
    out = []
    for table, col, is_json in _TEXTS:
        for rid, v in _values(conn, table, col):
            if table == "suggestions" and rid in skip_suggestions:
                continue
            old = uj(v, []) if is_json else v
            new = _scrub(old, rx)
            if new != old:      # compared as values: JSON written with other spacing is not a change
                out.append((table, col, is_json, rid, j(new) if is_json else new))
    return out


def _boards_of(conn: sqlite3.Connection, t: Target) -> list[dict]:
    """The found job boards (``sources boards``) that name ``t``. A company's: by the company named on it, by the board of one
    of its postings (``company_aliases``), or, when it shows no company, by a token that is one of its names (``by_token``: a
    page may show later that the board is somebody else's, so ``forget`` lists no mark of the board itself). A person's: by
    the poster's name, which stands in the company's place until a page names a better one."""
    found = rows(conn, "SELECT id, platform, board, company, status FROM board_candidates ORDER BY id")
    if t.etype == "person":
        wanted = {person_norm(n) for n in t.names} - {""}
        return [b for b in found if person_norm(b["company"]) in wanted]
    norms, tokens, domains, keys = {x for n in t.names for x in company_norms(n)}, Names(t.wide).joined, set(t.domains), set(t.keys)
    own = {r["alias"] for r in rows(conn, "SELECT alias, company_key FROM company_aliases WHERE alias LIKE 'board:%'") if r["company_key"] in keys}
    out = []
    for b in found:
        shown = b["company"]
        if board_key(b["platform"], b["board"]) in own or (shown and (
                company_norms(shown) & norms or company_domain(split_name(shown)[1]) in domains)):
            out.append({**b, "by_token": False})
        elif not shown and _joined(b["board"]) in tokens:
            out.append({**b, "by_token": True})
    return out


def _trimmed_snapshots(conn: sqlite3.Connection, t: Target, resolver: Resolver | None, named: set[str] | None = None) -> list[tuple[int, list]]:
    """(snapshot id, the entries that stay) for each kept snapshot that lists a posting of the company ``t``: one of its
    stored postings, or one that names it though no posting is stored (what a crawl kept after an earlier ``forget``).
    ``named`` (when given) gets the company names on the entries that go."""
    uids = {r["uid"] for i in range(0, len(t.item_ids), 500) for chunk in (t.item_ids[i:i + 500],)
            for r in rows(conn, f"SELECT uid FROM items WHERE id IN ({','.join('?' * len(chunk))})", chunk)}  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
    norms, domains, keys = {x for n in t.names for x in company_norms(n)}, set(t.domains), set(t.keys)

    def its(p: Any, source: str) -> bool:
        if not isinstance(p, dict):
            return False
        if p.get("uid") in uids:
            return True
        attrs = p.get("attrs")
        if p.get("kind") != "hiring" or not isinstance(attrs, dict):
            return False
        name = attrs.get("company") or attrs.get("org")
        if (name and company_norms(name) & norms) or company_domain(attrs.get("domain")) in domains:
            return True
        r = resolver.resolve({"source": source, "attrs": attrs}) if resolver is not None else None
        return r is not None and r.key in keys

    out = []
    for snap in conn.execute("SELECT id, source, items_json FROM snapshots"):
        payload = uj(snap["items_json"], [])
        kept, gone = [], []
        for p in payload:
            (gone if its(p, snap["source"]) else kept).append(p)
        if gone:
            if named is not None:
                attrs = [p["attrs"] for p in gone if isinstance(p.get("attrs"), dict)]
                named |= {str(a.get("company") or a.get("org") or "").strip() for a in attrs} - {""}
            out.append((int(snap["id"]), kept))
    return out


def find(conn: sqlite3.Connection, etype: str, query: str, resolver: Resolver | None = None, home: Path | None = None,
         *, counts: bool = True) -> Target:
    """Everything stored about one person or company. Reads only. With ``counts`` false, only which rows and names are its,
    without the numbers the preview shows. With ``home``, the saved evaluation pages under
    ``<home>/gold`` that show the name are counted too."""
    if etype not in TYPES:
        raise ValueError(f"forget takes 'person' or 'company', not {etype!r}")
    query = " ".join(str(query or "").split())
    t = Target(etype=etype, query=query, resolver=resolver)
    fg = Forgotten(conn)
    if etype == "person":
        want = person_norm(query)
        bare = person_norm(without_address(query))
        stored = rows(conn, "SELECT * FROM entities WHERE type='person' ORDER BY id")
        t.entities = [e for e in stored if e["key"] == query or (want and person_norm(e["name"]) == want)
                      or (bare and person_norm(without_address(e["name"])) == bare and not differ(query, e["name"]))]
        taken = {e["id"] for e in t.entities}
        t.near = sorted({e["name"] for e in stored if e["id"] not in taken and likeness(query, e["name"])})
        t.names = sorted({e["name"] for e in t.entities} | {query})
        t.already_forgotten = fg.has("person", name=query)
        t.orders = forget_orders.plan(conn, forget_orders.Person(query, t.names), home)
        t.boards = _boards_of(conn, t)
    else:
        qnorm, qnorms, qdomain = normalise_name(query), company_norms(query), company_domain(query)
        keys = {k for k in (name_key(qnorm) if qnorm else None, domain_key(qdomain) if qdomain else None, query) if k}
        names, domains = {query}, {qdomain} if qdomain else set()
        resolved = []
        if resolver is not None:
            for it in rows(conn, "SELECT id, source, attrs FROM items WHERE kind='hiring' ORDER BY id"):
                r = resolver.resolve(it)
                if r is not None:
                    resolved.append((it, r))
        ents = rows(conn, "SELECT * FROM entities WHERE type='company' ORDER BY id")
        hit_items: dict[int, dict] = {}
        hit_ents: dict[int, dict] = {}
        for _ in range(3):  # a spelling can lead to a domain and the domain to more spellings: settle in a few rounds
            before = (len(hit_items), len(hit_ents), len(keys))
            for it, r in resolved:
                if r.key in keys or r.norm in qnorms or company_norms(r.name) & qnorms or (r.domain and r.domain in domains):
                    hit_items[int(it["id"])] = it
                    keys.add(r.key)
                    names.add(r.name)
                    if r.domain:
                        domains.add(r.domain)
                    raw = str(uj(it["attrs"]).get("company") or uj(it["attrs"]).get("org") or "").strip()
                    if raw:
                        names.add(raw)
            for e in ents:
                if e["key"] in keys or company_norms(e["name"]) & qnorms or (e["domain"] and e["domain"] in domains):
                    hit_ents[int(e["id"])] = e
                    keys.add(e["key"])
                    names.add(e["name"])
                    if e["domain"] and company_domain(e["domain"]):
                        domains.add(company_domain(e["domain"]))
            if (len(hit_items), len(hit_ents), len(keys)) == before:
                break
        unhit = [r.name for it, r in resolved if int(it["id"]) not in hit_items]
        unhit += [e["name"] for e in ents if int(e["id"]) not in hit_ents]
        maybe = _maybe_norms(query)
        t.near = sorted({n for n in unhit if n and n not in names and _maybe_norms(n) & maybe})
        t.entities = list(hit_ents.values())
        t.item_ids = sorted(hit_items)
        t.sources = sorted({str(it["source"]) for it in hit_items.values()})
        t.keys, t.domains, t.names = sorted(keys), sorted(domains), sorted(n for n in names if n)
        t.boards = _boards_of(conn, t)
        t.candidates = [int(c["id"]) for c in rows(conn, "SELECT id, host FROM candidates ORDER BY id") if company_domain(c["host"]) in domains]
        keyset = set(t.keys)
        t.suggestions = [int(s["id"]) for s in rows(conn, "SELECT id, entity_keys FROM suggestions WHERE status != 'redacted'")
                         if keyset & {str(k) for k in uj(s["entity_keys"], [])}]
        t.already_forgotten = fg.has("company", name=query, domain=qdomain)
        if not counts:
            return t
        going_too = set(t.names)        # the company a board shows is printed beside the board
        t.snapshots = len(_trimmed_snapshots(conn, t, resolver, going_too))
        by_norm = {normalise_name(n) or n: n for n in sorted(going_too - {query}, reverse=True)}
        t.also = sorted(n for n in by_norm.values() if not company_norms(n) & qnorms)
        t.by_name = not qdomain and not any(query == k for k in (*(r.key for _, r in resolved), *(e["key"] for e in ents)))
        ph = ",".join("?" * len(t.keys))
        t.signals = int(one(conn, f"SELECT COUNT(*) AS n FROM signals WHERE entity_key IN ({ph})", t.keys)["n"])  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
        t.aliases = int(one(conn, f"SELECT COUNT(*) AS n FROM company_aliases WHERE company_key IN ({ph})", t.keys)["n"])  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
        t.qualifications = int(one(conn, f"SELECT COUNT(*) AS n FROM qualifications WHERE subject_key IN ({ph})", t.keys)["n"])  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
        norms = {x for n in t.names for x in company_norms(n)}
        t.staff_rows = sum(1 for p in rows(conn, "SELECT company FROM entities WHERE type='person' AND company IS NOT NULL")
                          if company_norms(p["company"]) & norms)
    ids = [int(e["id"]) for e in t.entities]
    if ids:
        t.links = int(one(conn, f"SELECT COUNT(*) AS n FROM item_entities WHERE entity_id IN ({','.join('?' * len(ids))})", ids)["n"])  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
    t.texts = len(_named_texts(conn, t.names, set(t.suggestions)))
    named = Names(t.names)
    t.robots = [r["host"] for r in rows(conn, "SELECT host, body FROM robots ORDER BY host")
                if any(r["host"] == d or r["host"].endswith("." + d) for d in t.domains)
                or named.in_text(r["host"], r["body"], joined=True)]
    if home is not None:
        from .gold import pages
        seen = pages.count_showing(home, t.wide)
        t.gold_pages, t.gold_lines = seen["pages"], seen["pairs"]
    rx = _Written(t.names)
    if rx:
        if etype == "person":
            t.offers = [o for o in self_offers(conn) if any(rx.search(o[k] or "") for k in ("title", "text", "author"))]
        going = set(t.item_ids) | {o["id"] for o in t.offers}
        handled = {"items": set(), "item_changes": set()}     # order rows: counted apart
        if t.orders is not None:
            handled["items"] = {*t.orders.drop, *t.orders.edit}
        for table, col in _CRAWLED:
            if table == "item_changes":
                skip = set(t.orders.changes) if t.orders is not None else set()
                t.crawled_mentions += sum(1 for r in conn.execute(f"SELECT id, item_id, {col} AS v FROM item_changes WHERE {col} IS NOT NULL")  # noqa: S608
                                          if r["item_id"] not in going and r["id"] not in skip and _mentions(uj(str(r["v"]), str(r["v"])), rx))
            else:
                t.crawled_mentions += sum(1 for rid, v in _values(conn, table, col)
                                          if rid not in going and rid not in handled.get(table, ()) and _mentions(uj(v, v), rx))
    return t


def _flush(conn: sqlite3.Connection) -> bool:
    """Fold the write-ahead log into the database and empty it, so the old rows are not left in the -wal file. False when
    another connection held it for longer than ``FLUSH_WAIT_S``: SQLite says that in the answer's first column, not with an
    error, and the old rows can then still be read in the file."""
    patience = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
    conn.execute(f"PRAGMA busy_timeout={int(FLUSH_WAIT_S * 1000)}")
    try:
        return conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    except sqlite3.OperationalError:
        return False
    finally:
        conn.execute(f"PRAGMA busy_timeout={patience}")


def _note_log(conn: sqlite3.Connection, at: float) -> None:
    """Note in ``meta`` that the log holds deleted rows. Written with the deletion, so a program killed right after it
    leaves the note; :func:`empty_log` takes it away."""
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('wal_pending', ?)", (repr(float(at)),))


def empty_log(conn: sqlite3.Connection, at: float) -> bool:
    """Empty the log and take the note away; when a reader holds the log, note this try (``finish_log`` waits from it)."""
    done = _flush(conn)
    with suppress(sqlite3.OperationalError):     # another writer: the note stays, and the log is emptied once more
        if done:
            conn.execute("DELETE FROM meta WHERE key='wal_pending'")
        else:
            _note_log(conn, at)
    return done


def log_pending(conn: sqlite3.Connection) -> bool:
    """Deleted rows may still be in the write-ahead log."""
    return one(conn, "SELECT 1 AS x FROM meta WHERE key='wal_pending'") is not None


def finish_log(conn: sqlite3.Connection, at: float) -> None:
    """Empty a log that an earlier deletion had to leave, at most once per ``SWEEP_BUSY_RETRY_S``."""
    noted = one(conn, "SELECT value FROM meta WHERE key='wal_pending'")
    if noted is None:
        return
    with suppress(ValueError):
        if 0 <= at - float(noted["value"]) < SWEEP_BUSY_RETRY_S:
            return
    empty_log(conn, at)


def files_left(conn: sqlite3.Connection) -> list[tuple[str, float]]:
    """(person or company, when) of each ``forget`` that deleted its rows and did not finish with the files. The note holds
    the hash of the name, never the name, so only the person who ran it can run it again."""
    out = []
    for r in rows(conn, "SELECT value FROM meta WHERE key LIKE 'forget_files:%' ORDER BY key"):
        etype, _, at = str(r["value"]).partition(" ")
        out.append((etype, float(at)))
    return out


def _delete_in(conn: sqlite3.Connection, table: str, col: str, values: list) -> int:
    n = 0
    for i in range(0, len(values), 500):
        chunk = values[i:i + 500]
        n += conn.execute(f"DELETE FROM {table} WHERE {col} IN ({','.join('?' * len(chunk))})", chunk).rowcount  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
    return n


def self_offers(conn: sqlite3.Connection) -> list[dict]:
    """Stored Hacker News comments in which a person offers their own work: rows written before the storage gate dropped
    them. A comment is a row with both a comment number and a thread number, whatever the source is called."""
    found = rows(conn, """SELECT id, uid, source, url, title, text, json_extract(attrs, '$.author') AS author, published_at
                          FROM items WHERE kind != 'thread' AND json_extract(attrs, '$.hn_id') IS NOT NULL
                          AND json_extract(attrs, '$.story_id') IS NOT NULL ORDER BY id""")
    return [r for r in found if is_self_offer(r["text"])]


def _drop_offers(conn: sqlite3.Connection, found: list[dict], now: float) -> int:
    """Delete those comments and what was made from them: dates, changes, signals, snapshot entries, suggestions, board
    mentions, and a company record read from the comment alone (a person's name taken for a company's). The caller holds
    the transaction."""
    if not found:
        return 0
    ids = [r["id"] for r in found]
    uids, urls = {r["uid"] for r in found}, [r["url"] for r in found]
    marks = ",".join("?" * len(ids))
    companies = rows(conn, f"SELECT DISTINCT e.id, e.key FROM entities e JOIN item_entities ie ON ie.entity_id=e.id "  # noqa: S608 — '?' lists only
                           f"WHERE e.type='company' AND ie.item_id IN ({marks})", ids)
    for table in ("item_dates", "item_changes", "item_entities", "embeddings", "signals"):
        _delete_in(conn, table, "item_id", ids)
    _delete_in(conn, "items", "id", ids)
    orphans = [e for e in companies if one(conn, "SELECT 1 AS x FROM item_entities WHERE entity_id=?", (e["id"],)) is None]
    _delete_in(conn, "entities", "id", [e["id"] for e in orphans])
    keys = [e["key"] for e in orphans]
    _delete_in(conn, "signals", "entity_key", keys)
    _delete_in(conn, "qualifications", "subject_key", keys)
    for s in rows(conn, "SELECT id, item_ids FROM suggestions WHERE status != 'redacted'"):
        if set(ids) & set(uj(s["item_ids"], [])):
            conn.execute("UPDATE suggestions SET status='redacted', title=?, steps='[]', reasons='[]', evidence='[]', "
                         "entity_keys='[]', item_ids='[]', held_reason=NULL, updated_at=? WHERE id=?", (REMOVED, now, s["id"]))
    for snap in rows(conn, "SELECT id, items_json FROM snapshots"):
        payload = uj(snap["items_json"], [])
        kept = [p for p in payload if not (isinstance(p, dict) and p.get("uid") in uids)]
        if len(kept) != len(payload):
            conn.execute("UPDATE snapshots SET items_json=? WHERE id=?", (j(kept), snap["id"]))
    _delete_in(conn, "board_mentions", "url", urls)
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        conn.execute(f"UPDATE board_candidates SET company=NULL, example_url=NULL WHERE example_url IN ({','.join('?' * len(chunk))})", chunk)  # noqa: S608 — '?' list
    return len(found)


def _apply(conn: sqlite3.Connection, t: Target, now: float) -> dict:
    """Delete what ``t`` names. The caller holds the transaction."""
    done = {"entities": 0, "links": 0, "items": 0, "signals": 0, "aliases": 0, "qualifications": 0, "suggestions": 0,
            "texts": 0, "snapshots": 0, "robots": 0, "boards": 0, "candidates": 0}
    ids = [int(e["id"]) for e in t.entities]
    done["links"] = _delete_in(conn, "item_entities", "entity_id", ids)
    done["entities"] = _delete_in(conn, "entities", "id", ids)
    if t.etype == "person":
        for b in t.boards:      # the board is not the person's: only the name goes
            done["boards"] += conn.execute("UPDATE board_candidates SET company=NULL WHERE id=?", (b["id"],)).rowcount
    else:
        for b in t.boards:
            conn.execute("DELETE FROM board_mentions WHERE platform=? AND board=? COLLATE NOCASE", (b["platform"], b["board"]))
            done["boards"] += conn.execute("DELETE FROM board_candidates WHERE id=?", (b["id"],)).rowcount
        done["candidates"] = _delete_in(conn, "candidates", "id", t.candidates)
        for sid, kept in _trimmed_snapshots(conn, t, t.resolver):  # before the postings go: their ids are asked of ``items``
            conn.execute("UPDATE snapshots SET items_json=? WHERE id=?", (j(kept), sid))
            done["snapshots"] += 1
        if t.item_ids:
            for table in ("item_dates", "item_changes", "item_entities", "embeddings", "signals"):
                _delete_in(conn, table, "item_id", t.item_ids)
            done["items"] = _delete_in(conn, "items", "id", t.item_ids)
        done["signals"] = _delete_in(conn, "signals", "entity_key", t.keys)
        done["aliases"] = _delete_in(conn, "company_aliases", "company_key", t.keys)
        done["qualifications"] = _delete_in(conn, "qualifications", "subject_key", t.keys)
        for sid in t.suggestions:
            done["suggestions"] += conn.execute(
                """UPDATE suggestions SET status='redacted', title=?, steps='[]', reasons='[]', evidence='[]', entity_keys='[]',
                   item_ids='[]', held_reason=NULL, updated_at=? WHERE id=?""", (REMOVED, now, sid)).rowcount
    for table, col, _is_json, rid, new in _named_texts(conn, t.names, set()):
        conn.execute(f"UPDATE {table} SET {col}=? WHERE id=?", (new, rid))  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
        done["texts"] += 1
    done["robots"] = _delete_in(conn, "robots", "host", t.robots)  # a cache: asked for again when the host is next fetched
    return done


def _renew(conn: sqlite3.Connection, t: Target) -> None:
    """Look again for what ``t`` names: a crawl may have stored more of it, or the sweep deleted some, while the question
    waited. The rows are the ones there now; the names, domains and keys of the preview stay on the list."""
    now = find(conn, t.etype, t.query, t.resolver, counts=False)
    t.entities, t.item_ids, t.sources, t.suggestions = now.entities, now.item_ids, now.sources, now.suggestions
    t.boards, t.candidates = now.boards, now.candidates
    t.names, t.domains, t.keys = (sorted({*a, *b}) for a, b in ((t.names, now.names), (t.domains, now.domains), (t.keys, now.keys)))


def forget(conn: sqlite3.Connection, t: Target, now: float, log: JsonlLog | None = None, home: Path | None = None,
           after: Callable[[], None] | None = None) -> dict:
    """Look again for what ``t`` names, delete it and put its names on the forgotten list, in one transaction. Logs a hash
    and counts. With ``home``, every saved evaluation page under ``<home>/gold`` that shows a name is deleted too and its pair line marked removed by forget
    (after the name is on the list, so a failure halfway leaves the name blocked and the rest to a second run)."""
    from . import resultfeed
    fg = Forgotten(conn)
    with _tx(conn):
        _renew(conn, t)
        boards = [board_key(b["platform"], b["board"]) for b in t.boards if not b["by_token"]] if t.etype == "company" else []
        marks = fg.marks(t.etype, t.names, t.domains, [*t.keys, *boards])
        feed_ids = resultfeed.keys_of(conn, t.item_ids, t.suggestions)     # before they are deleted or redacted
        done = _apply(conn, t, now)
        orders = None
        if t.orders is not None:     # planned again here: a row may have arrived since the preview
            orders = forget_orders.plan(conn, forget_orders.Person(t.query, t.names), home)
            done.update(forget_orders.apply_rows(conn, orders))
        done["offers"] = _drop_offers(conn, t.offers, now)
        done["listed"] = fg.add(t.etype, marks, now)
        fg.add_names(t.etype, t.names, now)
        if boards:
            fg.link_marks(t.names, fg.marks("company", keys=boards), now)
        fg.renew(marks, now)
        resultfeed.drop_rows(conn, feed_ids | resultfeed.named_keys(conn, Forgotten(conn)))
        _note_log(conn, now)
        note = "forget_files:" + (fg.marks(t.etype, [t.query]) or [""])[0]
        if home is not None:     # written with the deletion, so a forget stopped before the files are done leaves it
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (note, f"{t.etype} {float(now)!r}"))
    if orders is not None:
        done.update(forget_orders.apply_files(conn, orders))
        done["order_files_unread"] = len(orders.unread)
    not_read: list[str] = []
    pairs_not_read: list[tuple[str, list[int] | None]] = []
    if home is not None:
        from .gold import pages
        gone = pages.remove_showing(home, t.wide, unreadable=not_read, pairs_not_read=pairs_not_read)
        done["gold_pages"], done["gold_pairs"], done["gold_unreadable"] = gone["pages"], gone["pairs"], gone["unreadable"]
        done["gold_pairs_unreadable"] = gone["pairs_unreadable"]     # a pairs file with lines forget could not read (exit 1)
        done["gold_busy"] = gone["busy"]       # not checked: another gold command held the gold lock (``forget`` exits 1)
        done["gold_locked_out"] = gone["locked_out"]       # 1 then, also when no page was on disk yet
        done["gold_unreadable_folders"] = gone["unreadable_folders"]
    if not empty_log(conn, now):
        done["log_busy"] = 1       # not finished: a reader held the write-ahead log (``forget`` exits 1)
    if log is not None:
        log.write({"event": "forget", "type": t.etype, "mark": (fg.marks(t.etype, [t.query]) or [None])[0], **done})
    if after is not None:     # what else shows the name (the calendar file): a stop in it keeps the note too
        after()
    if home is not None and not (orders is not None and orders.unread) and not (not_read or pairs_not_read or any(
            done.get(k) for k in ("gold_locked_out", "gold_unreadable", "gold_unreadable_folders", "gold_pairs_unreadable"))):
        conn.execute("DELETE FROM meta WHERE key=?", (note,))
    if orders is not None and orders.unread:      # named to the person, never in the log
        done["order_files_not_read"] = orders.unread
    if not_read:    # named to the person (``forget`` prints them), never in the log: a folder's name could be anything
        done["gold_folders_not_read"] = not_read
    if pairs_not_read:      # the same: (file, numbers of the lines it could not read, or None for the whole file)
        done["gold_pairs_not_read"] = pairs_not_read
    return done


def rehearse(conn: sqlite3.Connection, t: Target, now: float, home: Path, profiles: list[str], tz: ZoneInfo) -> Rehearsal:
    """What the preview can only learn by doing it: ``forget`` on a copy of the store held in memory, so that what it says
    about the feeds can't differ from what the feeds' own filter then does. Writes nothing."""
    from . import resultfeed
    before = resultfeed.handed(conn, home, profiles, now=now, tz=tz)
    copy = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.backup(copy)
        copy.row_factory = conn.row_factory
        copy.execute("PRAGMA foreign_keys=ON")
        forget(copy, t, now)
        after = resultfeed.handed(copy, home, profiles, now=now, tz=tz)
        kept = {feed: {e["id"] for e in entries} for feed, entries in after.items()}
        leaving = [(feed, e["title"]) for feed, entries in before.items() for e in entries if e["id"] not in kept[feed]]
        in_address = []
        if t.etype == "person" and t.orders is not None and not t.orders.one_word:
            named = Names(t.names)
            for r in rows(copy, "SELECT title, url, attrs FROM items WHERE source='explorer' AND kind='discovery' ORDER BY id"):
                a = uj(r["attrs"], {})
                said = {"title": r["title"], "url": r["url"], "page": a.get("page"), **(a.get("fields") or {})}
                hit = [(k, str(v)) for k, v in said.items() if v is not None and named.in_text(str(v), joined=True)]
                if hit and all("://" in v for _, v in hit):      # anything else that shows it is listed above
                    in_address.append((a.get("order"), r["title"], hit))
        return Rehearsal(leaving, after, in_address)
    finally:
        copy.close()


# Legal forms ``lift`` can name back when it lifts "<name> <form>" by "<name>" (the list holds hashes only; a form not here
# is lifted all the same, by its link, and counted as "other form").
_LIFT_FORMS = sorted(LEGAL_FORMS | AMBIGUOUS_FORMS | {"gmbh co kg", "co ltd", "co inc", "s a", "s p a", "b v", "n v"})


def lift(conn: sqlite3.Connection, etype: str, query: str, log: JsonlLog | None = None, lifted: list[str] | None = None) -> int:
    """Take a name off the forgotten list (a typing mistake). Restores nothing; the next crawl may collect it again. A
    company is matched with its legal form taken off on both sides: lifting "Quillfeather Works" also lifts a forgotten
    "Quillfeather Works Inc" or "Quillfeather Works GmbH & Co. KG", and lifting "Quillfeather Works Inc" a forgotten
    "Quillfeather Works". Returns the number of marks removed; ``lifted`` (when given) gets the forgotten names it took
    off, as the check writes them ("quillfeather works inc"), for the person to read, never logged."""
    fg = Forgotten(conn)
    query = " ".join(str(query or "").split())
    marks = fg.marks(etype, [query], [query] if etype == "company" else (),
                     [k for k in (name_key(normalise_name(query)) if normalise_name(query) else None,
                                  domain_key(company_domain(query)) if company_domain(query) else None, query) if k]
                     if etype == "company" else ())
    with _tx(conn):
        listed = {str(r["mark"]) for r in rows(conn, "SELECT mark FROM forgotten")}
        names = match_names(etype, [query])
        if etype == "company" and (stem := " ".join(match_norm(without_legal_form(query)).split())):
            names += [f"{stem} {form}" for form in _LIFT_FORMS]
        found = {}      # name mark -> (the name as the check writes it, all its text marks), for each name on the list
        for x in names:
            if (own := fg.seq_marks(etype, [x], exact=True)) and own[0] in listed:
                found[own[0]] = (" ".join(match_norm(x).split()), own)
        links, link_names, link_other = fg.linked(query) if etype == "company" else ([], [], [])
        took = sorted({name for name, _ in found.values()})
        others = len({m for m in link_names if m in listed and m not in found})
        n = fg.lift(sorted(set(marks) | set(link_other)))
        fg.lift(sorted({m for _, own in found.values() for m in own} | set(link_names) | set(fg.seq_marks(etype, [query]))
                       | set(links)))
        # an unfinished forget of a lifted name is not to be run again: that would put the name back on the list
        for mark in {*marks, *(m for name in took for m in fg.marks(etype, [name]))}:
            conn.execute("DELETE FROM meta WHERE key=?", (f"forget_files:{mark}",))
    if lifted is not None:
        lifted.extend(took + ([f"{others} other form(s) with a legal form"] if others else []))
    if (n or took or others) and log is not None:
        log.write({"event": "forget_lifted", "type": etype, "mark": (fg.marks(etype, [query]) or [None])[0], "marks": n})
    return n


def _unescaped(text: str) -> str:
    """A file's text without the marks its format puts into a name: Markdown and JSON backslashes, HTML entities, the doubled
    quotation marks of a CSV cell."""
    return html.unescape(re.sub(r"\\([^\w\s])", r"\1", text)).replace('""', '"')


def exported_mentions(home: Path, names: list[str]) -> list[Path]:
    """Files that still show one of the names, as written or in the form an address writes it (``gold.pages.slug_re``, the
    match ``forget`` marks pair lines by: quillfeather-works): exports under ``feeds/``, the YAML files in the data home
    (config, profiles, aliases), orders and recipes, the ``backups/`` Ninshubur keeps of those, the explorer's hand-off files and the files
    under ``gold/`` (a gold sample among them). They are listed, not changed."""
    from .gold.pages import slug_re
    rx, slug = _Written(names), slug_re(list(names))
    if not rx:
        return []
    home = Path(home)
    out = []
    gold = home / "gold"       # what a gold run derived from saved pages (pairs, sheets, disagreements); the pages themselves are deleted
    derived = sorted(p for p in gold.rglob("*") if "pages" not in p.relative_to(gold).parts and not p.is_symlink()) \
        if gold.is_dir() and not gold.is_symlink() else []
    written = [p for pattern in ("orders/**/*", "recipes/**/*", "explorer/out/*.jsonl", "backups/**/*") for p in sorted(home.glob(pattern))]
    for p in sorted(home.glob("*.y*ml")) + written + (sorted((home / "feeds").rglob("*")) if (home / "feeds").is_dir() else []) + derived:
        try:
            if p.is_file() and p.stat().st_size <= _EXPORT_SCAN_MAX and (
                    rx.search(text := p.read_text(encoding="utf-8", errors="ignore")) or rx.search(_unescaped(text))
                    or (slug and slug.search(text))):
                out.append(p)
        except OSError:
            continue
    return out


# --- retention sweep ---------------------------------------------------------------------------------
def sweep(conn: sqlite3.Connection, policy: Any, now: float, log: JsonlLog | None = None, home: Path | None = None,
          *, at: float | None = None, offers: set[int] | None = None) -> dict:
    """Delete what policy ``retention`` says is too old. Idempotent. Records when it ran in ``meta``. With ``home``, saved
    evaluation pages under ``<home>/gold`` older than ``gold_pages_days`` go too (row G64). ``now`` is the time ages are judged by,
    ``at`` the clock's reading where that is another (the daemon's, ``clockwatch``). ``offers``: the ids of stored self-offer
    comments a person was shown and agreed to delete (the ``sweep`` command); without it, none is deleted.

    When the gold part meets a busy gold lock the rest is still made, but the sweep is not stamped as made: what it deleted
    is kept in ``meta`` (``sweep_pending``) and added to the report of the next sweep that is (``last_sweep``), the busy
    lock is logged once per run of busy sweeps (``sweep_busy_since``), and ``sweep_if_due`` tries again after
    ``SWEEP_BUSY_RETRY_S`` (``sweep_busy_at``), not at every daemon tick. Returns what this pass deleted."""
    at = now if at is None else at
    snap_days = int(policy.get("retention", "snapshots_days", default=30))
    quar_days = int(policy.get("retention", "quarantine_days", default=90))
    gold_days = int(policy.get("retention", "gold_pages_days", default=90))
    gold, gold_not_read, gold_busy = 0, [], False
    if home is not None:      # before the database write transaction: the gold lock is never waited for while it is held
        from .gold import pages
        try:
            gold = pages.sweep(home, gold_days, now, unreadable=gold_not_read)
        except pages.Busy:    # another gold command held the lock: said in the report and the log, and not stamped as made
            gold_busy = True
    with _tx(conn):
        expired = rows(conn, "SELECT * FROM entities WHERE type='person' AND retention_until IS NOT NULL AND retention_until < ?", (now,))
        t = Target(etype="person", query="", entities=expired, names=sorted({e["name"] for e in expired}))
        done = _apply(conn, t, now) if expired else {"entities": 0, "links": 0, "texts": 0}
        snapshots = conn.execute(
            """DELETE FROM snapshots WHERE taken_at < ? AND id NOT IN
               (SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY source ORDER BY taken_at DESC, id DESC) AS n
                                FROM snapshots) WHERE n = 1)""", (now - snap_days * DAY,)).rowcount
        quarantine = conn.execute("DELETE FROM quarantine WHERE ts < ?", (now - quar_days * DAY,)).rowcount
        report = {"persons": done["entities"], "links": done["links"], "texts": done["texts"], "snapshots": snapshots,
                  "quarantine": quarantine}
        if offers and (dropped := _drop_offers(conn, [o for o in self_offers(conn) if o["id"] in offers], now)):
            report["self_offer_comments"] = dropped
        if gold:      # only when it deleted something: the report of a data folder with no gold pages is as it was
            report["gold_pages"] = gold
        # the stored report holds what was removed only: `status` and the page list every key of it as removed. A sweep
        # whose gold part met a busy lock is not stamped, so a later call (``sweep_if_due``) makes it again
        pending = _meta_counts(conn, "sweep_pending")
        total = {k: pending.get(k, 0) + report.get(k, 0) for k in {**pending, **report}}
        first_busy = gold_busy and one(conn, "SELECT 1 AS x FROM meta WHERE key='sweep_busy_since'") is None
        if gold_busy:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('sweep_pending', ?)",
                         (j({k: v for k, v in total.items() if v}),))
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('sweep_busy_at', ?)", (repr(float(at)),))
            if first_busy:
                conn.execute("INSERT INTO meta(key, value) VALUES ('sweep_busy_since', ?)", (repr(float(at)),))
        else:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_sweep_at', ?)", (repr(float(at)),))
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_sweep_age', ?)", (repr(float(now)),))
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_sweep', ?)", (j(total),))
            conn.execute("DELETE FROM meta WHERE key IN ('sweep_pending', 'sweep_busy_at', 'sweep_busy_since')")
        if any(report.values()):
            _note_log(conn, at)
        unfinished = log_pending(conn)      # also an earlier deletion's
    if unfinished:
        empty_log(conn, at)
    logged = {**report, **({"gold_unreadable_folders": len(gold_not_read)} if gold_not_read else {}),   # a count, no name
              **({"gold_busy": 1} if first_busy else {})}       # once per run of busy sweeps
    if any(logged.values()) and log is not None:
        log.write({"event": "retention_sweep", **logged})
    if gold_busy:
        report = {**report, "gold_busy": 1}
    if gold_not_read:   # named to the person (``run`` prints them), never logged or stored: a folder's name could be anything
        return {**report, "gold_folders_not_read": gold_not_read}
    return report


def _meta_counts(conn: sqlite3.Connection, key: str) -> dict[str, int]:
    row = one(conn, "SELECT value FROM meta WHERE key=?", (key,))
    try:
        got = uj(row["value"]) if row else {}
    except ValueError:
        return {}
    return {str(k): int(v) for k, v in got.items() if isinstance(v, int)} if isinstance(got, dict) else {}


def last_sweep(conn: sqlite3.Connection) -> tuple[float | None, dict]:
    at = one(conn, "SELECT value FROM meta WHERE key='last_sweep_at'")
    rep = one(conn, "SELECT value FROM meta WHERE key='last_sweep'")
    try:
        return (float(at["value"]) if at else None), (uj(rep["value"]) if rep else {})
    except ValueError:
        return None, {}


def last_sweep_age(conn: sqlite3.Connection) -> float | None:
    """The time the last sweep judged ages by."""
    row = one(conn, "SELECT value FROM meta WHERE key='last_sweep_age'")
    return float(row["value"]) if row else None


def sweep_preview(conn: sqlite3.Connection, policy: Any, now: float) -> dict:
    """What the ``sweep`` command would delete at ``now``. The sweep is made inside a transaction that is rolled back, so the
    numbers are its own and nothing changes: ``total`` database rows removed (``meta`` aside), ``self_offers`` (the comments),
    ``companies`` (records that go with them), ``persons``, ``snapshots``, ``quarantine``, ``emptied`` suggestions. Saved gold
    pages are files with their own lock and are not counted."""
    offers = self_offers(conn)
    tables = [r["name"] for r in rows(conn, "SELECT name FROM sqlite_master WHERE type='table' AND name != 'meta' "
                                            "AND name NOT LIKE 'sqlite~_%' ESCAPE '~'")]
    total = lambda: sum(int(one(conn, f"SELECT COUNT(*) AS n FROM {t}")["n"]) for t in tables)  # noqa: E731, S608 — names from the schema
    companies = lambda: {int(r["id"]): r["name"] for r in rows(conn, "SELECT id, name FROM entities WHERE type='company'")}  # noqa: E731
    emptied = lambda: int(one(conn, "SELECT COUNT(*) AS n FROM suggestions WHERE status='redacted'")["n"])  # noqa: E731
    conn.execute("BEGIN IMMEDIATE")
    try:
        before, had, red = total(), companies(), emptied()
        report = sweep(conn, policy, now, offers={o["id"] for o in offers})
        left = companies()
        return {"total": before - total(), "self_offers": offers, "companies": sorted(n for i, n in had.items() if i not in left),
                "persons": report["persons"], "snapshots": report["snapshots"], "quarantine": report["quarantine"],
                "emptied": emptied() - red}
    finally:
        conn.execute("ROLLBACK")


def sweep_if_due(conn: sqlite3.Connection, policy: Any, now: float, log: JsonlLog | None = None,
                 home: Path | None = None, *, at: float | None = None) -> dict | None:
    """Run :func:`sweep` when ``retention.sweep_every_s`` (default one hour) has passed since the last one, and, after a
    sweep that met a busy gold lock, ``SWEEP_BUSY_RETRY_S`` since that one. A write-ahead log that a deletion could not
    empty is tried again here too (``finish_log``), whether a sweep is due or not."""
    every = float(policy.get("retention", "sweep_every_s", default=3600))
    clock = now if at is None else at
    finish_log(conn, clock)
    last, _ = last_sweep(conn)
    age = last_sweep_age(conn)
    # also due when the time ages go by has moved on that far since: a short session comes to believe a new time after its first tick
    if last is not None and 0 <= clock - last < every and not (age is not None and at is not None and now - age >= every):
        return None
    busy = one(conn, "SELECT value FROM meta WHERE key='sweep_busy_at'")
    try:
        if busy is not None and 0 <= clock - float(busy["value"]) < SWEEP_BUSY_RETRY_S:
            return None
    except ValueError:
        pass
    return sweep(conn, policy, now, log, home, at=clock)
