# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from ninshubur.policy import Check, Policy, PolicyError, check_url, merge_tightening


@dataclass(frozen=True)
class Spec:
    hosts: frozenset
    needs_key_env: str | None = None
    questions: tuple = ("which conferences are coming up?",)


GOOD_TRUST = {
    "tier": 1, "owner": "tech-conferences", "owner_url": "https://github.com/tech-conferences",
    "terms_url": "https://github.com/tech-conferences/conference-data/blob/main/LICENSE.md",
    "licence": "MIT", "legal_basis": "public_business_info", "rate_limit": "1/day", "expected_content_type": "text/plain",
    "schema": "confs_tech.v1", "reviewed_by": "alex", "reviewed_at": "2026-10-12", "review_every_days": 120,
}
GOOD_TEST = {"status": 200, "urls": ["https://raw.githubusercontent.com/x/y.json"], "tls_ok": True,
             "off_host_redirect": False, "field_validity": 0.99, "size": 1000, "robots_allowed": True,
             "unauthenticated": True, "schema_known": True}
SPEC = Spec(frozenset({"raw.githubusercontent.com"}))


def test_shipped_policy_loads(policy: Policy):
    assert "linkedin.com" in policy.denied_hosts
    assert policy.tier(0)["reputation"] == 0.90
    assert policy.notes == []


def test_user_policy_can_only_tighten(home: Path):
    (home / "policy.yaml").write_text(yaml.safe_dump({
        "fetch": {"denied_hosts": ["evil.example"], "max_body_bytes_hard": 100_000_000, "max_hops": 1,
                  "robots": {"honour": False}},
        "person_data": {"allowed_fields": ["name", "title", "home_address"]},
        "retention": {"months": 3},
        "made_up": {"x": 1},
    }))
    p = Policy.load(home)
    assert "evil.example" in p.denied_hosts and "linkedin.com" in p.denied_hosts
    assert p.get("fetch", "max_body_bytes_hard") == 8_000_000  # loosening ignored
    assert p.get("fetch", "max_hops") == 1
    assert p.get("fetch", "robots", "honour") is True
    assert p.allowed_person_fields == {"name", "title"}  # intersection; home_address never allowed
    assert p.get("retention", "months") == 3
    assert any("max_body_bytes_hard" in n for n in p.notes)
    assert any("robots.honour" in n for n in p.notes)
    assert any("made_up.x" in n for n in p.notes)


def _deny(home: Path, *entries) -> Policy:
    (home / "policy.yaml").write_text(yaml.safe_dump({"fetch": {"denied_hosts": list(entries)}}, allow_unicode=True),
                                      encoding="utf-8")
    return Policy.load(home)


@pytest.mark.parametrize("entry, host", [
    ("bad.example", "bad.example"),
    (".bad.example", "bad.example"),
    ("*.bad.example", "bad.example"),
    ("https://bad.example/", "bad.example"),
    ("HTTP://Bad.Example/jobs?page=2#top", "bad.example"),
    ("https://bad.example:8443/", "bad.example"),
    ("bad.example/jobs", "bad.example"),
    ("bad.example:443", "bad.example"),
    ("  BAD.example  ", "bad.example"),
    ("bad.example.", "bad.example"),
    ("https://www.bad.example/", "www.bad.example"),  # the host as pasted, not the site above it
    ("bad_site.example", "bad_site.example"),
    ("пример.example", "xn--e1afmkfd.example"),
    ("https://Пример.example/", "пример.example"),
    ("xn--e1afmkfd.example", "пример.example"),
    ("straße.example", "xn--strae-oqa.example"),
    ("example", "bad.example"),  # a bare ending has always blocked every name under it
    (".example", "bad.example"),
    ("192.0.2.7", "192.0.2.7"),
    ("https://192.0.2.7/", "192.0.2.7"),
    ("2001:DB8::7", "2001:db8::7"),
    ("https://[2001:db8::7]/", "2001:db8::7"),
])
def test_a_denied_hosts_entry_blocks_the_site_it_names(home: Path, entry, host):
    p = _deny(home, entry)
    assert p.host_denied(host)
    assert p.host_denied("a." + host) and p.host_denied(host.upper())
    assert not p.host_denied("not" + host + ".test")
    assert p.host_denied("linkedin.com")


