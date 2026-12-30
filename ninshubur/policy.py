# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Policy: what may be fetched, admitted, stored and sent to a model.

The shipped ``policy.yaml`` is the floor. A user policy at ``$NINSHUBUR_HOME/policy.yaml``
may tighten any setting but never loosen one; keys it is not allowed to touch are ignored
and reported. Loading fails closed: if either file is unreadable or malformed, no fetch
can happen because no ``Policy`` object exists.
"""
from __future__ import annotations

import ipaddress
import math
import re
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

SHIPPED = Path(__file__).with_name("policy.yaml")

SECONDS_PER_DAY = 86400.0
SOURCE_HEALTH_FETCHABLE = frozenset({"ok", "suspect"})
HARD_CRITERIA = ("H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8")


class PolicyError(Exception):
    """Policy could not be loaded or a user policy tried to loosen the floor."""


@dataclass(frozen=True)
class Refusal:
    code: str
    reason: str

    def __str__(self) -> str:
        return f"{self.code}: {self.reason}"


@dataclass(frozen=True)
class Check:
    criterion: str
    ok: bool
    detail: str


# --- merge rules ------------------------------------------------------------------------
DENIED = ("fetch", "denied_hosts")
_TIERS = ("0", "1", "2", "3")  # admission.tiers keys as paths spell them (the YAML has them as numbers)
# path -> how the user value combines with the shipped value. Anything not listed here is
# read-only for the user policy.
MERGE_RULES: dict[tuple[str, ...], str] = {
    ("fetch", "denied_hosts"): "union",
    ("fetch", "max_hops"): "min",
    ("fetch", "request_deadline_s"): "min",
    ("fetch", "max_body_bytes_default"): "min",
    ("fetch", "max_body_bytes_hard"): "min",
    ("fetch", "decompression_ratio_max"): "min",
    ("fetch", "per_host_rps_max"): "min",
    ("fetch", "robots", "cache_s"): "min",
    ("fetch", "derived_links", "allowed_adapters"): "intersection",
    ("fetch", "derived_links", "max_per_document"): "min",
    ("fetch", "derived_links", "path_terms"): "intersection",
    ("fetch", "derived_links", "max_query_len"): "min",
    ("explorer", "max_url_len"): "min",
    ("explorer", "max_depth"): "min",
    ("explorer", "max_query_params"): "min",
    ("explorer", "hosts_per_site"): "min",
    ("explorer", "pages_per_site_day"): "min",
    ("explorer", "pages_per_shape"): "min",
    ("explorer", "max_body_bytes"): "min",
    ("explorer", "daily_bytes"): "min",
    ("explorer", "min_delay_s"): "max",
    ("explorer", "sites_at_once"): "min",
    ("explorer", "near_duplicate_hamming"): "max",
    ("explorer", "near_duplicate_share"): "min",
    ("explorer", "no_yield_pages"): "min",
    ("explorer", "year_min"): "max",
    ("explorer", "years_ahead"): "min",
    ("explorer", "content_types"): "intersection",
    ("explorer", "parser_memory_mb"): "min",
    ("explorer", "parser_cpu_s"): "min",
    ("explorer", "parser_timeout_s"): "min",
    ("explorer", "tripwire_ssrf"): "min",
    ("explorer", "tripwire_window_s"): "max",
    ("explorer", "probe_tries"): "min",
    ("explorer", "disk_quota_bytes"): "min",
    ("explorer", "max_hops"): "min",              # fewer hops from a candidate page
    ("explorer", "yield_hops"): "min",            # no extra hop from a page that brought a new record
    ("explorer", "links_per_page"): "min",        # fewer links offered from one page
    ("explorer", "trial_pages_per_day"): "min",   # fewer pages a day from a site in trial
    ("explorer", "trial_days"): "max",            # a longer trial before a site can be admitted on time
    ("explorer", "trial_clean_fetches"): "max",   # more clean pages before a site is admitted
    ("explorer", "trial_min_clean"): "max",       # ... and more of them when it is admitted on time
    ("explorer", "admitted_stale_days"): "min",   # an admitted site goes back to trial sooner without a clean page
    ("explorer", "content_shift_bits"): "min",    # ... or on a smaller change to its front page
    ("admission", "min_field_validity"): "max",
    ("admission", "required_trust_fields"): "union",  # a trust field every source must carry
    **{("admission", "tiers", t, "review_every_days"): "min" for t in _TIERS},  # a source reviewed more often
    **{("admission", "tiers", t, "confidence_cap"): "min" for t in _TIERS},     # less certainty a tier can claim
    ("reputation", "suspect_below"): "max",
    ("reputation", "quarantine_below"): "max",
    ("reputation", "taint_events_24h"): "min",
    ("detectors", "schema_violation_ratio"): "min",
    ("detectors", "item_explosion_factor"): "min",
    ("detectors", "max_depth"): "min",
    ("detectors", "base64_run_min"): "min",
    ("detectors", "lookalike_max_distance"): "max",
    ("person_data", "allowed_sources"): "intersection",
    ("person_data", "allowed_fields"): "intersection",
    ("person_data", "forbidden_fields"): "union",
    ("legal_basis", "allowed"): "intersection",
    ("retention", "months"): "min",
    ("retention", "sweep_every_s"): "min",
    ("retention", "snapshots_days"): "min",
    ("retention", "quarantine_days"): "min",
    ("retention", "gold_pages_days"): "min",
    ("corroboration", "value_usd"): "min",
}


@dataclass(frozen=True)
class Range:
    """The values a "min" or "max" key may take, whatever the shipped value. A tighter value outside the range is
    refused, not ignored: the code that reads it would break, or would read it as no limit at all."""
    lo: float | None = None   # the lowest value the code reads as a limit
    above: bool = False       # lo itself is out: the value must be more than lo
    hi: float | None = None   # the highest
    whole: bool = False       # the code reads a whole number; a fraction is taken rounded toward zero
    why: str = ""             # why the range is narrower than any number

    def text(self) -> str:
        if self.lo is None and self.hi is None:
            span = "any number"
        elif self.lo is None:
            span = f"{self.hi:g} or less"
        elif self.hi is not None and not self.above:
            span = f"{self.lo:g} to {self.hi:g}"
        else:
            span = (f"more than {self.lo:g}" if self.above else f"{self.lo:g} or more") + (
                f" and {self.hi:g} or less" if self.hi is not None else "")
        return ("a whole number, " if self.whole else "") + span

    def holds(self, v: float) -> bool:
        if self.lo is not None and (v <= self.lo if self.above else v < self.lo):
            return False
        return self.hi is None or v <= self.hi

    def fix(self, v: float) -> str:
        """What to set instead of ``v``, which the range does not hold."""
        if self.hi is not None and v > self.hi:
            return f"{self.hi:g} or less"
        return f"more than {self.lo:g}" if self.above else f"{self.lo:g} or more"


_COUNT = "a count: 0 is the strictest, and a negative count means nothing"
_BYTES = "bytes: 0 is the strictest, and a negative size means nothing"
_SECONDS = "seconds: 0 is the strictest, and a negative time means nothing"
_DAYS = "days: 0 is the strictest, and a negative time means nothing"
_SHARE = "a share: 0 is the strictest, and a negative share means nothing"
_STOPS_SITE = "the explorer stops a site for good when a page breaks a parser limit"
_NO_READER = "no code reads it yet"
# Every "min" and "max" key in MERGE_RULES has a range here (tests/test_policy_edge_values.py holds it to that), so a
# new key needs a decision on which values its code can read. A user value is checked against it after rounding.
RANGES: dict[tuple[str, ...], Range] = {
    ("fetch", "max_hops"): Range(0, whole=True, why="redirects followed: " + _COUNT),
    ("fetch", "request_deadline_s"): Range(0, above=True, why="at 0 every request is started, then cut off, and the "
                                                              "failure counts against its source"),
    ("fetch", "max_body_bytes_default"): Range(0, whole=True, why="the size a source's test answer must fit in to be "
                                                                  "admitted; " + _BYTES),
    ("fetch", "max_body_bytes_hard"): Range(1, whole=True, why="at 0 every page is still fetched, then failed as too "
                                                               "large, which quarantines its source"),
    ("fetch", "decompression_ratio_max"): Range(1, why="an uncompressed body has a ratio of 1, so under 1 every page "
                                                       "counts as a decompression bomb and quarantines its source"),
    ("fetch", "per_host_rps_max"): Range(0.01, why="the fetcher reads anything lower as 0.01, one request to a host "
                                                   "every 100 s"),
    ("fetch", "robots", "cache_s"): Range(0, why="0 reads robots.txt again before every request; " + _SECONDS),
    ("fetch", "derived_links", "max_per_document"): Range(0, whole=True, why="links followed from one page, " + _COUNT),
    ("fetch", "derived_links", "max_query_len"): Range(0, whole=True, why="characters, " + _COUNT),
    ("explorer", "max_url_len"): Range(0, whole=True, why="characters, " + _COUNT),
    ("explorer", "max_depth"): Range(0, whole=True, why="path segments, " + _COUNT),
    ("explorer", "max_query_params"): Range(0, whole=True, why=_COUNT),
    ("explorer", "hosts_per_site"): Range(0, whole=True, why=_COUNT),
    ("explorer", "pages_per_site_day"): Range(0, whole=True, why=_COUNT),
    ("explorer", "pages_per_shape"): Range(0, whole=True, why=_COUNT),
    ("explorer", "max_body_bytes"): Range(1, whole=True, why="at 0 every page is still fetched, then failed as too "
                                                             "large, and the explorer stops its site for good"),
    ("explorer", "daily_bytes"): Range(1, whole=True, why="the fetcher reads 0 as no daily cap at all"),
    ("explorer", "min_delay_s"): Range(0, hi=86400, why="a run waits this long between two requests to one host (its "
                                                        "robots.txt, then the page), so over a day one run would "
                                                        "hang for days"),
    ("explorer", "sites_at_once"): Range(1, whole=True, why="1 asks one site after the other; a cycle with none asks nobody"),
    ("explorer", "near_duplicate_hamming"): Range(0, whole=True, why="simhash bits, " + _COUNT),
    ("explorer", "near_duplicate_share"): Range(0, why=_SHARE),
    ("explorer", "no_yield_pages"): Range(0, whole=True, why=_COUNT),
    ("explorer", "year_min"): Range(whole=True),
    ("explorer", "years_ahead"): Range(whole=True),  # an offset from this year: -1 refuses URLs that name this year
    ("explorer", "max_hops"): Range(0, whole=True, why=_COUNT),
    ("explorer", "yield_hops"): Range(0, whole=True, why=_COUNT),
    ("explorer", "links_per_page"): Range(0, whole=True, why="a count: 0 is the strictest, and below 0 the code would "
                                                             "follow every link on the page but the last"),
    ("explorer", "trial_pages_per_day"): Range(0, whole=True, why=_COUNT),
    ("explorer", "trial_days"): Range(0, whole=True, why=_DAYS),
    ("explorer", "trial_clean_fetches"): Range(0, whole=True, why=_COUNT),
    ("explorer", "trial_min_clean"): Range(0, whole=True, why=_COUNT),
    ("explorer", "admitted_stale_days"): Range(0, whole=True, why=_DAYS),
    ("explorer", "content_shift_bits"): Range(0, whole=True, why="simhash bits, " + _COUNT),
    ("explorer", "parser_memory_mb"): Range(1, whole=True, why="at 0 the parser crashes on every page and "
                                                               + _STOPS_SITE + "; below 0 the sandbox can't start"),
    ("explorer", "parser_cpu_s"): Range(1, whole=True, why="at 0 every page fails as a parser timeout and "
                                                           + _STOPS_SITE + "; below 0 the sandbox can't start"),
    ("explorer", "parser_timeout_s"): Range(0, above=True, why="at 0 every page fails as a parser timeout and "
                                                               + _STOPS_SITE),
    ("explorer", "tripwire_ssrf"): Range(1, whole=True, why="at 0 the tripwire trips with no attempt at all and writes "
                                                            "the STOP file; 1 trips on the first attempt"),
    ("explorer", "tripwire_window_s"): Range(0, whole=True, why=_SECONDS),
    ("explorer", "probe_tries"): Range(0, whole=True, why=_COUNT),
    ("explorer", "disk_quota_bytes"): Range(0, whole=True, why=_BYTES),
    ("admission", "min_field_validity"): Range(0, why=_SHARE),
    **{("admission", "tiers", t, "review_every_days"): Range(0, whole=True, why=_DAYS) for t in _TIERS},
    **{("admission", "tiers", t, "confidence_cap"): Range(0, why=_SHARE) for t in _TIERS},
    ("reputation", "suspect_below"): Range(0, why="a reputation, " + _SHARE),
    ("reputation", "quarantine_below"): Range(0, why="a reputation, " + _SHARE),
    ("reputation", "taint_events_24h"): Range(1, whole=True, why="at 0 every source is quarantined with no taint event "
                                                                 "at all; 1 quarantines on the first"),
    ("detectors", "schema_violation_ratio"): Range(0, why=_SHARE),
    ("detectors", "item_explosion_factor"): Range(0, why="a factor: 0 is the strictest, and a negative factor means "
                                                         "nothing; " + _NO_READER),
    ("detectors", "max_depth"): Range(0, whole=True, why="nesting levels, " + _COUNT),
    ("detectors", "base64_run_min"): Range(50, whole=True, why="the scanner reads anything lower as 50 characters"),
    ("detectors", "lookalike_max_distance"): Range(0, whole=True, why="an edit distance, " + _COUNT),
    ("retention", "months"): Range(0, whole=True, why="0 keeps nothing past the next sweep, and a negative time means "
                                                      "nothing"),
    ("retention", "sweep_every_s"): Range(60, why="the sweep runs from the daemon's tick, 30 s by default, so under a "
                                                  "minute it would run on almost every tick"),
    ("retention", "snapshots_days"): Range(0, whole=True, why=_DAYS),
    ("retention", "quarantine_days"): Range(0, whole=True, why=_DAYS),
    ("retention", "gold_pages_days"): Range(0, whole=True, why=_DAYS),
    ("corroboration", "value_usd"): Range(0, why="dollars: 0 is the strictest, and a negative value means nothing"),
}
# Booleans that are "safe" when true: the user may set them true, never false.
TRUE_ONLY: frozenset[tuple[str, ...]] = frozenset({
    ("fetch", "https_only_except_local"),
    ("fetch", "robots", "honour"),
    ("fetch", "refuse_private_addresses"),
    ("fetch", "derived_links", "same_host_only"),
    ("detectors", "medium_holds"),
    ("person_data", "llm", "require_local"),
})
# Keys an older shipped policy had. A user policy may still hold them, so each says what became of it.
REMOVED: dict[tuple[str, ...], str] = {
    ("person_data", "social", k): "removed, because no code read it; what is skipped is now built in and cannot be "
                                  "switched off (PRIVACY.md, pages and accounts that ask not to be indexed). Delete the line"
    for k in ("skip_noindex", "skip_undiscoverable", "skip_no_unauthenticated_label")}
_SCORING = "a scoring step, not a limit; to be stricter, raise reputation.suspect_below or quarantine_below"
# Shipped keys a user policy may not change, each with the reason a note gives when one tries. Every shipped key is
# in MERGE_RULES, TRUE_ONLY or here (tests/test_policy.py holds it to that), so a new key needs a decision.
FIXED: dict[tuple[str, ...], str] = {
    ("fetch", "follow_redirects"): "no code reads it: the fetcher always follows redirects within the same site only, "
                                   "up to fetch.max_hops, which a user policy may lower",
    ("fetch", "never"): "it records what no code path does (tests/test_invariants.py pins the list); "
                        "an entry added here would add no check",
    ("person_data", "location_granularity"): "no code reads it; to keep no city, leave office_city out of "
                                             "person_data.allowed_fields",
    **{("admission", "tiers", t, "name"): "a label in output, not a limit" for t in _TIERS},
    **{("admission", "tiers", t, "reputation"): "the tier's starting reputation, which scales every reputation step; "
                                                "a scoring parameter, not a limit" for t in _TIERS},
    **{("admission", "tiers", t, "value_factor"): "a weight in the value estimate, not a limit" for t in _TIERS},
    ("reputation", "parse_ok"): _SCORING,
    ("reputation", "cap_above_default"): _SCORING,
    ("reputation", "schema_drift"): _SCORING,
    ("reputation", "taint_medium"): _SCORING,
    ("reputation", "taint_high"): _SCORING,
    ("reputation", "integrity"): _SCORING,
    ("reputation", "size_anomaly"): _SCORING,
    ("reputation", "decay_weekly"): "how fast reputation drifts back to the tier default; " + _SCORING,
    ("reputation", "clear_factor"): "the reputation a source restarts at after a quarantine is cleared; " + _SCORING,
}


def _flatten(d: dict, prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    out: dict[tuple[str, ...], Any] = {}
    for k, v in d.items():
        p = prefix + (str(k),)
        if isinstance(v, dict) and p not in MERGE_RULES:
            out.update(_flatten(v, p))
        else:
            out[p] = v
    return out


def undecided_keys(shipped: dict) -> list[str]:
    """Shipped keys with neither a merge rule nor a written reason to stay fixed. Empty for the shipped policy."""
    return [".".join(p) for p in _flatten(shipped)
            if p not in MERGE_RULES and p not in TRUE_ONLY and not str(FIXED.get(p, "")).strip()]


def _key(d: dict, k: str) -> Any:
    """The key of ``d`` that path element ``k`` names: ``"0"`` finds the YAML's numeric tier key 0."""
    return k if k in d else next((x for x in d if str(x) == k), k)


