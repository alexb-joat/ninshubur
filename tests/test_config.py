"""Source loading: the trust fields every source must carry, and the ones a user policy adds."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ninshubur.config import TRUST_FIELDS, ConfigError, load_config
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
