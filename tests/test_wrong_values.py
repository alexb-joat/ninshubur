# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Wrong values in config.yaml and profiles.yaml are refused at load; linked settings files stay links."""
import sys

import pytest

from ninshubur import health, settings
from ninshubur.config import DEFAULTS, ConfigError, load_config
from ninshubur.profiles import ProfileError, load_profiles
from tests.conftest import write_config


@pytest.mark.parametrize(("block", "key"), [
    ({"budgets": {"hourly_rate_usd": "$50"}}, "budgets.hourly_rate_usd"),
    ({"budgets": {"hourly_rate_usd": -100}}, "budgets.hourly_rate_usd"),
    ({"base_value_usd": {"service_request_lead": "lots"}}, "base_value_usd.service_request_lead"),
    ({"costs": {"minutes": {"cfp_submit": float("nan")}}}, "costs.minutes.cfp_submit"),
    ({"corroboration_value_usd": "high"}, "corroboration_value_usd"),
])
def test_a_wrong_amount_is_refused_with_its_key(home, block, key):
    (home / "config.yaml").write_text(__import__("yaml").safe_dump(block), encoding="utf-8")
    with pytest.raises(ConfigError, match=key.replace(".", r"\.")):
        load_config(home)


def test_a_number_written_as_text_still_loads(home):
    write_config(home, {})
    (home / "config.yaml").write_text("budgets: {hourly_rate_usd: '50'}\n", encoding="utf-8")
    assert load_config(home).get("budgets", "hourly_rate_usd") == 50


def test_a_weight_that_is_no_number_and_a_missing_named_file_are_refused(home, monkeypatch):
    (home / "profiles.yaml").write_text("profiles: {a: {weights: {service_request_lead: .nan}}}\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="weights.service_request_lead"):
        load_profiles(home)
    monkeypatch.setenv("NINSHUBUR_PROFILES", str(home / "acme.yaml"))
    with pytest.raises(ProfileError, match="NINSHUBUR_PROFILES names"):
        load_profiles(home)


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a right most accounts lack")
def test_settings_written_through_a_link_keep_the_link(home):
    real = home / "kept.yaml"
    real.write_text("{}\n", encoding="utf-8")
    (home / "settings.yaml").symlink_to(real)
    settings.commit(home, {"budgets.hourly_rate_usd": 70}, {"action": "apply"})
    assert (home / "settings.yaml").is_symlink() and "70" in real.read_text(encoding="utf-8")
    settings.commit(home, {}, {"action": "undo"})
    assert (home / "settings.yaml").is_symlink() and "70" not in real.read_text(encoding="utf-8")


def test_an_empty_amount_takes_the_default(home):
    (home / "config.yaml").write_text("corroboration_value_usd:\nbudgets: {hourly_rate_usd: }\n", encoding="utf-8")
    cfg = load_config(home)
    assert cfg.get("corroboration_value_usd") == DEFAULTS["corroboration_value_usd"]
    assert cfg.get("budgets", "hourly_rate_usd") == DEFAULTS["budgets"]["hourly_rate_usd"]


def test_health_says_that_the_named_profiles_file_is_not_there(home, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_PROFILES", str(home / "gone.yaml"))
    why = {r.code: r.text for r in health.read(home, 1_800_000_000).why}
    assert "profiles_missing" in why and "gone.yaml" not in why["profiles_missing"] and str(home) not in why["profiles_missing"]


def test_an_infinite_corroboration_value_still_loads(home):
    (home / "config.yaml").write_text("corroboration_value_usd: .inf\n", encoding="utf-8")
    assert load_config(home).get("corroboration_value_usd") == float("inf")