def test_a_pasted_address_is_refused_at_the_gate(home: Path):
    p = _deny(home, "https://bad.example/")
    r = p.allow_fetch("https://jobs.bad.example/x", spec_hosts={"jobs.bad.example"})
    assert r is not None and r.code == "host_denied"
    assert p.allow_fetch("https://good.example/x", spec_hosts={"good.example"}) is None


@pytest.mark.parametrize("entry", [
    "*", ".", "*.", "bad.*", "*bad.example", "a.*.example", "..bad.example", "bad..example", "a.example b.example",
    "a.example, b.example", "a.example,b.example", "me@bad.example", "https://", "https:///jobs", "ftp://bad.example/",
    "https://a.example@b.example/", "https:\\\\bad.example", "bad.example:port", "192.0.2.0/24", "2001:db8::/32",
    "bad\u200b.example", "bad.exa\nmple", "/bad.example/", "-bad.example", "https://[bad/",
    "https//bad.example", "https:/bad.example", "http:/bad.example", "https.//bad.example", "https:bad.example",
    "https://https://bad.example/", "https://https//bad.example", "www/bad.example",  # would block the word before the slash
    "bad.example#worse.example", "bad.example?worse.example", "bad.example/#worse.example", "https://bad.example#worse.example",
    "https://bad.example?worse.example", "192.0.2.7#worse.example", "bad.example/worse.example", "bad.example/,worse.example/", "https://bad.example/,worse.example",
    "https://bad.example/;https://worse.example/", "https://bad.example/|https://worse.example/",  # ... or one of two
])
def test_a_denied_hosts_entry_that_names_no_one_site_is_refused(home: Path, entry):
    with pytest.raises(PolicyError) as e:
        _deny(home, "good.example", entry)
    assert str(e.value) == (f"fetch.denied_hosts: {entry!r} in {home / 'policy.yaml'} is not the name of one site. Write "
                            "the bare name, such as bad.example, which blocks that site and everything under it, "
                            "or delete the entry")


@pytest.mark.parametrize("text, entry", [
    ("[good.example, bad.example: ]", {"bad.example": None}),  # one colon too many makes it a mapping
    ("[bad.example: no thanks]", {"bad.example": "no thanks"}),
    ("{bad.example: }", {"bad.example": None}),
    ("[[bad.example]]", ["bad.example"]),
    ("[no]", False),
    ("5", 5),
])
def test_a_denied_hosts_entry_that_is_not_text_is_refused(home: Path, text, entry):
    (home / "policy.yaml").write_text(f"fetch:\n  denied_hosts: {text}\n")
    with pytest.raises(PolicyError) as e:
        Policy.load(home)
    assert str(e.value).startswith(f"fetch.denied_hosts: {entry!r} in {home / 'policy.yaml'} is not the name of one site. ")


def test_a_blank_denied_hosts_entry_is_still_a_note(home: Path):
    assert _deny(home, None, " ").notes == ["ignored fetch.denied_hosts entry None: not a name",
                                            "ignored fetch.denied_hosts entry ' ': not a name"]


def test_refused_hosts_and_ranges_are_named_together(home: Path):
    (home / "policy.yaml").write_text("fetch: {denied_hosts: ['bad.*', '*']}\nexplorer: {daily_bytes: 0}\n")
    with pytest.raises(PolicyError) as e:
        Policy.load(home)
    lines = str(e.value).splitlines()
    assert lines[0] == f"3 values in {home / 'policy.yaml'} can't be used:"
    assert ["'bad.*'" in lines[1], "'*'" in lines[2], "daily_bytes" in lines[3], len(lines)] == [True, True, True, 4]


def test_a_single_word_in_denied_hosts_gets_a_note(home: Path):
    """`badsite` blocks names that end in .badsite, which is hardly what was meant, and .example is meant so."""
    p = _deny(home, "badsite", ".example")
    assert p.notes == ["fetch.denied_hosts entry 'badsite' blocks only names that end in .badsite; to block one site, "
                       "write its whole name, such as bad.example"]


