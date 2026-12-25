# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The gold builder: pages come through the Fetcher (robots and all), land on disk by hash, pair with the sample's API
values without anything personal, and a second run asks for nothing that is already there. Synthetic pages only."""
from __future__ import annotations

import json

import pytest

from ninshubur.__main__ import App
from ninshubur.adapters.gold_pages import HOSTS
from ninshubur.db import connect, ledger_add, ledger_sum
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from tests.conftest import NOW, Seen, make_transport, public_resolver, trust, write_config

ROBOTS_OK = {"body": "User-agent: *\nAllow: /\n", "headers": {"Content-Type": "text/plain"}}
HTML = {"headers": {"Content-Type": "text/html; charset=utf-8"}}


class Clock:
    def __init__(self):
        self.t = NOW

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


def recs():
    return [
        A.Record("arxiv", "2001.00001", "https://arxiv.org/abs/2001.00001", "t",
                 {"primary_category": "cs.LG", "submitted": "2020-01-01", "versions": "1", "journal_ref": "", "doi": "",
                  "author_email": "someone@example.org"}),
        A.Record("arxiv", "2001.00002", "https://arxiv.org/abs/2001.00002", "t", {"primary_category": "cs.CL"}),
        A.Record("ted", "100-2026", "https://ted.europa.eu/en/notice/100-2026/html", "t",
                 {"buyer_country": "Poland", "buyer_country_code": "POL", "contact_name": "Jane Roe"}),
    ]


def page_sources(**over) -> dict:
    """One admitted page source per page host, as `ninshubur sources add` would have written them (probe pages are made up)."""
    return {f"gold-{s}": {"adapter": f"page_{s}", "params": {"probe_url": f"https://{h}/probe"},
                          "trust": trust(3, "gold_page.v1", "text/html", **over)} for s, h in HOSTS.items()}


def app_and_fetcher(home, tmp_path, routes, clock=None, extra=None, sources=None, admit=True):
    """The data folder's own App (its database, its logs) and a gold Fetcher on it. Pages go to ``<home>/gold``."""
    clock = clock or Clock()
    write_config(home, sources=page_sources() if sources is None else sources, extra=extra, admit=admit)
    app = App()
    seen = Seen()
    out = home / "gold"
    f = B.make_fetcher(app, transport=make_transport(routes, seen), resolve=public_resolver, sleep=clock.sleep, now=clock.now)
    OPEN.append(app)
    return f, out, seen


def build(f, records, out, **kw):
    return B.build(f, records, out, app=OPEN[-1], **kw)


OPEN: list = []


@pytest.fixture(autouse=True)
def _close_apps():
    yield
    while OPEN:
        OPEN.pop().conn.close()


def routes_ok(extra=None):
    r = {("arxiv.org", "/robots.txt"): ROBOTS_OK, ("ted.europa.eu", "/robots.txt"): ROBOTS_OK,
         ("arxiv.org", "/abs/2001.00001"): {"body": "<html><title>one</title></html>", **HTML},
         ("arxiv.org", "/abs/2001.00002"): {"body": "<html><title>two</title></html>", **HTML},
         ("ted.europa.eu", "/en/notice/100-2026/html"): {"body": "<html><body>notice</body></html>", **HTML}}
    r.update(extra or {})
    return r


