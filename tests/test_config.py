# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Source loading: the trust fields every source must carry, and the ones a user policy adds."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ninshubur.config import DEFAULTS, TRUST_FIELDS, Config, ConfigError, load_config
from ninshubur.policy import SHIPPED, Policy
from tests.conftest import trust, write_config

CONFS = {"adapter": "confs_tech", "params": {"year": 2026, "topics": ["general"]}}


def test_the_shipped_required_trust_fields_are_the_ones_source_loading_checks():
    shipped = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    assert tuple(shipped["admission"]["required_trust_fields"]) == TRUST_FIELDS


def test_a_user_policy_adds_a_required_trust_field_and_loading_names_the_source_and_the_field(home: Path):
    (home / "policy.yaml").write_text("admission:\n  required_trust_fields: [contact]\n")
    policy = Policy.load(home)
    assert policy.tightened == ["admission.required_trust_fields adds contact"]
    write_config(home, {"confs": {**CONFS, "trust": trust(1, "confs_tech.v1")}})
    with pytest.raises(ConfigError) as e:
        load_config(home, policy=policy)
    assert str(e.value) == ("source 'confs': trust block missing ['contact'] "
                            "(contact: required by admission.required_trust_fields in your policy.yaml)")
    write_config(home, {"confs": {**CONFS, "trust": trust(1, "confs_tech.v1", contact="data@owner.example")}})
    assert list(load_config(home, policy=policy).sources) == ["confs"]


def test_a_user_policy_cannot_drop_a_required_trust_field(home: Path):
    (home / "policy.yaml").write_text("admission:\n  required_trust_fields: [tier]\n")
    policy = Policy.load(home)
    assert sorted(policy.get("admission", "required_trust_fields")) == sorted(TRUST_FIELDS)
    assert policy.tightened == [] and policy.notes == []
    write_config(home, {"confs": {**CONFS, "trust": trust(1, "confs_tech.v1", rate_limit="")}})
    with pytest.raises(ConfigError, match=r"^source 'confs': trust block missing \['rate_limit'\]$"):
        load_config(home, policy=policy)


def test_a_config_that_is_not_utf8_is_refused_with_the_fix(home: Path):
    (home / "config.yaml").write_bytes("timezone: UTC\n# perch\u00e8\n".encode("latin-1"))
    with pytest.raises(ConfigError) as e:
        load_config(home)
    assert str(e.value) == (f"cannot load {home / 'config.yaml'}: it is not saved as UTF-8 (line 2 holds a character in "
                            "another encoding). Save the file again as UTF-8")


def test_with_no_policy_the_trust_fields_in_code_are_still_checked(home: Path):
    write_config(home, {"confs": {**CONFS, "trust": trust(1, "confs_tech.v1", rate_limit=None)}})
    with pytest.raises(ConfigError, match=r"^source 'confs': trust block missing \['rate_limit'\]$"):
        load_config(home)


def test_a_required_trust_field_that_is_not_a_name_is_ignored_with_a_note(home: Path):
    (home / "policy.yaml").write_text(yaml.safe_dump({"admission": {"required_trust_fields": ["contact", 5, "", None, {"a": 1}]}}))
    policy = Policy.load(home)
    assert "contact" in policy.get("admission", "required_trust_fields")
    assert policy.notes == ["ignored admission.required_trust_fields entry 5: not a name",
                            "ignored admission.required_trust_fields entry '': not a name",
                            "ignored admission.required_trust_fields entry None: not a name",
                            "ignored admission.required_trust_fields entry {'a': 1}: not a name"]
    assert policy.tightened == ["admission.required_trust_fields adds contact"]


BROWSER = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"


@pytest.mark.parametrize("ua", [BROWSER, "ninshubur/0.2", "Ninshubur", "Googlebot/2.1 Ninshubur/0.2", 42, None,
                                "Ninshubur/0.2\r\nX-Evil: 1", "Ninshubur/" + "x" * 300])
def test_a_user_agent_that_does_not_name_the_crawler_is_refused_at_load(home: Path, ua):
    write_config(home, sources={}, extra={"user_agent": ua})
    with pytest.raises(ConfigError) as e:
        load_config(home)
    msg = str(e.value)
    assert msg.startswith("user_agent in config.yaml must start with `Ninshubur/`")
    assert "Ninshubur/<anything>" in msg and "contact URL" in msg and "block it in robots.txt" in msg


