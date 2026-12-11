# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Every source file of the project's own code points to NOTICE, as section 7 of the AGPL asks.

The licence says whoever adds terms "must place, in the relevant source files, a
statement of the additional terms ... or a notice indicating where to find the
applicable terms". Third-party files (vendor/) and test or demo data are not ours
and carry no header. A new file without the two lines fails here.
"""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SPDX = "SPDX-License-Identifier: AGPL-3.0-or-later"
POINTER = "Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE."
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


def test_every_own_source_file_points_to_notice():
    files = _own_source_files()
    assert files, "git ls-files found no source files"
    missing = [rel for rel in files
               if not (SPDX in (head := "\n".join((ROOT / rel).read_text(encoding="utf-8").splitlines()[:4]))
                       and POINTER in head)]
    assert not missing, (f"{len(missing)} source file(s) lack the SPDX line and the NOTICE pointer "
                         f"in their first lines: {missing[:10]}")


def test_vendored_files_carry_no_header_of_ours():
    vendored = [rel for rel in subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                                              text=True, check=True).stdout.split() if "/vendor/" in rel]
    for rel in vendored:
        assert POINTER not in (ROOT / rel).read_text(encoding="utf-8", errors="replace")[:2000], rel