def _get(d: dict, path: tuple[str, ...]) -> Any:
    cur: Any = d
    for k in path:
        if not isinstance(cur, dict) or _key(cur, k) not in cur:
            return None
        cur = cur[_key(cur, k)]
    return cur


def _set(d: dict, path: tuple[str, ...], value: Any) -> None:
    cur = d
    for k in path[:-1]:
        cur = cur.setdefault(_key(cur, k), {})
    cur[_key(cur, path[-1])] = value


def _as_list(v: Any) -> list:
    if v is None:
        return []
    if isinstance(v, (list, tuple, set, frozenset)):
        return list(v)
    return [v]


def merge_tightening(shipped: dict, user: dict | None, where: str = "policy.yaml") -> tuple[dict, list[str]]:
    """Return (merged, notes). Notes name every user key that was ignored and why.

    Raises PolicyError, naming each key, ``where`` and the fix, when a tighter value is outside its key's range
    (``RANGES``): the code would break on it or read it as no limit, so nothing runs until it is fixed. The same for
    a denied host that names no one site: it would block nothing."""
    merged, notes, _ = _merge(shipped, user, where)
    return merged, notes


def _merge(shipped: dict, user: dict | None, where: str) -> tuple[dict, list[str], dict[tuple[str, ...], Any]]:
    """``merge_tightening`` plus ``rounded``: the user's own value for each whole-number key whose fraction was
    taken rounded toward zero, so ``ninshubur check`` can say so even when the result equals the shipped value."""
    merged = yaml.safe_load(yaml.safe_dump(shipped))  # deep copy via YAML round trip
    notes: list[str] = []
    refused: list[str] = []
    refused_hosts: list[str] = []
    rounded: dict[tuple[str, ...], Any] = {}
    if not user:
        return merged, notes, rounded
    if not isinstance(user, dict):
        raise PolicyError("user policy must be a mapping")
    for path, uval in _flatten(user).items():
        key = ".".join(path)
        sval = _get(shipped, path)
        if path in TRUE_ONLY:
            if uval is True:
                _set(merged, path, True)
            elif sval is True:
                notes.append(f"ignored {key}: cannot be set to false")
            continue
        rule = MERGE_RULES.get(path)
        if rule is None and path in REMOVED:
            notes.append(f"ignored {key}: {REMOVED[path]}")
            continue
        if rule is None:
            why = "not a key of the shipped policy" if sval is None else FIXED.get(path, "not tightenable by the user policy")
            notes.append(f"ignored {key}: {why}")
            continue
        if rule in ("min", "max"):
            why = _bound(path, rule, sval, uval)
            if why:
                notes.append(f"ignored {key}: {why}")
                continue
            v, rng = _number(path, sval, float(uval)), RANGES.get(path)
            if rng and not rng.holds(v):
                read = f" (read as {v:g})" if v != float(uval) else ""
                refused.append(f"{key}: {uval!r}{read} in {where} is outside its range, {rng.text()} ({rng.why}). "
                               f"Set it to {rng.fix(v)}, or delete the line to keep the shipped {sval!r}")
                continue
            _set(merged, path, v)
            if v != float(uval):
                rounded[path] = uval
            continue
        try:
            if rule == "union":
                names = [x for x in _as_list(uval) if isinstance(x, str) and x.strip()]
                if path == DENIED:  # `- bad.example:` is a mapping: refused below, not a note, for it would block nothing
                    names += [x for x in _as_list(uval) if x is not None and not isinstance(x, str)]
                notes.extend(f"ignored {key} entry {x!r}: not a name" for x in _as_list(uval) if x not in names)
                if path == DENIED:
                    names, bad, short = _denied_names(names, where)
                    refused_hosts += bad
                    notes += short
                _set(merged, path, sorted(set(map(str, _as_list(sval))) | {x.strip() for x in names}))
            elif rule == "intersection":
                _set(merged, path, [x for x in _as_list(sval) if x in set(map(str, _as_list(uval)))])
        except (TypeError, ValueError) as e:
            notes.append(f"ignored {key}: bad value ({e})")
    problem = "can't be used" if refused_hosts else "are outside their range"
    refused = refused_hosts + refused
    if len(refused) == 1:
        raise PolicyError(refused[0])
    if refused:
        raise PolicyError(f"{len(refused)} values in {where} {problem}:\n  " + "\n  ".join(refused))
    return merged, notes, rounded


