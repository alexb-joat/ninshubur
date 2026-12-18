# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A redirect to a page on the same host that the URL rules refuse is not an off-host redirect."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from tests.test_fetch import HOST, SPEC, SRC, make, run


@pytest.mark.xfail(strict=True, reason="fetch.py labels any refused redirect target off_host_redirect, also one on the same host "
                   "(a Location with raw '<' and '>' from a site's own bug); the fix is in ninshubur/fetch.py and waits for the owner")
def test_same_host_redirect_to_a_refused_url_is_not_called_off_host(home, policy):
    bad = f"https://{HOST}/Programm.pdf?text=<br />x"
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/a"): {"status": 302, "headers": {"Location": bad}, "body": ""}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] != ["off_host_redirect"]
