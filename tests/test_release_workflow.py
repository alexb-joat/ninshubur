# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The release workflow stays switched off until a person turns it on: only a v* tag starts it, nothing has any
permission by default, and only the PyPI job, behind the `pypi` environment and PYPI_PUBLISH, may ask for an
identity token."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows" / "release.yml"
PINS = {  # the same actions and commits as Trioditis's release.yml; a change here is a deliberate review
    "actions/checkout": "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
    "actions/setup-python": "6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
    "actions/upload-artifact": "cf430e030ddbb5b0abf93d22962f4752f3646cd9",
    "actions/download-artifact": "9000827ccba6bdab643e8b6fd33ac0654aef8333",
    "pypa/gh-action-pypi-publish": "7245906fb61fa33a13554f9d5fb856fe61758086",
}


@pytest.fixture(scope="module")
def wf() -> dict:
    doc = yaml.safe_load(WF.read_text(encoding="utf-8"))
    doc["on"] = doc.pop(True, doc.get("on"))  # YAML 1.1 reads the bare key `on` as true
    return doc


def test_only_a_v_tag_starts_it_and_nothing_has_permissions_by_default(wf):
    assert wf["on"] == {"push": {"tags": ["v*"]}}
    assert wf["permissions"] == {}
    assert all("permissions" in job for job in wf["jobs"].values()), "every job names its own permissions"


def test_only_the_pypi_job_can_ask_for_an_identity_token_and_only_behind_both_gates(wf):
    jobs = wf["jobs"]
    pypi = jobs["pypi"]
    assert pypi["permissions"] == {"id-token": "write"}
    assert pypi["environment"]["name"] == "pypi"
    assert "vars.PYPI_PUBLISH == 'true'" in pypi["if"]
    assert set(pypi["needs"]) == {"build", "check"}
    others = {name: job["permissions"] for name, job in jobs.items() if name != "pypi"}
    assert all("id-token" not in (p or {}) for p in others.values()), others
    assert not any("environment" in job for name, job in jobs.items() if name != "pypi")


def test_the_github_release_is_a_draft_a_person_publishes(wf):
    job = wf["jobs"]["github-release"]
    assert job["permissions"] == {"contents": "write"}
    script = "\n".join(s.get("run", "") for s in job["steps"])
    assert "gh release create" in script and "--draft" in script
    assert "gh release edit" not in script and "--draft=false" not in script


def test_every_action_is_pinned_to_the_reviewed_commit(wf):
    used = [s["uses"] for job in wf["jobs"].values() for s in job["steps"] if "uses" in s]
    assert used
    for u in used:
        name, _, ref = u.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", ref), u
        assert PINS.get(name) == ref, u


def test_the_build_installs_its_tools_by_hash_and_fetches_nothing_unpinned(wf):
    run = "\n".join(s.get("run", "") for s in wf["jobs"]["build"]["steps"])
    assert "pip install --require-hashes --no-deps -r requirements-release.txt" in run
    assert "python -m build --no-isolation" in run
    req = (ROOT / "requirements-release.txt").read_text(encoding="utf-8")
    pinned = re.findall(r"^([a-z][\w.-]*)==", req, re.M)
    assert {"build", "setuptools"} <= set(pinned)
    blocks = [b for b in re.split(r"\n(?=[a-z])", req) if re.match(r"[a-z]", b)]
    assert all("--hash=sha256:" in b for b in blocks), "every pinned tool carries its hashes"
