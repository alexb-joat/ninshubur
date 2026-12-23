# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Edge inputs to the explorer: odd encodings, corrupted files, extreme command-line numbers."""
from __future__ import annotations

import json
import random

import pytest

from ninshubur.__main__ import main
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.explorer import handoff, traps
from ninshubur.policy import check_url
from tests.conftest import NOW, write_config

BAD = "\ud800"  # a lone surrogate: valid in a JSON escape, not encodable as UTF-8


def line(**kw) -> bytes:
    r = {"v": 1, "id": "a", "type": "event", "name": "PyDay", "url": "https://one.example/e", "start": "2027-05-01", "end": "",
         "place": "", "org": "", "site": "one.example", "page": "https://one.example/p", "stage": "trial", "taint": [], "found_at": NOW}
    r.update(kw)
    return json.dumps(r).encode()


@pytest.fixture
def cli(home, capsys):
    write_config(home)

    def run(*argv):
        code = main(["--home", str(home), *argv])
        out = capsys.readouterr()
        return code, out.out + out.err
    return run


def test_a_canonical_url_is_already_canonical():
    rnd = random.Random(23)
    parts = ["a", "A", "1", "/", "//", ";sid=", ";jsessionid=", "?", "&", "=", "%", "%2F", "+", " ", "é", "#"]
    for _ in range(4000):
        url = "https://ex.org/" + "".join(rnd.choice(parts) for _ in range(rnd.randint(0, 12)))
        if check_url(url) is None:
            once = traps.canonical(url)
            assert traps.canonical(once) == once, url


def test_the_readers_line_check_answers_any_value():
    values = [None, True, False, 0, -1, 10 ** 400, 1.5, float("nan"), float("inf"), "", " ", "x" * 5000, BAD, [], [1], [[]], {}, {"a": 1}]
    for key in ("v", "id", "type", "name", "url", "start", "end", "place", "org", "site", "page", "stage", "taint", "found_at"):
        for value in values:
            got, why = handoff.check_line(line(**{key: value}))
            assert (got is None) == bool(why), (key, value)
