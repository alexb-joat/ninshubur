# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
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


# --- the patterns of the round 4 pick: stored items, independent sources, the grade, the window, deciding ---------
def test_results_rows_carry_the_stored_items_without_links(fixture_db):
    by = {r["name"]: r for r in _rows(fixture_db)}
    a = by["Alpha Labs"]
    assert a["items_total"] == 3 and [x["title"] for x in a["items"]] == ["Platform lead", "SRE", "Platform engineer"]
    assert a["items"][0] == {"id": a["items"][0]["id"], "source": "feed", "tier": None, "title": "Platform lead", "place": "Berlin",
                             "day": "2026-10-11", "copy": False}
    assert "http" not in json.dumps(a["items"]) and "url" not in a["items"][0]
    assert by["Beta Works"]["items_total"] == 1  # the held posting is not evidence


def test_results_site_of_is_the_registrable_part_of_the_host():
    assert results.site_of("https://api.ashbyhq.com/posting-api/x") == "ashbyhq.com"
    assert results.site_of("https://www.jobs.example.co.uk/a?b=1") == "example.co.uk"
    assert results.site_of("http://127.0.0.1:8000/x") == "127.0.0.1"
    assert results.site_of("") is None and results.site_of(None) is None and results.site_of("not a url") is None


def test_results_independent_sources_count_copies_of_one_post_once():
    post = {"title": "Robotics engineer", "text": "Build arms for small warehouses; Lisbon office; " * 3}
    first = {"id": 1, "source": "board", "url": "https://jobs.fern.example/42", "source_url": "https://api.board.example/fern",
             "first_seen_at": 1.0, **post}
    copy_by_link = {"id": 2, "source": "aggregator", "url": "https://jobs.fern.example/42/", "source_url": "https://agg.example/feed",
                    "first_seen_at": 2.0, "title": "Robotics Engineer (copy)", "text": "short"}
    copy_by_text = {"id": 3, "source": "mirror", "url": None, "source_url": "https://mirror.example/x", "first_seen_at": 3.0, **post}
    same_site = {"id": 4, "source": "board-html", "url": "https://jobs.fern.example/43", "source_url": "https://www.board.example/fern",
                 "first_seen_at": 4.0, "title": "Controls engineer", "text": "Other role"}
    other = {"id": 5, "source": "forum", "url": None, "source_url": "https://forum.example/item?id=9", "first_seen_at": 5.0,
             "title": "Fern | Lisbon | robotics engineers", "text": "onsite"}
    out = results.independent([other, same_site, copy_by_text, copy_by_link, first])
    assert out["copies"] == [2, 3] and out["posts"] == 3
    assert out["origins"] == ["board.example", "forum.example"]  # the same site twice counts once
    assert results.independent([first, copy_by_link, copy_by_text])["origins"] == ["board.example"]


def test_results_grade_letters_follow_the_low_end_of_the_agreement_interval():
    g = lambda low, n=12: results.letter({"low": low, "n": n})  # noqa: E731
    assert [g(0.85), g(0.8), g(0.61), g(0.4), g(0.2), g(0.19), g(0.0)] == ["A", "A", "B", "C", "D", "E", "E"]
    assert g(0.9, n=4) == "F" and results.letter({"low": None, "n": 0}) == "F"
    assert results.company_grade(["a", "b"], 2, {"a": "C", "b": "B"}) == {"letter": "B", "number": 1, "word": "confirmed",
                                                                          "independent": 2}
    assert results.company_grade(["a"], 1, {"a": "F"}) == {"letter": "F", "number": 3, "word": "one source", "independent": 1}
    assert results.company_grade([], 0, {})["number"] == 6
    assert all(f"{lt} from {round(floor * 100)}%" in results.GRADE_METHOD for lt, floor in results.LETTERS[:-1])


def test_results_a_source_name_longer_than_the_page_shows_is_still_graded(fixture_db, monkeypatch):
    long = "board-" + "x" * 70  # 76 characters: the page shows 60
    conn = connect(fixture_db)
    item(conn, "d1", long, "Delta Robotics", domain="delta.example")
    conn.commit()
    conn.close()
    monkeypatch.setattr(results, "scorecards", lambda conn, now, days: {"sources": [{"source": long, "grade": {"value": "B"}}]})
    status, out = results.build(fixture_db, "demo", NOW, 30)
    by = {r["name"]: r for r in out["rows"]}
    assert status == 200 and by["Delta Robotics"]["grade"]["letter"] == "B"
    assert by["Delta Robotics"]["evidence_sources"] == [long[:59] + "…"]  # cut for display only
    assert by["Alpha Labs"]["grade"]["letter"] == "F"


