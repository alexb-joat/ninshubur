# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
from __future__ import annotations

import json

import pytest

from ninshubur.adapters.base import Fetched, FetchPlan, all_adapters, get_adapter
from ninshubur.config import SourceConfig
from ninshubur.schemas import SCHEMAS
from tests.conftest import NOW, load_sample


def fetched(plan: FetchPlan, body: bytes) -> Fetched:
    return Fetched(plan=plan, status=200, body=body, headers={"content-type": "application/json"}, changed=True, fetched_at=NOW)


def test_every_adapter_declares_known_schemas_and_hosts():
    for name, cls in all_adapters().items():
        spec = cls.spec
        assert spec.name == name
        assert spec.schema in SCHEMAS and all(s in SCHEMAS for s in spec.schemas)
        # fixed hosts, hosts from other sources' data, or (feed) exactly the hosts the person wrote into this source's params
        assert spec.hosts or spec.dynamic_hosts or hasattr(cls, "source_hosts"), f"{name} has no hosts and is not dynamic"
        if hasattr(cls, "source_hosts"):
            assert not spec.hosts and not spec.dynamic_hosts, f"{name} mixes fixed hosts with a params-named host list"
        assert all("/" not in h and h == h.lower() for h in spec.hosts)
        if spec.dynamic_hosts:
            assert spec.needs, f"{name} is dynamic but declares no scheduler-provided data"
        assert spec.questions, f"{name} declares no business question (H7)"
        assert spec.legal_basis in ("public_business_info", "licensed", "legitimate_interest", "contract")


def test_confs_tech_plan_and_parse():
    a = get_adapter("confs_tech")
    src = SourceConfig(name="confs", adapter="confs_tech", params={"year": 2026, "topics": ["general", "../evil", "python"]},
                       trust={"legal_basis": "public_business_info"})
    plans = a.plan(src, {}, NOW)
    assert [p.key for p in plans] == ["confs_tech:2026:general", "confs_tech:2026:python"]
    assert all(p.url.startswith("https://raw.githubusercontent.com/tech-conferences/conference-data/main/conferences/2026/") for p in plans)
    res = a.parse(src, fetched(plans[0], load_sample("confs_tech/general.json")), NOW)
    assert [i.title for i in res.items] == ["PyCon Portugal", "SaaStock Dublin", "Remote Growth Summit"]
    py = res.items[0]
    assert py.kind == "event" and py.attrs["city"] == "Lisbon" and py.attrs["topic"] == "general"
    assert {d.kind for d in py.dates} == {"event_start", "cfp_deadline"}
    assert "twitter" not in py.attrs and "cocUrl" not in py.attrs and "bluesky" not in py.attrs
    assert res.projection.dropped_rows == 1
    assert ("pycon.pt", "https://pycon.pt/2026", "conference site") in res.candidates
    assert res.followups == []


def test_greenhouse_plan_and_parse():
    a = get_adapter("greenhouse")
    src = SourceConfig(name="gh", adapter="greenhouse",
                       params={"boards": ["acme", "Bad Board!"], "companies": {"acme": {"name": "Acme Inc", "domain": "acme.example"}}},
                       trust={"legal_basis": "public_business_info"})
    plans = a.plan(src, {}, NOW)
    assert [p.url for p in plans] == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=false"]
    res = a.parse(src, fetched(plans[0], load_sample("greenhouse/jobs.json")), NOW)
    assert [i.title for i in res.items] == ["Sales Development Representative", "Head of Growth", "Senior Backend Engineer"]
    sdr = res.items[0]
    assert sdr.kind == "hiring" and sdr.entities[0].key == "company:acme.example" and sdr.entities[0].name == "Acme Inc"
    assert sdr.attrs["location"] == "Lisbon, Portugal" and "content" not in sdr.attrs
    assert sdr.dates[0].kind == "posted" and sdr.published_at == sdr.dates[0].at
    assert res.items[2].published_at is not None  # falls back to updated_at


