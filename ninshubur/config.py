# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Configuration: ``config.yaml`` (sources with trust blocks, budgets, LLM endpoints, sinks).

Secrets never live here, only the names of environment variables. Loading validates the
shape and the trust blocks; anything invalid is a ``ConfigError`` and nothing runs.
"""
from __future__ import annotations

import copy
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from . import __version__
from .home import data_home, not_a_mapping, not_utf8
from .policy import SECONDS_PER_DAY, Policy, _parse_day, check_url, host_of

# Every request names the crawler: the User-Agent starts with this, whatever config.yaml says, and robots.txt is read for
# this product token alone, so a site owner can find the crawler in their logs and block it by name.
UA_PREFIX = "Ninshubur/"
ROBOTS_TOKEN = "Ninshubur"  # noqa: S105 - the robots.txt product token, not a secret
# The two trust-block fields of guardrail G3's reviewed path exception. They belong to the source a person reviewed and
# are never copied to another one (the explorer's probes leave them behind).
ROBOTS_PATH_EXCEPTION_FIELDS = ("robots_reviewed_paths", "robots_reviewed_terms_url")

DEFAULTS: dict[str, Any] = {
    "user_agent": f"Ninshubur/{__version__} (+https://github.com/alexb-joat/ninshubur; contact: https://github.com/alexb-joat/ninshubur/issues)",
    "timezone": "Europe/Lisbon",
    "llm": {
        "local": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b", "embed_model": "nomic-embed-text",
                  "embed_query_prefix": "search_query: ", "embed_document_prefix": "search_document: ",
                  "timeout_s": 60, "concurrency": 1},
        # An OpenAI-compatible router (e.g. Trioditis). It may forward to cloud models, so it always counts as remote.
        "router": {"enabled": False, "base_url": "http://127.0.0.1:8787/v1", "api_key_env": "NINSHUBUR_ROUTER_KEY",
                   "timeout_s": 120, "concurrency": 4, "models": {}},
        "cloud": {"enabled": False, "base_url": "https://api.openai.com/v1", "api_key_env": "NINSHUBUR_CLOUD_KEY",
                  "model": "gpt-5-mini", "price_usd_per_mtok": {"input": 0.25, "output": 2.0}},
        "caps": {"daily_usd": 0.50, "daily_tokens": 300000},
        "person_data": "local_only",
    },
    "budgets": {"daily_bytes": 200_000_000, "daily_human_minutes": 45, "hourly_rate_usd": 60},
    "scheduler": {"tick_s": 30, "max_concurrent_sources": 4, "per_host_rps": 1.0, "boost_cooldown_s": 600, "jitter": 0.10},
    # Phase 2 relevance: add the cached embedding (`ninshubur embed`) to the score. Off until it is measured on labels.
    "relevance": {"embeddings": {"enabled": False, "per_tick": 256}},
    "corroboration_value_usd": 300,
    "exploration_share": 0.1,
    "base_value_usd": {
        "service_request_lead": 400, "hiring_signal_outreach": 250, "outreach_window": 200, "conference_prospecting": 600,
        "cfp_submit": 800, "local_meeting_suggestion": 150, "pain_content_idea": 60, "tooling_adopt": 100,
        "tool_deprecation": 300, "tool_price_change": 100, "tool_outage": 50,
    },
    "costs": {
        "travel_same_city_usd": 0, "travel_same_country_usd": 150, "travel_abroad_usd": 600,
        "minutes": {"conference_prospecting": 20, "cfp_submit": 120, "hiring_signal_outreach": 15, "service_request_lead": 10,
                    "tool_outage": 0, "outreach_window": 15, "local_meeting_suggestion": 20},
    },
    "sinks": {
        "ics": {"path": "feeds/timings.ics"},
    },
    "api": {"host": "127.0.0.1", "port": 8791},
    "sources": {},
}

# The top-level keys of config.yaml that something reads. ``retention_months`` is read by nothing, but older copies of the
# example have it, so it is not worth a note.
TOP_KEYS = frozenset(DEFAULTS) | {"explorer", "serve", "retention_months"}

# The trust fields every source must carry: the floor in code. The shipped policy's admission.required_trust_fields is
# the same list (a test holds them equal); a user policy may add fields, never remove one.
TRUST_FIELDS = ("tier", "owner", "owner_url", "terms_url", "licence", "legal_basis", "rate_limit",
                "expected_content_type", "schema", "reviewed_by", "reviewed_at", "review_every_days")


class ConfigError(Exception):
    pass


@dataclass
class SourceConfig:
    name: str
    adapter: str
    params: dict = field(default_factory=dict)
    enabled: bool = True
    trust: dict = field(default_factory=dict)
    base_interval_s: int | None = None
    max_interval_s: int | None = None

    @property
    def tier(self) -> int:
        return int(self.trust.get("tier", 3))

    @property
    def schema_id(self) -> str:
        return str(self.trust.get("schema", ""))

    @property
    def legal_basis(self) -> str:
        return str(self.trust.get("legal_basis", "public_business_info"))

    @property
    def expected_content_type(self) -> str:
        return str(self.trust.get("expected_content_type", ""))

    @property
    def robots_reviewed_status(self) -> int | None:
        """The robots.txt status (401 or 403) a person reviewed and accepted for this source's hosts, or None.
        Only that exact answer is let through; a real robots.txt, a 5xx or a network error are judged as usual."""
        v = self.trust.get("robots_reviewed_status")
        return int(v) if v is not None else None

    @property
    def robots_reviewed_paths(self) -> tuple[str, ...]:
        """The path prefixes (1 to 3) a person reviewed against this source's written terms, or ``()``. Only valid
        together with ``robots_reviewed_terms_url``; anything malformed reads as no exception at all (the loader already
        refuses such a config, so this is the second lock)."""
        paths, terms = self.trust.get("robots_reviewed_paths"), self.trust.get("robots_reviewed_terms_url")
        if paths is None or reviewed_paths_problem(paths, terms):
            return ()
        return tuple(paths)

    @property
    def robots_reviewed_terms_url(self) -> str | None:
        """The https URL of the terms that invite programs to use the reviewed paths, or None."""
        paths, terms = self.trust.get("robots_reviewed_paths"), self.trust.get("robots_reviewed_terms_url")
        return None if paths is None or reviewed_paths_problem(paths, terms) else str(terms)

    def reviewed_at_ts(self) -> float | None:
        return _parse_day(self.trust.get("reviewed_at"))

    def review_due_at(self) -> float | None:
        at = self.reviewed_at_ts()
        every = self.trust.get("review_every_days")
        if at is None or every is None:
            return None
        return at + int(every) * SECONDS_PER_DAY


MAX_REVIEWED_PATHS = 3


def reviewed_paths_problem(paths: Any, terms_url: Any) -> str | None:
    """Why ``robots_reviewed_paths`` / ``robots_reviewed_terms_url`` are not a valid pair (a plain sentence that says how
    to fix it), or None when they are valid or both absent. A path prefix is literal: it starts with ``/``, is longer than
    ``/``, and has no query, fragment, wildcard, escape, space, control character, ``.``/``..`` segment or empty segment."""
    if paths is None and terms_url in (None, ""):
        return None
    if paths is None or terms_url in (None, ""):
        have, lack = ("robots_reviewed_paths", "robots_reviewed_terms_url") if paths is not None else (
            "robots_reviewed_terms_url", "robots_reviewed_paths")
        return (f"{have} is set without {lack}; the two go together: a person who has read the site's terms records the "
                "path prefixes and the URL of those terms. Add the missing one, or remove both")
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_REVIEWED_PATHS:
        n = f" ({len(paths)} given)" if isinstance(paths, list) else ""
        return (f"robots_reviewed_paths must be a list of 1 to {MAX_REVIEWED_PATHS} path prefixes{n}; "
                "list only the paths the site's terms invite programs to use")
    for p in paths:
        if not isinstance(p, str) or not p.startswith("/") or p == "/":
            return (f"robots_reviewed_paths entry {p!r} must start with / and be longer than / (a bare / would be the "
                    "whole host); write the API's own prefix, for example /api")
        if any(c in p for c in "?#*$\\%;") or any(ord(c) < 0x21 or ord(c) == 0x7F for c in p):
            return (f"robots_reviewed_paths entry {p!r} must be a plain path prefix: no query, fragment, wildcard, "
                    "percent-escape, space or control character")
        segs = p[1:].split("/")
        if segs[-1] == "":
            segs = segs[:-1]  # one trailing slash is fine: /api/ means /api
        if not segs or any(sg in ("", ".", "..") for sg in segs):
            return f"robots_reviewed_paths entry {p!r} must not have an empty, . or .. segment"
    if not isinstance(terms_url, str) or not terms_url.startswith("https://") or check_url(terms_url):
        return ("robots_reviewed_terms_url must be a valid https URL of the page where the site's terms invite "
                "programs to use that API")
    return None


@dataclass
class Config:
    data: dict
    sources: dict[str, SourceConfig]
    path: Path | None
    warnings: list[str] = field(default_factory=list)
    watched: dict[str, list[str]] = field(default_factory=dict)  # boards boards.yaml added, per source

    def get(self, *path: str, default: Any = None) -> Any:
        cur: Any = self.data
        for k in path:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    @property
    def user_agent(self) -> str:
        ua = self.data.get("user_agent")
        if (why := user_agent_problem(ua)) is not None:  # load_config refused it already; a Config built by hand can't skip it
            raise ConfigError(why)
        return str(ua)


def user_agent_problem(ua: Any) -> str | None:
    """Why ``ua`` can't be the User-Agent, or None. It must start with ``Ninshubur/`` and be one line of printable text."""
    shown = repr(ua)[:80]
    if not isinstance(ua, str) or not ua.startswith(UA_PREFIX) or len(ua) > 300 or any(ch < " " or ch == "\x7f" for ch in ua):
        return (f"user_agent in config.yaml must start with `{UA_PREFIX}` (got {shown}): write `{UA_PREFIX}<anything>` on one "
                f"line, at most 300 characters, for example `{UA_PREFIX}{__version__} (+https://example.org/contact)` with your own "
                "contact URL. A site must be able to identify the crawler by name and block it in robots.txt, so it never "
                "sends another program's name")
    return None


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def config_path(home: Path | None = None) -> Path | None:
    """The config.yaml in use, or None. A file named in NINSHUBUR_CONFIG that isn't there is refused: reading another one in
    its place, or writing to it, is not what was asked."""
    env = os.environ.get("NINSHUBUR_CONFIG")
    if env and not Path(env).expanduser().is_file():
        raise ConfigError(f"NINSHUBUR_CONFIG names {Path(env).expanduser().absolute()}, and there is no such file; correct the path, "
                          "or unset NINSHUBUR_CONFIG to use config.yaml in the data folder")
    candidates = [Path(env).expanduser()] if env else []
    candidates += [(home or data_home()) / "config.yaml", Path("config.yaml")]
    for c in candidates:
        if c.is_file():
            return c
    return None