def test_only_denied_hosts_is_read_as_hosts(home: Path):
    (home / "policy.yaml").write_text("person_data: {forbidden_fields: ['*.x'], allowed_sources: ['.pretalx']}\n")
    p = Policy.load(home)
    assert "*.x" in p.forbidden_person_fields
    assert p.allowed_person_sources == frozenset()


def test_malformed_user_policy_fails_closed(home: Path):
    (home / "policy.yaml").write_text("fetch: [unclosed")
    with pytest.raises(PolicyError):
        Policy.load(home)


@pytest.mark.parametrize("data, line", [
    ("fetch:\n  # perch\u00e8\n  max_hops: 1\n".encode("latin-1"), 2),
    ("fetch: {max_hops: 1}\n".encode("utf-16"), 1),
])
def test_a_user_policy_that_is_not_utf8_fails_closed_with_the_fix(home: Path, data, line):
    (home / "policy.yaml").write_bytes(data)
    with pytest.raises(PolicyError) as e:
        Policy.load(home)
    assert str(e.value) == (f"cannot load user policy {home / 'policy.yaml'}: it is not saved as UTF-8 (line {line} holds "
                            "a character in another encoding). Save the file again as UTF-8")


def test_merge_rejects_non_mapping():
    with pytest.raises(PolicyError):
        merge_tightening({"fetch": {}}, ["x"])  # type: ignore[arg-type]


@pytest.mark.parametrize("url,code", [
    ("https://example.com/a", None),
    ("http://example.com/a", "url_not_https"),
    ("http://127.0.0.1:11434/v1", "url_ip_literal"),
    ("https://user:pw@example.com/", "url_userinfo"),
    ("https://93.184.216.34/", "url_ip_literal"),
    ("https://[2001:db8::1]/", "url_ip_literal"),
    ("https://xn--80ak6aa92e.com/", "url_punycode"),
    ("https://*.example.com/", "url_wildcard"),
    ("ftp://example.com/", "url_scheme"),
    ("https://exa mple.com/", "url_control_chars"),
    ("https://example.com/" + "a" * 2100, "url_too_long"),
    ("", "url_empty"),
    ("https://example.com:443/a", None),
    ("https://example.com:22/", "url_port"),
    ("https://example.com:6379/", "url_port"),
    ("https://example.com:8443/", "url_port"),
    ("https://example.com:99999/", "url_bad_port"),
    ("https://localhost/", "url_single_label"),
    ("https://intranet/", "url_single_label"),
    ("https://2130706433/", "url_single_label"),
    ("https://0x7f000001/", "url_single_label"),
    ("https://127.1/", "url_numeric_host"),
    ("https://0177.0.0.1/", "url_numeric_host"),
    ("https://0x7f.0.0.1/", "url_numeric_host"),
    ("https://017700000001.0/", "url_numeric_host"),
    ("https://example.0x7f/", "url_numeric_host"),
    ("https://h1.example/", None),
])
def test_check_url(url, code):
    assert check_url(url) == code


def test_check_url_allows_local_http_only_when_asked():
    assert check_url("http://127.0.0.1:11434/v1", allow_http_local=True) is None
    assert check_url("http://localhost:11434/v1", allow_http_local=True) is None
    assert check_url("http://10.0.0.5:11434/v1", allow_http_local=True) == "url_ip_literal"
    assert check_url("http://localhost:8787/v1", allow_http_local=True) is None  # the local router keeps its port
    assert check_url("http://localhost:8787/v1") == "url_not_https"
    assert check_url("https://example.com:8787/v1", allow_http_local=True) == "url_port"


