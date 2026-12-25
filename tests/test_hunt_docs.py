# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the documents promise: every commented source in config.example.yaml loads once uncommented and filled in.
from __future__ import annotations

import re
from pathlib import Path

import pytest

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
