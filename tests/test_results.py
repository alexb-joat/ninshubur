"""The Results view: one row per company from a fixture database built here, and the route that serves it."""
from __future__ import annotations

import json

import pytest

from ninshubur import results, web
from ninshubur.companies import Resolver, companies
from ninshubur.db import connect, connect_readonly, j
from ninshubur.profiles import load_profiles
from tests.conftest import NOW, write_config
from tests.test_web import Page

DAY = 86400.0
PROFILES = """\
profiles:
  demo:
    keywords: [platform, kubernetes]
    qualify:
      question: Is this company a fit for a platform engineering pilot?
      labels: [fit, not_fit, unsure]
  other:
    keywords: [design]
"""


def item(conn, uid, source, company, *, domain=None, kind="hiring", title="Platform engineer", text="Kubernetes and Terraform",
         tainted=0, held=0, person=0, location="Lisbon", age_days=1.0) -> int:
    attrs = {"company": company, "location": location, "department": "Engineering"}
    if domain:
        attrs["domain"] = domain
    cur = conn.execute("""INSERT INTO items(uid, source, kind, title, text, url, first_seen_at, last_seen_at, attrs, tainted, held,
                                            person_data, legal_basis) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (uid, source, kind, title, text, f"https://jobs.example/{uid}", NOW - age_days * DAY, NOW, j(attrs), tainted,
                        held, person, "public_job_posting"))
    return int(cur.lastrowid)


def suggestion(conn, key, item_ids, *, profile="demo", status="new", held_reason=None, value=120.0, cost=20.0, conf=0.6,
               fp=None) -> int:
    evidence = [{"source": "board", "tier": 2, "values": {"title": "Platform engineer", "company": "Demo"}}]
    cur = conn.execute("""INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value,
                                                  est_cost, expires_at, status, held_reason, created_at, updated_at, entity_keys,
                                                  item_ids) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (fp or f"fp-{key}-{profile}", "hiring_signal_outreach", profile, "Demo is hiring: Platform engineer", j([]),
                        j(["title matches profile (platform)", "posted 2026-11-26 in Lisbon"]), j(evidence), conf, value, cost,
                        NOW + 30 * DAY, status, held_reason, NOW - DAY, NOW - DAY, j([key]), j(sorted(item_ids))))
    return int(cur.lastrowid)


def keys(home, conn) -> dict[str, str]:
    resolver = Resolver.load(None, load_profiles(home), home)
    return {c.name: c.key for c in companies(conn, resolver)}


@pytest.fixture
def fixture_db(home):
    """Three companies with usable postings, plus rows that must not become companies (tainted, person data, not hiring)."""
    write_config(home, {})
    (home / "profiles.yaml").write_text(PROFILES, encoding="utf-8")
    conn = connect(home)
    a1 = item(conn, "a1", "board", "Alpha Labs", domain="alpha.example", age_days=3,
              text="Kubernetes on call. Write to jobs@alpha.example or see https://alpha.example/apply")
    a2 = item(conn, "a2", "board", "Alpha Labs", domain="alpha.example", title="SRE", age_days=2)
    a3 = item(conn, "a3", "feed", "Alpha Labs", domain="alpha.example", title="Platform lead", location="Berlin", age_days=1)
    b1 = item(conn, "b1", "board", "Beta Works", domain="beta.example")
    b2 = item(conn, "b2", "board", "Beta Works", domain="beta.example", held=1)
    item(conn, "c1", "feed", "Gamma Cloud", domain="gamma.example")
    item(conn, "t1", "board", "Tainted Co", domain="tainted.example", tainted=1)
    item(conn, "p1", "board", "Person Co", domain="person.example", person=1)
    item(conn, "e1", "events", "Event Co", kind="event")
    k = keys(home, conn)
    suggestion(conn, k["Alpha Labs"], [a1, a2, a3], status="accepted", value=300.0, cost=25.0, conf=0.72)
    suggestion(conn, k["Beta Works"], [b1, b2], status="held", held_reason="a posting in the group is held")
    suggestion(conn, k["Gamma Cloud"], [], profile="other")  # another profile's suggestion is not this profile's row
    conn.execute("""INSERT INTO llm_runs(task, profile, slot, model, prompt_hash, started_at) VALUES
                    ('qualify', 'demo', 'local', 'qwen2.5:7b', 'h', ?)""", (NOW,))
    conn.execute("""INSERT INTO qualifications(run_id, profile, subject_key, subject_name, model, prompt_hash, evidence_hash,
                                               status, label, reason, created_at) VALUES (1,'demo',?,?,?,?,?,?,?,?,?)""",
                 (k["Alpha Labs"], "Alpha Labs", "qwen2.5:7b", "h", "e", "ok", "fit", "It runs Kubernetes in production.", NOW))
    conn.commit()
    conn.close()
    return home


