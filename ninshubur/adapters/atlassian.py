# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Atlassian's careers listings: ``https://www.atlassian.com/endpoint/careers/listings``, one request that answers every
open role as a JSON list (202 roles, 1.48 MB, on 13 Dec 2026).

The host is fixed in code (``www.atlassian.com`` exactly) and so is the path; nothing in params or in the answer changes
either. One request per run, interval 24 hours. The plan caps the answer at 4 MB, under the fetcher's hard cap of 8 MB.
The schema takes at most 400 roles: a listing longer than that is cut to its first 400 and the run's note says how many
were left unread, so a growing list is noticed and not quietly truncated.

The listing gives no posted date (its update time is not a posting date, so it is not read). ``overview`` is HTML and is
reduced to text by the schema and cut at 2000 characters. The posting link shown to a person is
``https://www.atlassian.com/company/careers/details/{id}``; the apply link in the answer, which points at another host, is not
declared and never read."""
from __future__ import annotations

from ..config import SourceConfig
from ..items import EntityRef, Item, apply_taint, item_uid
from ..schemas import get_schema, project
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register, run_projection

HOST = "www.atlassian.com"
URL = f"https://{HOST}/endpoint/careers/listings"
MAX_BYTES = 4_000_000


@register
class Atlassian:
    spec = AdapterSpec(
        name="atlassian", kind="hiring", hosts=frozenset({HOST}), schema="atlassian_listings.v1", schemas=("atlassian_listings.v1",),
        expected_content_type="application/json", base_interval_s=24 * 3600, max_interval_s=72 * 3600, default_tier=1,
        legal_basis="public_business_info", min_delay_s=5.0,
        questions=("Is Atlassian hiring for roles that imply it needs our service, and where?",),
    )

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        return [FetchPlan(url=URL, key="atlassian:listings", purpose="Atlassian careers listings", max_bytes=MAX_BYTES)]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        cap = int(get_schema(self.spec.schema)["max_items"])
        try:
            data = fetched.json()
        except (ValueError, UnicodeDecodeError):
            data = None
        left = 0
        if isinstance(data, list) and len(data) > cap:
            left = len(data) - cap
            proj = project(data[:cap], get_schema(self.spec.schema), now, allowlisted_hosts=tuple(sorted(self.spec.hosts)))
        else:
            proj = run_projection(fetched, self.spec.schema, now, spec=self.spec)
        res = ParseResult(projection=proj)
        if left:
            res.notes.append(f"the listing has {cap + left} roles; the first {cap} were read and {left} were not (the schema's cap)")
        entity = EntityRef(type="company", name="Atlassian", key="company:atlassian.com", domain="atlassian.com")
        for row in proj.rows:
            where = "; ".join(row.get("locations") or []) or None
            item = Item(
                uid=item_uid(src.name, str(row["id"])), source=src.name, kind="hiring", title=row["title"],
                url=f"https://{HOST}/company/careers/details/{row['id']}", text=row.get("overview") or "", published_at=None,
                entities=[entity], dates=[],
                attrs={"board": HOST, "company": "Atlassian", "location": where, "job_id": str(row["id"]), "department": row.get("category")},
                legal_basis=src.legal_basis,
            )
            apply_taint(item, row)
            res.items.append(item)
        return res