def test_allow_fetch_gate(policy: Policy, now: float):
    hosts = {"hn.algolia.com"}
    assert policy.allow_fetch("https://hn.algolia.com/api/v1/search", spec_hosts=hosts, now=now) is None
    assert policy.allow_fetch("http://hn.algolia.com/x", spec_hosts=hosts, now=now).code == "url_not_https"
    assert policy.allow_fetch("https://www.linkedin.com/in/x", spec_hosts={"www.linkedin.com"}, now=now).code == "host_denied"
    assert policy.allow_fetch("https://sub.linkedin.com/x", spec_hosts={"sub.linkedin.com"}, now=now).code == "host_denied"
    assert policy.allow_fetch("https://evil.example/x", spec_hosts=hosts, now=now).code == "host_not_in_spec"
    assert policy.allow_fetch("https://hn.algolia.com/x", spec_hosts=hosts, method="POST", now=now).code == "method_not_allowed"
    assert policy.allow_fetch("https://hn.algolia.com/x", spec_hosts=hosts, source_health="quarantined", now=now).code == "source_health"
    assert policy.allow_fetch("https://hn.algolia.com/x", spec_hosts=hosts, review_due_at=now - 1, now=now).code == "review_overdue"
    assert policy.allow_fetch("https://hn.algolia.com/x", spec_hosts=hosts, source_health="suspect", now=now) is None


def test_admission_passes_good_source(policy: Policy, now: float):
    checks = policy.admission_check(GOOD_TRUST, SPEC, GOOD_TEST, now=now)
    assert [c.criterion for c in checks] == ["H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8"]
    assert Policy.admitted(checks), [c for c in checks if not c.ok]


def test_admission_names_a_reviewed_robots_exception(policy: Policy, now: float):
    checks = policy.admission_check(GOOD_TRUST, SPEC, {**GOOD_TEST, "robots_exception": 401}, now=now)
    h2 = next(c for c in checks if c.criterion == "H2")
    assert h2.ok and "robots.txt answers 401, reviewed exception" in h2.detail


@pytest.mark.parametrize("criterion,trust_patch,test_patch,spec", [
    ("H1", {"owner": None}, {}, SPEC),
    ("H1", {"owner_url": "http://example.com"}, {}, SPEC),
    ("H2", {"terms_url": None}, {}, SPEC),
    ("H2", {"legal_basis": "vibes"}, {}, SPEC),
    ("H2", {}, {"robots_allowed": False}, SPEC),
    ("H3", {}, {"urls": ["http://raw.githubusercontent.com/x"]}, SPEC),
    ("H3", {}, {"urls": ["https://93.184.216.34/x"]}, SPEC),
    ("H3", {}, {"off_host_redirect": True}, SPEC),
    ("H3", {}, {"tls_ok": False}, SPEC),
    ("H3", {}, {"urls": ["https://other.example/x"]}, SPEC),
    ("H4", {}, {"field_validity": 0.8}, SPEC),
    ("H4", {"schema": None}, {"schema_known": False}, SPEC),
    ("H5", {}, {"status": 403}, SPEC),
    ("H5", {}, {"unauthenticated": False}, SPEC),
    ("H6", {"rate_limit": None}, {}, SPEC),
    ("H6", {}, {"size": 9_000_000}, SPEC),
    ("H7", {}, {}, Spec(frozenset({"raw.githubusercontent.com"}), questions=())),
    ("H8", {"reviewed_by": None}, {}, SPEC),
    ("H8", {"review_every_days": 365}, {}, SPEC),
    ("H8", {"reviewed_at": "2025-01-01"}, {}, SPEC),
])
def test_admission_refuses_each_hard_criterion(policy: Policy, now: float, criterion, trust_patch, test_patch, spec):
    trust = {**GOOD_TRUST, **trust_patch}
    test = {**GOOD_TEST, **test_patch}
    checks = policy.admission_check(trust, spec, test, now=now)
    failed = {c.criterion for c in checks if not c.ok}
    assert criterion in failed, checks
    assert not Policy.admitted(checks)


def test_licensed_source_may_use_key(policy: Policy, now: float):
    spec = Spec(frozenset({"api.apollo.io"}), needs_key_env="APOLLO_KEY")
    trust = {**GOOD_TRUST, "tier": 0, "legal_basis": "licensed", "review_every_days": 180}
    test = {**GOOD_TEST, "urls": ["https://api.apollo.io/v1/x"], "unauthenticated": False}
    assert Policy.admitted(policy.admission_check(trust, spec, test, now=now))