def load_config(home: Path | None = None, path: Path | None = None, policy: Policy | None = None, *,
                quiet_overlay: bool = False) -> Config:
    """``quiet_overlay``: don't print the overlay's warnings to standard error (they are still in ``cfg.warnings``);
    ``settings list`` sets it because it prints them itself, once, with the list."""
    path = path or config_path(home)
    raw: dict = {}
    if path is not None:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except UnicodeDecodeError as e:
            raise ConfigError(f"cannot load {path}: {not_utf8(e)}") from e
        except (OSError, yaml.YAMLError) as e:
            raise ConfigError(f"cannot load {path}: {e}") from e
        if not isinstance(raw, dict):
            raise ConfigError(f"{path} is not a mapping")
        if (why := not_a_mapping(raw.get("sources"))) is not None:
            raise ConfigError(f"{path}: sources {why}")
    data = _deep_merge(copy.deepcopy(DEFAULTS), raw)   # a copy: a caller that changes its config never changes the defaults
    from .settings import merge_overlay  # settings.yaml: the learnable keys `ninshubur settings apply` wrote (imported here: settings imports config)
    data, overlay_warnings = merge_overlay(data, home or data_home(), announce=not quiet_overlay)
    from .boards import merge_watched  # boards.yaml: the job boards `ninshubur sources boards --watch` added
    data, watched, board_warnings = merge_watched(data, home or data_home())
    for w in board_warnings if not quiet_overlay else ():
        print(f"warning: {w}", file=sys.stderr)
    cfg = Config(data=data, sources={}, path=path, warnings=overlay_warnings + board_warnings, watched=watched)
    if (why := user_agent_problem(data.get("user_agent"))) is not None:
        raise ConfigError(why)
    _validate_llm(cfg)
    _validate_api(cfg)
    _validate_load(cfg)
    _validate_minutes(cfg)
    _validate_values(cfg)
    for name, s in (data.get("sources") or {}).items():
        cfg.sources[name] = _source(name, s, policy, cfg.warnings)
    return cfg