def _denied_names(entries: list, where: str) -> tuple[list[str], list[str], list[str]]:
    """The hosts a person's ``fetch.denied_hosts`` entries name, a refusal for each entry that names no one site, and a
    note for each single word: ``badsite`` blocks ``.badsite``, not ``badsite.example``."""
    key = ".".join(DENIED)
    hosts, refused, notes = [], [], []
    for entry in entries:
        host = denied_host(entry) if isinstance(entry, str) else None
        if host is None:
            refused.append(f"{key}: {entry!r} in {where} is not the name of one site. Write the bare name, such as "
                           "bad.example, which blocks that site and everything under it, or delete the entry")
            continue
        hosts.append(host)
        if not is_ip_literal(host) and "." not in host and not entry.strip().startswith((".", "*")):
            notes.append(f"{key} entry {entry!r} blocks only names that end in .{host}; to block one site, write its "
                         "whole name, such as bad.example")
    return hosts, refused, notes


def _number(path: tuple[str, ...], sval: Any, u: float) -> int | float:
    """``u`` as the code reads the key: a whole number rounded toward zero where the range says so. A whole value
    stays an int where the shipped one is an int, so ``ninshubur check`` shows 600, not 600.0."""
    rng = RANGES.get(path)
    whole = rng.whole if rng else isinstance(sval, int)
    return int(u) if whole or (u.is_integer() and isinstance(sval, int)) else u


