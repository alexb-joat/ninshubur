# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""scripts/release_grade.py: the version number has to fit what the changelog says changed (RELEASING.md)."""

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import release_grade as rg  # noqa: E402


def sections() -> dict:
    return rg.parse_changelog((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))


def test_unreleased_uses_only_standard_headings():
    unreleased = sections().get("Unreleased")
    if unreleased is not None:
        assert (unreleased.unknown, unreleased.loose) == ([], 0)


def test_0_3_1_needed_a_minor():
    """0.3.1 shipped as a patch with Added and Changed entries: the case this check exists for."""
    _, want, _ = rg.judge(sections()["0.3.1"], (0, 3, 0), (0, 3, 1), [], need_grade_line=False)
    assert want == "minor"


def test_before_1_0_a_breaking_change_bumps_the_middle_number():
    s = rg.parse_changelog("## 0.4.0 - 2026-12-04\n\nMinor: renames a flag.\n\n### Breaking\n\n- `--x` is `--y`\n")["0.4.0"]
    assert rg.judge(s, (0, 3, 1), (0, 4, 0), [])[0] == []


def test_the_release_build_runs_the_grade_check_with_the_tags_it_needs():
    build = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))["jobs"]["build"]
    assert any('release_grade.py --tag "$GITHUB_REF_NAME"' in s.get("run", "") for s in build["steps"])
    checkout = next(s for s in build["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