def test_allow_store_whitelist(policy: Policy):
    kept, dropped = policy.allow_store(
        {"name": "Ada", "title": "CTO", "home_address": "1 Main St", "personal_email": "a@x.y", "office_city": "Lisbon",
         "street": "x", "shoe_size": 7, "tz": ""}, source_adapter="apollo")
    assert kept == {"name": "Ada", "title": "CTO", "office_city": "Lisbon"}
    assert dropped == ["home_address", "personal_email", "shoe_size", "street", "tz"]
    kept, dropped = policy.allow_store({"name": "Ada"}, source_adapter="hn")
    assert kept == {} and dropped == ["name"]


def test_allow_llm_person_data_local_only(policy: Policy):
    assert policy.allow_llm(person_data=True, local=False).code == "person_data_remote_llm"
    assert policy.allow_llm(person_data=True, local=True) is None
    assert policy.allow_llm(person_data=False, local=False) is None


def test_review_due_and_retention(policy: Policy, now: float):
    due = policy.review_due_at(GOOD_TRUST)
    assert due is not None and due > now
    assert policy.retention_until(now) > now + 364 * 86400


def test_never_invariants_have_no_code_path():
    """The policy lists things that must have no implementation. Grep the package for them."""
    import ninshubur
    root = Path(ninshubur.__file__).parent
    banned = ("import subprocess", "from subprocess", "import pickle", "from pickle", "eval(", "exec(",
              "selenium", "playwright", "2captcha", "anticaptcha", "capsolver", "capmonster", "undetected_chromedriver")
    for py in root.rglob("*.py"):
        text = py.read_text(encoding="utf-8").lower()
        spawns = py.relative_to(root).as_posix() == "explorer/sandbox.py"  # bwrap only: see test_explorer_sandbox.py
        for b in banned:
            if spawns and "subprocess" in b:
                continue
            assert b not in text, f"{py.name} contains {b!r}"
    assert isinstance(Check("H1", True, ""), Check)


def test_derived_links_policy(policy: Policy):
    base = "https://event.example/"
    ok = policy.allow_derived_link("https://event.example/speakers/", base_url=base, adapter="event_sites")
    assert ok is None
    assert policy.allow_derived_link("https://event.example/sponsors", base_url=base, adapter="hn").code == "derived_links_not_allowed"
    assert policy.allow_derived_link("https://other.example/speakers", base_url=base, adapter="event_sites").code == "derived_off_host"
    assert policy.allow_derived_link("https://event.example/tickets", base_url=base, adapter="event_sites").code == "derived_path_term"
    assert policy.allow_derived_link("https://event.example/people", base_url=base, adapter="event_sites", anchor_text="Our speakers") is None
    assert policy.allow_derived_link("https://event.example/speakers#top", base_url=base, adapter="event_sites").code == "derived_fragment"
    assert policy.allow_derived_link("https://event.example/speakers?x=" + "a" * 300, base_url=base, adapter="event_sites").code == "derived_query_too_long"
    assert policy.allow_derived_link("http://event.example/speakers", base_url=base, adapter="event_sites").code == "url_not_https"
    assert policy.allow_derived_link("https://www.linkedin.com/in/x", base_url="https://www.linkedin.com/", adapter="event_sites").code == "host_denied"
    assert policy.allow_derived_link("javascript:alert(1)", base_url=base, adapter="event_sites").code == "url_scheme"
    assert policy.allow_derived_link("https://event.example/speakers/", base_url=base, adapter="event_sites", already=3) is None
    assert policy.allow_derived_link("https://event.example/speakers/", base_url=base, adapter="event_sites", already=4).code == "derived_too_many"


def test_derived_links_user_policy_tightens_only(home: Path):
    (home / "policy.yaml").write_text(yaml.safe_dump({"fetch": {
        "derived_links": {"allowed_adapters": ["event_sites", "hn"], "max_per_document": 2, "path_terms": ["speaker"], "same_host_only": False},
        "refuse_private_addresses": False}}))
    p = Policy.load(home)
    dl = p.get("fetch", "derived_links")
    assert dl["allowed_adapters"] == ["event_sites"] and dl["max_per_document"] == 2 and dl["path_terms"] == ["speaker"]
    assert dl["same_host_only"] is True and p.get("fetch", "refuse_private_addresses") is True
    assert p.allow_derived_link("https://e.example/sponsors", base_url="https://e.example/", adapter="event_sites").code == "derived_path_term"
    assert p.allow_derived_link("https://e.example/speakers", base_url="https://e.example/", adapter="event_sites", already=2).code == "derived_too_many"