def test_a_job_open_in_several_places_keeps_them_all():
    """Ashby puts the first place in ``location`` and the rest in ``secondaryLocations``; Lever lists all in ``allLocations``."""
    ashby = json.loads(load_sample("ashby/jobs.json"))
    ashby["jobs"][0]["secondaryLocations"] = [{"location": "Serbia", "address": {"postalAddress": {"addressLocality": "STREET-MARKER"}}},
                                              {"location": "Lisbon, Portugal"}, {"address": {}}, {"location": "Poland"}]
    del ashby["jobs"][1]["secondaryLocations"]
    a = get_adapter("ashby")
    src = SourceConfig(name="ab", adapter="ashby", params={"boards": ["acme"]}, trust={"legal_basis": "public_business_info"})
    res = a.parse(src, fetched(a.plan(src, {}, NOW)[0], json.dumps(ashby)), NOW)
    assert [i.attrs["location"] for i in res.items[:2]] == ["Lisbon, Portugal; Serbia; Poland", "Remote"]  # each place once
    assert res.projection.field_validity == 1.0 and "STREET-MARKER" not in repr(res.items)

    lever = json.loads(load_sample("lever/postings.json"))
    lever[0]["categories"]["allLocations"] = ["Lisbon, Portugal", "Novi Sad"]
    del lever[1]["categories"]["allLocations"]
    v = get_adapter("lever")
    src = SourceConfig(name="lv", adapter="lever", params={"boards": ["acme"]}, trust={"legal_basis": "public_business_info"})
    res = v.parse(src, fetched(v.plan(src, {}, NOW)[0], json.dumps(lever)), NOW)
    assert [i.attrs["location"] for i in res.items[:2]] == ["Lisbon, Portugal; Novi Sad", "Remote"]


@pytest.mark.parametrize("name", ["ashby", "greenhouse", "lever"])
def test_one_board_written_without_a_list_is_one_board(name):
    """``boards: acme`` was read letter by letter, so strangers' boards ``a``, ``c``, ``m`` and ``e`` were asked for."""
    src = SourceConfig(name="x", adapter=name, params={"boards": "acme", "max_postings": 200}, trust={})
    (plan,) = get_adapter(name).plan(src, {}, NOW)
    assert "acme" in plan.url


def test_ashby_plan_and_parse():
    a = get_adapter("ashby")
    src = SourceConfig(name="ab", adapter="ashby",
                       params={"boards": ["acme", "Bad Board!", "../x"], "companies": {"acme": {"name": "Acme Inc", "domain": "acme.example"}}},
                       trust={"legal_basis": "public_business_info"})
    plans = a.plan(src, {}, NOW)
    assert [p.url for p in plans] == ["https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=false"]
    assert plans[0].key == "ashby:acme" and plans[0].max_bytes == 8_000_000
    res = a.parse(src, fetched(plans[0], load_sample("ashby/jobs.json")), NOW)
    # the unlisted posting is skipped and said so
    assert [i.title for i in res.items] == ["Sales Development Representative", "Head of Growth", "Senior Backend Engineer"]
    assert res.notes == ["acme: 1 unlisted posting(s) skipped"]
    assert res.projection.field_validity == 1.0
    sdr, growth, backend = res.items
    assert sdr.kind == "hiring" and sdr.entities[0].key == "company:acme.example" and sdr.entities[0].name == "Acme Inc"
    assert sdr.attrs == {"board": "acme", "company": "Acme Inc", "location": "Lisbon, Portugal",
                         "job_id": "00000001-aaaa-4bbb-8ccc-000000000001", "department": "Sales", "workplace": "OnSite",
                         "employment": "FullTime", "remote": False}
    assert sdr.url == "https://jobs.ashbyhq.com/acme/00000001-aaaa-4bbb-8ccc-000000000001"
    assert sdr.dates[0].kind == "posted" and sdr.published_at == sdr.dates[0].at
    assert growth.attrs["workplace"] == "RemoteFirst" and growth.attrs["remote"] is True  # a new type is kept, not invalid
    # a job link off Ashby's job host is replaced by the one built from board and id
    assert backend.url == "https://jobs.ashbyhq.com/acme/00000004-aaaa-4bbb-8ccc-000000000004"
    # the description is never declared, so never stored anywhere on the item
    assert all("DESCRIPTION-MARKER" not in repr(i) for i in res.items)