def _bound(path: tuple[str, ...], rule: str, sval: Any, uval: Any) -> str | None:
    """Why a user value for a "min" or "max" key is not taken, or None when it is tighter and sound."""
    if sval is None or isinstance(sval, bool) or not isinstance(sval, (int, float)):
        return "the shipped policy has no number to compare it with"  # never guess what the floor would be
    if isinstance(uval, bool) or not isinstance(uval, (int, float, str)):
        return f"{uval!r} is not a number"
    try:
        u = float(uval)
    except ValueError:
        return f"{uval!r} is not a number"
    except OverflowError:  # a whole number too big for a float: 10**400
        return f"{str(uval)[:20]}... is not a finite number"
    if not math.isfinite(u):
        return f"{uval!r} is not a finite number"
    if rule == "min" and u > float(sval) or rule == "max" and u < float(sval):
        return f"{uval!r} would loosen {sval!r}"
    return None


def tightened(shipped: dict, merged: dict, rounded: dict[tuple[str, ...], Any] | None = None) -> list[str]:
    """One line per key whose value in effect differs from the shipped one: what a user policy changed. A key in
    ``rounded`` (its user value, from ``_merge``) always gets a line, naming the fraction the code reads as a
    whole number: ``explorer.trial_days 7 (7.5 rounded down; shipped 7)``."""
    out = []
    rounded = rounded or {}
    for p, v in _flatten(merged).items():
        s = _get(shipped, p)
        if p in rounded:
            u = rounded[p]
            out.append(f"{'.'.join(p)} {v!r} ({u!r} rounded {'toward zero' if float(u) < 0 else 'down'}; shipped {s!r})")
            continue
        if isinstance(v, list) and isinstance(s, list):
            added, dropped = [x for x in v if x not in s], [x for x in s if x not in v]
            if added or dropped:
                out.append(f"{'.'.join(p)}" + (f" adds {', '.join(map(str, added))}" if added else "")
                           + (";" if added and dropped else "") + (f" drops {', '.join(map(str, dropped))}" if dropped else ""))
        elif v != s:
            out.append(f"{'.'.join(p)} {v!r} (shipped {s!r})")
    return out