def test_the_default_and_a_user_agent_with_your_own_contact_load(home: Path):
    write_config(home, sources={})
    assert load_config(home).user_agent == DEFAULTS["user_agent"]
    write_config(home, sources={}, extra={"user_agent": "Ninshubur/0.2.0 (+https://example.org/contact)"})
    assert load_config(home).user_agent == "Ninshubur/0.2.0 (+https://example.org/contact)"


def test_a_config_built_by_hand_still_cannot_send_a_browser_user_agent():
    with pytest.raises(ConfigError, match="must start with `Ninshubur/`"):
        Config(data={"user_agent": BROWSER}, sources={}, path=None).user_agent  # noqa: B018 - reading it is the check


# -- the reviewed robots path exception (guardrail G3): the two trust fields ---------------------------------------------

TERMS = "https://api.example/terms-of-use"


def _with_paths(home: Path, policy, **over):
    write_config(home, {"x": {"adapter": "greenhouse", "params": {"boards": ["acme"]},
                              "trust": trust(0, "greenhouse_jobs.v1", **over)}})
    return load_config(home, policy=policy).sources["x"]


def test_a_good_reviewed_path_block_loads_and_reads_back(home: Path, policy):
    src = _with_paths(home, policy, robots_reviewed_paths=["/api", "/export/v2/"], robots_reviewed_terms_url=TERMS)
    assert src.robots_reviewed_paths == ("/api", "/export/v2/") and src.robots_reviewed_terms_url == TERMS
    plain = _with_paths(home, policy)
    assert plain.robots_reviewed_paths == () and plain.robots_reviewed_terms_url is None  # no shipped default uses it


@pytest.mark.parametrize("over, words", [
    ({"robots_reviewed_paths": ["/api"]}, "without robots_reviewed_terms_url"),
    ({"robots_reviewed_terms_url": TERMS}, "without robots_reviewed_paths"),
    ({"robots_reviewed_paths": ["/"], "robots_reviewed_terms_url": TERMS}, "longer than /"),
    ({"robots_reviewed_paths": ["api"], "robots_reviewed_terms_url": TERMS}, "must start with /"),
    ({"robots_reviewed_paths": ["/a", "/b", "/c", "/d"], "robots_reviewed_terms_url": TERMS}, "1 to 3 path prefixes (4 given)"),
    ({"robots_reviewed_paths": [], "robots_reviewed_terms_url": TERMS}, "1 to 3 path prefixes"),
    ({"robots_reviewed_paths": "/api", "robots_reviewed_terms_url": TERMS}, "list of 1 to 3"),
    ({"robots_reviewed_paths": ["/api"], "robots_reviewed_terms_url": "http://api.example/terms"}, "valid https URL"),
    ({"robots_reviewed_paths": ["/api"], "robots_reviewed_terms_url": "terms"}, "valid https URL"),
    ({"robots_reviewed_paths": ["/api?x=1"], "robots_reviewed_terms_url": TERMS}, "plain path prefix"),
    ({"robots_reviewed_paths": ["/api/*"], "robots_reviewed_terms_url": TERMS}, "plain path prefix"),
    ({"robots_reviewed_paths": ["/a/../b"], "robots_reviewed_terms_url": TERMS}, "empty, . or .. segment"),
    ({"robots_reviewed_paths": ["/a//b"], "robots_reviewed_terms_url": TERMS}, "empty, . or .. segment"),
])
def test_a_bad_reviewed_path_block_stops_the_config_with_a_message_that_says_the_fix(home: Path, policy, over, words):
    with pytest.raises(ConfigError, match=r"^source 'x': trust\.robots_reviewed_") as e:
        _with_paths(home, policy, **over)
    assert words in str(e.value)


def test_a_source_built_by_hand_with_a_broken_pair_has_no_exception():
    from ninshubur.config import SourceConfig
    for t in ({"robots_reviewed_paths": ["/api"]}, {"robots_reviewed_paths": ["/"], "robots_reviewed_terms_url": TERMS},
              {"robots_reviewed_paths": ["/api"], "robots_reviewed_terms_url": "http://x.example/t"}):
        assert SourceConfig(name="h", adapter="a", trust=t).robots_reviewed_paths == ()