def test_ashby_drops_a_posting_without_a_valid_id():
    a = get_adapter("ashby")
    src = SourceConfig(name="ab", adapter="ashby", params={"boards": ["acme"]}, trust={"legal_basis": "public_business_info"})
    plan = a.plan(src, {}, NOW)[0]
    body = b'{"jobs": [{"id": "../../etc", "title": "X", "jobUrl": "https://jobs.ashbyhq.com/acme/x"}]}'
    res = a.parse(src, fetched(plan, body), NOW)
    assert res.items == [] and res.projection.dropped_rows == 1


def test_lever_plan_and_parse():
    a = get_adapter("lever")
    src = SourceConfig(name="lv", adapter="lever",
                       params={"boards": ["acme", "Bad Board!", "../x"], "companies": {"acme": {"name": "Acme Inc", "domain": "acme.example"}}},
                       trust={"legal_basis": "public_business_info"})
    plans = a.plan(src, {}, NOW)
    # two pages of 200 by default, each its own request and fetch-state key
    assert [p.url for p in plans] == ["https://api.lever.co/v0/postings/acme?mode=json&skip=0&limit=200",
                                      "https://api.lever.co/v0/postings/acme?mode=json&skip=200&limit=200"]
    assert [p.key for p in plans] == ["lever:acme:0", "lever:acme:200"] and plans[0].max_bytes == 8_000_000
    res = a.parse(src, fetched(plans[0], load_sample("lever/postings.json")), NOW)
    assert res.notes == [res.left_out] and "1 job left out" in res.left_out
    # the posting with a path-like id is dropped at projection
    assert [i.title for i in res.items] == ["Sales Development Representative", "Head of Growth", "Senior Backend Engineer", "Data Analyst"]
    assert res.projection.dropped_rows == 1
    sdr, growth, backend, analyst = res.items
    assert sdr.kind == "hiring" and sdr.entities[0].key == "company:acme.example" and sdr.entities[0].name == "Acme Inc"
    assert sdr.attrs == {"board": "acme", "company": "Acme Inc", "location": "Lisbon, Portugal",
                         "job_id": "00000001-aaaa-4bbb-8ccc-000000000001", "department": "Sales", "team": "SDR",
                         "workplace": "onsite", "employment": "Full-time", "country": "PT", "remote": False}
    assert sdr.url == "https://jobs.lever.co/acme/00000001-aaaa-4bbb-8ccc-000000000001"
    # createdAt is epoch milliseconds
    assert sdr.dates[0].kind == "posted" and sdr.published_at == sdr.dates[0].at == 1_790_845_200.0
    # no department: the team stands in; a null country stays empty
    assert growth.attrs["department"] == "Marketing" and growth.attrs["country"] is None and growth.attrs["remote"] is True
    # a job link off Lever's job host is replaced by the one built from site and id
    assert backend.url == "https://jobs.lever.co/acme/00000003-aaaa-4bbb-8ccc-000000000003"
    assert backend.attrs["remote"] is False and analyst.attrs["remote"] is None  # "unspecified" is not a no
    # descriptions, lists, salary and the apply link are never declared, so never stored anywhere on the item
    assert all("DESCRIPTION-MARKER" not in repr(i) and "/apply" not in repr(i) and "40000" not in repr(i) for i in res.items)


@pytest.mark.parametrize("given,pages", [(None, 2), (200, 1), (1000, 5), (1, 1), ("lots", 2), (99999, 10)])
def test_lever_max_postings_sets_the_pages(given, pages):
    params = {"boards": ["acme"]} | ({} if given is None else {"max_postings": given})
    src = SourceConfig(name="lv", adapter="lever", params=params, trust={"legal_basis": "public_business_info"})
    assert len(get_adapter("lever").plan(src, {}, NOW)) == pages


