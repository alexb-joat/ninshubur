# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Shared rules of the careers-site adapters (workday, eightfold, phenom): which hosts a source may name, and how
its search text and location are written into a URL.

A host never comes from crawled text. A source's hosts are the ``hosts`` list of its reviewed trust block; each one
must pass the rule of its adapter before the fetcher is told about it, and a plan for a host outside the list is not
made. Two kinds of rule:

* a suffix rule that fits the platform (``workday_host_problem``: ``{tenant}.wd{digits}.myworkdayjobs.com``);
* the exact-host rule for platforms that run on company domains (``exact_host_problem``): the host must be written
  in the trust block, lower case, a plain DNS name with a registered-looking top-level label, no wildcard, no
  userinfo, no port, no IP literal, no punycode. The adapter then fixes the path.

At most ``MAX_HOSTS`` hosts per source, and at most ``MAX_REQUESTS`` requests per source per run."""
from __future__ import annotations

import re
from urllib.parse import urlencode

from ..config import SourceConfig
from ..policy import check_url

MAX_HOSTS = 5
MAX_REQUESTS = 5
TEXT_MAX = 80  # a search text or a location

_DNS = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,23}$")
_WORKDAY = re.compile(r"^(?P<tenant>[a-z0-9][a-z0-9-]{0,62})\.wd(?P<n>\d{1,3})\.myworkdayjobs\.com$")
_SAFE_TEXT = re.compile(rf"^[^\x00-\x1f\x7f]{{0,{TEXT_MAX}}}$")
SITE_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}\Z")
DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,78}[a-z0-9]\Z")


def exact_host_problem(host: object) -> str | None:
    """Why this host may not be used, or None. The host must already be lower case and bare (no scheme, path, port)."""
    if not isinstance(host, str) or not host:
        return "a host must be a text"
    if host != host.lower() or host != host.strip():
        return "a host is written in lower case with no spaces"
    if any(c in host for c in "*/@:?#[]\\ ") or host.endswith("."):
        return "a host is a bare name: no wildcard, scheme, userinfo, port, path or trailing dot"
    if not _DNS.match(host):
        return "not a plain DNS name"
    if code := check_url(f"https://{host}/"):
        return f"refused by the URL rules ({code})"
    return None


def workday_host_problem(host: object) -> str | None:
    if problem := exact_host_problem(host):
        return problem
    if not _WORKDAY.match(str(host)):
        return "a Workday host looks like {tenant}.wd{digits}.myworkdayjobs.com"
    return None


def workday_tenant(host: str) -> str | None:
    m = _WORKDAY.match(host)
    return m.group("tenant") if m else None


def trust_hosts(src: SourceConfig, rule=exact_host_problem) -> tuple[frozenset[str], list[str]]:
    """The hosts a source's trust block lists that pass ``rule``, and a plain line for each one that does not."""
    raw = src.trust.get("hosts")
    if raw is None:
        return frozenset(), ["trust.hosts is missing: list the exact host this source reads, e.g. hosts: [careers.example.com]"]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return frozenset(), [f"trust.hosts must be a list of host names, not {type(raw).__name__}"]
    ok: list[str] = []
    problems: list[str] = []
    for h in raw:
        if (why := rule(h)) is not None:
            problems.append(f"trust.hosts: {str(h)[:60]!r} refused: {why}")
        elif h in ok:
            continue
        elif len(ok) >= MAX_HOSTS:
            problems.append(f"trust.hosts: {h!r} ignored: at most {MAX_HOSTS} hosts per source")
        else:
            ok.append(h)
    return frozenset(ok), problems


def text_param(value: object, name: str, problems: list[str]) -> str:
    """A search text or location from params: a short line of text, or "" (with a problem) for anything else."""
    if value is None:
        return ""
    if not isinstance(value, str) or not _SAFE_TEXT.match(value):
        problems.append(f"params.{name} must be a text of at most {TEXT_MAX} characters on one line")
        return ""
    return value.strip()


def query_string(pairs: list[tuple[str, str]]) -> str:
    return urlencode([(k, v) for k, v in pairs if v != ""])
