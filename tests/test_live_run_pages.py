# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The dated live-run pages under docs/: each is a run report as `ninshubur export run-report` wrote it, linked from the
README, holding counts only (no link, address or host), with a note that says where it came from and that it is unedited."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
PAGES = sorted((ROOT / "docs").glob("live-run-*.md"))
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_there_is_a_live_run_page_and_each_one_is_linked_from_the_readme():
    assert PAGES, "no docs/live-run-YYYY-MM-DD.md"
    for page in PAGES:
        assert re.fullmatch(r"live-run-\d{4}-\d{2}-\d{2}\.md", page.name), page.name
        assert f"](docs/{page.name})" in README, page.name


def test_each_page_is_the_command_output_with_one_note_on_top():
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        date = page.name.removeprefix("live-run-").removesuffix(".md")
        lines = text.splitlines()
        assert lines[0] == f"# Ninshubur run report, {date}", page.name
        notes = [x for x in lines if x.startswith("> ")]
        assert len(notes) == 1 and "unedited" in notes[0] and f"-o docs/{page.name}" in notes[0], page.name
        assert "The database was opened read-only" in text and "Rebuild this page with `ninshubur export run-report`" in text
        assert f"Generated {date} " in text, page.name


def test_each_page_holds_no_link_address_host_or_private_path():
    host = re.compile(r"\b[a-z0-9-]+\.(?:com|io|org|net|dev|ai|co|app)\b", re.IGNORECASE)
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"https?://|@|www\.", text, re.IGNORECASE), page.name
        assert not host.search(text), page.name
        assert "/home/" not in text and "/Users/" not in text and "~/" not in text, page.name