def test_allow_fetch_extra_hosts(policy: Policy, now: float):
    assert policy.allow_fetch("https://event.example/x", spec_hosts=set(), now=now).code == "host_not_in_spec"
    assert policy.allow_fetch("https://event.example/x", spec_hosts=set(), extra_hosts={"event.example"}, now=now) is None
    assert policy.allow_fetch("https://www.linkedin.com/x", spec_hosts=set(), extra_hosts={"www.linkedin.com"}, now=now).code == "host_denied"
    assert policy.allow_fetch("https://www.event.example/x", spec_hosts=set(), extra_hosts={"event.example"}, now=now) is None  # www twin
    assert policy.allow_fetch("https://cdn.event.example/x", spec_hosts=set(), extra_hosts={"event.example"}, now=now).code == "host_not_in_spec"
    assert policy.allow_fetch("https://www.hn.algolia.com/x", spec_hosts={"hn.algolia.com"}, now=now).code == "host_not_in_spec"  # fixed hosts stay exact


def test_every_policy_key_has_a_merge_rule_or_a_written_reason():
    """A new shipped key must come with a decision: how a user policy tightens it, or why it stays fixed."""
    from ninshubur.policy import FIXED, MERGE_RULES, SHIPPED, TRUE_ONLY, undecided_keys
    shipped = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    assert undecided_keys(shipped) == []
    decided = [set(MERGE_RULES), set(TRUE_ONLY), set(FIXED)]
    assert all(not (a & b) for i, a in enumerate(decided) for b in decided[i + 1:]), "a key has two decisions"


def test_every_policy_key_check_catches_a_key_without_a_decision():
    from ninshubur.policy import SHIPPED, undecided_keys
    shipped = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    shipped["fetch"]["invented_cap"] = 5
    shipped["admission"]["tiers"][4] = {"name": "invented"}
    assert undecided_keys(shipped) == ["fetch.invented_cap", "admission.tiers.4.name"]


def test_every_policy_key_check_counts_an_empty_reason_as_no_decision(monkeypatch):
    from ninshubur import policy as P
    monkeypatch.setitem(P.FIXED, ("reputation", "parse_ok"), "  ")
    assert P.undecided_keys(yaml.safe_load(P.SHIPPED.read_text(encoding="utf-8"))) == ["reputation.parse_ok"]


def test_a_fixed_key_is_ignored_with_its_reason(home: Path):
    (home / "policy.yaml").write_text("reputation:\n  taint_high: -0.5\n")
    p = Policy.load(home)
    assert p.get("reputation", "taint_high") == -0.25
    assert p.notes == ["ignored reputation.taint_high: a scoring step, not a limit; to be stricter, "
                       "raise reputation.suspect_below or quarantine_below"]


def test_every_policy_key_rule_names_a_shipped_key():
    """A rule for a key the shipped policy lacks has nothing to compare with, so it could only loosen."""
    from ninshubur.policy import FIXED, MERGE_RULES, SHIPPED, TRUE_ONLY, _flatten
    shipped = set(_flatten(yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))))
    assert [".".join(k) for k in [*MERGE_RULES, *TRUE_ONLY, *FIXED] if k not in shipped] == []


@pytest.mark.parametrize(("value", "in_effect", "note"), [
    (600, 600, None),
    (60, 60, None),
    ("900", 900, None),
    (7200, 3600, "ignored retention.sweep_every_s: 7200 would loosen 3600"),
    ("hourly", 3600, "ignored retention.sweep_every_s: 'hourly' is not a number"),
    (True, 3600, "ignored retention.sweep_every_s: True is not a number"),
    ([600], 3600, "ignored retention.sweep_every_s: [600] is not a number"),
    (float("nan"), 3600, "ignored retention.sweep_every_s: nan is not a finite number"),
])
def test_sweep_every_s_tightens_down_to_its_floor(home: Path, value, in_effect, note):
    (home / "policy.yaml").write_text(yaml.safe_dump({"retention": {"sweep_every_s": value}}))
    p = Policy.load(home)
    assert p.get("retention", "sweep_every_s") == in_effect
    assert type(p.get("retention", "sweep_every_s")) is int
    assert p.notes == ([note] if note else [])
    assert p.tightened == ([] if in_effect == 3600 else [f"retention.sweep_every_s {in_effect} (shipped 3600)"])


