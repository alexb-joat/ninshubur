# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Edge values in a user policy.yaml: 0, -1 and a fraction on every "min" and "max" key.

Each case ends one of three ways. A value that would loosen the shipped one is ignored with a note, as before. A
tighter value outside the key's range (``policy.RANGES``) is refused. Any other value is taken, and then the code
that reads the key runs with it, raises nothing, and lets through no more than it does with the shipped policy: each
probe below calls that code and returns how much it lets through (a count of sample inputs it accepts, or the limit
as the reading object holds it), so a bigger number is looser.
"""
from __future__ import annotations

import math
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from ninshubur.policy import MERGE_RULES, RANGES, SHIPPED, Policy, _get
from tests.conftest import NOW, public_resolver
from tests.conftest import trust as make_trust

SHIPPED_DATA = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
BOUNDED = [p for p, rule in MERGE_RULES.items() if rule in ("min", "max")]


def nested(path: tuple[str, ...], value) -> dict:
    out: dict = {}
    cur = out
    for k in path[:-1]:
        cur = cur.setdefault(int(k) if k.isdigit() else k, {})
    cur[path[-1]] = value
    return out


def edge_values(path: tuple[str, ...]) -> list:
    return [0, -1, 7.5 if RANGES[path].whole else 0.5]


def verdict(path: tuple[str, ...], value) -> tuple[str, float]:
    """What policy.py should do with ``value``: ("ignored" | "refused" | "taken", the value it would take)."""
    s, u, rng = float(_get(SHIPPED_DATA, path)), float(value), RANGES[path]
    if MERGE_RULES[path] == "min" and u > s or MERGE_RULES[path] == "max" and u < s:
        return "ignored", s
    v = float(int(u)) if rng.whole else u
    return ("taken" if rng.holds(v) else "refused"), v


CASES = [pytest.param(p, v, id=f"{'.'.join(p)}={v}") for p in BOUNDED if p in RANGES for v in edge_values(p)]


# --- the readers ---------------------------------------------------------------------------------------------------
def _cfg(p, home):
    from ninshubur.config import load_config
    return load_config(home, policy=p)


def _404(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404)


def _fetcher(p, home):
    from ninshubur.db import connect
    from ninshubur.fetch import Fetcher
    return Fetcher(connect(home), p, _cfg(p, home), home, transport=httpx.MockTransport(_404), resolve=public_resolver)


def _gate(p, home):
    from ninshubur.explorer import store
    from ninshubur.explorer.gate import ExplorerGate
    return ExplorerGate(store.connect(home), p, _cfg(p, home), home, transport=httpx.MockTransport(_404),
                        resolve=public_resolver, now=lambda: NOW)


def _frontier(p, home):
    from ninshubur.explorer import store
    from ninshubur.explorer.frontier import Frontier
    return Frontier(store.connect(home), p, home, now=lambda: NOW)


def _limits(p, home):
    from ninshubur.explorer.frontier import Limits
    return Limits.from_policy(p)


def offered_urls(p, home) -> int:
    """URLs of several lengths, depths, query sizes and years, at 0 to 3 hops: how many the frontier would queue."""
    fr = _frontier(p, home)
    urls = ["https://ex.org/", "https://ex.org/a/b/c", "https://ex.org/a/b/c/d/e", "https://ex.org/news/2026/talk",
            "https://ex.org/news/2027/talk", "https://ex.org/list?a=1&b=2&c=3", "https://ex.org/" + "x" * 300]
    return sum(fr.offer(u, depth=d, dry_run=True).queued for u in urls for d in range(4))


def hosts_queued(p, home) -> int:
    fr = _frontier(p, home)
    return sum(fr.offer(f"https://{h}.ex.org/page").queued for h in "abcdef")


def same_shape_queued(p, home) -> int:
    fr = _frontier(p, home)
    return sum(fr.offer(f"https://ex.org/item/{i}").queued for i in range(12))


def pages_before_no_yield_stop(p, home) -> int:
    fr = _frontier(p, home)
    for i in range(40):
        url = f"https://ex.org/{chr(97 + i % 26)}{chr(97 + i // 26)}"
        assert fr.offer(url).queued
        if fr.record(url, status=404, useful=False):
            return i
    return 40


def links_followed(p, home) -> int:
    from ninshubur.explorer.cycle import Line, _follow
    from ninshubur.explorer.sandbox import Page
    page = Page(title="", description="", lang="", links=[f"https://ex.org/{chr(97 + i)}" for i in range(26)],
                hidden_links=0, records=[])
    line = Line(url="https://ex.org/", code="")
    _follow(_frontier(p, home), page, {"depth": 0, "url": "https://ex.org/"}, line, _limits(p, home))
    return line.links_offered


def yield_hops_allowed(p, home) -> int:
    """Hops past ``max_hops`` that a page which brought a new record gets, out of three asked for."""
    from ninshubur.explorer import yields
    fr = _frontier(p, home)
    yields.remember(fr.conn, "ex.org", "https://ex.org/", ["k"], 0)
    return sum(fr.offer(f"https://ex.org/{d}", depth=fr.limits.max_hops + d, found_from="https://ex.org/", dry_run=True).queued
               for d in (1, 2, 3))


def recents_not_stopped(p, home) -> int:
    """Sets of 10 page fingerprints, from all alike to all far apart: how many the near-duplicate stop lets pass."""
    fr = _frontier(p, home)
    far = [0x0123456789ABCDEF, 0xFEDCBA9876543210, 0x0F0F0F0F0F0F0F0F, 0xF0F0F0F0F0F0F0F0, 0x3333333333333333,
           0xCCCCCCCCCCCCCCCC, 0x5555555555555555, 0xAAAAAAAAAAAAAAAA, 0x00000000FFFFFFFF, 0xFFFFFFFF00000000]
    sets = [[far[0] ^ (1 << b) for b in range(k)] + far[k:] for k in range(0, 11, 2)]
    return sum(fr._dup_stop([format(h, "016x") for h in s]) is None for s in sets)


def probes_before_stop(p, home) -> int:
    fr = _frontier(p, home)
    assert fr.offer("https://ex.org/").queued
    for i in range(1, 10):
        if fr.note_probe_miss("ex.org", "no answer"):
            return i
    return 10


def sandbox_limits(field):
    def probe(p, home):
        from ninshubur.explorer.sandbox import Sandbox, SandboxError, limits_from
        lim = limits_from(_limits(p, home))
        if shutil.which("bwrap"):
            try:
                Sandbox(lim).run("print(1)")
            except SandboxError:
                pass  # the sandbox's own verdict on a page (timeout, memory, can't start); any other exception fails
        return getattr(lim, field)
    return probe


def tripwire_probe(field):
    def probe(p, home):
        from ninshubur.explorer import tripwire
        lim = _limits(p, home)
        assert tripwire.check(home, lim, now=NOW) is None  # no attempt logged: nothing trips
        return getattr(lim, field) * (-1 if field == "tripwire_window_s" else 1)
    return probe


def admission(criterion, field, values):
    def probe(p, home):
        trust = make_trust(2, "confs_tech.v1")
        spec = SimpleNamespace(hosts=("ex.org",), questions=("q",), needs_key_env=None)
        return sum(next(c for c in p.admission_check(trust, spec, {"status": 200, field: v, "schema_known": True},
                                                     now=NOW) if c.criterion == criterion).ok for v in values)
    return probe


def derived_links_allowed(p, home) -> int:
    dl = p.get("fetch", "derived_links")
    term = (dl.get("path_terms") or ["events"])[0]
    adapter = dl["allowed_adapters"][0]
    return sum(p.allow_derived_link(f"https://ex.org/{term}" + ("?" + "q" * n if n else ""), base_url="https://ex.org/",
                                    adapter=adapter) is None for n in (0, 5, 50, 150))


def derived_links_per_page(p, home) -> int:
    """How many links found on one page the gate lets through, out of ten that pass every other check."""
    dl = p.get("fetch", "derived_links")
    term, adapter = (dl.get("path_terms") or ["events"])[0], dl["allowed_adapters"][0]
    return sum(p.allow_derived_link(f"https://ex.org/{term}/{n}", base_url="https://ex.org/", adapter=adapter, already=n)
               is None for n in range(10))


def not_quarantined(field):
    """Sources at several reputations with no taint event: how many stay out of quarantine (or out of suspect)."""
    def probe(p, home):
        from ninshubur.db import connect
        from ninshubur.ingest import Ingestor
        conn = connect(home)
        ing = Ingestor(conn, p, _cfg(p, home), home, now=lambda: NOW)
        ok = 0
        for i, rep in enumerate((0.1, 0.3, 0.5, 0.7, 0.9)):
            name = f"s{i}"
            conn.execute("INSERT INTO sources(name, adapter, kind, tier, reputation, interval_s, base_interval_s, "
                         "max_interval_s, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (name, "confs_tech", "events", 2, rep, 3600, 3600, 86400, NOW, NOW))
            ok += ing._reevaluate_health(name) == "ok" if field == "suspect_below" else \
                ing._reevaluate_health(name) != "quarantined"
        return ok
    return probe


def structure_not_flagged(p, home) -> int:
    from ninshubur import detectors
    data: object = 1
    samples = []
    for _ in range(6):
        samples.append(data)
        data = {"a": data}
    return sum(not detectors.check_structure(s, max_depth=int(p.get("detectors", "max_depth"))) for s in samples)


def text_not_flagged(p, home) -> int:
    from ninshubur import detectors
    det = p.get("detectors")
    return sum(not detectors.scan_text("see " + "QUJD" * n + " here", base64_run_min=int(det["base64_run_min"]),
                                       lookalike_max_distance=int(det["lookalike_max_distance"])) for n in (5, 15, 30, 60))


def lookalikes_not_flagged(p, home) -> int:
    from ninshubur import detectors
    d = int(p.get("detectors", "lookalike_max_distance"))
    return sum(not detectors.is_lookalike(h, {"github.com"}, d) for h in ("githab.com", "gitlab.com", "example.org"))


def drift_not_flagged(p, home) -> int:
    from ninshubur.schemas import Projection
    ratio = float(p.get("detectors", "schema_violation_ratio"))
    return sum(not Projection(checked=10, violations=v).drift(ratio) for v in range(11))


def sweep_probe(field, gold=False):
    def probe(p, home):
        from ninshubur import erase
        from ninshubur.db import connect
        conn = connect(home)
        assert erase.sweep_if_due(conn, p, NOW, home=home if gold else None) is not None
        if field == "sweep_every_s":
            every = float(p.get("retention", "sweep_every_s"))
            assert erase.sweep_if_due(conn, p, NOW + every - 1) is None
            return every
        return int(p.get("retention", field))
    return probe


def suggester_threshold(p, home) -> float:
    from ninshubur.analyze.suggest import Suggester
    return Suggester(_fetcher(p, home).conn, p, _cfg(p, home), {}, now=lambda: NOW, home=home).corroboration_usd


def confidence(tier):
    def probe(p, home):
        from ninshubur.analyze.value import confidence as conf
        return conf(1.0, 1.0, 3, int(tier), p)
    return probe


def review_every(tier):
    """The longest review interval a source of ``tier`` may declare (config.py refuses a source that declares more)."""
    return lambda p, home: int(p.tier(int(tier))["review_every_days"])


def limit(field, sign=1):
    return lambda p, home: sign * getattr(_limits(p, home), field)


# Keys no code reads yet: a value is checked against its range and shown by `ninshubur check`, and that is all.
NO_READER = {("detectors", "item_explosion_factor")}

PROBES = {
    ("fetch", "max_hops"): lambda p, h: _fetcher(p, h).max_hops,
    ("fetch", "request_deadline_s"): lambda p, h: _fetcher(p, h).deadline_s,
    ("fetch", "max_body_bytes_default"): admission("H6", "size", (0, 1, 1000, 1_000_000, 2_000_000)),
    ("fetch", "max_body_bytes_hard"): lambda p, h: _fetcher(p, h).hard_cap,
    ("fetch", "decompression_ratio_max"): lambda p, h: _fetcher(p, h).ratio_max,
    ("fetch", "per_host_rps_max"): lambda p, h: 1 / _fetcher(p, h).gate.min_gap,
    ("fetch", "robots", "cache_s"): lambda p, h: _fetcher(p, h).robots.ttl,
    ("fetch", "derived_links", "max_query_len"): derived_links_allowed,
    ("fetch", "derived_links", "max_per_document"): derived_links_per_page,
    ("explorer", "max_url_len"): offered_urls,
    ("explorer", "max_depth"): offered_urls,
    ("explorer", "max_query_params"): offered_urls,
    ("explorer", "hosts_per_site"): hosts_queued,
    ("explorer", "pages_per_site_day"): lambda p, h: _frontier(p, h).day_cap("admitted"),
    ("explorer", "pages_per_shape"): same_shape_queued,
    ("explorer", "max_body_bytes"): lambda p, h: _gate(p, h).max_bytes,
    ("explorer", "daily_bytes"): lambda p, h: _gate(p, h).fetcher.daily_bytes or math.inf,  # fetch.py: 0 is no cap
    ("explorer", "min_delay_s"): lambda p, h: -_gate(p, h).spec.min_delay_s,
    ("explorer", "sites_at_once"): limit("sites_at_once"),
    ("explorer", "near_duplicate_hamming"): recents_not_stopped,
    ("explorer", "near_duplicate_share"): recents_not_stopped,
    ("explorer", "no_yield_pages"): pages_before_no_yield_stop,
    ("explorer", "year_min"): offered_urls,
    ("explorer", "years_ahead"): offered_urls,
    ("explorer", "max_hops"): offered_urls,
    ("explorer", "links_per_page"): links_followed,
    ("explorer", "yield_hops"): yield_hops_allowed,
    ("explorer", "trial_pages_per_day"): lambda p, h: _frontier(p, h).day_cap("trial"),
    ("explorer", "trial_days"): limit("trial_days", -1),
    ("explorer", "trial_clean_fetches"): limit("trial_clean_fetches", -1),
    ("explorer", "trial_min_clean"): limit("trial_min_clean", -1),
    ("explorer", "admitted_stale_days"): limit("admitted_stale_days"),
    ("explorer", "content_shift_bits"): limit("content_shift_bits"),
    ("explorer", "parser_memory_mb"): sandbox_limits("memory_mb"),
    ("explorer", "parser_cpu_s"): sandbox_limits("cpu_s"),
    ("explorer", "parser_timeout_s"): sandbox_limits("timeout_s"),
    ("explorer", "tripwire_ssrf"): tripwire_probe("tripwire_ssrf"),
    ("explorer", "tripwire_window_s"): tripwire_probe("tripwire_window_s"),
    ("explorer", "probe_tries"): probes_before_stop,
    ("explorer", "disk_quota_bytes"): limit("disk_quota_bytes"),
    ("admission", "min_field_validity"): admission("H4", "field_validity", (0.5, 0.9, 0.95, 0.99, 1.0)),
    **{("admission", "tiers", t, "review_every_days"): review_every(t) for t in "0123"},
    **{("admission", "tiers", t, "confidence_cap"): confidence(t) for t in "0123"},
    ("reputation", "suspect_below"): not_quarantined("suspect_below"),
    ("reputation", "quarantine_below"): not_quarantined("quarantine_below"),
    ("reputation", "taint_events_24h"): not_quarantined("taint_events_24h"),
    ("detectors", "schema_violation_ratio"): drift_not_flagged,
    ("detectors", "max_depth"): structure_not_flagged,
    ("detectors", "base64_run_min"): text_not_flagged,
    ("detectors", "lookalike_max_distance"): lookalikes_not_flagged,
    ("retention", "months"): lambda p, h: p.retention_until(NOW) - NOW,
    ("retention", "sweep_every_s"): sweep_probe("sweep_every_s"),
    ("retention", "snapshots_days"): sweep_probe("snapshots_days"),
    ("retention", "quarantine_days"): sweep_probe("quarantine_days"),
    ("retention", "gold_pages_days"): sweep_probe("gold_pages_days", gold=True),
    ("corroboration", "value_usd"): suggester_threshold,
}


# --- the table -----------------------------------------------------------------------------------------------------
def test_edge_value_every_min_and_max_key_has_a_range():
    missing = [".".join(p) for p in BOUNDED if p not in RANGES]
    assert missing == [], "add these keys to policy.RANGES: " + ", ".join(missing)
    stray = [".".join(p) for p in RANGES if MERGE_RULES.get(p) not in ("min", "max")]
    assert stray == [], "policy.RANGES names keys without a min or max rule: " + ", ".join(stray)


def test_edge_value_a_range_narrower_than_any_number_says_why():
    assert [".".join(p) for p, r in RANGES.items() if (r.lo is not None or r.hi is not None) and not r.why] == []


def test_edge_value_the_shipped_values_are_inside_their_ranges():
    for p, rng in RANGES.items():
        s = _get(SHIPPED_DATA, p)
        assert rng.holds(float(s)), f"{'.'.join(p)}: shipped {s!r} is outside {rng.text()}"
        assert not rng.whole or float(s).is_integer(), f"{'.'.join(p)}: shipped {s!r} is not a whole number"


def test_edge_value_every_key_has_a_probe_or_no_reader():
    assert [".".join(p) for p in BOUNDED if p not in PROBES and p not in NO_READER] == []


@pytest.mark.parametrize("path", sorted(NO_READER))
def test_edge_value_keys_without_a_probe_have_no_reader(path):
    """If code starts reading one of these keys, it needs a probe above."""
    pkg = Path(__file__).resolve().parents[1] / "ninshubur"
    word = re.compile(rf"\b{path[-1]}\b")
    hits = [f.name for f in pkg.rglob("*.py") if f.name != "policy.py" and word.search(f.read_text(encoding="utf-8"))]
    assert hits == []


def assert_refused(path, value, home: Path, capsys) -> None:
    """`ninshubur check` stops with exit 3 and one line naming the key, the file, the range and the fix."""
    from ninshubur.__main__ import main
    from ninshubur.policy import PolicyError
    capsys.readouterr()
    assert main(["check"]) == 3
    out, err = capsys.readouterr()
    assert out == ""
    rng, key = RANGES[path], ".".join(path)
    line = f"refusing to run: {key}: {value!r}"
    assert err.startswith(line), err
    assert f" in {home / 'policy.yaml'} is outside its range, {rng.text()} ({rng.why}). Set it to " in err, err
    assert f", or delete the line to keep the shipped {_get(SHIPPED_DATA, path)!r}" in err, err
    assert err.count("\n") == 1, err
    with pytest.raises(PolicyError):  # every command loads the policy the same way, so none of them runs
        Policy.load(home)


# --- each key and value --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("path", "value"), CASES)
def test_edge_value(path, value, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    from ninshubur.home import ensure_home
    key = ".".join(path)
    what, v = verdict(path, value)
    shipped_home = ensure_home(tmp_path / "shipped")
    home = ensure_home(tmp_path / "home")
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    (home / "policy.yaml").write_text(yaml.safe_dump(nested(path, value)), encoding="utf-8")
    if what == "refused":
        assert_refused(path, value, home, capsys)
        return
    p = Policy.load(home)
    if what == "ignored":
        assert p.get(*path) == _get(SHIPPED_DATA, path)
        assert any(n.startswith(f"ignored {key}: ") for n in p.notes), p.notes
        return
    assert p.get(*path) == v and p.notes == []
    if v != float(value):  # a fraction the code reads as a whole number: `ninshubur check` says so, never silently
        how = "toward zero" if float(value) < 0 else "down"
        assert f"{key} {p.get(*path)!r} ({value!r} rounded {how}; shipped {_get(SHIPPED_DATA, path)!r})" in p.tightened
    else:
        assert not any("rounded" in t for t in p.tightened), p.tightened
    if path in NO_READER:
        return
    probe = PROBES[path]
    got, base = probe(p, home), probe(Policy.load(shipped_home), shipped_home)
    assert got <= base, f"{key}: {value!r} lets through {got}, the shipped value {base}"


# --- fractions on whole-number keys ----------------------------------------------------------------------------------
def test_edge_value_check_says_a_fraction_was_rounded_down(home: Path, capsys: pytest.CaptureFixture):
    """`trial_days: 7.5` is taken as 7, the shipped value, so the old `in effect:` list printed nothing: the user could
    not tell the half day was dropped. `ninshubur check` names the value in effect and the fraction it came from."""
    from ninshubur.__main__ import main
    (home / "policy.yaml").write_text("explorer:\n  trial_days: 7.5\n", encoding="utf-8")
    main(["check"])
    out = capsys.readouterr().out
    assert "  in effect: explorer.trial_days 7 (7.5 rounded down; shipped 7)\n" in out, out
    assert "note:" not in out


def test_edge_value_a_fraction_on_a_decimal_key_is_not_called_rounded(home: Path):
    (home / "policy.yaml").write_text("fetch:\n  request_deadline_s: 0.5\n  max_hops: 1.9\n", encoding="utf-8")
    p = Policy.load(home)
    assert p.get("fetch", "request_deadline_s") == 0.5
    assert any(t.startswith("fetch.request_deadline_s 0.5 (shipped ") for t in p.tightened), p.tightened
    assert any(t.startswith("fetch.max_hops 1 (1.9 rounded down; shipped 2)") for t in p.tightened), p.tightened


def test_edge_value_the_usage_guide_lists_every_range_other_than_0_or_more():
    """docs/USAGE.md "Your own policy" names each key whose range is not "0 or more"; a range change shows up here."""
    import re
    doc = (Path(__file__).resolve().parent.parent / "docs" / "USAGE.md").read_text(encoding="utf-8")
    table = doc.split("| Key | Range |\n|---|---|\n", 1)[1].split("\n\n", 1)[0]
    listed = {}
    for row in table.splitlines():
        keys, rng = row.strip("|").split("|")
        for k in re.findall(r"`([^`]+)`", keys):
            listed[tuple(k.split("."))] = rng.strip().split(" (")[0]
    want = {p: r.text().replace("a whole number, any number", "any whole number").replace("a whole number, ", "")
            for p, r in RANGES.items() if not (r.lo == 0 and not r.above and r.hi is None)}
    assert listed == want