def test_results_rows_route_grades_each_company_and_takes_a_window(page):
    status, _, body = page.get("/api/results?profile=demo&window=7", headers={web.TOKEN_HEADER: page.site.token})
    out = json.loads(body)
    assert status == 200 and out["window"] == "7" and out["scorecards"]["window"]["days"] == 7
    by = {r["name"]: r for r in out["rows"]}
    # board and feed postings all link to jobs.example: one site, so one independent source; too few decisions for a letter
    assert by["Alpha Labs"]["grade"] == {"letter": "F", "number": 3, "word": "one source", "independent": 1}
    assert out["grade_method"] == results.GRADE_METHOD and out["labels"] == ["fit", "not_fit", "unsure"]
    status, _, body = page.get("/api/results?profile=demo&window=all", headers={web.TOKEN_HEADER: page.site.token})
    assert status == 200 and json.loads(body)["scorecards"]["window"]["days"] is None and json.loads(body)["window"] == "all"
    assert page.get("/api/results?profile=demo&window=90", headers={web.TOKEN_HEADER: page.site.token})[0] == 422


def _decide(page, payload):
    status, _, body = page.post("/api/decide", payload)
    return status, json.loads(body)


def test_results_decide_previews_then_records_it_as_the_cli_does(page, fixture_db):
    conn = connect(fixture_db)
    sid = suggestion(conn, keys(fixture_db, conn)["Gamma Cloud"], [], fp="fp-gamma-demo")
    conn.commit()
    conn.close()
    before = (fixture_db / "ninshubur.db").read_bytes()
    status, out = _decide(page, {"suggestion": sid, "decision": "dismiss"})
    assert status == 200 and out["written"] is False and out["status"] == "new" and out["title"] == f"Dismiss #{sid}?"
    assert any("no scorecard changes" in x for x in out["lines"])
    assert (fixture_db / "ninshubur.db").read_bytes() == before  # the preview writes nothing
    assert _decide(page, {"suggestion": sid, "decision": "dismiss", "confirm": True, "expect": "accepted"})[0] == 409  # stale
    status, out = _decide(page, {"suggestion": sid, "decision": "dismiss", "confirm": True, "expect": "new"})
    assert status == 200 and out["written"] is True and out["status"] == "dismissed"
    assert out["lines"][0].endswith(": dismissed.")  # the answer names the suggestion, not only its number
    conn = connect_readonly(fixture_db)
    try:
        assert conn.execute("SELECT status FROM suggestions WHERE id=?", (sid,)).fetchone()[0] == "dismissed"
        assert [tuple(r) for r in conn.execute("SELECT status FROM feedback WHERE suggestion_id=?", (sid,))] == [("dismissed",)]
    finally:
        conn.close()


def test_results_decide_names_the_sources_it_feeds_and_refuses_what_the_cli_refuses(page, fixture_db):
    conn = connect_readonly(fixture_db)
    held = conn.execute("SELECT id FROM suggestions WHERE status='held'").fetchone()[0]
    accepted = conn.execute("SELECT id FROM suggestions WHERE status='accepted'").fetchone()[0]
    conn.close()
    status, out = _decide(page, {"suggestion": held, "decision": "accept"})
    assert status == 409 and "held" in out["error"] and "review the source first" in out["error"]
    status, out = _decide(page, {"suggestion": accepted, "decision": "dismiss"})
    assert status == 200 and out["sources"] == ["board", "feed"] and "board, feed" in out["lines"][1]
    assert _decide(page, {"suggestion": 999, "decision": "accept"})[0] == 404
    assert _decide(page, {"suggestion": accepted, "decision": "maybe"})[0] == 422
    assert _decide(page, {"suggestion": "1", "decision": "accept"})[0] == 422


