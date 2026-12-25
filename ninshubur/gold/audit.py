# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Blind check of an answer key: a person reads each record's page and writes down what it shows, without seeing the value the
source's API gave. Comparing the two measures how often the automatic answer key (the API record) disagrees with the page.

The sample. A JSONL file, one record per line, frozen when it was drawn from the API::

    {"v": 1, "source": "arxiv", "id": "2412.01234", "url": "https://arxiv.org/abs/2412.01234",
     "frozen_at": "2026-12-07T13:50:00Z", "api": {"primary_category": "cs.CL", ...}}

``api`` holds only the fields the sheet asks about, never person fields. The sources and their fields are in ``fields.py``.

The sheet. ``render_sheet`` writes one self-contained HTML page (no network, no external file): one record card at a time,
a link to the page, a blank box per field and a "not on the page" tick. The page holds the record ids, links and field
names, never an API value (a test checks that). Answers are saved in the browser as they are typed and leave it only as a
CSV the person exports. Records come grouped by source, in the order the sources are declared, so one site's page layout
is learnt once and used for every record of that site; within a source the order comes from SHA-256 of the seed and the
record key, so the same seed gives the same sheet anywhere.

The score. ``read_answers`` reads the exported CSV; ``score`` compares each answer with the frozen API value after
``normalise`` (case, spacing, punctuation at the ends, date forms, thousands separators in a number, the order of a list typed
in one box), per source and field: agreement with a Wilson 95% interval, the number marked "not on the page", and every
disagreement listed for a look. A number is compared as written ("1.5" is not "15", "03000000" is not "3000000", "n/a" is not
empty), a date is compared whole, and a list value in the sample (a JSON list) is compared item by item in the API's order.
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..stats import wilson

SAMPLE_VERSION = 1
FLAGS = ("", "not_shown")           # what a person can say besides a value: nothing, or "the page doesn't show it"
CSV_HEADER = ("sheet", "n", "source", "id", "field", "value", "flag", "at")
KINDS = ("text", "date", "number", "choice", "list")


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    hint: str = ""
    kind: str = "text"
    choices: tuple[str, ...] = ()

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"field {self.name!r}: kind {self.kind!r} is not one of {', '.join(KINDS)}")


@dataclass(frozen=True)
class Record:
    source: str
    id: str
    url: str
    frozen_at: str
    api: dict = field(default_factory=dict, compare=False, hash=False)   # field -> text, or a tuple of texts for a list value

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"


# ---------------------------------------------------------------------------------------------------------------- sample

def api_value(v: object) -> str | tuple[str, ...]:
    """One API value as the sample keeps it: text, or for a JSON list the items as text, in the order the API gave them
    (never the list's own ``str()``, which could not agree with anything a person types)."""
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return tuple("" if x is None else str(x) for x in v)
    return str(v)


def is_present(v: str | tuple[str, ...] | list[str]) -> bool:
    return any(x.strip() for x in v) if isinstance(v, (list, tuple)) else bool(v.strip())


def show(v: str | tuple[str, ...] | list[str]) -> str:
    return " | ".join(v) if isinstance(v, (list, tuple)) else v


def is_sample(path: Path) -> bool:
    """Whether the file reads as a gold sample: its first line that is not blank is a JSON object of this sample version
    with the keys every sample line has. Never raises; a file that can't be read is not a sample."""
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.strip():
                    d = json.loads(line)
                    return (isinstance(d, dict) and d.get("v") == SAMPLE_VERSION
                            and all(k in d for k in ("source", "id", "url", "frozen_at", "api")))
    except (OSError, ValueError):
        return False
    return False


def read_sample(path: Path) -> list[Record]:
    out: list[Record] = []
    seen: set[str] = set()
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{i}: not JSON ({e.msg}); each line is one record") from None
        if d.get("v") != SAMPLE_VERSION:
            raise ValueError(f"{path}:{i}: sample version {d.get('v')!r}, this reader knows {SAMPLE_VERSION}")
        for k in ("source", "id", "url", "frozen_at", "api"):
            if k not in d:
                raise ValueError(f"{path}:{i}: missing {k!r}")
        if not str(d["url"]).startswith("https://"):
            raise ValueError(f"{path}:{i}: url must be https, got {str(d['url'])[:80]!r}")
        r = Record(str(d["source"]), str(d["id"]), str(d["url"]), str(d["frozen_at"]),
                   {str(k): api_value(v) for k, v in dict(d["api"]).items()})
        if r.key in seen:
            raise ValueError(f"{path}:{i}: {r.key} appears twice")
        seen.add(r.key)
        out.append(r)
    return out