def test_sweep_every_s_under_its_floor_refuses_to_load(home: Path):
    """Under a minute is outside the key's range: refused with the fix rather than ignored, so nothing runs on a value
    the user believes is in effect."""
    (home / "policy.yaml").write_text("retention:\n  sweep_every_s: 10\n")
    with pytest.raises(PolicyError) as e:
        Policy.load(home)
    assert str(e.value) == (f"retention.sweep_every_s: 10 in {home / 'policy.yaml'} is outside its range, 60 or more (the "
                            "sweep runs from the daemon's tick, 30 s by default, so under a minute it would run on "
                            "almost every tick). Set it to 60 or more, or delete the line to keep the shipped 3600")


def test_every_value_outside_its_range_is_named_in_one_refusal(home: Path):
    (home / "policy.yaml").write_text("explorer:\n  daily_bytes: 0.5\n  links_per_page: -1\n  max_hops: 1\n")
    with pytest.raises(PolicyError) as e:
        Policy.load(home)
    lines = str(e.value).splitlines()
    assert lines[0] == f"2 values in {home / 'policy.yaml'} are outside their range:"
    assert lines[1].startswith(f"  explorer.daily_bytes: 0.5 (read as 0) in {home / 'policy.yaml'} is outside its "
                               "range, a whole number, 1 or more (the fetcher reads 0 as no daily cap at all). "
                               "Set it to 1 or more")
    assert lines[2].startswith("  explorer.links_per_page: -1 in ")
    assert len(lines) == 3


def test_the_retention_sweep_runs_at_the_interval_in_effect(home: Path):
    from ninshubur.db import connect
    from ninshubur.erase import sweep_if_due
    (home / "policy.yaml").write_text("retention:\n  sweep_every_s: 600\n")
    p, conn, t = Policy.load(home), connect(home), 1_000_000.0
    assert sweep_if_due(conn, p, t) is not None
    assert sweep_if_due(conn, p, t + 599) is None
    assert sweep_if_due(conn, p, t + 600) is not None  # an hour under the shipped policy; ten minutes here


def test_tier_review_interval_and_confidence_cap_tighten(home: Path, now: float):
    from ninshubur.analyze.value import confidence
    (home / "policy.yaml").write_text(
        "admission:\n  tiers:\n"
        "    0: {confidence_cap: 0.8, review_every_days: 400, name: mine}\n"
        "    1: {review_every_days: 30, confidence_cap: '0.99'}\n"
        "    2: {review_every_days: soon}\n")
    p = Policy.load(home)
    assert p.tier(0)["confidence_cap"] == 0.8 and p.tier(0)["review_every_days"] == 180 and p.tier(0)["name"] == "authoritative"
    assert p.tier(1)["review_every_days"] == 30 and p.tier(1)["confidence_cap"] == 0.95
    assert p.tier(2)["review_every_days"] == 90
    assert sorted(p.data["admission"]["tiers"]) == [0, 1, 2, 3]  # the YAML's numeric keys, no "0" beside 0
    assert p.notes == [
        "ignored admission.tiers.0.review_every_days: 400 would loosen 180",
        "ignored admission.tiers.0.name: a label in output, not a limit",
        "ignored admission.tiers.1.confidence_cap: '0.99' would loosen 0.95",
        "ignored admission.tiers.2.review_every_days: 'soon' is not a number",
    ]
    assert p.tightened == ["admission.tiers.0.confidence_cap 0.8 (shipped 0.95)",
                           "admission.tiers.1.review_every_days 30 (shipped 120)"]
    assert confidence(1.0, 1.0, 3, 0, p) == 0.8
    checks = {c.criterion: c for c in p.admission_check(GOOD_TRUST, SPEC, GOOD_TEST, now=now)}
    assert not checks["H8"].ok  # a tier 1 source reviewed every 120 days is now over the tier's maximum


