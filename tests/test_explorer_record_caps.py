# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The explorer's record caps hold on both sides of the hand-off: a record at every cap the explorer allows reaches
main Ninshubur, and one character more is refused by the sandbox's output check and by main's ``check_line`` alike.
If the two sides drift apart, these fail before the explorer hands off lines main refuses."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ninshubur.explorer import caps, handoff, sandbox
from ninshubur.explorer import extract as extract_mod
from ninshubur.explorer.extract import extract
from ninshubur.explorer.handoff import Writer, check_line, out_dir
from ninshubur.explorer.sandbox import SandboxError, check_output, read_page
from ninshubur.logs import JsonlLog

# Today's numbers, written out: changing a cap is a deliberate change that shows here in the diff.
PINNED = {"name": 200, "url": 2048, "start": 40, "end": 40, "place": 160, "org": 160, "published": 40, "status": 12}
SITE = "one.example"
PAGE = f"https://{SITE}/"


def at_len(field: str, n: int) -> str:
    """A value of exactly ``n`` characters that is otherwise valid for ``field`` (a URL must still be a URL)."""
    return PAGE + "a" * (n - len(PAGE)) if field == "url" else "x" * n


def sandbox_answer(**fields) -> bytes:
    o = extract(b"<html><body><a href='/a'>a</a></body></html>", PAGE, "text/html")
    o["records"] = [{"type": "event", "name": "E", "url": "", "start": "", "end": "", "place": "", "org": "", **fields}]
    return json.dumps(o).encode()


def handoff_line(**fields) -> bytes:
    r = {"v": 1, "id": "x" * 24, "type": "event", "name": "E", "url": "", "start": "", "end": "", "place": "", "org": "",
         "site": SITE, "page": PAGE, "stage": "trial", "taint": [], "found_at": 1_800_000_000, **fields}
    return json.dumps(r).encode()


def test_record_caps_one_table_with_todays_numbers_feeds_all_three_sides():
    assert caps.RECORD_CAPS == PINNED
    assert sandbox.RECORD_CAPS is caps.RECORD_CAPS and extract_mod.RECORD_CAPS is caps.RECORD_CAPS
    assert {k: handoff.CAPS[k] for k in PINNED} == PINNED  # the hand-off can't sit below the explorer
    assert {k: v for k, v in handoff.CAPS.items() if k not in PINNED} == {"id": 24, "site": 253, "page": 2048}


@pytest.mark.parametrize("field", sorted(PINNED))
def test_record_caps_a_field_at_its_cap_passes_both_checks(field):
    v = at_len(field, PINNED[field])
    assert check_output(sandbox_answer(**{field: v}), 2_000_000)["records"][0][field] == v
    assert check_line(handoff_line(**{field: v})) == (json.loads(handoff_line(**{field: v})), "")


@pytest.mark.parametrize("field", sorted(PINNED))
def test_record_caps_one_character_over_is_refused_by_both_checks(field):
    v = at_len(field, PINNED[field] + 1)
    with pytest.raises(SandboxError) as e:
        check_output(sandbox_answer(**{field: v}), 2_000_000)
    assert e.value.code == "parser_output_invalid" and f"record {field}" in e.value.detail
    assert check_line(handoff_line(**{field: v})) == (None, "bad_field")


