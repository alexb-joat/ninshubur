# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The careers-site adapters (workday, eightfold, phenom, atlassian, google_careers): fixtures turn into hiring items,
a host outside the rule is refused at plan time, and no fetch address is taken from content. No network."""
from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import UTC, datetime

import pytest

from ninshubur.adapters.base import Fetched, FetchPlan, get_adapter, source_hosts
from ninshubur.config import SourceConfig, load_config
from ninshubur.db import connect
from ninshubur.fetch import Fetcher
from tests.conftest import NOW, Seen, load_sample, make_transport, public_resolver, trust


def fetched(plan: FetchPlan, body: bytes, status: int = 200) -> Fetched:
    return Fetched(plan=plan, status=status, body=body, headers={"content-type": "application/json"}, changed=True, fetched_at=NOW)


def src_for(adapter: str, schema: str, params: dict, hosts: list[str] | None = None) -> SourceConfig:
    t = trust(1, schema)
    if hosts is not None:
        t["hosts"] = hosts
    return SourceConfig(name=f"{adapter}-src", adapter=adapter, params=params, trust=t)


def day(y: int, m: int, d: int) -> float:
    return datetime(y, m, d, tzinfo=UTC).timestamp()


class _Clock:
    def __init__(self) -> None:
        self.t = NOW
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def make_fetcher(home, policy, routes: dict, clock: _Clock | None = None):
    clock = clock or _Clock()
    seen = Seen()
    f = Fetcher(connect(home), policy, load_config(home, policy=policy), home, transport=make_transport(routes, seen),
                sleep=clock.sleep, now=clock.now, resolve=public_resolver)
    return f, seen, clock


# ---------------------------------------------------------------------------------------------------- workday
WD_HOST = "acme.wd5.myworkdayjobs.com"
WD_PARAMS = {"query": "software engineer", "boards": [{"host": WD_HOST, "site": "AcmeCareers", "name": "Acme Inc", "domain": "acme.example"}]}


def wd_src(params: dict | None = None, hosts: list[str] | None = None) -> SourceConfig:
    return src_for("workday", "workday_postings.v1", params if params is not None else WD_PARAMS, [WD_HOST] if hosts is None else hosts)


def test_workday_turns_its_fixture_into_hiring_items():
    a = get_adapter("workday")
    (plan,) = a.plan(wd_src(), {}, NOW)
    assert plan.method == "POST" and plan.url == f"https://{WD_HOST}/wday/cxs/acme/AcmeCareers/jobs"
    assert json.loads(plan.body) == {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "software engineer"}
    res = a.parse(wd_src(), fetched(plan, load_sample("workday/jobs.json")), NOW)
    assert [i.title for i in res.items] == ["Software Engineer, Platform", "Data Engineer", "Site Reliability Engineer",
                                            "Technical Writer", "Locations Roll-up"]
    assert all(i.kind == "hiring" and i.url.startswith(f"https://{WD_HOST}/AcmeCareers/job/") for i in res.items)
    first = res.items[0]
    assert first.attrs["job_id"] == "JR100001" and first.attrs["location"] == "Remote - Serbia" and first.attrs["company"] == "Acme Inc"
    assert first.entities[0].key == "company:acme.example"
    # relative dates: exact forms become that day, "30+ Days Ago" is dropped, not guessed
    assert [i.published_at for i in res.items] == [day(2026, 10, 12), day(2026, 10, 11), day(2026, 10, 9), None, day(2026, 10, 11)]
    assert res.projection.dropped_rows == 1  # the row whose path is another site's address
    assert "RECRUITER-MARKER" not in json.dumps([i.__dict__ for i in res.items], default=str)


@pytest.mark.parametrize("board_host,hosts,why", [
    ("acme.example.com", None, "wrong suffix"),
    ("acme.wd5.myworkdayjobs.com.evil.example", None, "suffix is not at the end"),
    ("evilmyworkdayjobs.com", None, "no tenant label"),
    ("acme.wd5.myworkdayjobs.com:8443", None, "port"),
    ("user@acme.wd5.myworkdayjobs.com", None, "userinfo"),
    ("https://acme.wd5.myworkdayjobs.com", None, "scheme"),
    ("10.0.0.5", None, "IP literal"),
    ("*.wd5.myworkdayjobs.com", None, "wildcard"),
    ("ACME.wd5.myworkdayjobs.com", None, "upper case"),
    ("other.wd5.myworkdayjobs.com", [WD_HOST], "a host the trust block does not list"),
    (WD_HOST, [], "an empty host list"),
])
def test_workday_refuses_a_host_outside_the_rule_at_plan_time(board_host, hosts, why):
    a = get_adapter("workday")
    src = wd_src({"boards": [{"host": board_host, "site": "AcmeCareers"}]}, hosts=[board_host] if hosts is None else hosts)
    assert a.plan(src, {}, NOW) == [], why
    assert a.plan_problems(src), why
    assert source_hosts(a, src) <= {WD_HOST}  # nothing the rule refused is ever handed to the fetcher


def test_workday_refuses_a_tenant_that_is_not_the_hosts():
    a = get_adapter("workday")
    src = wd_src({"boards": [{"host": WD_HOST, "tenant": "other", "site": "AcmeCareers"}]})
    assert a.plan(src, {}, NOW) == []
    assert any("tenant" in p for p in a.plan_problems(src))
    ok = wd_src({"boards": [{"host": WD_HOST, "tenant": "acme", "site": "AcmeCareers"}]})
    assert len(a.plan(ok, {}, NOW)) == 1


def test_workday_a_site_name_cannot_change_the_path():
    a = get_adapter("workday")
    for site in ("../x", "a/b", "a?b=1", "a b", ""):
        assert a.plan(wd_src({"boards": [{"host": WD_HOST, "site": site}]}), {}, NOW) == [], site


def test_workday_plans_at_most_five_requests_one_page_each():
    a = get_adapter("workday")
    hosts = [f"t{i}.wd5.myworkdayjobs.com" for i in range(7)]
    src = wd_src({"boards": [{"host": h, "site": "S"} for h in hosts]}, hosts=hosts)
    plans = a.plan(src, {}, NOW)
    assert len(plans) == 5 and len({p.key for p in plans}) == 5
    assert all(json.loads(p.body)["offset"] == 0 and json.loads(p.body)["limit"] == 20 for p in plans)
    assert len(source_hosts(a, src)) == 5
    assert any("at most 5" in p for p in a.plan_problems(src))


def test_workday_is_post_only_and_a_get_with_a_body_is_refused(home, policy):
    a = get_adapter("workday")
    (plan,) = a.plan(wd_src(), {}, NOW)
    f, seen, _ = make_fetcher(home, policy, {(WD_HOST, "*"): {"body": {}}})
    src = wd_src()
    hosts = source_hosts(a, src)
    get_plan = FetchPlan(url=plan.url, key=plan.key, method="GET")
    assert asyncio.run(f.fetch(get_plan, src, a.spec, extra_hosts=hosts)).error == "refused:method_not_allowed"
    body_on_get = FetchPlan(url=plan.url, key=plan.key, method="GET", body=b"{}")
    both = dataclasses.replace(a.spec, methods=frozenset({"GET", "POST"}))  # even where GET is allowed, a body on it is not
    assert asyncio.run(f.fetch(body_on_get, src, both, extra_hosts=hosts)).error == "refused:body_on_get"
    assert seen.calls == []