def test_a_looser_explorer_limit_is_never_taken(home: Path):
    """Regression: explorer.max_hops and seven more had a rule but no shipped value, so any number was taken."""
    from ninshubur.explorer.frontier import Limits
    (home / "policy.yaml").write_text("explorer:\n  max_hops: 100\n  trial_days: 0\n")
    p = Policy.load(home)
    assert p.get("explorer", "max_hops") == 2 and Limits.from_policy(p).max_hops == 2
    assert p.get("explorer", "trial_days") == 7 and Limits.from_policy(p).trial_days == 7
    assert p.notes == ["ignored explorer.max_hops: 100 would loosen 2",
                       "ignored explorer.trial_days: 0 would loosen 7"]


# The explorer limits the policy-keys run left out of the shipped policy: (key, shipped, tighter, looser).
EXPLORER_LIMITS = [
    ("max_hops", 2, 1, 3),
    ("yield_hops", 1, 0, 2),
    ("links_per_page", 20, 5, 50),
    ("trial_pages_per_day", 5, 2, 10),
    ("trial_days", 7, 14, 3),
    ("trial_clean_fetches", 20, 40, 10),
    ("trial_min_clean", 3, 6, 1),
    ("admitted_stale_days", 30, 10, 90),
    ("content_shift_bits", 24, 12, 40),
]


@pytest.mark.parametrize(("key", "shipped", "tighter", "looser"), EXPLORER_LIMITS)
def test_an_explorer_limit_tightens_and_never_loosens(home: Path, key, shipped, tighter, looser):
    from ninshubur.explorer.frontier import Limits
    assert getattr(Limits(), key) == shipped
    for value, in_effect, notes in [
        (tighter, tighter, []),
        (looser, shipped, [f"ignored explorer.{key}: {looser} would loosen {shipped}"]),
        ("many", shipped, [f"ignored explorer.{key}: 'many' is not a number"]),
        (True, shipped, [f"ignored explorer.{key}: True is not a number"]),
        ([tighter], shipped, [f"ignored explorer.{key}: [{tighter}] is not a number"]),
    ]:
        (home / "policy.yaml").write_text(yaml.safe_dump({"explorer": {key: value}}))
        p = Policy.load(home)
        assert (p.get("explorer", key), p.notes) == (in_effect, notes), value
        assert getattr(Limits.from_policy(p), key) == in_effect
        assert p.tightened == ([f"explorer.{key} {tighter} (shipped {shipped})"] if in_effect != shipped else [])


def test_a_min_rule_without_a_shipped_number_ignores_the_user_value():
    merged, notes = merge_tightening({"retention": {}}, {"retention": {"months": 1}})
    assert merged == {"retention": {}}
    assert notes == ["ignored retention.months: the shipped policy has no number to compare it with"]


def test_list_tightening_is_shown_as_what_it_adds_and_drops(home: Path):
    (home / "policy.yaml").write_text(yaml.safe_dump({"fetch": {"denied_hosts": ["evil.example", "x.com"]},
                                                      "person_data": {"allowed_fields": ["name", "country"]}}))
    p = Policy.load(home)
    assert p.tightened[0] == "fetch.denied_hosts adds evil.example"
    assert p.tightened[1] == ("person_data.allowed_fields drops handle, title, company, company_domain, office_city, "
                              "tz, seniority, department")


def test_a_user_policy_that_still_sets_the_removed_default_crawl_delay_loads_with_a_note(home: Path):
    """fetch.robots.default_crawl_delay_s was read by no code and is gone; a policy.yaml written for 0.2.0 still loads."""
    (home / "policy.yaml").write_text(yaml.safe_dump({"fetch": {"robots": {"default_crawl_delay_s": 5.0}}}))
    p = Policy.load(home)
    assert p.get("fetch", "robots", "default_crawl_delay_s") is None
    assert "ignored fetch.robots.default_crawl_delay_s: not a key of the shipped policy" in p.notes
