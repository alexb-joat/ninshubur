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
    assert "arxiv.org" in B.format_summary(json.loads(line))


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

