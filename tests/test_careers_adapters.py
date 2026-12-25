# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The careers-site adapters (workday, eightfold, phenom, atlassian, google_careers): fixtures turn into hiring items,
a host outside the rule is refused at plan time, and no fetch address is taken from content. No network."""
from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import UTC, datetime

import pytest

from ninshubur.adapters.base import Fetched, FetchPlan, all_adapters, get_adapter, source_hosts
from ninshubur.config import SourceConfig, load_config
from ninshubur.db import connect
from ninshubur.fetch import Fetcher
from ninshubur.policy import host_of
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


# ---------------------------------------------------------------------------------------------------- eightfold
EF_HOST = "careers.example.com"
EF_PARAMS = {"host": EF_HOST, "domain": "example.com", "query": "software engineer", "location": "Serbia",
             "company": {"name": "Example Corp", "domain": "example.com"}}
ROBOTS_ALLOW = {"body": "User-agent: *\nAllow: /\n", "headers": {"Content-Type": "text/plain"}}


def ef_src(params: dict | None = None, hosts: list[str] | None = None) -> SourceConfig:
    return src_for("eightfold", "eightfold_positions.v1", params if params is not None else EF_PARAMS, [EF_HOST] if hosts is None else hosts)


def test_eightfold_turns_its_fixture_into_hiring_items():
    a = get_adapter("eightfold")
    (plan,) = a.plan(ef_src(), {}, NOW)
    assert plan.method == "GET" and plan.body is None
    assert plan.url == f"https://{EF_HOST}/api/pcsx/search?domain=example.com&query=software+engineer&location=Serbia&start=0"
    res = a.parse(ef_src(), fetched(plan, load_sample("eightfold/search.json")), NOW)
    assert [i.title for i in res.items] == ["Software Engineer II, Platform", "Applied Scientist (student)", "Program Manager"]
    assert all(i.kind == "hiring" and i.url.startswith(f"https://{EF_HOST}/careers/job/") for i in res.items)
    first = res.items[0]
    assert first.url == f"https://{EF_HOST}/careers/job/1000000000001" and first.attrs["job_id"] == "300001"
    assert first.attrs["location"] == "Serbia, Multiple Locations; Ireland, Dublin" and first.attrs["department"] == "Engineering"
    assert first.published_at == 1796653968 and first.entities[0].key == "company:example.com"
    assert res.items[2].published_at is None and res.items[2].attrs["location"] is None  # "soon" is not a date; no guess
    assert res.projection.dropped_rows == 1  # a position link on another site
    assert "RECRUITER-MARKER" not in json.dumps([i.__dict__ for i in res.items], default=str)


@pytest.mark.parametrize("host", [
    "https://careers.example.com", "careers.example.com:8443", "user@careers.example.com", "*.example.com", "Careers.Example.com",
    "careers.example.com.", "10.0.0.5", "[::1]", "localhost", "careers.example.com/api", "xn--e1afmkfd.example.com", "",
])
def test_eightfold_refuses_a_host_that_is_not_a_plain_exact_name(host):
    a = get_adapter("eightfold")
    src = ef_src({**EF_PARAMS, "host": host}, hosts=[host])
    assert a.plan(src, {}, NOW) == [] and a.plan_problems(src)
    assert source_hosts(a, src) == frozenset()


def test_eightfold_reads_only_a_host_the_trust_block_lists():
    a = get_adapter("eightfold")
    assert a.plan(ef_src(hosts=["other.example.com"]), {}, NOW) == []
    assert a.plan(ef_src(hosts=[]), {}, NOW) == []
    src = SourceConfig(name="x", adapter="eightfold", params=EF_PARAMS, trust=trust(1, "eightfold_positions.v1"))  # no trust.hosts at all
    assert a.plan(src, {}, NOW) == [] and any("trust.hosts is missing" in p for p in a.plan_problems(src))
    # the path is the adapter's, whatever the params say
    assert all(host_of(p.url) == EF_HOST and p.url.split("?")[0].endswith("/api/pcsx/search") for p in a.plan(ef_src(), {}, NOW))


def test_eightfold_one_query_by_default_and_never_more_than_five():
    a = get_adapter("eightfold")
    assert len(a.plan(ef_src(), {}, NOW)) == 1
    assert len(a.plan(ef_src({**EF_PARAMS, "queries": ["a", "b", "c"]}), {}, NOW)) == 3
    many = a.plan(ef_src({**EF_PARAMS, "queries": [f"q{i}" for i in range(9)]}), {}, NOW)
    assert len(many) == 5 and all("start=0" in p.url and "page" not in p.url for p in many)
    # query text is encoded, so it cannot add a parameter or change the path
    (p,) = a.plan(ef_src({**EF_PARAMS, "query": "x&start=50#/../y"}), {}, NOW)
    assert p.url.count("start=") == 1 and "start=0" in p.url and p.url.split("?")[0].endswith("/api/pcsx/search")
    assert a.plan(ef_src({**EF_PARAMS, "query": "line\nbreak"}), {}, NOW) == []


def _env_source(home, adapter: str, schema: str, params: dict, hosts: list[str]):
    from tests.conftest import write_config
    write_config(home, {f"{adapter}-src": {"adapter": adapter, "params": params, "trust": trust(1, schema, hosts=hosts)}})


def test_eightfold_a_429_leaves_no_items_and_is_recorded_without_a_retry(home):
    from tests.conftest import Env
    _env_source(home, "eightfold", "eightfold_positions.v1", EF_PARAMS, [EF_HOST])
    routes = {(EF_HOST, "/robots.txt"): ROBOTS_ALLOW,
              (EF_HOST, "/api/pcsx/search"): {"status": 429, "body": {"error": "slow down"}, "headers": {"Retry-After": "120"}}}
    env = Env(home, routes)
    (report,) = env.run_once()
    assert report.fetched == 1 and report.errors == 1 and report.stored == 0
    assert [c for c in env.seen.calls if c[1] == "/api/pcsx/search"] == [(EF_HOST, "/api/pcsx/search", "GET", False)]  # one request
    from ninshubur.db import rows
    assert rows(env.conn, "SELECT * FROM items") == []
    from ninshubur.logs import read_jsonl
    log = [r for r in read_jsonl(home / "logs" / "fetch.jsonl") if r.get("url", "").startswith(f"https://{EF_HOST}/api")]
    assert log and log[-1]["status"] == 429  # the fetcher's own log carries it


# ---------------------------------------------------------------------------------------------------- phenom
PH_HOST = "careers.example.org"
PH_PARAMS = {"host": PH_HOST, "location": "Serbia", "company": {"name": "Example Org", "domain": "example.org"}}


def ph_src(params: dict | None = None, hosts: list[str] | None = None) -> SourceConfig:
    return src_for("phenom", "phenom_jobs.v1", params if params is not None else PH_PARAMS, [PH_HOST] if hosts is None else hosts)


def test_phenom_turns_its_fixture_into_hiring_items_with_a_text_description():
    a = get_adapter("phenom")
    (plan,) = a.plan(ph_src(), {}, NOW)
    assert plan.url == f"https://{PH_HOST}/api/jobs?limit=100&location=Serbia&page=1" and plan.method == "GET"
    res = a.parse(ph_src(), fetched(plan, load_sample("phenom/jobs.json")), NOW)
    assert [i.title for i in res.items] == ["Firmware Engineer", "Software Development Engineer", "Infrastructure Engineer"]
    assert all(i.kind == "hiring" and i.url == f"https://{PH_HOST}/careers-home/jobs/{i.attrs['job_id']}" for i in res.items)
    first = res.items[0]
    assert first.attrs["location"] == "Belgrade, Serbia" and first.published_at == datetime(2026, 10, 14, 14, 40, tzinfo=UTC).timestamp()
    # HTML reduced to text: no tag survives, entities are decoded, whitespace is folded
    assert "<" not in first.text and ">" not in first.text and first.text.startswith("WHAT YOU DO & WHY")
    assert "Write drivers" in first.text and "Review code" in first.text
    assert res.items[1].published_at is None  # "last week" is not a date; no guess
    assert res.projection.dropped_rows == 1  # a slug that is a path
    assert "RECRUITER-MARKER" not in json.dumps([i.__dict__ for i in res.items], default=str)
    assert "ats.example.org" not in json.dumps([i.__dict__ for i in res.items], default=str)  # the apply link is not read


def test_phenom_description_is_cut_at_the_schemas_cap():
    a = get_adapter("phenom")
    (plan,) = a.plan(ph_src(), {}, NOW)
    body = json.dumps({"jobs": [{"data": {"slug": "1", "title": "T", "description": "<p>" + "word " * 2000 + "</p>"}}]}).encode()
    (item,) = a.parse(ph_src(), fetched(plan, body), NOW).items
    assert 0 < len(item.text) <= 2000


@pytest.mark.parametrize("host", ["https://careers.example.org", "careers.example.org:443", "u@careers.example.org", "*.example.org",
                                  "CAREERS.example.org", "192.168.1.1", "careers.example.org/api/jobs", ""])
def test_phenom_refuses_a_host_that_is_not_a_plain_exact_name(host):
    a = get_adapter("phenom")
    src = ph_src({**PH_PARAMS, "host": host}, hosts=[host])
    assert a.plan(src, {}, NOW) == [] and a.plan_problems(src) and source_hosts(a, src) == frozenset()
    assert a.plan(ph_src(hosts=["other.example.org"]), {}, NOW) == []


def test_phenom_asks_once_per_run_for_page_one_only():
    a = get_adapter("phenom")
    plans = a.plan(ph_src({**PH_PARAMS, "location": "x&page=2"}), {}, NOW)
    assert len(plans) == 1 and plans[0].url.count("page=") == 1 and plans[0].url.endswith("&page=1")


def test_phenom_a_crawl_delay_of_five_seconds_is_kept(home, policy):
    a = get_adapter("phenom")
    (plan,) = a.plan(ph_src(), {}, NOW)
    routes = {(PH_HOST, "/robots.txt"): {"body": "User-agent: *\nAllow: /\nCrawl-delay: 5\n", "headers": {"Content-Type": "text/plain"}},
              (PH_HOST, "/api/jobs"): {"body": load_sample("phenom/jobs.json")}}
    f, seen, clock = make_fetcher(home, policy, routes)
    spec = dataclasses.replace(a.spec, min_delay_s=0.0)  # only the robots.txt delay is in play
    src, hosts = ph_src(), source_hosts(a, ph_src())
    first = asyncio.run(f.fetch(plan, src, spec, extra_hosts=hosts, unconditional=True))
    assert first.status == 200
    before = clock.t
    second = asyncio.run(f.fetch(plan, src, spec, extra_hosts=hosts, unconditional=True))
    assert second.status == 200 and clock.t - before >= 5.0 - 1e-6  # the fake clock was slept forward by the delay
    assert max(clock.sleeps) == pytest.approx(5.0, abs=0.01), clock.sleeps


# ---------------------------------------------------------------------------------------------------- atlassian
def at_src() -> SourceConfig:
    return src_for("atlassian", "atlassian_listings.v1", {})


def test_atlassian_turns_its_fixture_into_hiring_items():
    a = get_adapter("atlassian")
    (plan,) = a.plan(at_src(), {}, NOW)
    assert plan.url == "https://www.atlassian.com/endpoint/careers/listings" and plan.method == "GET" and plan.max_bytes < 8_000_000
    res = a.parse(at_src(), fetched(plan, load_sample("atlassian/listings.json")), NOW)
    assert [i.title for i in res.items] == ["Backend Engineer, Platform", "Support Engineer", "Product Designer"]
    assert all(i.kind == "hiring" and i.url == f"https://www.atlassian.com/company/careers/details/{i.attrs['job_id']}" for i in res.items)
    first = res.items[0]
    assert first.attrs["location"] == "Remote - Serbia; Remote - Poland" and first.attrs["department"] == "Engineering"
    assert first.text.startswith("Working here Build services & tools.") and "<" not in first.text
    assert first.published_at is None and first.dates == []  # no posting date in the listing, so none is made up
    assert res.items[2].attrs["location"] is None
    assert res.projection.dropped_rows == 1  # the role without an id
    dump = json.dumps([i.__dict__ for i in res.items], default=str)
    assert "RESPONSIBILITIES-MARKER" not in dump and "QUALIFICATIONS-MARKER" not in dump and "ats.example.org" not in dump


def test_atlassian_host_and_path_are_fixed_whatever_the_params_say():
    a = get_adapter("atlassian")
    src = src_for("atlassian", "atlassian_listings.v1", {"host": "evil.example", "url": "https://evil.example/x", "path": "/x"},
                  hosts=["evil.example"])
    assert [p.url for p in a.plan(src, {}, NOW)] == ["https://www.atlassian.com/endpoint/careers/listings"]
    assert a.spec.hosts == frozenset({"www.atlassian.com"}) and not hasattr(a, "source_hosts")


def test_atlassian_rows_beyond_the_cap_are_dropped_and_counted():
    a = get_adapter("atlassian")
    (plan,) = a.plan(at_src(), {}, NOW)
    cap = 400
    body = json.dumps([{"id": i, "title": f"Role {i}", "locations": ["Remote"], "category": "Eng"} for i in range(1, cap + 38)]).encode()
    res = a.parse(at_src(), fetched(plan, body), NOW)
    assert len(res.items) == cap and res.items[-1].title == f"Role {cap}"
    assert res.notes == [f"the listing has {cap + 37} roles; the first {cap} were read and 37 were not (the schema's cap)"]
    assert not any(f.code == "too_many_items" for f in res.findings)
    exact = json.dumps([{"id": i, "title": f"Role {i}"} for i in range(1, cap + 1)]).encode()
    assert len(a.parse(at_src(), fetched(plan, exact), NOW).items) == cap


def test_atlassian_something_that_is_not_json_is_a_structure_finding_and_no_items():
    a = get_adapter("atlassian")
    (plan,) = a.plan(at_src(), {}, NOW)
    res = a.parse(at_src(), fetched(plan, b"<html>maintenance</html>"), NOW)
    assert res.items == [] and [f.code for f in res.findings] == ["not_json"]


# ---------------------------------------------------------------------------------------------------- google_careers
GG_PARAMS = {"query": "software engineer", "location": "Serbia"}
GG_BASE = "https://www.google.com/about/careers/applications/jobs/results/"


def gg_src(params: dict | None = None) -> SourceConfig:
    return src_for("google_careers", "google_careers.v1", GG_PARAMS if params is None else params)


def html_fetched(plan: FetchPlan, body: bytes) -> Fetched:
    return Fetched(plan=plan, status=200, body=body, headers={"content-type": "text/html"}, changed=True, fetched_at=NOW)


def test_google_careers_turns_its_fixture_into_hiring_items():
    a = get_adapter("google_careers")
    (plan,) = a.plan(gg_src(), {}, NOW)
    assert plan.url == GG_BASE + "?q=software+engineer&location=Serbia" and plan.method == "GET"
    res = a.parse(gg_src(), html_fetched(plan, load_sample("google_careers/results.html")), NOW)
    assert [i.title for i in res.items] == ["Software Engineer, Infrastructure", "Technical Program Manager", "Role with no places"]
    first = res.items[0]
    assert first.kind == "hiring" and first.url == GG_BASE + "100000000000000001-software-engineer-infrastructure"
    assert first.attrs["location"] == "Belgrade, Serbia; Dublin, Ireland" and first.attrs["job_id"] == "100000000000000001"
    assert res.items[2].attrs["location"] is None and res.projection.dropped_rows == 1
    dump = json.dumps([i.__dict__ for i in res.items], default=str)
    for marker in ("DESCRIPTION-MARKER", "DESCRIPTION-LINK-MARKER", "DECOY-MARKER", "HTML-MARKER"):
        assert marker not in dump  # only the ds:1 block's three named positions are read


@pytest.mark.parametrize("page,why", [
    (b"<html><body><h1>Results</h1><li>Staff Engineer</li></body></html>", "no block at all"),
    (b"<script>AF_initDataCallback({key: 'ds:0', hash: '1', data:[[[\"1\",\"T\"]]], sideChannel: {}});</script>", "only another block"),
    (b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:[[[\"1\",\"T\"]], sideChannel: {}});</script>", "not JSON"),
    (b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:{\"a\": 1}, sideChannel: {}});</script>", "not a list of rows"),
    (b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:[null,null,0,20], sideChannel: {}});</script>", "no rows list first"),
    (b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:[[]], sideChannel: {}});" * 2 + b"</script>", "two blocks"),
    (b"\xff\xfe not utf-8", "bytes that are not text"),
    (b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:" + b"[" * 5000 + b"]" * 5000 + b", sideChannel: {}});</script>", "nested too deep"),
    (b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:" + b"[" * 200_000 + b"]" * 200_000 + b", sideChannel: {}});</script>",
     "nested too deep for the parser"),  # every Python gives up somewhere: 3.11 near 1,000 levels, 3.14 past 50,000
])
def test_google_careers_a_missing_or_malformed_block_is_a_structure_finding_and_no_items(page, why):
    a = get_adapter("google_careers")
    (plan,) = a.plan(gg_src(), {}, NOW)
    res = a.parse(gg_src(), html_fetched(plan, page), NOW)
    assert res.items == [] and [f.code for f in res.findings] in (["structure_changed"], ["depth_exceeded"]), why
    assert why.startswith("nested too deep") == bool(res.findings and res.findings[0].code == "depth_exceeded")


def test_google_careers_no_plan_url_carries_a_page_parameter():
    from urllib.parse import parse_qs, urlsplit
    a = get_adapter("google_careers")
    for params in (GG_PARAMS, {}, {"query": "x&page=2"}, {"location": "Serbia&page=3"}, {"query": "page=2", "location": "?*&page="},
                   {"query": "a#b", "location": "c d/e"}):
        for plan in a.plan(gg_src(params), {}, NOW):
            parts = urlsplit(plan.url)
            assert parts.scheme == "https" and parts.netloc == "www.google.com" and parts.path == GG_BASE.removeprefix("https://www.google.com")
            assert "page" not in parse_qs(parts.query) and "&page=" not in plan.url and "?page=" not in plan.url, plan.url
            assert set(parse_qs(parts.query)) <= {"q", "location"}


def test_google_careers_the_rfc_9309_matcher_allows_each_plan_url_and_refuses_paging():
    from ninshubur.fetch import RobotsCache
    from tests.test_robots_rfc9309 import sample
    body = sample("www.google.com")
    a = get_adapter("google_careers")
    plans = [p for params in (GG_PARAMS, {}, {"query": "ai engineer"}, {"location": "Remote"}) for p in a.plan(gg_src(params), {}, NOW)]
    assert len(plans) == 4
    for p in plans:
        assert RobotsCache.evaluate(body, 200, p.url)[0], p.url
    assert not RobotsCache.evaluate(body, 200, plans[0].url + "&page=2")[0]


def test_google_careers_host_and_path_are_fixed_and_a_bad_param_gives_no_request():
    a = get_adapter("google_careers")
    assert a.spec.hosts == frozenset({"www.google.com"}) and not hasattr(a, "source_hosts")
    src = gg_src({"host": "evil.example", "url": "https://evil.example/", "path": "/x", "query": "ok"})
    assert [p.url for p in a.plan(src, {}, NOW)] == [GG_BASE + "?q=ok"]
    for bad in ({"query": "a\nb"}, {"location": 5}, {"query": "x" * 200}):
        assert a.plan(gg_src(bad), {}, NOW) == [] and a.plan_problems(gg_src(bad))


def test_microsoft_plan_url_is_allowed_by_its_recorded_robots_file():
    from ninshubur.fetch import RobotsCache
    from tests.test_robots_rfc9309 import sample
    a = get_adapter("eightfold")
    src = ef_src({"host": "apply.careers.microsoft.com", "domain": "microsoft.com", "query": "software engineer", "location": "Serbia"},
                 hosts=["apply.careers.microsoft.com"])
    (plan,) = a.plan(src, {}, NOW)
    assert RobotsCache.evaluate(sample("apply.careers.microsoft.com"), 200, plan.url)[0], plan.url


# ------------------------------------------------------------------------------------ end to end, through the Scheduler
HTML_CT = {"Content-Type": "text/html; charset=utf-8"}
E2E = {
    # adapter: (schema, content type, params, trust.hosts, host, api path, fixture, content-type header, items stored)
    "workday": ("workday_postings.v1", "application/json", WD_PARAMS, [WD_HOST], WD_HOST, "/wday/cxs/acme/AcmeCareers/jobs",
                "workday/jobs.json", {}, 5),
    "eightfold": ("eightfold_positions.v1", "application/json", EF_PARAMS, [EF_HOST], EF_HOST, "/api/pcsx/search",
                  "eightfold/search.json", {}, 3),
    "phenom": ("phenom_jobs.v1", "application/json", PH_PARAMS, [PH_HOST], PH_HOST, "/api/jobs", "phenom/jobs.json", {}, 3),
    "atlassian": ("atlassian_listings.v1", "application/json", {}, None, "www.atlassian.com", "/endpoint/careers/listings",
                  "atlassian/listings.json", {}, 3),
    "google_careers": ("google_careers.v1", "text/html", GG_PARAMS, None, "www.google.com",
                       "/about/careers/applications/jobs/results/", "google_careers/results.html", HTML_CT, 3),
}


@pytest.mark.parametrize("adapter", sorted(E2E))
def test_each_careers_adapter_stores_items_on_one_tick_and_nothing_new_on_the_next(home, adapter):
    from ninshubur.db import rows
    from tests.conftest import Env, write_config
    schema, ct, params, hosts, host, path, fixture, headers, expected = E2E[adapter]
    t = trust(1, schema, ct)
    if hosts is not None:
        t["hosts"] = hosts
    write_config(home, {f"{adapter}-src": {"adapter": adapter, "params": params, "trust": t}})
    routes = {(host, "/robots.txt"): ROBOTS_ALLOW, (host, path): {"body": load_sample(fixture), "headers": headers}}
    env = Env(home, routes)
    (first,) = env.run_once()
    assert first.fetched == 1 and first.refused == 0 and first.errors == 0, first
    assert first.stored == expected
    stored = rows(env.conn, "SELECT uid, kind, url FROM items ORDER BY uid")
    assert len(stored) == expected and {r["kind"] for r in stored} == {"hiring"}
    assert [c for c in env.seen.calls if c[1] == path][0][2] == ("POST" if adapter == "workday" else "GET")
    assert sum(1 for c in env.seen.calls if c[1] == path) == 1  # one request for the run, no paging
    env.clock.advance(2 * 86400)
    (second,) = env.run_once(force=True)
    assert second.stored == 0 and second.errors == 0 and second.refused == 0, second
    assert rows(env.conn, "SELECT uid, kind, url FROM items ORDER BY uid") == stored
    assert env.source(f"{adapter}-src")["health"] == "ok"


# ------------------------------------------------------------------------------------ found by the independent review
def test_a_trailing_newline_in_a_site_or_domain_is_refused():
    wd = get_adapter("workday")
    assert wd.plan(wd_src({"boards": [{"host": WD_HOST, "site": "Abc\n"}]}), {}, NOW) == []
    ef = get_adapter("eightfold")
    assert ef.plan(ef_src({**EF_PARAMS, "domain": "example.com\n"}), {}, NOW) == []


@pytest.mark.parametrize("adapter,mk", [("eightfold", ef_src), ("phenom", ph_src)])
@pytest.mark.parametrize("host", [["careers.example.com"], {"a": 1}, 5, None])
def test_a_host_param_that_is_not_text_is_a_plain_refusal_not_an_exception(adapter, mk, host):
    a = get_adapter(adapter)
    src = mk({"host": host, "domain": "example.com"}, hosts=["careers.example.com"])
    assert a.plan(src, {}, NOW) == [] and a.plan_problems(src) and source_hosts(a, src) == frozenset()


@pytest.mark.parametrize("path", ["/job/../../x", "/job/./x", "/job/a/../b", "/job/%2e%2e/x", "/job/a/%2E/b", "/job/.."])
def test_workday_a_dot_segment_in_a_path_is_dropped(path):
    a = get_adapter("workday")
    (plan,) = a.plan(wd_src(), {}, NOW)
    body = json.dumps({"jobPostings": [{"title": "T", "externalPath": path}]}).encode()
    res = a.parse(wd_src(), fetched(plan, body), NOW)
    assert res.items == [], path


def test_workday_a_date_far_in_the_past_is_not_a_date():
    from ninshubur.adapters.workday import posted_day
    assert posted_day("Posted 999 Days Ago", NOW) is None and posted_day("Posted 3 Days Ago", NOW) is not None


def test_google_careers_a_page_whose_rows_are_all_the_wrong_shape_is_a_structure_finding():
    a = get_adapter("google_careers")
    (plan,) = a.plan(gg_src(), {}, NOW)
    page = b"<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:[[{\"a\":1},5,null,[]]], sideChannel: {}});</script>"
    res = a.parse(gg_src(), html_fetched(plan, page), NOW)
    assert res.items == [] and [f.code for f in res.findings] == ["structure_changed"]


# ---------------------------------------------------------------------------------------------------- unread postings
def _with_total(sample: str, total) -> bytes:
    """The fixture with its total set: Workday ``total``, Eightfold ``data.count``, Phenom ``totalCount``."""
    d = json.loads(load_sample(sample))
    if "jobPostings" in d:
        d["total"] = total
    elif "jobs" in d:
        d["totalCount"] = total
    else:
        d["data"]["count"] = total
    return json.dumps(d).encode()


_UNREAD = [("workday", wd_src, "workday/jobs.json", 6), ("eightfold", ef_src, "eightfold/search.json", 4),
           ("phenom", ph_src, "phenom/jobs.json", 4)]


@pytest.mark.parametrize("adapter, make_src, sample, page", _UNREAD)
def test_a_search_with_more_postings_than_its_one_page_says_how_many_were_not_read(adapter, make_src, sample, page):
    """One page per board or query is all these adapters ask for; a site that reports more must not look complete."""
    a = get_adapter(adapter)
    plan = a.plan(make_src(), {}, NOW)[0]
    res = a.parse(make_src(), fetched(plan, _with_total(sample, page + 50)), NOW)
    assert any(f"{page + 50} postings" in n and "50 were not read" in n for n in res.notes), res.notes


@pytest.mark.parametrize("total", [None, "500", True, -1, 2.5, 10**12])
@pytest.mark.parametrize("adapter, make_src, sample, page", _UNREAD)
def test_a_total_that_is_missing_equal_or_not_a_count_adds_no_note(adapter, make_src, sample, page, total):
    a = get_adapter(adapter)
    plan = a.plan(make_src(), {}, NOW)[0]
    for t in (total, page):
        res = a.parse(make_src(), fetched(plan, _with_total(sample, t)), NOW)
        assert not any("not read" in n for n in res.notes), (t, res.notes)


JOB_BOARDS = {  # every job board whose schema requires a title: (the source, its sample)
    "ashby": (lambda: src_for("ashby", "ashby_jobs.v1", {"boards": ["acme"]}), "ashby/jobs.json"),
    "atlassian": (at_src, "atlassian/listings.json"),
    "eightfold": (ef_src, "eightfold/search.json"),
    "google_careers": (gg_src, "google_careers/results.html"),
    "greenhouse": (lambda: src_for("greenhouse", "greenhouse_jobs.v1", {"boards": ["acme"]}), "greenhouse/jobs.json"),
    "lever": (lambda: src_for("lever", "lever_postings.v1", {"boards": ["acme"]}), "lever/postings.json"),
    "phenom": (ph_src, "phenom/jobs.json"),
    "workday": (wd_src, "workday/jobs.json"),
}


def test_the_list_of_job_boards_is_every_hiring_adapter():
    assert set(JOB_BOARDS) == {n for n in all_adapters() if get_adapter(n).spec.kind == "hiring"}


@pytest.mark.parametrize("title", ["", " ", "<br>"])
@pytest.mark.parametrize("adapter", sorted(JOB_BOARDS))
def test_a_job_with_an_empty_title_stays_a_job_and_its_board_stays_whole(adapter, title):
    """Dropped, it would leave the board with a missing row, and no job that vanished from that board would be marked gone."""
    make_src, sample = JOB_BOARDS[adapter]
    a, body = get_adapter(adapter), load_sample(sample)
    plan = a.plan(make_src(), {}, NOW)[0]
    if adapter == "lever":  # its sample holds a broken posting, which alone keeps the board from being whole
        good = {i.attrs["job_id"] for i in a.parse(make_src(), html_fetched(plan, body), NOW).items}
        body = json.dumps([p for p in json.loads(body) if p.get("id") in good]).encode()
    before = a.parse(make_src(), html_fetched(plan, body), NOW)
    quoted = next(q for q in (json.dumps(i.title).encode() for i in before.items) if q in body)
    after = a.parse(make_src(), html_fetched(plan, body.replace(quoted, json.dumps(title).encode(), 1)), NOW)
    assert [i.uid for i in after.items] == [i.uid for i in before.items] and "" in [i.title for i in after.items]
    assert after.whole_board == before.whole_board and after.projection.dropped_rows == before.projection.dropped_rows
    assert after.whole_board == ("acme" if adapter in ("ashby", "greenhouse", "lever") else None)
