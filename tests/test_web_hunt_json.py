# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Bug hunt on the page: what ``json_bytes`` writes must be JSON a browser parses, whatever number is in it."""

from __future__ import annotations

import json

import pytest

from ninshubur import web


def test_hunt_an_answer_is_always_strict_json_even_for_non_finite_numbers():
    out = web.json_bytes({"a": float("nan"), "b": float("inf"), "c": [float("-inf")]})
    json.loads(out, parse_constant=lambda c: pytest.fail(f"{c} is not JSON"))


def test_hunt_a_lone_surrogate_in_crawled_text_does_not_fail_the_whole_answer():
    out = web.json_bytes({"title": "a\ud800b", "ok": 1})
    got = json.loads(out)
    assert got["ok"] == 1
    assert got["title"].startswith("a") and got["title"].endswith("b")