# --- URL and host checks --------------------------------------------------------------------
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DEFAULT_PORTS = {"https": 443, "http": 80}


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def check_url(url: str, *, allow_http_local: bool = False, allow_punycode: bool = False) -> str | None:
    """Return a refusal code or None. Pure; shared by policy, schemas and detectors."""
    if not isinstance(url, str) or not url:
        return "url_empty"
    if len(url) > 2048:
        return "url_too_long"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url) or any(c.isspace() for c in url):
        return "url_control_chars"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "url_unparseable"
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https"):
        return "url_scheme"
    if not host:
        return "url_no_host"
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return "url_userinfo"
    if is_ip_literal(host):
        if parts.scheme == "http" and allow_http_local and host in LOCAL_HOSTS:
            return None
        return "url_ip_literal"
    if parts.scheme == "http" and not (allow_http_local and host in LOCAL_HOSTS):
        return "url_not_https"
    if "*" in host:
        return "url_wildcard"
    if not allow_punycode and any(label.startswith("xn--") for label in host.split(".")):
        return "url_punycode"
    if not _HOST_RE.match(host):
        return "url_bad_host"
    local = allow_http_local and host in LOCAL_HOSTS
    try:
        port = parts.port
    except ValueError:
        return "url_bad_port"
    if port not in (None, DEFAULT_PORTS[parts.scheme]) and not local:
        return "url_port"  # 443 (or 80) only: no SSH, Redis or admin ports, wherever a link points
    labels = host.split(".")
    if len(labels) < 2 and not local:
        return "url_single_label"  # "localhost", "intranet": names that only mean something inside a network
    if not labels[-1][0].isalpha():
        return "url_numeric_host"  # 127.1, 0177.0.0.1, 2130706433: IP addresses in disguise, no real TLD starts so
    return None


