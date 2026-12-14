# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Eightfold careers sites (``/api/pcsx/search``): one adapter for any company on the platform.

Eightfold sites run on the company's own domain, so no suffix rule fits (unlike workday, whose hosts end in
``myworkdayjobs.com``). The host comes only from the source's reviewed trust block: ``trust.hosts`` is an exact host list
(lower case, https, no wildcard, no userinfo, no IP literal, no port; at most 5), the source's ``params.host`` must be one
of them, and the adapter fixes the path to ``/api/pcsx/search``. A host that fails any of this is named in the run's
note and gets no request.

One query per source per run by default (``params.query``, with ``params.location``); ``params.queries`` may list up
to 5. Each is one request for the first page (``start=0``), never a paging loop. The fetcher keeps 90 seconds between
requests to a host, backs off on 429 and 503 and does not retry; a 429 therefore leaves the run with no items from that
request, and the fetcher's own log records it. One answer of about 10 positions is around 20 KB; the plan caps it at 1 MB.

The posting link shown to a person is ``https://{host}{positionUrl}`` with ``positionUrl`` held to ``/careers/job/{digits}``."""
from __future__ import annotations

from ..config import SourceConfig
from ..items import DateRef, EntityRef, Item, apply_taint, item_uid
from ..policy import host_of
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register, run_projection
from .careers import DOMAIN_RE, MAX_REQUESTS, query_string, text_param, trust_hosts, unread_note

MAX_BYTES = 1_000_000


@register
class Eightfold:
    spec = AdapterSpec(
        name="eightfold", kind="hiring", hosts=frozenset(), schema="eightfold_positions.v1", schemas=("eightfold_positions.v1",),
        expected_content_type="application/json", base_interval_s=24 * 3600, max_interval_s=72 * 3600, default_tier=1,
        legal_basis="public_business_info", min_delay_s=90.0,
        questions=("Which target companies on Eightfold are hiring for roles that imply they need our service, and since when?",),
    )

    def source_hosts(self, src: SourceConfig) -> frozenset[str]:
        allowed, _ = trust_hosts(src)
        host = src.params.get("host")
        return frozenset({host}) if isinstance(host, str) and host in allowed else frozenset()

    def _setup(self, src: SourceConfig) -> tuple[str | None, str, list[str], str, list[str]]:
        """(host or None, domain, queries, location, problems)."""
        allowed, problems = trust_hosts(src)
        host, domain = src.params.get("host"), src.params.get("domain")
        if not isinstance(host, str) or host not in allowed:
            problems.append(f"params.host {str(host)[:60]!r} is not in trust.hosts (or fails the host rule), so it is not read")
            host = None
        if not isinstance(domain, str) or not DOMAIN_RE.match(domain):
            problems.append("params.domain is missing: the company's domain as the site knows it, e.g. domain: example.com")
            domain = ""
        raw = src.params.get("queries")
        if raw is None:
            raw = [src.params.get("query", "")]
        if not isinstance(raw, list) or not raw:
            problems.append("params.queries must be a list of search texts")
            raw = []
        queries: list[str] = []
        for q in raw:
            text = text_param(q, "query", problems)
            if text in queries:
                continue
            if len(queries) >= MAX_REQUESTS:
                problems.append(f"query {text[:30]!r} ignored: at most {MAX_REQUESTS} queries per source")
                continue
            queries.append(text)
        location = text_param(src.params.get("location"), "location", problems)
        return host, domain, queries, location, problems

    def plan_problems(self, src: SourceConfig) -> list[str]:
        return self._setup(src)[4]

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        host, domain, queries, location, problems = self._setup(src)
        if host is None or not domain or any(p.startswith(("params.query", "params.location", "params.queries")) for p in problems):
            return []
        return [FetchPlan(url=f"https://{host}/api/pcsx/search?" + query_string([("domain", domain), ("query", q), ("location", location), ("start", "0")]),
                          key=f"eightfold:{host}:{i}", purpose=f"jobs at {host}" + (f" for {q!r}" if q else ""), max_bytes=MAX_BYTES)
                for i, q in enumerate(queries)]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        proj = run_projection(fetched, self.spec.schema, now, spec=self.spec)
        res = ParseResult(projection=proj)
        if (note := unread_note(fetched, ("data", "count"), ("data", "positions"))):
            res.notes.append(note)
        host = host_of(fetched.plan.url)
        meta = src.params.get("company")
        meta = meta if isinstance(meta, dict) else {}
        name = str(meta.get("name") or host)
        domain = meta.get("domain") if isinstance(meta.get("domain"), str) else None
        entity = EntityRef(type="company", name=name, key=f"company:{domain or host}", domain=domain)
        for row in proj.rows:
            posted = row.get("postedTs")
            where = "; ".join(row.get("locations") or []) or None
            workplace = row.get("workLocationOption")
            item = Item(
                uid=item_uid(src.name, f"{host}:{row['id']}"), source=src.name, kind="hiring", title=row["name"],
                url=f"https://{host}{row['positionUrl']}", text="", published_at=posted, entities=[entity],
                dates=[DateRef("posted", posted)] if posted else [],
                attrs={"board": host, "company": name, "location": where, "job_id": row.get("displayJobId") or row["id"],
                       "department": row.get("department"), "workplace": workplace},
                legal_basis=src.legal_basis,
            )
            apply_taint(item, row)
            res.items.append(item)
        return res
