# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the documents promise: every commented source in config.example.yaml loads once uncommented and filled in, and
``explore reach`` counts no request while everything is stopped. Names and addresses are invented."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.explorer.reach.run import reach
from tests.test_explorer_reach import ctx
from tests.test_explorer_reach_search import PROFILES, routes
from tests.test_first_hour import cli  # noqa: F401 - fixture

EXAMPLE = (Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(encoding="utf-8")
BLOCK = re.compile(r"^  # ([a-z0-9-]+):\n(?:  #   .*\n)+", re.M)
NAMES = [m[1] for m in BLOCK.finditer(EXAMPLE)]


def _filled(block: str) -> str:
    """The block without its comment marks, each ``<...>`` filled in as a person would."""
    text = re.sub(r"^  # ", "  ", block, flags=re.M)
    text = re.sub(r"https://<the [^>]*>/|<https address [^>]*>", "https://acme.example/", text)
    text = text.replace("<today, YYYY-MM-DD>", "2026-12-14")
    return re.sub(r"<[^>\n]*>", "careers", text)


@pytest.mark.parametrize("name", NAMES)
def test_an_uncommented_example_source_loads(cli, home, name):  # noqa: F811
    text = BLOCK.sub(lambda m: _filled(m[0]) if m[1] == name else m[0], EXAMPLE)
    (home / "config.yaml").write_text(text, encoding="utf-8")
    code, out = cli("check")
    assert code == 0 and name in out, out


def test_the_example_sources_are_all_found():
    assert len(NAMES) == EXAMPLE.count("\n  #   adapter: ")


def test_reach_while_stopped_counts_no_request_and_says_the_stop_once(home, capsys):
    connect(home).close()
    assert main(["stop", "trial"]) == 0
    seen: list = []
    for only in ("hn", None):
        report = reach(ctx(home, routes=routes(), profiles=PROFILES, seen=seen), only=only)
        assert not seen and report.requests == 0
        assert len([n for n in report.notes if "stopped" in n]) == 1 and "fetch.jsonl" not in " ".join(report.notes), report.notes
