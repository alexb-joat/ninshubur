# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The command that a failed source's sentence and the docs name has to be one that ``run`` accepts."""
import re
from pathlib import Path

from ninshubur.__main__ import build_parser
from ninshubur.schedule import FAILED, failed_text

ROOT = Path(__file__).resolve().parents[1]


def test_the_command_a_failed_source_names_runs():
    text = failed_text("hn-jobs", {FAILED: {"error": "ValueError", "where": "plan", "setting": None}})
    command = re.search(r"`ninshubur ([^`]+)`", text).group(1)
    args = build_parser().parse_args(command.split())
    assert args.source == "hn-jobs"


def test_the_docs_name_no_option_that_run_lacks():
    pages = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    wrong = [f"{p.name}: {m}" for p in pages for m in re.findall(r"`(?:ninshubur )?run --only[^`]*`", p.read_text(encoding="utf-8"))]
    assert wrong == []