def amount(value: Any) -> float | None:
    """``value`` as a plain number of 0 or more, else None. Nothing is larger than NaN, so as a cap it would be no cap."""
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def same_address(a: str, b: str) -> bool:
    """True when two model URLs name one server: ``localhost``, ``127.0.0.1`` and ``::1`` are all this machine."""
    def parts(url: str) -> tuple:
        u = urlsplit(url.strip().rstrip("/"))
        host = (u.hostname or "").lower()
        host = "127.0.0.1" if host in ("localhost", "::1") else host
        try:
            port = u.port or {"http": 80, "https": 443}.get(u.scheme.lower())
        except ValueError:
            return (url,)
        return u.scheme.lower(), host, port, u.path

    return parts(a) == parts(b)


def _validate_llm(cfg: Config) -> None:
    local = cfg.get("llm", "local", "base_url")
    if check_url(str(local), allow_http_local=True) is not None or host_of(str(local)) not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError(f"llm.local.base_url must be a local http(s) endpoint, got {local!r}")
    cloud = cfg.get("llm", "cloud", "base_url")
    if cfg.get("llm", "cloud", "enabled") and check_url(str(cloud)) is not None:
        raise ConfigError(f"llm.cloud.base_url must be https, got {cloud!r}")
    router = str(cfg.get("llm", "router", "base_url", default="") or "")
    if cfg.get("llm", "router", "enabled"):
        if check_url(router, allow_http_local=True) is not None:
            raise ConfigError(f"llm.router.base_url must be https, or http on this machine, got {router!r}")
        if same_address(router, str(local)):
            # Same address: the "local" slot would be the router, and person data could reach a cloud model.
            raise ConfigError("llm.local.base_url must not be the router's address (llm.router.base_url)")
        models = cfg.get("llm", "router", "models", default={}) or {}
        if not isinstance(models, dict) or not models:
            raise ConfigError("llm.router.models must list at least one model with price_usd_per_mtok")
        for name, m in models.items():
            price = (m or {}).get("price_usd_per_mtok") if isinstance(m, dict) else None
            if not isinstance(price, dict) or any(amount(price.get(k)) is None for k in ("input", "output")):
                raise ConfigError(f"llm.router.models.{name}.price_usd_per_mtok needs input and output >= 0")
    for slot in ("local", "router"):
        c = int(cfg.get("llm", slot, "concurrency", default=1) or 0)
        if not 1 <= c <= 16:
            raise ConfigError(f"llm.{slot}.concurrency must be between 1 and 16")
    if cfg.get("llm", "person_data") != "local_only":
        raise ConfigError("llm.person_data must be 'local_only'")
    for k in ("daily_usd", "daily_tokens"):
        v = cfg.get("llm", "caps", k, default=0)
        if amount(v) is None:
            raise ConfigError(f"llm.caps.{k} must be a plain number of 0 or more, got {v!r}")