def _rows(home, profile="demo"):
    conn = connect_readonly(home)
    try:
        return results.rows(profile, conn=conn, home=home)
    finally:
        conn.close()


def test_results_rows_one_row_per_company(fixture_db):
    out = _rows(fixture_db)
    names = [r["name"] for r in out]
    assert sorted(names) == ["Alpha Labs", "Beta Works", "Gamma Cloud"]  # no tainted, person-data or non-hiring company
    assert len({r["key"] for r in out}) == len(out) == 3
    assert names[0] == "Alpha Labs"  # suggested and worth most comes first


def test_results_rows_list_the_sources_behind_each_row(fixture_db):
    by = {r["name"]: r for r in _rows(fixture_db)}
    assert by["Alpha Labs"]["sources"] == ["board", "feed"]
    assert by["Beta Works"]["sources"] == ["board"]
    assert by["Gamma Cloud"]["sources"] == ["feed"]


def test_results_rows_carry_the_suggestion_and_the_qualify_answer(fixture_db):
    by = {r["name"]: r for r in _rows(fixture_db)}
    a = by["Alpha Labs"]
    assert a["status"] == "accepted" and a["suggested"] is True and a["postings"] == 3
    assert (a["confidence"], a["est_value_usd"], a["est_cost_usd"]) == (0.72, 300.0, 25.0)
    assert a["why"]["kind"] == "hiring_signal_outreach" and a["why"]["reasons"][0].startswith("title matches profile")
    assert a["why"]["evidence"][0] == {"source": "board", "tier": 2, "values": {"title": "Platform engineer", "company": "Demo"}}
    assert a["qualify"] == {"label": "fit", "status": "ok", "model": "qwen2.5:7b", "reason": "It runs Kubernetes in production.",
                            "error": None, "at": "2026-10-12"}
    assert a["held_reason"] is None
    b = by["Beta Works"]
    assert b["status"] == "open" and b["held_reason"] == "a posting in the group is held" and b["qualify"] is None
    g = by["Gamma Cloud"]
    assert g["status"] == "not suggested" and g["why"] is None and g["confidence"] is None and g["est_value_usd"] is None


def test_results_rows_description_comes_from_evidence_with_contacts_and_links_out(fixture_db):
    by = {r["name"]: r for r in _rows(fixture_db)}
    d = by["Alpha Labs"]["description"]
    assert d.startswith("Alpha Labs: 3 posting(s) seen between ") and "on board, feed." in d
    assert "Roles: Platform lead; SRE; Platform engineer." in d and "Places: Lisbon; Berlin." in d
    assert "jobs@alpha.example" not in d and "https://" not in d and "alpha.example/apply" not in d
    assert "1 more posting(s) are held." in by["Beta Works"]["description"]


def test_results_rows_reads_only(fixture_db):
    before = (fixture_db / "ninshubur.db").read_bytes()
    _rows(fixture_db)
    assert (fixture_db / "ninshubur.db").read_bytes() == before


def test_results_rows_other_profile_sees_its_own_suggestions(fixture_db):
    by = {r["name"]: r for r in _rows(fixture_db, "other")}
    assert by["Gamma Cloud"]["suggested"] is True and by["Alpha Labs"]["suggested"] is False


# --- the route ------------------------------------------------------------------------------------------
@pytest.fixture
def page(fixture_db):
    p = Page(fixture_db)
    yield p
    p.close()


def test_results_rows_route_serves_the_rows(page):
    status, _, body = page.get("/api/results?profile=demo", headers={web.TOKEN_HEADER: page.site.token})
    out = json.loads(body)
    assert status == 200 and out["profile"] == "demo" and out["profiles"] == ["demo", "other"] and len(out["rows"]) == 3


def test_results_rows_route_unknown_profile_is_404(page):
    status, _, body = page.get("/api/results?profile=nope", headers={web.TOKEN_HEADER: page.site.token})
    assert status == 404 and "unknown profile" in json.loads(body)["error"]


def test_results_rows_route_keeps_the_host_token_and_origin_checks(page):
    status, _, _ = page.get("/api/results?profile=demo", headers={web.TOKEN_HEADER: page.site.token}, host="evil.example")
    assert status == 421
    assert page.get("/api/results?profile=demo")[0] == 403
    assert page.get("/api/results?profile=demo", headers={web.TOKEN_HEADER: "wrong"})[0] == 403
    assert page.get("/api/results?profile=demo", headers={web.TOKEN_HEADER: page.site.token, "Origin": "http://evil.example"})[0] == 403