def write_sample(path: Path, records: list[Record]) -> None:
    lines = [json.dumps({"v": SAMPLE_VERSION, "source": r.source, "id": r.id, "url": r.url, "frozen_at": r.frozen_at,
                         "api": r.api}, ensure_ascii=False, sort_keys=True) for r in records]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _seeded(records: list[Record], seed: int) -> list[Record]:
    return sorted(records, key=lambda r: hashlib.sha256(f"{seed}:{r.key}".encode()).hexdigest())


def ordered(records: list[Record], seed: int, sources: tuple[str, ...] = ()) -> list[Record]:
    """Grouped by source (``sources`` first, in that order, then any other by name), seeded order within a source."""
    rank = {s: i for i, s in enumerate(sources)}
    return sorted(_seeded(records, seed), key=lambda r: (rank.get(r.source, len(rank)), r.source))


def sheet_id(records: list[Record], seed: int) -> str:
    """Names the sample and the seed, not the layout: a sheet re-made in another order keeps the answers saved under it."""
    h = hashlib.sha256(f"{seed}\n".encode())
    for r in _seeded(records, seed):
        h.update(f"{r.key}\n".encode())
    return h.hexdigest()[:12]


# ----------------------------------------------------------------------------------------------------------------- sheet

def _sheet_data(records: list[Record], fields: dict[str, tuple[Field, ...]], seed: int, names: dict[str, str]) -> dict:
    missing = sorted({r.source for r in records} - set(fields))
    if missing:
        raise ValueError(f"no fields declared for source(s) {', '.join(missing)}; add them to gold/fields.py")
    rows = [{"n": i, "source": r.source, "id": r.id, "url": r.url} for i, r in enumerate(ordered(records, seed, tuple(fields)), 1)]
    used = {r["source"] for r in rows}
    return {
        "sheet": sheet_id(records, seed), "seed": seed,
        "rows": rows,
        "sources": {s: {"name": names.get(s, s),
                        "fields": [{"name": f.name, "label": f.label, "hint": f.hint, "kind": f.kind,
                                    "choices": list(f.choices)} for f in fields[s]]} for s in sorted(used)},
    }


def render_sheet(records: list[Record], fields: dict[str, tuple[Field, ...]], *, seed: int,
                 names: dict[str, str] | None = None) -> str:
    """The sheet page. It carries ids, links and field names only: no value from ``Record.api`` is ever written into it."""
    data = _sheet_data(records, fields, seed, names or {})
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return (_PAGE.replace("{{TITLE}}", html.escape(f"Blind check · {len(data['rows'])} records · sheet {data['sheet']}"))
            .replace("{{DATA}}", blob))


# ---------------------------------------------------------------------------------------------------------------- answers

@dataclass(frozen=True)
class Answer:
    value: str
    flag: str


def read_answers(path: Path, sheet: str) -> dict[tuple[str, str, str], Answer]:
    """``(source, id, field) -> Answer`` from an exported sheet CSV. Rows from another sheet are refused, not mixed in."""
    out: dict[tuple[str, str, str], Answer] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        rd = csv.DictReader(fh)
        if tuple(rd.fieldnames or ()) != CSV_HEADER:
            raise ValueError(f"{path}: header {rd.fieldnames} is not {list(CSV_HEADER)}; export it again from the sheet page")
        for i, row in enumerate(rd, 2):
            if row["sheet"] != sheet:
                raise ValueError(f"{path}:{i}: row from sheet {row['sheet']!r}, expected {sheet!r}")
            if row["flag"] not in FLAGS:
                raise ValueError(f"{path}:{i}: flag {row['flag']!r} is not one of {FLAGS}")
            out[(row["source"], row["id"], row["field"])] = Answer(row["value"], row["flag"])
    return out


# -------------------------------------------------------------------------------------------------------------- normalise

