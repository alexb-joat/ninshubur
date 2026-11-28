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
