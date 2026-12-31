# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The parser's patterns are compiled when first used, and each of them is a pattern."""
from __future__ import annotations

import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ninshubur import lazyre

MODULES = ("explorer.extract", "explorer.shown", "explorer.values", "explorer.days", "explorer.parts", "explorer.people", "money")


def _patterns(module: str) -> list[lazyre.Lazy]:
    found, todo = [], list(vars(importlib.import_module(f"ninshubur.{module}")).values())
    while todo:
        x = todo.pop()
        if isinstance(x, lazyre.Lazy):
            found.append(x)
        elif isinstance(x, (list, tuple, set, frozenset)):
            todo += x
        elif isinstance(x, dict):
            todo += [*x.keys(), *x.values()]
    return found


@pytest.mark.parametrize("module", MODULES)
def test_every_pattern_compiles(module):
    found = _patterns(module)
    assert found
    for p in found:
        assert isinstance(p.pattern, str)
        p.search("some text 12")


def test_it_answers_as_the_compiled_pattern_does():
    lazy, made = lazyre.lazy(r"(\d+)-(?P<b>\w)", re.I), re.compile(r"(\d+)-(?P<b>\w)", re.I)
    text = "1-a, 22-B; 3"
    assert lazy.findall(text) == made.findall(text) and lazy.sub("x", text) == made.sub("x", text)
    assert lazy.search(text)["b"] == "a" and lazy.match("no") is None and lazy.fullmatch("1-a") and lazy.split(text) == made.split(text)
    assert lazy.pattern == made.pattern and lazy.flags == made.flags and dict(lazy.groupindex) == dict(made.groupindex)
    with pytest.raises(AttributeError):
        lazy.serach("x")


def test_loading_the_parser_compiles_none_of_its_own_patterns():
    """What the parser's process does before it reads its page. Counted, not timed."""
    code = ("import re, sys; sys.path.insert(0, sys.argv[1]); real = re.compile; seen = []\n"
            "def count(p, flags=0):\n"
            "    f = sys._getframe(1).f_code.co_filename\n"
            "    seen.append(f) if 'explorer' in f or 'money' in f else None\n"
            "    return real(p, flags)\n"
            "re.compile = count\n"
            "import ninshubur.explorer.extract\n"
            "print(len(seen))")
    out = subprocess.run([sys.executable, "-B", "-c", code, str(Path(lazyre.__file__).parents[1])], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "0", out.stdout + out.stderr
