# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A regular expression compiled when it is first used, not when its module is loaded.

The explorer parses each page in a process of its own (``explorer/sandbox.py``), so whatever the parser's modules do on
loading is paid again for every page. Compiling their patterns was most of it: about 170 of 220 ms of processor time, for
patterns of which a page without a day or an amount uses none.

``tests/test_lazyre.py`` compiles every one of them, so a pattern that is no pattern fails there and not on a page."""
from __future__ import annotations

import re

_METHODS = ("search", "match", "fullmatch", "finditer", "findall", "sub", "subn", "split", "pattern", "flags", "groups", "groupindex")


class Lazy:
    """Stands for ``re.compile(pattern, flags)``: the same methods, there from the first one asked for. Not for ``re.search(p, ...)``
    and the like, which take a compiled pattern only."""

    def __init__(self, pattern: str, flags: int = 0):
        self._made_of = (pattern, flags)

    def __getattr__(self, name: str):  # asked only for what is not set yet
        if name not in _METHODS:
            raise AttributeError(name)
        made = re.compile(*self._made_of)
        for m in _METHODS:  # set on the instance: every later use goes straight to the compiled pattern
            setattr(self, m, getattr(made, m))
        return getattr(made, name)


def lazy(pattern: str, flags: int = 0) -> Lazy:
    return Lazy(pattern, flags)