def test_lever_a_full_last_page_says_the_site_may_list_more():
    import json
    a = get_adapter("lever")
    src = SourceConfig(name="lv", adapter="lever", params={"boards": ["acme"]}, trust={"legal_basis": "public_business_info"})
    first, last = a.plan(src, {}, NOW)
    full = json.dumps([{"id": f"{n:08x}-aaaa-4bbb-8ccc-000000000000", "text": f"Job {n}",
                        "hostedUrl": f"https://jobs.lever.co/acme/{n}"} for n in range(200)]).encode()
    assert a.parse(src, fetched(first, full), NOW).notes == []  # a full page with a page after it is fine
    res = a.parse(src, fetched(last, full), NOW)
    assert len(res.items) == 200
    assert res.notes == ["acme: the last page read (201 to 400) is full, so the site may list more; "
                         "raise params.max_postings (now 400, at most 2000)"]


def test_hn_stories_followups_from_ids_only():
    a = get_adapter("hn")
    src = SourceConfig(name="hn", adapter="hn", params={"show_hn_queries": ["lead gen", "<bad>"]}, trust={"legal_basis": "public_business_info"})
    plans = a.plan(src, {}, NOW)
    assert [p.key for p in plans] == ["hn:whoishiring:latest", "hn:whoishiring:freelancer", "hn:show:lead gen"]
    res = a.parse(src, fetched(plans[1], load_sample("hn/freelancer_stories.json")), NOW)
    assert len(res.items) == 3 and all(i.kind == "thread" and i.tier == 2 for i in res.items)
    assert [f.key for f in res.followups] == ["hn:comments:45400001", "hn:comments:45400001:p1"]  # only the fresh freelancer thread, 210 comments
    assert res.followups[0].url == "https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_45400001&hitsPerPage=200&page=0"
    assert res.followups[0].schema == "hn_comment.v1"
    assert ("example.org", "https://example.org/old", "linked from HN story") in res.candidates


def test_hn_comments_classified_and_taint_scanned():
    a = get_adapter("hn")
    src = SourceConfig(name="hn", adapter="hn", trust={"legal_basis": "public_business_info"})
    plan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_45400001", key="hn:comments:45400001", schema="hn_comment.v1")
    res = a.parse(src, fetched(plan, load_sample("hn/comments.json")), NOW)
    by = {i.attrs["author"]: i for i in res.items}
    assert by["founder_a"].kind == "service_request" and by["founder_a"].attrs["classification"] == "SEEKING_FREELANCER"
    assert not by["founder_a"].tainted
    assert by["dev_b"].kind == "social" and by["dev_b"].attrs["classification"] == "SEEKING_WORK"
    assert by["spammer"].taint_severity == "high" and "prompt_injection" in by["spammer"].taint_codes
    assert by["ops_c"].taint_severity == "medium" and "shell_fragment" in by["ops_c"].taint_codes
    assert by["x"].attrs["classification"] == "UNCLEAR"  # small talk: dropped with a count at the storage gate
    assert all(i.tier == 3 for i in res.items)
    assert all(i.url.startswith("https://news.ycombinator.com/item?id=") for i in res.items)


def test_statuspage_known_hosts_only():
    a = get_adapter("statuspage")
    assert a.plan(SourceConfig(name="s", adapter="statuspage", params={"host": "status.evil.example"}), {}, NOW) == []
    src = SourceConfig(name="s", adapter="statuspage", params={"host": "status.claude.com", "provider": "anthropic"},
                       trust={"legal_basis": "public_business_info"})
    plans = a.plan(src, {}, NOW)
    assert plans[0].url == "https://status.claude.com/api/v2/summary.json"
    res = a.parse(src, fetched(plans[0], load_sample("statuspage/summary.json")), NOW)
    kinds = {(i.kind, i.title): i for i in res.items}
    inc = kinds[("incident", "Elevated error rates on the API")]
    assert inc.attrs["impact"] == "major" and inc.attrs["resolved"] is False and inc.attrs["provider"] == "anthropic"
    assert inc.url == "https://stspg.io/abc1" and {d.kind for d in inc.dates} == {"incident_started"}
    assert kinds[("incident", "Resolved earlier blip")].attrs["resolved"] is True
    assert kinds[("status_component", "API")].attrs["status"] == "degraded_performance"
    assert not any("incident_updates" in i.attrs for i in res.items)  # body text never read