def test_pages_stored_by_hash_and_paired_with_declared_api_values_only(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    s = build(f, recs(), out)
    pairs = B.read_pairs(out / "pairs.jsonl")
    assert [p["id"] for p in pairs] == ["2001.00001", "2001.00002", "100-2026"]
    assert all(p["status"] == 200 and p["error"] is None and p["sha256"] for p in pairs)
    for p in pairs:
        assert B.snapshot_path(out, p["sha256"]).read_bytes()
    text = (out / "pairs.jsonl").read_text()
    assert "someone@example.org" not in text and "Jane Roe" not in text and "contact_name" not in text
    assert pairs[2]["api"] == {"buyer_country": "Poland", "buyer_country_code": "POL"}
    assert {"v", "source", "id", "url", "final_url", "status", "fetched_at", "sha256"} <= set(pairs[0])
    assert s["hosts"]["arxiv.org"]["loaded"] == 2 and s["hosts"]["ted.europa.eu"]["requests"] == 1
    assert {c[0] for c in seen.calls} == {"arxiv.org", "ted.europa.eu"}


def test_second_run_fetches_nothing_that_is_on_disk(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    before = (out / "pairs.jsonl").read_text()
    f2, _, seen2 = app_and_fetcher(home, tmp_path, routes_ok())
    s = build(f2, recs(), out)
    assert seen2.calls == [] and s["already_on_disk"] == 3
    assert (out / "pairs.jsonl").read_text() == before


def test_a_failed_page_is_tried_again_and_the_loaded_one_is_kept(home, tmp_path):
    bad = routes_ok({("arxiv.org", "/abs/2001.00002"): {"status": 500, "body": "oops", **HTML}})
    f, out, _ = app_and_fetcher(home, tmp_path, bad)
    build(f, recs(), out)
    p = {x["id"]: x for x in B.read_pairs(out / "pairs.jsonl")}
    assert p["2001.00002"]["error"] == "http_500" and p["2001.00002"]["sha256"] is None and p["2001.00001"]["sha256"]
    f2, _, seen2 = app_and_fetcher(home, tmp_path, routes_ok())
    build(f2, recs(), out)
    assert [c[1] for c in seen2.calls if c[1].startswith("/abs")] == ["/abs/2001.00002"]
    assert all(x["sha256"] for x in B.read_pairs(out / "pairs.jsonl"))


def test_robots_refusal_is_recorded_and_the_source_is_left_alone(home, tmp_path):
    r = routes_ok({("arxiv.org", "/robots.txt"): {"body": "User-agent: *\nDisallow: /abs/\n",
                                                   "headers": {"Content-Type": "text/plain"}}})
    f, out, seen = app_and_fetcher(home, tmp_path, r)
    s = build(f, recs(), out)
    p = {x["id"]: x for x in B.read_pairs(out / "pairs.jsonl")}
    assert p["2001.00001"]["error"] == "refused:robots_disallow" and p["2001.00001"]["sha256"] is None
    assert p["2001.00002"]["error"].startswith("skipped:")
    assert not [c for c in seen.calls if c[1].startswith("/abs")]            # nothing asked past the refusal
    assert p["100-2026"]["sha256"]                                           # the other source went on
    h = s["hosts"]["arxiv.org"]
    assert h["refused"] == {"robots_disallow": 1} and h["skipped"] == 1 and "left alone" in h["note"]


def test_three_walls_in_a_row_leave_the_source_alone(home, tmp_path):
    rs = [A.Record("arxiv", f"2001.0000{i}", f"https://arxiv.org/abs/2001.0000{i}", "t", {}) for i in range(1, 6)]
    r = {("arxiv.org", "/robots.txt"): ROBOTS_OK}
    r.update({("arxiv.org", f"/abs/2001.0000{i}"): {"status": 403, "body": "no", **HTML} for i in range(1, 6)})
    f, out, seen = app_and_fetcher(home, tmp_path, r)
    s = build(f, rs, out)
    assert len([c for c in seen.calls if c[1].startswith("/abs")]) == 3
    assert s["hosts"]["arxiv.org"]["skipped"] == 2 and "403" in s["hosts"]["arxiv.org"]["note"]


def test_off_host_redirect_and_wrong_content_type_are_not_pages(home, tmp_path):
    rs = [A.Record("greenhouse", "1", "https://job-boards.greenhouse.io/acme/jobs/1", "t", {}),
          A.Record("greenhouse", "2", "https://job-boards.greenhouse.io/acme/jobs/2", "t", {})]
    r = {("job-boards.greenhouse.io", "/robots.txt"): ROBOTS_OK,
         ("job-boards.greenhouse.io", "/acme/jobs/1"): {"status": 302, "headers": {"Location": "https://careers.acme.example/x"}, "body": ""},
         ("job-boards.greenhouse.io", "/acme/jobs/2"): {"body": "{}", "headers": {"Content-Type": "application/json"}}}
    f, out, _ = app_and_fetcher(home, tmp_path, r)
    build(f, rs, out)
    p = B.read_pairs(out / "pairs.jsonl")
    assert "off_host_redirect" in p[0]["error"] and "content_type_mismatch" in p[1]["error"]
    assert not (out / "pages").exists() or not list((out / "pages").iterdir())


def test_a_url_that_is_not_the_sources_page_shape_is_not_asked_for(home, tmp_path):
    rs = [A.Record("arxiv", "x", "https://arxiv.org/abs/../../evil", "t", {}),
          A.Record("ted", "y", "https://elsewhere.example/en/notice/1-2026/html", "t", {}),
          A.Record("mystery", "z", "https://arxiv.org/abs/2001.00001", "t", {})]
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, rs, out)
    p = B.read_pairs(out / "pairs.jsonl")
    assert [x["error"].split(":")[0] for x in p] == ["refused", "refused", "skipped"]
    assert seen.calls == []


def test_stop_file_ends_the_run_before_any_request(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    (home / "STOP").write_text("by test\n")
    s = build(f, recs(), out)
    assert seen.calls == [] and "STOP" in " ".join(h["note"] for h in s["hosts"].values())


def test_dry_run_and_only_and_limit(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    todo, done = B.plan(recs(), out, {"arxiv"}, 1)
    assert {k: len(v) for k, v in todo.items()} == {"arxiv": 1} and done == 0
    assert B.expected_seconds(todo) == 15.0
    assert seen.calls == []


def test_summary_is_valid_json_lines(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    line = (out / "build-summary.jsonl").read_text().splitlines()[-1]
    assert set(json.loads(line)) == {"at", "wall_s", "already_on_disk", "hosts"}
    rows = B.format_summary(json.loads(line)).splitlines()[3:]  # under the wall time, an empty line and the header
    assert [r.split()[0] for r in rows] == ["arxiv.org", "ted.europa.eu"]


# ---------------------------------------------------------------------------------- one budget, one fetch log (G11, G36)

def page_lines(home):
    from ninshubur.logs import read_jsonl
    return [d for d in read_jsonl(home / "logs" / "fetch.jsonl") if "/abs/" in (d.get("url") or "") or "/notice/" in (d.get("url") or "")]


def test_a_gold_run_spends_the_data_folders_byte_budget(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    before = f.bytes_today()
    build(f, recs(), out)
    spent = len(b"<html><title>one</title></html>") + len(b"<html><title>two</title></html>") + len(b"<html><body>notice</body></html>")
    assert before == 0 and f.bytes_today() == spent
    other = connect(home)                                   # the daemon's own view of the same database
    try:
        assert ledger_sum(other, "bytes", 0) == spent
    finally:
        other.close()


def test_a_request_past_the_daily_budget_is_refused_before_it_is_sent(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok(), extra={"budgets": {"daily_bytes": 1000}})
    ledger_add(OPEN[-1].conn, "bytes", 1000, "daemon", NOW)  # the daemon already spent the day's budget
    s = build(f, recs(), out)
    assert seen.calls == []
    p = B.read_pairs(out / "pairs.jsonl")
    assert [x["error"].split(":")[0] for x in p] == ["refused", "skipped", "refused"]
    assert p[0]["error"] == "refused:byte_budget" and s["hosts"]["arxiv.org"]["refused"] == {"byte_budget": 1}


def test_the_data_folders_fetch_log_gains_one_line_per_page_request(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    lines = page_lines(home)
    assert sorted(d["url"] for d in lines) == sorted(r.url for r in recs())
    assert all(d["status"] == 200 and d["bytes"] > 0 for d in lines)


def test_gold_build_takes_no_crawl_lock_and_runs_while_a_crawl_holds_it(home, tmp_path):
    """Like `look` and `lookup` (row G45): it neither takes the lock nor waits for it; the shared clock spaces it (G44)."""
    from ninshubur import lockfile
    from ninshubur.schedule import CRAWL_LOCK, CrawlBusy
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    with lockfile.held(home / CRAWL_LOCK, CrawlBusy):          # the daemon is crawling right now
        s = build(f, recs(), out)
    assert s["hosts"]["arxiv.org"]["loaded"] == 2
    assert not (home / CRAWL_LOCK).exists()                    # and it left no lock of its own behind


def test_no_home_folder_or_ledger_of_gold_s_own_appears_under_the_output(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    assert sorted(p.name for p in out.iterdir()) == ["build-summary.jsonl", "pages", "pairs.jsonl"]
    assert not list(out.rglob("*.db")) and not list(out.rglob("fetch.jsonl"))


# ----------------------------------------------------------------------- minor findings 4, 6 and 8 (the review of 10 Dec)

def test_an_error_in_one_source_is_reported_the_others_finish_and_the_exit_code_is_not_zero(home, tmp_path, monkeypatch):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    real = B.pages.store

    def full_disk(o, body):
        if b"<title>" in body:                   # the arXiv pages; the TED page still saves
            raise OSError(28, "No space left on device")
        return real(o, body)

    monkeypatch.setattr(B.pages, "store", full_disk)
    s = build(f, recs(), out)
    arxiv, ted = s["hosts"]["arxiv.org"], s["hosts"]["ted.europa.eu"]
    assert "OSError" in arxiv["error"] and "No space left" in arxiv["error"] and "ended on an error" in arxiv["note"]
    assert ted["loaded"] == 1 and ted["error"] == ""                        # the other source went on to the end
    p = {x["id"]: x for x in B.read_pairs(out / "pairs.jsonl")}
    assert p["2001.00001"]["sha256"] is None and p["2001.00002"]["error"].startswith("skipped: arxiv ended on an error")
    assert B.exit_code(s) == 1 and "ERROR: OSError" in B.format_summary(s)


def test_a_run_with_no_error_exits_zero_and_a_missing_source_exits_two(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    s = build(f, recs(), out)
    assert B.exit_code(s) == 0
    f2, _, _ = app_and_fetcher(home, tmp_path, routes_ok(), sources={})
    assert B.exit_code(build(f2, recs(), home / "gold" / "no-sources")) == 2


def test_a_same_site_redirect_to_another_kind_of_address_is_not_stored_as_the_records_page(home, tmp_path):
    r = routes_ok({("arxiv.org", "/abs/2001.00001"): {"status": 302, "headers": {"Location": "https://arxiv.org/login"}, "body": ""},
                   ("arxiv.org", "/login"): {"body": "<html><title>sign in</title></html>", **HTML}})
    f, out, _ = app_and_fetcher(home, tmp_path, r)
    s = build(f, recs(), out)
    p = {x["id"]: x for x in B.read_pairs(out / "pairs.jsonl")}
    assert p["2001.00001"]["sha256"] is None and "final_url_shape" in p["2001.00001"]["error"]
    assert p["2001.00001"]["final_url"] == "https://arxiv.org/abs/2001.00001"          # the address shown is the one asked for
    assert p["2001.00002"]["sha256"]                                                    # the next record is unaffected
    assert s["hosts"]["arxiv.org"]["failed"] == {"final_url_shape": 1}
    assert len(list((out / "pages").iterdir())) == 2


def test_a_redirect_to_another_address_of_the_same_shape_is_kept(home, tmp_path):
    r = routes_ok({("arxiv.org", "/abs/2001.00001"): {"status": 301, "headers": {"Location": "https://arxiv.org/abs/2001.00001v2"}, "body": ""},
                   ("arxiv.org", "/abs/2001.00001v2"): {"body": "<html><title>v2</title></html>", **HTML}})
    f, out, _ = app_and_fetcher(home, tmp_path, r)
    build(f, recs(), out)
    p = {x["id"]: x for x in B.read_pairs(out / "pairs.jsonl")}
    assert p["2001.00001"]["sha256"] and p["2001.00001"]["final_url"].endswith("2001.00001v2")


def test_requests_counts_only_requests_that_were_sent(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok(), extra={"budgets": {"daily_bytes": 1000}})
    ledger_add(OPEN[-1].conn, "bytes", 1000, "daemon", NOW)
    s = build(f, recs(), out)
    assert seen.calls == [] and all(h["requests"] == 0 for h in s["hosts"].values())     # refused before anything was sent


def test_requests_counts_the_sent_ones_and_not_the_refused_ones_in_one_run(home, tmp_path):
    """Mixed, one host: a page that is loaded, then one that redirects to a target robots.txt refuses (the request answered
    with the redirect had gone out, so it counts), and the record after it, which is left alone and sends nothing."""
    robots = {"body": "User-agent: *\nDisallow: /abs/2001.00099\n", "headers": {"Content-Type": "text/plain"}}
    r = routes_ok({("arxiv.org", "/robots.txt"): robots,
                   ("arxiv.org", "/abs/2001.00001"): {"status": 301, "headers": {"Location": "https://arxiv.org/abs/2001.00099"}, "body": ""},
                   ("arxiv.org", "/abs/2001.00003"): {"body": "<html><title>three</title></html>", **HTML}})
    mk = lambda n: A.Record("arxiv", f"2001.0000{n}", f"https://arxiv.org/abs/2001.0000{n}", "t", {})   # noqa: E731
    f, out, seen = app_and_fetcher(home, tmp_path, r)
    s = build(f, [mk(3), mk(1), mk(2)], out)
    arxiv = s["hosts"]["arxiv.org"]
    assert [c[1] for c in seen.calls if c[1].startswith("/abs")] == ["/abs/2001.00003", "/abs/2001.00001"]   # what really went out
    assert arxiv["requests"] == 2 and arxiv["loaded"] == 1
    assert arxiv["refused"] == {"robots_disallow": 1} and arxiv["skipped"] == 1


def test_a_robots_refusal_and_a_normal_run_count_their_page_requests(home, tmp_path):
    r = routes_ok({("arxiv.org", "/robots.txt"): {"body": "User-agent: *\nDisallow: /abs/\n", "headers": {"Content-Type": "text/plain"}}})
    f2, out2, seen2 = app_and_fetcher(home, tmp_path, r)
    s2 = build(f2, recs(), home / "gold" / "second")
    assert s2["hosts"]["arxiv.org"]["requests"] == 0 and s2["hosts"]["arxiv.org"]["refused"] == {"robots_disallow": 1}
    assert not [c for c in seen2.calls if c[1].startswith("/abs")]
    assert s2["hosts"]["ted.europa.eu"]["requests"] == 1


def test_a_normal_run_counts_one_request_per_page(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    s = build(f, recs(), out)
    assert s["hosts"]["arxiv.org"]["requests"] == 2 and s["hosts"]["ted.europa.eu"]["requests"] == 1


@pytest.mark.skipif(__import__("os").name == "nt", reason="file modes are POSIX")
def test_the_disagreements_file_and_the_sheet_are_readable_by_the_user_only(home, tmp_path):
    from ninshubur.__main__ import main
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    build(f, recs(), out)
    sample = out / "sample.jsonl"
    A.write_sample(sample, recs())
    assert main(["eval-extract", "--pairs", str(out / "pairs.jsonl")]) == 0
    assert main(["gold", "sheet", "--sample", str(sample)]) == 0
    files = [out / "eval-extract-disagreements.jsonl", *out.glob("sheet-*.html")]
    assert len(files) == 2
    for p in files:
        assert oct(p.stat().st_mode & 0o777) == oct(0o600), p.name



# ---------------------------------------------------------------------------------- repeated and changed samples

def test_limited_runs_get_past_the_records_that_fail(home, tmp_path):
    ids = [f"2001.0000{n}" for n in (1, 2, 3, 4)]
    records = [A.Record("arxiv", i, f"https://arxiv.org/abs/{i}", "t", {"primary_category": "cs.LG"}) for i in ids]
    routes = routes_ok({("arxiv.org", f"/abs/{i}"): {"status": 404} for i in ids[:2]})
    routes.update({("arxiv.org", f"/abs/{i}"): {"body": f"<title>{i}</title>", **HTML} for i in ids[2:]})
    f, out, seen = app_and_fetcher(home, tmp_path, routes)
    build(f, records, out, limit=2)
    f2, _, again = app_and_fetcher(home, tmp_path, routes)
    build(f2, records, out, limit=2)
    assert [bool(p["sha256"]) for p in B.read_pairs(out / "pairs.jsonl")] == [False, False, True, True]
    assert [c[1] for c in seen.calls + again.calls if c[1].startswith("/abs/")] == [f"/abs/{i}" for i in ids]


def test_a_new_address_for_the_same_record_is_fetched(home, tmp_path):
    def rec(v, value):
        return [A.Record("arxiv", "2001.00001", f"https://arxiv.org/abs/2001.00001{v}", "t", {"journal_ref": value}),
                A.Record("arxiv", "2001.00002", f"https://arxiv.org/abs/2001.00002{v}", "t", {"journal_ref": value})]
    routes = routes_ok({("arxiv.org", f"/abs/2001.0000{n}{v}"): {"body": f"<title>{v}</title>", **HTML}
                        for n in (1, 2) for v in ("v1", "v2")})
    f, out, _ = app_and_fetcher(home, tmp_path, routes)
    build(f, rec("v1", "Old 1"), out)
    f2, _, _ = app_and_fetcher(home, tmp_path, routes)
    build(f2, rec("v2", "New 2"), out, limit=1)
    first, second = B.read_pairs(out / "pairs.jsonl")
    assert (first["url"][-2:], first["api"]["journal_ref"]) == ("v2", "New 2")
    # not reached yet: the old page stays beside the values it was fetched with, never beside the new ones
    assert (second["url"][-2:], second["api"]["journal_ref"]) == ("v1", "Old 1")
