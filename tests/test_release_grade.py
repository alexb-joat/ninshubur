# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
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


def test_before_1_0_added_and_changed_ship_as_a_patch():
    """0.3.1 shipped as a patch with Added and Changed entries; since 14 Dec 2026 that is the rule before 1.0."""
    _, want, _ = rg.judge(sections()["0.3.1"], (0, 3, 0), (0, 3, 1), [], need_grade_line=False)
    assert want == "patch"


def test_before_1_0_the_middle_number_needs_a_named_milestone():
    def judge(first: str, heading: str) -> list[str]:
        s = rg.parse_changelog(f"## 0.4.0 - 2026-12-14\n\n{first}\n\n### {heading}\n\n- x\n")["0.4.0"]
        return rg.judge(s, (0, 3, 1), (0, 4, 0), [])[0]

    assert any("name the milestone" in p for p in judge("Minor: adds x.", "Added"))
    assert judge("Minor (milestone: Recipes): adds x.", "Added") == []
    assert any("Breaking entry before 1.0" in p for p in judge("Minor: renames a flag.", "Breaking"))
    assert judge("Minor (milestone: Recipes): renames a flag.", "Breaking") == []


def test_the_release_build_runs_the_grade_check_with_the_tags_it_needs():
    build = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))["jobs"]["build"]
    assert any('release_grade.py --tag "$GITHUB_REF_NAME"' in s.get("run", "") for s in build["steps"])
    checkout = next(s for s in build["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
