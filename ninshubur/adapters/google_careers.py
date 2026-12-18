# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Google's careers results page: ``https://www.google.com/about/careers/applications/jobs/results/?q=...&location=...``.

The host (``www.google.com`` exactly) and the path prefix are fixed in code; ``params.query`` and ``params.location`` are
the only variable parts and are URL-encoded. **Page 1 only**: the plan never carries a ``page`` parameter, one request per
source per run, interval 24 hours. The page is 1.45 MB (13 Dec 2026); the plan caps it at 4 MB, under the fetcher's hard cap
of 8 MB.

The page is HTML, but its rows are data: an ``AF_initDataCallback({key: 'ds:1', hash: '...', data:[...], sideChannel: ...})``
block whose ``data`` is JSON, a list whose first element is the list of rows. This adapter finds that one named block, once,
decodes ``data`` strictly as JSON, and names three positions of each row: 0 the id, 1 the title, 9 the places. A page with no
such block, more than one, or one that does not decode is a structure finding with zero items; the page is never searched for
titles by pattern. Descriptions, the apply link and the timestamps in a row are not read.

The posting link shown to a person is ``https://www.google.com/about/careers/applications/jobs/results/{id}-{title as a slug}``
on the same host; nothing in the page is fetched."""
from __future__ import annotations

import json
import re

from ..config import SourceConfig
from ..detectors import Finding
from ..items import EntityRef, Item, apply_taint, item_uid
from ..schemas import Projection, get_schema, project
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register
from .careers import query_string, text_param

HOST = "www.google.com"
PATH = "/about/careers/applications/jobs/results/"
MAX_BYTES = 4_000_000
_BLOCK = "AF_initDataCallback({key: 'ds:1', hash: '"
_HEAD = re.compile(r"[0-9A-Za-z_-]{1,16}', data:")
TOO_DEEP = "the ds:1 data is nested deeper than the parser reads"


def rows_of(page: str) -> tuple[list[dict] | None, str]:
    """(rows, "") or (None, why). Rows are dicts of the three named positions; no row is judged here."""
    if page.count(_BLOCK) != 1:
        return None, f"expected one ds:1 block, found {page.count(_BLOCK)}"
    at = page.index(_BLOCK) + len(_BLOCK)
    head = _HEAD.match(page, at)
    if not head:
        return None, "the ds:1 block does not start the way it did"
    try:
        data, _ = json.JSONDecoder().raw_decode(page, head.end())
    except RecursionError:  # where the parser gives up depends on the Python: near 1,000 levels on 3.11, past 50,000 on 3.14
        return None, TOO_DEEP
    except ValueError:
        return None, "the ds:1 data is not JSON"
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        return None, "the ds:1 data has no list of rows first"
    out = []
    for r in data[0]:
        if not isinstance(r, list):
            out.append({})  # counted as a dropped row by the projection
            continue
        places = r[9] if len(r) > 9 and isinstance(r[9], list) else []
        out.append({"id": r[0] if r else None, "title": r[1] if len(r) > 1 else None,
                    "places": [p[0] for p in places if isinstance(p, list) and p and isinstance(p[0], str)]})
    return out, ""


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80]


@register
class GoogleCareers:
    spec = AdapterSpec(
        name="google_careers", kind="hiring", hosts=frozenset({HOST}), schema="google_careers.v1", schemas=("google_careers.v1",),
        expected_content_type="text/html", base_interval_s=24 * 3600, max_interval_s=72 * 3600, default_tier=1,
        legal_basis="public_business_info", min_delay_s=10.0,
        questions=("Is Google hiring for roles that imply it needs our service, and where?",),
    )

    def plan_problems(self, src: SourceConfig) -> list[str]:
        problems: list[str] = []
        text_param(src.params.get("query"), "query", problems)
        text_param(src.params.get("location"), "location", problems)
        return problems

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        bad: list[str] = []
        q = text_param(src.params.get("query"), "query", bad)
        loc = text_param(src.params.get("location"), "location", bad)
        if bad:
            return []
        url = f"https://{HOST}{PATH}?" + query_string([("q", q), ("location", loc)])
        return [FetchPlan(url=url.rstrip("?"), key="google_careers:results", purpose="Google careers results, page 1",
                          max_bytes=MAX_BYTES)]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        try:
            page = fetched.text()
        except UnicodeDecodeError:
            page = ""
        rows, why = rows_of(page)
        if rows is None:
            proj = Projection()
            proj.findings.append(Finding("high", "depth_exceeded" if why == TOO_DEEP else "structure_changed", why))
            return ParseResult(projection=proj)
        proj = project(rows, get_schema(self.spec.schema), now, allowlisted_hosts=(HOST,))
        if rows and not proj.rows and proj.dropped_rows == len(rows) and not proj.findings:
            proj.findings.append(Finding("high", "structure_changed", "no row had the expected shape"))
        res = ParseResult(projection=proj)
        entity = EntityRef(type="company", name="Google", key="company:google.com", domain="google.com")
        for row in proj.rows:
            where = "; ".join(row.get("places") or []) or None
            s = slug(row["title"])
            item = Item(
                uid=item_uid(src.name, row["id"]), source=src.name, kind="hiring", title=row["title"],
                url=f"https://{HOST}{PATH}{row['id']}" + (f"-{s}" if s else ""), text="", published_at=None, entities=[entity], dates=[],
                attrs={"board": HOST, "company": "Google", "location": where, "job_id": row["id"]},
                legal_basis=src.legal_basis,
            )
            apply_taint(item, row)
            res.items.append(item)
        return res