def test_record_caps_the_longest_record_the_explorer_makes_reaches_main_whole(tmp_path):
    """The explorer's own path, end to end: overlong JSON-LD fields are clipped to the caps inside the parser, pass
    the parent's check and clean step, are written by the Writer and pass main's check, every field at its cap."""
    url = at_len("url", PINNED["url"])
    event = {"@context": "https://schema.org", "@type": "Event", "url": url, "name": "N" * 500,
             "startDate": "S" * 100, "endDate": "E" * 100, "location": {"name": "P" * 500},
             "organizer": {"@type": "Organization", "name": "O" * 500}}
    body = f"<html><head><script type='application/ld+json'>{json.dumps(event)}</script></head></html>".encode()
    page = read_page(check_output(json.dumps(extract(body, PAGE, "text/html")).encode(), 2_000_000))
    (rec,) = page.records
    assert {k: len(rec[k]) for k in PINNED if k not in caps.OPTIONAL_KEYS} == {k: v for k, v in PINNED.items() if k not in caps.OPTIONAL_KEYS}
    assert "published" not in rec  # an overlong text is no date (tests/test_explorer_published.py)

    writer = Writer(tmp_path, JsonlLog(tmp_path / "explorer.jsonl"), now=lambda: 1_800_000_000)
    writer.write([{**rec, "site": SITE, "page": PAGE, "stage": "trial", "taint": []}])
    assert (writer.written, writer.refused) == (1, 0)
    (line,) = next(out_dir(tmp_path).iterdir()).read_bytes().splitlines()
    r, why = check_line(line)
    assert why == "" and {k: len(r[k]) for k in PINNED if k not in caps.OPTIONAL_KEYS} == {k: v for k, v in PINNED.items() if k not in caps.OPTIONAL_KEYS}


# -- the caps table is safe to load inside the sandbox ------------------------------------------------------------------
REPO = Path(__file__).parents[1]
SANDBOX_OWN = {"ninshubur.parse.htmltree", "ninshubur.explorer.caps", "ninshubur.explorer.shown", "ninshubur.explorer.days",
               "ninshubur.explorer.parts", "ninshubur.explorer.people", "ninshubur.explorer.values", "ninshubur.lazyre", "ninshubur.money", "ninshubur.redact"}


def foreign_imports(source: str, package: str = "ninshubur.explorer") -> list[str]:
    """The modules ``source`` imports that are neither the standard library nor allowed inside the sandbox."""
    parts, out = package.split("."), []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = parts[: len(parts) - node.level + 1] if node.level else []
            names = [".".join([*base, node.module] if node.module else base)]
        else:
            continue
        out += [n for n in names if n.split(".")[0] not in sys.stdlib_module_names and n not in SANDBOX_OWN]
    return out


def test_record_caps_extract_imports_only_the_stdlib_the_html_parser_the_caps_table_and_the_labels():
    # all run inside the sandbox
    for name in ("explorer.extract", "explorer.shown", "explorer.days", "explorer.parts", "explorer.people", "explorer.values", "money", "redact"):
        source = (REPO / f"ninshubur/{name.replace('.', '/')}.py").read_text(encoding="utf-8")
        assert foreign_imports(source, f"ninshubur.{name}".rpartition(".")[0]) == [], name
    assert foreign_imports("from .handoff import CAPS\n") == ["ninshubur.explorer.handoff"]  # what the check is for
    assert foreign_imports("from .. import schemas\nimport yaml\n") == ["ninshubur", "yaml"]
    caps_tree = ast.parse((REPO / "ninshubur/explorer/caps.py").read_text())
    assert not [n for n in ast.walk(caps_tree) if isinstance(n, (ast.Import, ast.ImportFrom))]


def test_record_caps_a_fresh_interpreter_loads_nothing_else_of_ninshubur_for_extract():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import ninshubur.explorer.extract; "
            "print(' '.join(sorted(m for m in sys.modules if m.startswith('ninshubur') or m in ('yaml', 'sqlite3'))))")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(REPO)], capture_output=True, text=True, check=True, timeout=60).stdout
    assert out.split() == ["ninshubur", "ninshubur.explorer", "ninshubur.explorer.caps", "ninshubur.explorer.days",
                           "ninshubur.explorer.extract", "ninshubur.explorer.parts", "ninshubur.explorer.people", "ninshubur.explorer.shown",
                           "ninshubur.explorer.values",
                           "ninshubur.lazyre", "ninshubur.money", "ninshubur.parse", "ninshubur.parse.htmltree", "ninshubur.redact"]