def test_not_json_is_a_structure_finding():
    a = get_adapter("confs_tech")
    src = SourceConfig(name="c", adapter="confs_tech")
    plan = a.plan(src, {}, NOW)[0]
    res = a.parse(src, fetched(plan, b"<html>served as json</html>"), NOW)
    assert res.items == [] and [f.code for f in res.findings] == ["not_json"]


EVENT_HOSTS = ("pycon.example.com", "summit.example.org")  # the hosts an admitted Tier 1 dataset lists, as the scheduler hands them over
PLAN_PARAMS = {"host": "status.claude.com", "boards": ["acme"], "provider": "anthropic", "year": 2026, "topics": ["general"],
               "feeds": ["https://blog.example.com/feed.xml"], "ingredients": ["examplamine"]}


# Adapters whose hosts come from the source's reviewed trust block (careers sites) need that block to plan anything:
# name -> (params, trust.hosts). Hosts are the ones each platform's rule allows.
CAREERS_PLAN = {
    "eightfold": ({"host": "careers.example.com", "domain": "example.com", "query": "engineer"}, ["careers.example.com"]),
    "phenom": ({"host": "careers.example.org", "location": "Serbia"}, ["careers.example.org"]),
    "workday": ({"boards": [{"host": "acme.wd5.myworkdayjobs.com", "site": "AcmeCareers"}]}, ["acme.wd5.myworkdayjobs.com"]),
}


@pytest.mark.parametrize("name", sorted(all_adapters()))
def test_adapter_never_fetches_urls_from_content(name):
    """Every adapter in the registry plans fetches only on hosts that did not come from page content: its own fixed
    hosts, the hosts the person wrote into this source's params (feed), or, for the one adapter with a named
    exception, the event hosts the scheduler takes from an admitted dataset (event_sites; its same-site links are G17)."""
    from ninshubur.adapters.base import source_hosts
    from ninshubur.policy import host_of
    a = get_adapter(name)
    params, hosts = CAREERS_PLAN.get(name, (dict(PLAN_PARAMS), None))
    if a.spec.on_demand:   # a page source plans the one probe page a person names, on its own host
        params["probe_url"] = f"https://{sorted(a.spec.hosts)[0]}/a-page"
    src = SourceConfig(name=name, adapter=name, params=params, trust={} if hosts is None else {"hosts": hosts})
    state: dict = {}
    allowed = set(a.spec.hosts) | set(source_hosts(a, src))
    if a.spec.dynamic_hosts:  # event_sites: the one named exception
        assert name == "event_sites", f"{name} is dynamic-host but has no named exception here"
        state["events"] = [{"uid": f"e{i}", "url": f"https://{h}/", "title": "x", "start": NOW + 86400, "end": NOW + 2 * 86400}
                           for i, h in enumerate(EVENT_HOSTS)]
        allowed |= set(EVENT_HOSTS)
    plans = a.plan(src, state, NOW)
    assert plans, f"{name} planned nothing for these params, so this test would prove nothing"
    for plan in plans:
        assert host_of(plan.url) in allowed, f"{name} planned {plan.url}"