def same_site(a: str, b: str) -> bool:
    """True when two hosts are the same site modulo a leading ``www.`` (the one redirect shape that is
    both ubiquitous and harmless). Nothing else counts: a subdomain is a different site here."""
    a, b = a.lower(), b.lower()
    strip = lambda h: h[4:] if h.startswith("www.") else h  # noqa: E731
    return bool(a) and strip(a) == strip(b)


def resolve_dots(path: str) -> str:
    """``path`` with its ``.`` and ``..`` segments resolved (RFC 3986, 5.2.4)."""
    out: list[str] = []
    segs = path.removeprefix("/").split("/")
    for i, seg in enumerate(segs):
        if seg not in (".", ".."):
            out.append(seg)
            continue
        if seg == ".." and out:
            out.pop()
        if i == len(segs) - 1:  # "/a/b/.." is the folder "/a/"
            out.append("")
    return "/" + "/".join(out)


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _ascii_host(host: str) -> str:
    """One spelling per host: lower case, no trailing dot, a label with other letters in its ``xn--`` form."""
    host = unicodedata.normalize("NFKC", host).lower().removesuffix(".")
    return ".".join(x if x.isascii() else "xn--" + x.encode("punycode").decode("ascii") for x in host.split("."))


def denied_host(entry: str) -> str | None:
    """The host a ``fetch.denied_hosts`` entry names: ``bad.example`` for ``.bad.example``, ``*.bad.example`` and
    ``https://bad.example/jobs``. None when it isn't the name of one site, so the person is told. For a deny list
    only: an allow list read this way would let more in."""
    text = entry.strip()
    if is_ip_literal(text):
        return text.strip("[]").lower()
    scheme, sep, rest = text.partition("://")
    if sep and scheme.lower() not in DEFAULT_PORTS or any(c.isspace() or c in "@,;|" for c in text) or "://" in rest:
        return None  # a user name, or two names in one entry
    try:
        parts = urlsplit("//" + (rest if sep else text))
        _ = parts.port  # raises when it is no port number
    except ValueError:
        return None
    host = parts.hostname or ""
    tail = parts.path + parts.query + parts.fragment
    if "." in tail and not (sep and parts.path):
        return None  # a.example/b.example or a.example#b.example: two sites, and the second would be dropped
    if is_ip_literal(host):
        return None if tail and not sep else host  # 192.0.2.0/24 is a network, not a host
    host = host.removeprefix("*").removeprefix(".") if host.startswith(("*.", ".")) else host
    if not all(c in "-_." or c.isalnum() or unicodedata.category(c).startswith("M") for c in host):
        return None  # a hidden character would make it the name of another site
    host = _ascii_host(host)
    if tail.strip("/") and "." not in host:
        return None  # https//bad.example: the first word is not the site
    return host if _HOST_RE.match(host.replace("_", "a")) else None


def _parse_day(v: Any) -> float | None:
    if isinstance(v, datetime):
        return v.replace(tzinfo=v.tzinfo or UTC).timestamp()
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=UTC).timestamp()
    if isinstance(v, str):
        try:
            d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return d.replace(tzinfo=d.tzinfo or UTC).timestamp()
    return None


