# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Workday careers sites (``{tenant}.wd{N}.myworkdayjobs.com``): one adapter for every company on the platform.

The job search is a POST to ``/wday/cxs/{tenant}/{site}/jobs`` with a fixed JSON body (``limit`` 20, ``offset`` 0, the
source's search text). One page per board per run, never a paging loop. The adapter takes methods ``{"POST"}``, so a
GET plan is refused by the same gate as everything else; a body on a GET is refused by the fetcher.

Hosts: each ``params.boards`` entry names a ``host`` that must be in the source's ``trust.hosts`` and must match
``{tenant}.wd{digits}.myworkdayjobs.com``; the path's tenant is taken from the host, and a ``tenant`` written in the
entry that differs from it makes that board unplanned. A host that fails any rule is named in the run's note and gets
no request. At most 5 boards (so at most 5 requests) per source per run; the answer of one page is about 20 KB, and
the plan caps it at 1 MB.

A posting link shown to a person is always ``https://{host}/{site}{externalPath}`` on the board's own host; no
address from the answer is ever fetched. ``postedOn`` is relative text: "Posted Today", "Posted Yesterday" and
"Posted N Days Ago" become that day (UTC, to the day); "Posted 30+ Days Ago" and anything else is dropped, not guessed."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from ..config import SourceConfig
from ..items import DateRef, EntityRef, Item, apply_taint, item_uid
from ..policy import host_of
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register, run_projection
from .careers import MAX_REQUESTS, SITE_RE, text_param, trust_hosts, unread_note, workday_host_problem, workday_tenant

PAGE = 20
MAX_BYTES = 1_000_000
_AGO = re.compile(r"^Posted (\d{1,3}) Days? Ago$")
_REQ = re.compile(r"^[A-Za-z0-9_-]{1,40}\Z")


def posted_day(text: str | None, now: float) -> float | None:
    """The UTC day a relative ``postedOn`` names, or None for "30+ Days Ago" and anything not understood."""
    if not text:
        return None
    today = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    if text == "Posted Today":
        return today.timestamp()
    if text == "Posted Yesterday":
        return (today - timedelta(days=1)).timestamp()
    m = _AGO.match(text)
    ts = (today - timedelta(days=int(m.group(1)))).timestamp() if m else None
    return ts if ts is not None and int(m.group(1)) <= 30 else None  # Workday says "30+" beyond a month


@register
class Workday:
    spec = AdapterSpec(
        name="workday", kind="hiring", hosts=frozenset(), schema="workday_postings.v1", schemas=("workday_postings.v1",),
        expected_content_type="application/json", base_interval_s=24 * 3600, max_interval_s=72 * 3600, default_tier=1,
        legal_basis="public_business_info", min_delay_s=30.0, methods=frozenset({"POST"}),
        questions=("Which target companies on Workday are hiring for roles that imply they need our service, and since when?",),
    )

    def source_hosts(self, src: SourceConfig) -> frozenset[str]:
        return trust_hosts(src, workday_host_problem)[0]

    def _boards(self, src: SourceConfig) -> tuple[list[dict], list[str]]:
        """The boards that may be planned, and a plain line for each thing refused."""
        allowed, problems = trust_hosts(src, workday_host_problem)
        raw = src.params.get("boards")
        if not isinstance(raw, list) or not raw:
            return [], problems + ["params.boards is missing: list each site as {host: ..., site: ...}"]
        boards: list[dict] = []
        for b in raw:
            if not isinstance(b, dict):
                problems.append(f"a board entry must be a mapping, not {type(b).__name__}")
                continue
            host, site = b.get("host"), b.get("site")
            if (why := workday_host_problem(host)) is not None:
                problems.append(f"board host {str(host)[:60]!r} refused: {why}")
            elif host not in allowed:
                problems.append(f"board host {host!r} is not in trust.hosts, so it is not read")
            elif not isinstance(site, str) or not SITE_RE.match(site):
                problems.append(f"board {host}: site must be letters, digits, - and _ (at most 80)")
            elif b.get("tenant") is not None and b.get("tenant") != workday_tenant(host):
                problems.append(f"board {host}: tenant {str(b.get('tenant'))[:40]!r} is not the host's tenant")
            elif len(boards) >= MAX_REQUESTS:
                problems.append(f"board {host}/{site} ignored: at most {MAX_REQUESTS} boards per source")
            elif any(x["host"] == host and x["site"] == site for x in boards):
                continue
            else:
                boards.append({"host": host, "site": site, "name": b.get("name"), "domain": b.get("domain") if isinstance(b.get("domain"), str) else None})
        return boards, problems

    def plan_problems(self, src: SourceConfig) -> list[str]:
        problems = self._boards(src)[1]
        text_param(src.params.get("query"), "query", problems)
        return problems

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        bad: list[str] = []
        query = text_param(src.params.get("query"), "query", bad)
        if bad:
            return []
        body = json.dumps({"appliedFacets": {}, "limit": PAGE, "offset": 0, "searchText": query}, separators=(",", ":")).encode()
        return [FetchPlan(url=f"https://{b['host']}/wday/cxs/{workday_tenant(b['host'])}/{b['site']}/jobs", method="POST", body=body,
                          headers=(("Content-Type", "application/json"), ("Accept", "application/json")),
                          key=f"workday:{b['host']}:{b['site']}", purpose=f"jobs at {b['host']}/{b['site']}", max_bytes=MAX_BYTES)
                for b in self._boards(src)[0]]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        proj = run_projection(fetched, self.spec.schema, now, spec=self.spec)
        res = ParseResult(projection=proj)
        if (note := unread_note(fetched, ("total",), ("jobPostings",))):
            res.notes.append(note)
        host = host_of(fetched.plan.url)
        _, _, site = fetched.plan.key.split(":")
        meta = next((b for b in self._boards(src)[0] if b["host"] == host and b["site"] == site), {})
        name = str(meta.get("name") or workday_tenant(host) or host)
        domain = meta.get("domain")
        entity = EntityRef(type="company", name=name, key=f"company:{domain or host}", domain=domain)
        for row in proj.rows:
            path = row["externalPath"]
            bullets = row.get("bulletFields") or []
            job_id = bullets[0] if bullets and _REQ.match(bullets[0]) else None
            posted = posted_day(row.get("postedOn"), now)
            item = Item(
                uid=item_uid(src.name, f"{host}:{site}:{path}"), source=src.name, kind="hiring", title=row["title"],
                url=f"https://{host}/{site}{path}", text="", published_at=posted, entities=[entity],
                dates=[DateRef("posted", posted)] if posted else [],
                attrs={"board": f"{host}/{site}", "company": name, "location": row.get("locationsText"), "job_id": job_id},
                legal_basis=src.legal_basis,
            )
            apply_taint(item, row)
            res.items.append(item)
        return res