@pytest.mark.parametrize("decision,done", [("accept", "accepted"), ("dismiss", "dismissed")])
def test_results_decide_says_it_is_done_when_only_the_calendar_file_failed(page, fixture_db, monkeypatch, decision, done):
    from ninshubur.sinks import ics

    def refuse(path, data, **_):
        raise PermissionError(13, "Permission denied", str(path))

    conn = connect(fixture_db)
    sid = suggestion(conn, keys(fixture_db, conn)["Gamma Cloud"], [], fp="fp-gamma-demo")
    conn.execute("UPDATE suggestions SET deadline=? WHERE id=?", (NOW + DAY, sid))  # only a date makes a calendar entry
    conn.commit()
    conn.close()
    _, pre = _decide(page, {"suggestion": sid, "decision": decision})
    with monkeypatch.context() as m:
        m.setattr(ics, "write_private", refuse)
        status, out = _decide(page, {"suggestion": sid, "decision": decision, "confirm": True, "expect": pre["status"]})
    assert status == 200 and out["written"] is True and out["title"] == f"#{sid} {done}"
    assert "The decision is saved, but the calendar file timings.ics could not be written (Permission denied)" in out["lines"][-1]
    conn = connect_readonly(fixture_db)
    assert [r["status"] for r in conn.execute("SELECT status FROM suggestions WHERE id=?", (sid,))] == [done]
    conn.close()
    _, pre = _decide(page, {"suggestion": 1, "decision": "dismiss"})  # the next decision writes the whole file again
    status, out = _decide(page, {"suggestion": 1, "decision": "dismiss", "confirm": True, "expect": pre["status"]})
    assert status == 200 and "calendar" not in out["lines"][-1]
    assert ("fp-gamma-demo" in (fixture_db / "feeds" / "timings.ics").read_text(encoding="utf-8")) is (decision == "accept")


def test_results_decide_keeps_the_write_checks(page, fixture_db):
    payload = {"suggestion": 1, "decision": "dismiss", "confirm": True, "expect": "accepted"}
    assert page.post("/api/decide", payload, token=None)[0] == 403
    assert page.post("/api/decide", payload, origin="http://evil.example")[0] == 403
    assert page.post("/api/decide", payload, host="evil.example")[0] == 421
    assert page.get("/api/decide")[0] in (404, 405)


def test_results_page_files_are_served(page):
    for path, ctype in (("/static/results.js", "text/javascript"), ("/static/prompts.js", "text/javascript"),
                        ("/static/panels.js", "text/javascript"), ("/static/panels.css", "text/css")):
        status, head, _ = page.get(path)
        assert status == 200 and head["content-type"].startswith(ctype), path


def test_results_page_switch_reads_a_malformed_hash_as_the_overview():
    """``#%`` makes decodeURIComponent throw: the page switch decodes the hash only through a helper that can't."""
    import re
    import shutil
    import subprocess
    from pathlib import Path

    src = (Path(web.__file__).parent / "static" / "panels.js").read_text(encoding="utf-8")
    assert src.count("decodeURIComponent(") == 1 and src.count("location.hash.slice(1)") == 1
    helper = re.search(r"^ *const hashId = .*$", src, re.M)
    assert helper and "try {" in helper.group(0) and "catch (e) { return 'overview'; }" in helper.group(0)
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: the helper's text was checked, not run")
    script = "const location = { hash: '' };\n" + helper.group(0) + """
const out = [];
for (const h of ['#%', '#%E0%A4%A', '#results', '#pg%2Dprompts', '']) { location.hash = h; out.push(hashId()); }
console.log(JSON.stringify(out));"""
    got = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True)  # noqa: S603
    assert json.loads(got.stdout) == ["overview", "overview", "results", "pg-prompts", ""]


def test_results_page_files_draw_text_only_and_keep_the_policy(page):
    """The Prompts and Results pages put server text in as text nodes, link only to their own #pages, and need no inline style."""
    import re
    from pathlib import Path

    static = Path(web.__file__).parent / "static"
    for name in ("panels.js", "prompts.js", "results.js"):
        src = (static / name).read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", ".style.", "h('select'"):
            assert bad not in src, (name, bad)
        hrefs = re.findall(r"href: ([^,}]+)", src)
        assert all(x.strip().startswith("'#") for x in hrefs), (name, hrefs)  # never a URL taken from content
    index = (static / "index.html").read_text(encoding="utf-8")
    for section in ('id="pg-prompts" data-page="prompts"', 'id="pg-results" data-page="results"', 'id="pages"'):
        assert section in index
    status, head, _ = page.get("/")
    assert status == 200 and "style-src 'self';" in head["content-security-policy"] and "unsafe-inline" not in head["content-security-policy"]