class Policy:
    def __init__(self, data: dict, notes: Iterable[str] = (), tightened: Iterable[str] = ()):
        self.data = data
        self.notes = list(notes)
        self.tightened = list(tightened)  # "key value (shipped value)" for each key the user policy changed
        self._validate()
        self.denied_hosts: frozenset[str] = frozenset(_ascii_host(h) for h in _as_list(_get(data, DENIED)))
        self.allowed_person_fields: frozenset[str] = frozenset(_as_list(_get(data, ("person_data", "allowed_fields"))))
        self.forbidden_person_fields: frozenset[str] = frozenset(_as_list(_get(data, ("person_data", "forbidden_fields"))))
        self.allowed_person_sources: frozenset[str] = frozenset(_as_list(_get(data, ("person_data", "allowed_sources"))))
        self.legal_bases: frozenset[str] = frozenset(_as_list(_get(data, ("legal_basis", "allowed"))))

    # -- loading ------------------------------------------------------------------------------
    @classmethod
    def load(cls, home: Path | None = None, shipped: Path = SHIPPED) -> Policy:
        try:
            base = yaml.safe_load(shipped.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as e:
            raise PolicyError(f"cannot load shipped policy {shipped}: {e}") from e
        if not isinstance(base, dict):
            raise PolicyError("shipped policy is not a mapping")
        user: dict | None = None
        if home is not None:
            up = Path(home) / "policy.yaml"
            if up.is_file():
                try:
                    user = yaml.safe_load(up.read_text(encoding="utf-8")) or {}
                except UnicodeDecodeError as e:
                    line = e.object.count(b"\n", 0, e.start) + 1
                    raise PolicyError(f"cannot load user policy {up}: it is not saved as UTF-8 (line {line} holds a "
                                      "character in another encoding). Save the file again as UTF-8") from e
                except (OSError, yaml.YAMLError) as e:
                    raise PolicyError(f"cannot load user policy {up}: {e}") from e
        merged, notes, rounded = _merge(base, user, str(Path(home or ".") / "policy.yaml"))
        return cls(merged, notes, tightened(base, merged, rounded))

    def _validate(self) -> None:
        for path in (("fetch", "denied_hosts"), ("admission", "tiers"), ("person_data", "allowed_fields"),
                     ("reputation", "suspect_below"), ("retention", "months"), ("legal_basis", "allowed")):
            if _get(self.data, path) is None:
                raise PolicyError(f"policy missing {'.'.join(path)}")
        tiers = _get(self.data, ("admission", "tiers"))
        if not isinstance(tiers, dict) or not all(int(k) in (0, 1, 2, 3) for k in tiers):
            raise PolicyError("policy admission.tiers must define tiers 0-3")

    def get(self, *path: str, default: Any = None) -> Any:
        v = _get(self.data, path)
        return default if v is None else v

    def tier(self, n: int) -> dict:
        tiers = _get(self.data, ("admission", "tiers"))
        t = tiers.get(n, tiers.get(str(n)))
        if t is None:
            raise PolicyError(f"unknown tier {n}")
        return t

    # -- fetching -----------------------------------------------------------------------------
    def host_denied(self, host: str) -> bool:
        host = _ascii_host(host)
        return host in self.denied_hosts or any(host.endswith("." + d) for d in self.denied_hosts)

    def allow_fetch(self, url: str, *, spec_hosts: Iterable[str], method: str = "GET",
                    allowed_methods: Iterable[str] = ("GET",), source_health: str = "ok",
                    review_due_at: float | None = None, now: float | None = None,
                    extra_hosts: Iterable[str] = ()) -> Refusal | None:
        """The single admission gate for a network request. None means allowed.

        ``extra_hosts`` is the per-run allowlist a dynamic-host adapter receives from the scheduler
        (hosts of event URLs taken from an admitted Tier 1 dataset); it is never derived from the page
        being fetched."""
        now = time.time() if now is None else now
        code = check_url(url, allow_http_local=False)
        if code:
            return Refusal(code, f"url rejected: {url[:120]}")
        host = host_of(url)
        if self.host_denied(host):
            return Refusal("host_denied", f"{host} is in denied_hosts")
        hosts = {h.lower() for h in spec_hosts}
        dyn = {h.lower() for h in extra_hosts}
        if host not in hosts and host not in dyn and not any(same_site(host, h) for h in dyn):
            return Refusal("host_not_in_spec", f"{host} is not one of the adapter's hosts")
        if method.upper() not in {m.upper() for m in allowed_methods}:
            return Refusal("method_not_allowed", f"{method} not allowed for this adapter")
        if source_health not in SOURCE_HEALTH_FETCHABLE:
            return Refusal("source_health", f"source health is {source_health}")
        if review_due_at is not None and review_due_at <= now:
            return Refusal("review_overdue", "source review is overdue (H8)")
        return None

    def allow_derived_link(self, url: str, *, base_url: str, adapter: str, anchor_text: str = "",
                           already: int = 0) -> Refusal | None:
        """May ``adapter`` follow ``url`` found on the page ``base_url``, after ``already`` links from that page were
        let through? The only relaxation of the never-fetch-content-URLs rule, and a narrow one."""
        dl = self.get("fetch", "derived_links", default={}) or {}
        if adapter not in set(_as_list(dl.get("allowed_adapters"))):
            return Refusal("derived_links_not_allowed", f"adapter {adapter} may not follow links")
        cap = int(dl.get("max_per_document", 4))
        if already >= cap:
            return Refusal("derived_too_many", f"{cap} links from this page were already followed (max_per_document)")
        code = check_url(url)
        if code:
            return Refusal(code, f"derived url rejected: {url[:120]}")
        host, base_host = host_of(url), host_of(base_url)
        if self.host_denied(host):
            return Refusal("host_denied", f"{host} is in denied_hosts")
        if dl.get("same_host_only", True) and not same_site(host, base_host):
            return Refusal("derived_off_host", f"{host} is not {base_host}")
        parts = urlsplit(url)
        if parts.fragment:
            return Refusal("derived_fragment", "fragment links are the same page")
        if len(parts.query) > int(dl.get("max_query_len", 200)):
            return Refusal("derived_query_too_long", "query string over the limit")
        terms = [str(t).lower() for t in _as_list(dl.get("path_terms"))]
        path = re.sub("%2e", ".", parts.path, flags=re.I)
        path = resolve_dots(path) if "/." in path else parts.path  # the page asked for: "/speakers/../admin" is "/admin"
        hay = (path + " " + parts.query + " " + (anchor_text or "")).lower()
        if terms and not any(t in hay for t in terms):
            return Refusal("derived_path_term", "link path/text matches none of the allowed terms")
        return None

    # -- admission ----------------------------------------------------------------------------
    def admission_check(self, trust: dict, spec: Any, test: dict | None = None,
                        now: float | None = None) -> list[Check]:
        """Run H1-H8. ``spec`` is an AdapterSpec-like object; ``test`` holds the results of a
        test fetch: status, final_host, off_host_redirect, content_type, size, field_validity,
        tls_ok, robots_allowed, unauthenticated."""
        now = time.time() if now is None else now
        t = test or {}
        checks: list[Check] = []
        trust = trust or {}
        hosts = {h.lower() for h in getattr(spec, "hosts", ())}
        # The hosts a source's own params name (feed) or the stored event page the probe asked (event-sites).
        hosts |= {h.lower() for h in t.get("source_hosts", ())}

        owner, owner_url = trust.get("owner"), trust.get("owner_url")
        ok = bool(owner) and bool(owner_url) and check_url(str(owner_url or "")) is None
        checks.append(Check("H1", ok, "owner and owner_url recorded" if ok else "owner / owner_url missing or invalid"))

        basis = trust.get("legal_basis")
        ok = bool(trust.get("terms_url")) and bool(trust.get("licence")) and basis in self.legal_bases
        robots_ok = t.get("robots_allowed", True)
        robots_note = (f"robots.txt answers {t['robots_exception']}, reviewed exception in the trust block"
                       if t.get("robots_exception") else "robots allows")
        checks.append(Check("H2", ok and bool(robots_ok),
                            f"terms, licence, legal basis recorded; {robots_note}" if ok and robots_ok
                            else ("robots.txt disallows the planned path" if ok else "terms_url / licence / legal_basis missing or not allowed")))

        url_codes = [check_url(u) for u in t.get("urls", [])]
        bad = [c for c in url_codes if c]
        tls_ok = t.get("tls_ok", True)
        off_host = t.get("off_host_redirect", False)
        ok = not bad and bool(tls_ok) and not off_host and all(host_of(u) in hosts for u in t.get("urls", []))
        checks.append(Check("H3", ok, "https, fixed hostnames, no off-host redirect" if ok
                            else f"transport integrity failed: {bad or ('tls' if not tls_ok else 'off-host redirect or host not in spec')}"))

        validity = t.get("field_validity")
        min_validity = float(self.get("admission", "min_field_validity", default=0.95))
        schema_known = bool(t.get("schema_known", trust.get("schema") is not None))
        ok = schema_known and validity is not None and float(validity) >= min_validity
        checks.append(Check("H4", ok, f"schema {trust.get('schema')} validity {validity}" if ok
                            else f"schema missing or field validity {validity} < {min_validity}"))

        needs_key = getattr(spec, "needs_key_env", None)
        status = t.get("status")
        ok = status == 200 and (needs_key is not None or bool(t.get("unauthenticated", True)))
        checks.append(Check("H5", ok, "public or licensed read works" if ok
                            else f"test fetch status {status}; login/paywall/CAPTCHA are refused"))

        size = t.get("size")
        max_bytes = int(t.get("max_bytes", self.get("fetch", "max_body_bytes_default", default=2_000_000)))
        ok = bool(trust.get("rate_limit")) and size is not None and int(size) <= max_bytes
        checks.append(Check("H6", ok, f"rate limit recorded, size {size} <= {max_bytes}" if ok
                            else "rate_limit missing or response over the size cap"))

        questions = tuple(getattr(spec, "questions", ()) or ())
        ok = len(questions) > 0 and bool(trust.get("schema"))
        checks.append(Check("H7", ok, f"{len(questions)} business question(s), schema declared" if ok
                            else "adapter declares no business question or no schema"))

        tier = trust.get("tier")
        reviewed_at = _parse_day(trust.get("reviewed_at"))
        every = trust.get("review_every_days")
        try:
            tier_default = int(self.tier(int(tier))["review_every_days"]) if tier is not None else None
        except (PolicyError, ValueError, TypeError):
            tier_default = None
        ok = (bool(trust.get("reviewed_by")) and reviewed_at is not None and tier_default is not None
              and every is not None and 0 < int(every) <= tier_default
              and reviewed_at + int(every) * SECONDS_PER_DAY > now)
        checks.append(Check("H8", ok, f"reviewed by {trust.get('reviewed_by')}, every {every} d" if ok
                            else "reviewer/date missing, interval above the tier maximum, or review overdue"))
        return checks

    @staticmethod
    def admitted(checks: Iterable[Check]) -> bool:
        return all(c.ok for c in checks if c.criterion in HARD_CRITERIA)

    def review_due_at(self, trust: dict) -> float | None:
        at = _parse_day(trust.get("reviewed_at"))
        every = trust.get("review_every_days")
        if at is None or every is None:
            return None
        return at + int(every) * SECONDS_PER_DAY

    # -- storing ------------------------------------------------------------------------------
    def allow_store(self, fields: dict, *, source_adapter: str) -> tuple[dict, list[str]]:
        """Project person fields through the whitelist. Returns (kept, dropped_keys)."""
        if source_adapter not in self.allowed_person_sources:
            return {}, sorted(fields)
        kept: dict = {}
        dropped: list[str] = []
        for k, v in fields.items():
            if k in self.allowed_person_fields and k not in self.forbidden_person_fields and v not in (None, ""):
                kept[k] = v
            else:
                dropped.append(k)
        return kept, sorted(dropped)

    def allow_llm(self, *, person_data: bool, local: bool) -> Refusal | None:
        if person_data and not local and self.get("person_data", "llm", "require_local", default=True):
            return Refusal("person_data_remote_llm", "person data may only go to a local model")
        return None

    def retention_until(self, fetched_at: float) -> float:
        months = int(self.get("retention", "months", default=12))
        return fetched_at + months * 30.4375 * SECONDS_PER_DAY