_EDGE = re.compile(r"^[\s\"'“”‘’«».,;:()\[\]]+|[\s\"'“”‘’«».,;:()\[\]]+$")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


_OFFSET_H = r"[+-](?:0\d|1[0-4])"     # the hours of a UTC offset: -12 to +14 are in use


def _date(s: str) -> str:
    s = s.strip()
    # 2024-12-03, 2024-12, or a whole timestamp (2024-12-03T10:00:00Z: the sheet asks for the date, an API gives the moment).
    # The whole value must be that: "2024-12-03 and 2025-01-01" or "2024-12-03 (revised)" is not the date 2024-12-03.
    # A whole date may be followed directly by Z or an offset with minutes (2024-12-03+01:00), as an API writes it without a time.
    # Only a real offset counts: hours 00 to 14, minutes 00 to 59 ("2024-12-03-2025" is not the date 2024-12-03).
    m = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2})(?:(?:[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|" + _OFFSET_H + r"(?::?[0-5]\d)?)?)"
                     r"|Z|" + _OFFSET_H + r":?[0-5]\d)?)?", s)
    if m:
        return "-".join(x for x in m.groups() if x)
    m = re.match(r"^(?:[A-Za-z]{3,9},?\s+)?(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})$", s)   # (Tue,) 3 Dec(ember) 2024
    if m and m.group(2)[:3].lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(2)[:3].lower()]:02d}-{int(m.group(1)):02d}"
    m = re.match(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$", s)        # December 3, 2024
    if m and m.group(1)[:3].lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(1)[:3].lower()]:02d}-{int(m.group(2)):02d}"
    m = re.match(r"^([A-Za-z]{3,9})\.?\s+(\d{4})$", s)                       # December 2024
    if m and m.group(1)[:3].lower() in _MONTHS:
        return f"{m.group(2)}-{_MONTHS[m.group(1)[:3].lower()]:02d}"
    m = re.match(r"^(\d{1,2})[./](\d{1,2})[./](\d{4})$", s)                  # 03.12.2024 or 03/12/2024: day first (EU pages)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return _text(s)


def _text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    s = re.sub(r"\s+", " ", s)
    return _EDGE.sub("", s)


_ITEM_SPLIT = re.compile(r"[|;\n]|\s+and\s+|\s+&\s+")          # between the items of a list typed in one box
_LIST_SPLIT = re.compile(r"[|;/\n]|\s+and\s+|\s+&\s+")          # the same, and "/" for a field that is a list of places
# A number as written, with thousands separators the sources use (a comma or a space between groups of three digits) taken
# out: "1,250" and "1 250" are 1250. A decimal point stays ("1.5" is not "15"), so do the leading zeros of a code
# ("03000000" is not "3000000"), and so does any word ("n/a" is not nothing).
_THOUSANDS = re.compile(r"[+-]?\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?")


def _number(s: str) -> str:
    t = unicodedata.normalize("NFKC", s).strip()
    return re.sub(r"[ ,]", "", t) if _THOUSANDS.fullmatch(t) else t


def _list_items(s: str) -> list[str]:
    return [x for x in (_text(p) for p in _LIST_SPLIT.split(s)) if x]


def normalise(kind: str, s: str) -> str:
    if kind == "date":
        return _date(s)
    if kind == "list":   # several places typed in one box: order and separator don't matter ("A | B" == "B; A")
        return "|".join(sorted(set(_list_items(s))))
    if kind == "number":
        return _number(s)
    return _text(s)


def agrees(kind: str, page: str, api: str | tuple[str, ...] | list[str]) -> bool:
    """Whether what the page shows is the API value. A text value is compared after ``normalise``. A list value (the API gave
    a JSON list) is compared item by item, in the order the API gave it: the page's answer, split into items, must be the
    same items in the same order. A piece of the answer that is one of the API's items as a whole stays one item even when it
    holds a separator ("Bosnia and Herzegovina", "Research & Development"); the plain split is tried as well, so no answer
    that agreed by splitting stops agreeing."""
    if not isinstance(api, (list, tuple)):
        return normalise(kind, page) == normalise(kind, api)
    if kind == "list":
        return _list_items(page) == [y for i in api for y in _list_items(i)]
    want = [x for x in (normalise(kind, i) for i in api) if x]
    got = [x for x in (normalise(kind, p) for p in _ITEM_SPLIT.split(page)) if x]      # one box, several items typed in it
    return got == want or _items_keeping_whole(kind, page, set(want)) == want


