# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Phenom careers sites (``/api/jobs``): one adapter for any company on the platform.

Phenom sites run on the company's own domain, so no suffix rule fits. The host comes only from the source's reviewed
trust block: ``trust.hosts`` is an exact host list (lower case, https, no wildcard, no userinfo, no IP literal, no port;
at most 5) and ``params.host`` must be one of them; the adapter fixes the path to ``/api/jobs``. A host that fails any of
this is named in the run's note and gets no request.

One request per source per run: the first page of 100 (``limit=100``, ``page=1``), with ``params.location`` when given.
No paging loop. A page with descriptions is about 20 KB a posting, so the plan caps the answer at 4 MB, under the
fetcher's hard cap of 8 MB. These hosts ask for a crawl delay in robots.txt; the fetcher keeps it, and the adapter keeps
at least 5 seconds between requests to a host even where the file says nothing.

The description is HTML in the answer. The schema reduces it to text (tags removed, entities decoded, whitespace folded) and
cuts it at 2000 characters; the taint scan reads the raw value first. The posting link shown to a person is
``https://{host}/careers-home/jobs/{slug}``; the apply link in the answer, which points at another site, is not declared and
never read."""
from __future__ import annotations

from ..config import SourceConfig
from ..items import DateRef, EntityRef, Item, apply_taint, item_uid
from ..policy import host_of
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register, run_projection
from .careers import query_string, text_param, trust_hosts, unread_note

PAGE = 100
MAX_BYTES = 4_000_000


@register
class Phenom:
    spec = AdapterSpec(
        name="phenom", kind="hiring", hosts=frozenset(), schema="phenom_jobs.v1", schemas=("phenom_jobs.v1",),
        expected_content_type="application/json", base_interval_s=24 * 3600, max_interval_s=72 * 3600, default_tier=1,
        legal_basis="public_business_info", min_delay_s=5.0,
        questions=("Which target companies on Phenom are hiring for roles that imply they need our service, and since when?",),
    )

    def source_hosts(self, src: SourceConfig) -> frozenset[str]:
        allowed, _ = trust_hosts(src)
        host = src.params.get("host")
        return frozenset({host}) if isinstance(host, str) and host in allowed else frozenset()

    def _setup(self, src: SourceConfig) -> tuple[str | None, str, list[str]]:
        allowed, problems = trust_hosts(src)
        host = src.params.get("host")
        if not isinstance(host, str) or host not in allowed:
            problems.append(f"params.host {str(host)[:60]!r} is not in trust.hosts (or fails the host rule), so it is not read")
            host = None
        location = text_param(src.params.get("location"), "location", problems)
        return host, location, problems

    def plan_problems(self, src: SourceConfig) -> list[str]:
        return self._setup(src)[2]

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        host, location, problems = self._setup(src)
        if host is None or any(p.startswith("params.location") for p in problems):
            return []
        url = f"https://{host}/api/jobs?" + query_string([("limit", str(PAGE)), ("location", location), ("page", "1")])
        return [FetchPlan(url=url, key=f"phenom:{host}", purpose=f"jobs at {host}", max_bytes=MAX_BYTES)]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        proj = run_projection(fetched, self.spec.schema, now, spec=self.spec)
        res = ParseResult(projection=proj)
        if (note := unread_note(fetched, ("totalCount",), ("jobs",))):
            res.notes.append(note)
        host = host_of(fetched.plan.url)
        meta = src.params.get("company")
        meta = meta if isinstance(meta, dict) else {}
        name = str(meta.get("name") or host)
        domain = meta.get("domain") if isinstance(meta.get("domain"), str) else None
        entity = EntityRef(type="company", name=name, key=f"company:{domain or host}", domain=domain)
        for row in proj.rows:
            posted = row.get("posted_date")
            item = Item(
                uid=item_uid(src.name, f"{host}:{row['slug']}"), source=src.name, kind="hiring", title=row["title"],
                url=f"https://{host}/careers-home/jobs/{row['slug']}", text=row.get("description") or "", published_at=posted,
                entities=[entity], dates=[DateRef("posted", posted)] if posted else [],
                attrs={"board": host, "company": name, "location": row.get("full_location"), "job_id": row.get("req_id") or row["slug"]},
                legal_basis=src.legal_basis,
            )
            apply_taint(item, row)
            res.items.append(item)
        return res
