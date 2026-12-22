# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Every source file of the project's own code names the licence and the copyright holder.

Third-party files (vendor/) and test or demo data are not ours and carry no header. A new
file without the two SPDX lines fails here, and so does a pyproject.toml or LICENSE that
names a different licence from the headers.
"""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LICENSE_ID = "Apache-2.0"
SPDX = f"SPDX-License-Identifier: {LICENSE_ID}"
COPYRIGHT = "SPDX-FileCopyrightText: 2026 Alex Bubnov"
SUFFIXES = (".py", ".sh", ".ps1", ".js", ".css", ".html")
SKIP = ("/vendor/", "tests/samples/", "tests/malicious/", "/data/demo/")


def _own_source_files() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True,
                             check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("not a git checkout, so the tracked source files can't be listed")
    keep = []
    for rel in out.split():
        if rel.startswith("docs/") or any(s in rel for s in SKIP):
            continue
        if rel.endswith(".py") or (rel.endswith(SUFFIXES) and not rel.startswith("tests/")):
            keep.append(rel)
    return keep


def test_every_own_source_file_has_the_licence_header():
    files = _own_source_files()
    assert files, "git ls-files found no source files"
    missing = [rel for rel in files
               if not (SPDX in (head := "\n".join((ROOT / rel).read_text(encoding="utf-8").splitlines()[:4]))
                       and COPYRIGHT in head)]
    assert not missing, (f"{len(missing)} source file(s) lack the two header lines; put {SPDX!r} and "
                         f"{COPYRIGHT!r} as comments in the first 4 lines: {missing[:10]}")


def test_vendored_files_carry_no_header_of_ours():
    vendored = [rel for rel in subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                                              text=True, check=True).stdout.split() if "/vendor/" in rel]
    for rel in vendored:
        assert COPYRIGHT not in (ROOT / rel).read_text(encoding="utf-8", errors="replace")[:2000], rel


def test_package_metadata_names_the_same_licence():
    assert f'license = "{LICENSE_ID}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_license_file_is_the_named_licence():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.split()[:4] == ["Apache", "License", "Version", "2.0,"]
    assert "END OF TERMS AND CONDITIONS" in text
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "Copyright 2026 Alex Bubnov" in notice and "Apache License, Version 2.0" in notice