def test_hn_who_is_hiring_threads_and_comments():
    a = get_adapter("hn")
    src = SourceConfig(name="hn", adapter="hn", trust={"legal_basis": "public_business_info"})
    plan = a.plan(src, {}, NOW)[0]
    assert plan.key == "hn:whoishiring:latest" and "query=" not in plan.url
    res = a.parse(src, fetched(plan, load_sample("hn/whoishiring_stories.json")), NOW)
    # October + September "Who is hiring?" are fresh (< 45 d); "Who wants to be hired?" skipped; 2025 freelancer thread stale
    # one page per 200 comments: October has 450, September 500
    assert [f.key for f in res.followups] == ["hn:comments:49922569", "hn:comments:49922569:p1", "hn:comments:49922569:p2",
                                              "hn:comments:49522897", "hn:comments:49522897:p1", "hn:comments:49522897:p2"]
    assert res.followups[2].url.endswith("tags=comment,story_49922569&hitsPerPage=200&page=2")
    cplan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_49922569", key="hn:comments:49922569", schema="hn_comment.v1")
    res = a.parse(src, fetched(cplan, load_sample("hn/whoishiring_comments.json")), NOW)
    by = {i.attrs["author"]: i for i in res.items}
    acme = by["acme_cto"]
    assert acme.kind == "hiring" and acme.attrs["company"] == "Acme Inc" and acme.attrs["board"] == "acme-inc"
    assert set(acme.attrs["roles"]) >= {"sdr", "account executive", "sales"} and acme.entities[0].key == "company:acme-inc"
    assert acme.tier == 3 and not acme.tainted and acme.url.endswith("49922701")
    assert by["nimbus_hr"].kind == "hiring" and "growth" in by["nimbus_hr"].attrs["roles"]
    assert by["quietlabs"].kind == "social" and by["quietlabs"].attrs["classification"] == "OTHER"  # engineer role: no signal
    assert by["spammer"].taint_severity == "high" and "prompt_injection" in by["spammer"].taint_codes
    assert by["ops_d"].attrs["classification"] == "UNCLEAR" and by["ops_d"].taint_severity == "medium"  # no word of a company's ad
    assert by["x"].attrs["classification"] == "UNCLEAR"
    assert not any("@" in (i.attrs.get("company") or "") for i in res.items)  # no emails extracted


def test_hn_comment_pages_capped_and_built_from_ids():
    import json

    from ninshubur.adapters.hn import MAX_COMMENT_PAGES
    a = get_adapter("hn")
    src = SourceConfig(name="hn", adapter="hn", trust={"legal_basis": "public_business_info"})
    plan = a.plan(src, {}, NOW)[0]
    doc = json.loads(load_sample("hn/whoishiring_stories.json"))
    doc["hits"][0]["num_comments"] = 50_000
    doc["hits"][2]["num_comments"] = 0
    res = a.parse(src, fetched(plan, json.dumps(doc).encode()), NOW)
    keys = [f.key for f in res.followups]
    assert sum(k.startswith("hn:comments:49922569") for k in keys) == MAX_COMMENT_PAGES
    assert [k for k in keys if k.startswith("hn:comments:49522897")] == ["hn:comments:49522897"]  # no count: still one page
    assert all(f.url.startswith("https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_") for f in res.followups)


def test_hn_role_terms_param():
    a = get_adapter("hn")
    cplan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_49922569", key="hn:comments:49922569", schema="hn_comment.v1")
    src = SourceConfig(name="hn", adapter="hn", params={"role_terms": ["Engineer", "backend", "<b>bad</b>", "sales"]},
                       trust={"legal_basis": "public_business_info"})
    by = {i.attrs["author"]: i for i in a.parse(src, fetched(cplan, load_sample("hn/whoishiring_comments.json")), NOW).items}
    assert by["quietlabs"].kind == "hiring" and by["quietlabs"].attrs["roles"] == ["engineer", "backend"]
    assert by["acme_cto"].kind == "hiring" and by["acme_cto"].attrs["roles"] == ["sales"]
    assert by["nimbus_hr"].kind == "social"  # growth and marketing are no longer listed
    for empty in ([], ["<bad>"], "engineer"):  # nothing usable, or not a list: the built-in sales and growth terms
        src = SourceConfig(name="hn", adapter="hn", params={"role_terms": empty}, trust={"legal_basis": "public_business_info"})
        by = {i.attrs["author"]: i for i in a.parse(src, fetched(cplan, load_sample("hn/whoishiring_comments.json")), NOW).items}
        assert by["quietlabs"].kind == "social" and by["nimbus_hr"].kind == "hiring"


