# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""What the sdist and the wheel ship: the package, its data, the licence and the README, and nothing stray.

The build runs offline (no build isolation) with the first interpreter here that has setuptools 77 or later, on a copy
of the project with stray files planted in it: notes, logs, local settings, a private-words file inside the package.
Skipped when no interpreter has setuptools."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "MANIFEST.in")
PLANTED = ("REVIEW.md", "logs/fetch.jsonl", ".claude/settings.local.json", "config.local.yaml",
           "ninshubur/static/notes.local.js", "ninshubur/data/private-words.local.sha256", "tests/samples/real.json")
BUILD = """
import sys, setuptools, setuptools.build_meta as b
assert int(setuptools.__version__.split(".")[0]) >= 77, setuptools.__version__
out = sys.argv[1]  # read once: setuptools rewrites sys.argv while it builds
print(b.build_sdist(out)); print(b.build_wheel(out))
"""


def builder() -> str | None:
    for exe in dict.fromkeys(filter(None, (sys.executable, shutil.which("python3"), shutil.which("python")))):
        ok = subprocess.run([exe, "-c", "import setuptools.build_meta, setuptools; "
                                        "assert int(setuptools.__version__.split('.')[0]) >= 77"],
                            capture_output=True, timeout=60)
        if ok.returncode == 0:
            return exe
    return None


def forbidden(name: str) -> str | None:
    parts = name.split("/")
    if any(p in (".claude", "logs", "tests", ".git") for p in parts):
        return "a folder that never ships"
    if parts[-1] == "REVIEW.md" or ".local." in parts[-1]:
        return "a private or stray file"
    return None


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> tuple[list[str], list[str]]:
    exe = builder()
    if exe is None:
        pytest.skip("no interpreter here has setuptools >= 77, so the package can't be built offline")
    src = tmp_path_factory.mktemp("src")
    for f in SHIPPED:
        shutil.copy2(ROOT / f, src / f)
    shutil.copytree(ROOT / "ninshubur", src / "ninshubur", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "tests", src / "tests", ignore=shutil.ignore_patterns("__pycache__", "samples"))
    for f in PLANTED:
        (src / f).parent.mkdir(parents=True, exist_ok=True)
        (src / f).write_text("planted: must not ship\n", encoding="utf-8")
    out = tmp_path_factory.mktemp("dist")
    r = subprocess.run([exe, "-I", "-c", BUILD, str(out)], cwd=src, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    sdist = next(out.glob("*.tar.gz"))
    wheel = next(out.glob("*.whl"))
    with tarfile.open(sdist) as t:
        snames = [m.name.split("/", 1)[1] for m in t.getmembers() if m.isfile()]
    with zipfile.ZipFile(wheel) as z:
        wnames = z.namelist()
    return snames, wnames


def test_the_sdist_ships_the_package_and_nothing_stray(built):
    snames, _ = built
    assert {"pyproject.toml", "README.md", "LICENSE", "NOTICE", "ninshubur/policy.yaml", "ninshubur/fetch.py",
            "ninshubur/static/index.html", "ninshubur/data/public_suffix_list.dat"} <= set(snames)
    assert [(n, why) for n in snames if (why := forbidden(n))] == []


def test_the_wheel_ships_the_package_and_nothing_stray(built):
    _, wnames = built
    assert {"ninshubur/policy.yaml", "ninshubur/fetch.py", "ninshubur/static/index.html",
            "ninshubur/data/public_suffix_list.dat", "ninshubur/demo.py", "ninshubur/data/demo/confs_tech/general.json",
            "ninshubur/data/demo/event_sites/home.html"} <= set(wnames)
    assert [(n, why) for n in wnames if (why := forbidden(n))] == []
    assert {n.rsplit("/", 1)[1] for n in wnames if ".dist-info/licenses/" in n} == {"LICENSE", "NOTICE"}
    assert {n.split("/")[0] for n in wnames} == {"ninshubur", next(n.split("/")[0] for n in wnames if ".dist-info/" in n)}