def _items_keeping_whole(kind: str, page: str, whole: set[str]) -> list[str]:
    """The page's items: split at ``|``, ``;`` and line ends, then each piece that is not one of the API's items as it stands is
    split at "and" and "&" too."""
    out: list[str] = []
    for piece in re.split(r"[|;\n]", page):
        if (n := normalise(kind, piece)) in whole:
            out.append(n)
        else:
            out += [x for x in (normalise(kind, p) for p in re.split(r"\s+and\s+|\s+&\s+", piece)) if x]
    return out


# ----------------------------------------------------------------------------------------------------------------- score

def score(records: list[Record], fields: dict[str, tuple[Field, ...]], answers: dict[tuple[str, str, str], Answer]) -> dict:
    """Per source and field: records answered, how many agree with the API after ``normalise`` (Wilson 95%), how many were
    marked "not on the page", and the disagreements. "Not on the page" is an answer too: it agrees when the API has no
    value and disagrees when it has one. A record with no answer for a field is left out of that field's n."""
    out: dict = {"fields": [], "disagreements": [], "answered_records": 0}
    answered: set[str] = set()
    for src in sorted({r.source for r in records}):
        for f in fields[src]:
            n = k = not_shown = api_empty = 0
            for r in (x for x in records if x.source == src):
                a = answers.get((src, r.id, f.name))
                if a is None:
                    continue
                answered.add(r.key)
                api = r.api.get(f.name, "")
                if a.flag == "not_shown":
                    not_shown += 1
                    page = ""
                elif a.value.strip():
                    page = a.value
                else:
                    continue
                n += 1
                if not is_present(api):
                    api_empty += 1
                if agrees(f.kind, page, api):
                    k += 1
                else:
                    out["disagreements"].append({"source": src, "id": r.id, "url": r.url, "field": f.name,
                                                 "page": page if page else "(not on the page)",
                                                 "api": show(api) if is_present(api) else "(none)"})
            row = {"source": src, "field": f.name, "n": n, "agree": k, "not_shown": not_shown, "api_empty": api_empty}
            if n:
                lo, hi = wilson(k, n)
                row.update(agreement=k / n, ci=[lo, hi])
            out["fields"].append(row)
    out["answered_records"] = len(answered)
    known = {(r.source, r.id) for r in records}
    out["unknown_ids"] = sorted({f"{src}:{i}" for (src, i, _), a in answers.items()
                                 if (src, i) not in known and (a.flag == "not_shown" or a.value.strip())})
    return out


def format_score(s: dict) -> str:
    lines = [f"{s['answered_records']} records answered", "",
             f"{'source':<16} {'field':<22} {'n':>4} {'agree':>6} {'95% interval':>15} {'not shown':>10}"]
    for r in s["fields"]:
        ci = f"{r['ci'][0]:.0%}–{r['ci'][1]:.0%}" if r["n"] else "—"
        ag = f"{r['agreement']:.0%}" if r["n"] else "—"
        lines.append(f"{r['source']:<16} {r['field']:<22} {r['n']:>4} {ag:>6} {ci:>15} {r['not_shown']:>10}")
    if ids := s["unknown_ids"]:
        lines += ["", (f"{len(ids)} ids in the answers are not in the sample, so their answers are not counted: " if len(ids) > 1 else
                       "1 id in the answers is not in the sample, so its answers are not counted: ") + ", ".join(ids[:10]) + (" ..." if ids[10:] else ""),
                  "a spreadsheet can change an id (2412.01230 to 2412.0123); export the answers from the sheet page again"]
    if s["disagreements"]:
        lines += ["", f"{len(s['disagreements'])} disagreements (page vs API):"]
        for d in s["disagreements"]:
            lines.append(f"  {d['source']}:{d['id']} {d['field']}: page {d['page']!r} vs API {d['api']!r}")
    return "\n".join(lines)


_PAGE = (Path(__file__).with_name("audit_page.html")).read_text(encoding="utf-8")