@pytest.mark.parametrize(("post", "company"), [
    # first lines of live posts, Oct to Dec 2026, whose record had the wrong company
    ("Full Stack Engineer | Ajax | NYC Onsite", None),
    ("Software Engineer, Platform | We're Hiring (100% US Remote)", None),
    ("Head of Global GTM + Regional Sales Partners | REMOTE (worldwide)", None),
    ("*No longer accepting new applications* Via Agentic | AI Engineer | Los Angeles, CA", None),
    ("*Confidential Healthcare AI Startup | Senior Full Stack Engineer | NYC*", "Confidential Healthcare AI Startup"),
    ("Don't Use This Code: https://dutc.io | Training & Consulting", "Don't Use This Code"),
    ("Apply here: https://tally.so/r/x Consumer Physical AI (stealth, robotics) | Mechatronics Engineer", "Consumer Physical AI (stealth, robotics)"),
    # names that hold a role word stay names
    ("Fortech Engineering | Full-Stack Software Developer", "Fortech Engineering"),
    ("Engineer.ai | Developer", "Engineer.ai"),
    ("Lead Bank | Software Engineer", "Lead Bank"),
    ("The Sales Developers | SDR", "The Sales Developers"),
    ("*Acme* | SDR", "Acme"),
    ("Acme Inc. | SDR | Remote", "Acme Inc."),
    ("Borealis Co. | SDR", "Borealis Co."),
    ("Cobalt Labs Ltd. | SDR", "Cobalt Labs Ltd."),
    ("Delta Corp. | SDR", "Delta Corp."),
    ("We build tools for Mexico. | SDR", None),
])
def test_company_of_never_gives_a_role_or_a_notice(post, company):
    from ninshubur.adapters.hn import company_of
    assert company_of(post) == company


def test_company_of():
    from ninshubur.adapters.hn import company_of
    assert company_of('Baserow ( <a href="https:&#x2F;&#x2F;baserow.io" rel="nofollow">https:&#x2F;&#x2F;baserow.io</a> ) | Backend') == "Baserow"
    assert company_of("Typify.dev (https://typify.dev) | Remote") == "Typify.dev"
    assert company_of("https://only-a-link.example | Remote") is None
    assert company_of("Acme Inc | SDR | Lisbon") == "Acme Inc"
    assert company_of("no pipes here") is None
    # a recruiter's post names the poster first; the company follows "@" in the second segment
    assert company_of("Jane Example | Talent Sourcer @ Acme | NYC (onsite)") == "Acme"
    assert company_of("Jane Example | Talent Sourcer @ Acme\n\nAcme builds things | more") == "Acme"
    assert company_of("Acme | jobs@acme.example | Remote") == "Acme"  # an address is not "@ Company"
    assert company_of("We are a small team looking for help with our sales process and more | SDR") is None
    assert company_of("Acme <b>Inc</b>​ | SDR") == "Acme Inc"


def test_reingest_applies_a_new_kind_and_logs_it(home):
    """A role term added later turns a stored 'social' comment into a hiring item on its next fetch."""
    from tests.conftest import Env, write_config
    write_config(home)
    env = Env(home, {})
    a = get_adapter("hn")
    cplan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_49922569", key="hn:comments:49922569", schema="hn_comment.v1")
    body = load_sample("hn/whoishiring_comments.json")
    src = env.cfg.sources["hn"]
    env.ingestor.ensure_source(src, a.spec)
    env.ingestor.ingest(src, a.spec, a.parse(src, fetched(cplan, body), NOW), fetched(cplan, body))
    kind = "SELECT id, kind, first_seen_at FROM items WHERE json_extract(attrs, '$.author')='quietlabs'"
    before = env.conn.execute(kind).fetchone()
    assert before["kind"] == "social"
    env.clock.advance(3600)
    wide = SourceConfig(name="hn", adapter="hn", params={"role_terms": ["engineer"]}, trust=src.trust)
    env.ingestor.ingest(wide, a.spec, a.parse(wide, fetched(cplan, body), NOW), fetched(cplan, body))
    after = env.conn.execute(kind).fetchone()
    assert after["kind"] == "hiring" and after["id"] == before["id"] and after["first_seen_at"] == before["first_seen_at"]
    change = env.conn.execute("SELECT old, new FROM item_changes WHERE item_id=? AND field='kind'", (after["id"],)).fetchall()
    assert [tuple(r) for r in change] == [("social", "hiring")]
