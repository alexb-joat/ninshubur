# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A redirect to a page on the same host that the URL rules refuse is not an off-host redirect."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from tests.test_fetch import HOST, SPEC, SRC, make, run


def test_same_host_redirect_to_a_refused_url_is_not_called_off_host(home, policy):
    """Found 18 Dec 2026: a Location with raw '<' and '>' from a site's own bug was labelled off_host_redirect, an
    integrity finding that quarantines the source. It is a refused request instead, logged like a robots.txt refusal."""
    bad = f"https://{HOST}/Programm.pdf?text=<br />x"
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/a"): {"status": 302, "headers": {"Location": bad}, "body": ""}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == []
    assert r.error is not None and r.error.startswith("refused:url_")
    assert [c[1] for c in seen.calls if c[1] != "/robots.txt"] == ["/a"]  # the refused URL is never asked for
    lines = (home / "logs" / "policy.jsonl").read_text(encoding="utf-8").splitlines()
    assert any('"refused_fetch"' in x and "Programm.pdf" in x for x in lines)


def test_a_redirect_to_a_refused_url_on_another_host_is_still_off_host(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/a"): {"status": 302, "headers": {"Location": "https://elsewhere.example/<x>"}, "body": ""}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["off_host_redirect"]