# Load on other people's hosts: limits config.yaml can't cross. Each was a way to switch politeness off from config alone.
DAILY_BYTES_MAX = 2_000_000_000  # ten times the shipped 200 MB; above it the budget no longer bounds anything
JITTER_MAX = 0.5                 # at 1 or more a source's next run can land on the next tick, whatever its interval
PER_HOST_RPS_MAX = 1.0           # the shipped policy's fetch.per_host_rps_max, which a user policy can only lower
TICK_MIN_S = 1                   # the daemon's wait between two rounds; at 0 or below it would go round without a pause
MIN_INTERVAL_S = 300             # a source's own base_interval_s / max_interval_s; half the shortest shipped adapter's (600 s)


def _number(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _validate_minutes(cfg: Config) -> None:
    """``budgets.daily_human_minutes`` as a number: a word there passed ``check`` and ``budget`` printed it."""
    budgets = cfg.data.get("budgets")
    if not isinstance(budgets, dict):
        return
    raw = budgets.get("daily_human_minutes")
    try:
        minutes = float(DEFAULTS["budgets"]["daily_human_minutes"] if raw is None else raw)
    except (TypeError, ValueError):
        minutes = -1.0
    if isinstance(raw, bool) or not (math.isfinite(minutes) and minutes >= 0):
        raise ConfigError(f"budgets.daily_human_minutes in config.yaml must be a number of minutes, 0 or more, got {raw!r}; write for "
                          "example `daily_human_minutes: 45`")
    if not isinstance(raw, int | float):
        budgets["daily_human_minutes"] = int(minutes) if minutes.is_integer() else minutes


def _validate_values(cfg: Config) -> None:
    """The money and minutes config.yaml sets: a word or ``.nan`` passed ``check`` and ended ``run`` in a crash, and a
    negative number raised the return of everything. A number written as text becomes one; no upper limit is added."""
    from .settings import LEARNABLE, MISSING, lookup
    for s in LEARNABLE:
        if s.kind != "usd" and s.path[:2] != ("costs", "minutes"):
            continue
        raw = lookup(cfg.data, s.path)
        if raw is MISSING or (s.key == "corroboration_value_usd" and raw == math.inf):  # .inf: the policy's number counts
            continue
        node = cfg.data
        for part in s.path[:-1]:
            node = node[part]
        if raw is None:  # an empty value: the default, as if the line were not there
            if s.default is MISSING:
                del node[s.path[-1]]
            else:
                node[s.path[-1]] = s.default
            continue
        n = None if isinstance(raw, bool) else amount(raw)
        if n is None:
            raise ConfigError(f"{s.key} in config.yaml must be a number, 0 or more, got {raw!r}; write for example "
                              f"`{s.path[-1]}: {s.default}`")
        if isinstance(raw, str):
            node[s.path[-1]] = n


def _validate_load(cfg: Config) -> None:
    """The keys that set how hard Ninshubur asks other people's hosts for pages. config.yaml may make them gentler; past
    these limits it is refused at load, with the key, the limit and the reason, rather than read as something else."""
    daily = cfg.get("budgets", "daily_bytes")
    if not isinstance(daily, int) or isinstance(daily, bool) or not 1 <= daily <= DAILY_BYTES_MAX:
        raise ConfigError(f"budgets.daily_bytes must be a whole number from 1 to {DAILY_BYTES_MAX:_}, got {daily!r}: "
                          "it caps the bytes downloaded a day, and the fetcher would read 0 as no cap at all")
    jitter = _number(cfg.get("scheduler", "jitter"))
    if jitter is None or not 0 <= jitter <= JITTER_MAX:
        raise ConfigError(f"scheduler.jitter must be a number from 0 to {JITTER_MAX}, got {cfg.get('scheduler', 'jitter')!r}: "
                          "it spreads each source's next run by that share of its interval, and at 1 or more a source "
                          "could run again on the next tick")
    rps = _number(cfg.get("scheduler", "per_host_rps"))
    if rps is None or not 0 < rps <= PER_HOST_RPS_MAX:
        raise ConfigError(f"scheduler.per_host_rps must be a number above 0 and at most {PER_HOST_RPS_MAX}, got "
                          f"{cfg.get('scheduler', 'per_host_rps')!r}: one request a second to one host is the most "
                          "Ninshubur sends")
    tick = cfg.get("scheduler", "tick_s")
    if isinstance(tick, str):  # `tick_s: "30"` is taken, as it always was
        try:
            tick = cfg.data["scheduler"]["tick_s"] = float(tick)
        except ValueError:
            pass
    elif tick is None:  # a blank `tick_s:` is the default
        tick = cfg.data["scheduler"]["tick_s"] = DEFAULTS["scheduler"]["tick_s"]
    tick = _number(tick)
    if tick is None or not TICK_MIN_S <= tick < float("inf"):
        raise ConfigError(f"scheduler.tick_s in config.yaml must be a number of seconds, {TICK_MIN_S} or more, got "
                          f"{cfg.get('scheduler', 'tick_s')!r}: the daemon waits that long between its rounds; write for "
                          "example `tick_s: 30`")


def _validate_interval(name: str, s: dict) -> None:
    for key in ("base_interval_s", "max_interval_s"):
        v = s.get(key)
        if v is None:
            continue
        if not isinstance(v, int) or isinstance(v, bool) or v < MIN_INTERVAL_S:
            raise ConfigError(f"source {name!r}: {key} must be a whole number of seconds, at least {MIN_INTERVAL_S}, got "
                              f"{v!r}: the shipped adapters wait 10 minutes to a day, and under 5 minutes one site is asked for "
                              "the same pages again within a few ticks")
    base, mx = s.get("base_interval_s"), s.get("max_interval_s")
    if base is not None and mx is not None and mx < base:
        raise ConfigError(f"source {name!r}: max_interval_s ({mx}) is below base_interval_s ({base}); the scheduler would "
                          "use the smaller one")


def _validate_api(cfg: Config) -> None:
    host = str(cfg.get("api", "host"))
    key = os.environ.get("NINSHUBUR_API_KEY", "")
    if host not in ("127.0.0.1", "localhost", "::1") and len(key) < 32:
        raise ConfigError("api.host is not loopback and NINSHUBUR_API_KEY is missing or shorter than 32 chars")


def _source(name: str, s: Any, policy: Policy | None, warnings: list[str]) -> SourceConfig:
    if not isinstance(s, dict) or not s.get("adapter"):
        raise ConfigError(f"source {name!r}: needs an adapter")
    if not isinstance(name, str) or not name.replace("-", "").replace("_", "").isalnum():
        raise ConfigError(f"source name {name!r}: letters, digits, - and _ only")
    _validate_interval(name, s)
    trust = s.get("trust") or {}
    if (why := not_a_mapping(trust)) is not None:
        raise ConfigError(f"source {name!r}: trust {why}")
    added = [] if policy is None else [k for k in policy.get("admission", "required_trust_fields", default=[])
                                       if isinstance(k, str) and k not in TRUST_FIELDS]
    missing = [k for k in (*TRUST_FIELDS, *added) if trust.get(k) in (None, "")]
    if missing:
        why = [k for k in missing if k in added]
        raise ConfigError(f"source {name!r}: trust block missing {missing}" + (
            f" ({', '.join(why)}: required by admission.required_trust_fields in your policy.yaml)" if why else ""))
    try:
        tier = int(trust["tier"])
    except (TypeError, ValueError):
        raise ConfigError(f"source {name!r}: tier must be 0-3") from None
    if tier not in (0, 1, 2, 3):
        raise ConfigError(f"source {name!r}: tier must be 0-3")
    for u in ("owner_url", "terms_url"):
        if check_url(str(trust[u])):
            raise ConfigError(f"source {name!r}: trust.{u} must be a valid https URL")
    if _parse_day(trust.get("reviewed_at")) is None:
        raise ConfigError(f"source {name!r}: trust.reviewed_at must be an ISO date")
    if trust.get("robots_reviewed_status") is not None and str(trust["robots_reviewed_status"]) not in ("401", "403"):
        raise ConfigError(f"source {name!r}: trust.robots_reviewed_status is {trust['robots_reviewed_status']!r}; "
                          "only 401 or 403 can be reviewed (other 4xx already mean no robots rules, and a 5xx or "
                          "network error always disallows). Remove the key or set it to the status robots.txt answers")
    if problem := reviewed_paths_problem(trust.get("robots_reviewed_paths"), trust.get("robots_reviewed_terms_url")):
        raise ConfigError(f"source {name!r}: trust.{problem}")
    if policy is not None:
        if trust["legal_basis"] not in policy.legal_bases:
            raise ConfigError(f"source {name!r}: legal_basis {trust['legal_basis']!r} not allowed by policy")
        limit = int(policy.tier(tier)["review_every_days"])
        if int(trust["review_every_days"]) > limit:
            raise ConfigError(f"source {name!r}: review_every_days {trust['review_every_days']} exceeds tier {tier} max {limit}")
    params = s.get("params") or {}
    if not isinstance(params, dict):
        raise ConfigError(f"source {name!r}: params must be a mapping")
    return SourceConfig(name=name, adapter=str(s["adapter"]), params=params, enabled=bool(s.get("enabled", True)),
                        trust=trust, base_interval_s=s.get("base_interval_s"), max_interval_s=s.get("max_interval_s"))
