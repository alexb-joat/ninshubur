# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""docs/guardrails.md names, for each promise, the function that enforces it and the test that fails without it. This
test reads the tables and fails if a named file, function or test does not exist, so the page can't drift from the code."""
from __future__ import annotations

import ast
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "guardrails.md"
REF = re.compile(r"`((?:ninshubur|tests)/[\w/.-]+\.py)::([\w.]+)`")
NO_CODE = "no code path"  # a promise that nothing exists (no bypass library, no eval): its test scans the package


def rows() -> list[dict]:
    """Each table row whose first cell is a row id (G1, G2, ...): id, promise, enforced-in refs, test refs."""
    out = []
    for line in DOC.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*(G\d+)\s*\|", line)
        if not m:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        assert len(cells) == 4, f"{m.group(1)}: expected 4 cells (#, promise, enforced in, test), got {len(cells)}"
        out.append({"id": cells[0], "promise": cells[1], "enforced": REF.findall(cells[2]), "enforced_text": cells[2],
                    "tests": REF.findall(cells[3])})
    return out


@lru_cache
def _tree(path: Path) -> ast.Module:
    """The page names many tests of one file: each file is parsed once."""
    return ast.parse(path.read_text(encoding="utf-8"))


def _defined(path: Path, qualname: str) -> bool:
    """Whether ``qualname`` (``name`` or ``Class.method``) is defined at the top of ``path`` (a def, class or
    assignment), or as a method of that class."""
    scope: list[ast.stmt] = _tree(path).body
    *outer, last = qualname.split(".")
    for name in outer:
        cls = next((n for n in scope if isinstance(n, ast.ClassDef) and n.name == name), None)
        if cls is None:
            return False
        scope = cls.body
    for n in scope:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == last:
            return True
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == last for t in n.targets):
            return True
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == last:
            return True
    return False


def test_the_page_has_rows_with_unique_ids_in_order():
    ids = [r["id"] for r in rows()]
    assert ids, "no rows found in docs/guardrails.md"
    assert ids == [f"G{i}" for i in range(1, len(ids) + 1)], ids


def test_every_row_names_an_enforcing_function_and_a_test():
    for r in rows():
        assert r["tests"], f"{r['id']} names no test"
        assert all(f.startswith("tests/") for f, _ in r["tests"]), f"{r['id']}: a test outside tests/"
        assert r["enforced"] or r["enforced_text"] == NO_CODE, f"{r['id']} names no enforcing function"
        assert all(f.startswith("ninshubur/") for f, _ in r["enforced"]), f"{r['id']}: enforced outside the package"


def test_every_named_function_and_test_exists():
    missing = []
    for r in rows():
        for f, name in r["enforced"] + r["tests"]:
            p = ROOT / f
            if not p.is_file():
                missing.append(f"{r['id']}: no file {f}")
            elif not _defined(p, name):
                missing.append(f"{r['id']}: {f} defines no {name}")
            elif f.startswith("tests/") and not name.split(".")[-1].startswith("test_"):
                missing.append(f"{r['id']}: {f}::{name} is not a test")
    assert not missing, "\n".join(missing)


def test_the_checker_catches_a_name_that_does_not_exist():
    assert _defined(ROOT / "ninshubur/fetch.py", "Fetcher.fetch")
    assert _defined(ROOT / "ninshubur/policy.py", "TRUE_ONLY")
    assert not _defined(ROOT / "ninshubur/fetch.py", "Fetcher.no_such_method")
    assert not _defined(ROOT / "ninshubur/fetch.py", "NoSuchClass.fetch")
