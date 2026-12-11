# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The page is documented where a person looks: README, the operator guide, the changelog and an example unit."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).parents[1]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_readme_usage_and_changelog_all_name_the_serve_command():
    for rel in ("README.md", "docs/USAGE.md", "CHANGELOG.md"):
        assert "ninshubur serve" in read(rel), rel


def test_the_operator_guide_holds_the_contract_for_anyone_framing_the_page():
    guide = read("docs/USAGE.md")
    for needle in ("serve.frame_ancestors", "/healthz", "/api/state", "?parent=", "theme=light|dark", "frame-ancestors 'self'",
                   "`STOP` file", "ninshubur stop", "ninshubur resume", "status --json", "sources review NAME --clear"):
        assert needle in guide, needle


def test_the_example_unit_runs_the_page_and_names_no_private_path():
    unit = read("deploy/linux/ninshubur-web.service")
    assert "ExecStart=" in unit and "-m ninshubur serve" in unit
    assert "EXAMPLE, not installed" in unit
    assert "/home/" not in unit and "/Users/" not in unit  # the user's own folder is %h
    assert "ReadWritePaths=%h/.ninshubur" in unit and "RestrictAddressFamilies=AF_INET AF_UNIX" in unit
    for key in ("NoNewPrivileges=yes", "ProtectSystem=strict", "CapabilityBoundingSet="):
        assert key in unit, key
