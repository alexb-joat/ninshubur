# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Page sources for evaluation sets (``ninshubur gold build``): one adapter per page host, on demand only.

An evaluation page is one whole page a person asked for by its address, fetched once so an extractor can be scored
against it. Each adapter names one fixed host and is registered here like every other adapter (row G16). A source of one of
these adapters is admitted the normal way: `ninshubur sources add NAME --adapter page_arxiv ...` writes it only after the
H1-H8 checklist passes on the page named in ``params.probe_url``, with the trust block a person fills in (G20, G21).

They are the least-trusted tier (3), and ``on_demand``: the daemon and ``ninshubur run`` never plan or fetch them. Only
``gold build`` asks for their pages, and only for addresses of the sample it was given, each also checked against the
page-address shape in ``gold/build.py``. The adapter keeps nothing of a page: ``parse`` returns no item, only the address
it was shown (schema ``gold_page.v1``); where a page goes when ``gold build`` saves it is row G64.
"""
from __future__ import annotations

from ..config import SourceConfig
from ..policy import check_url, host_of
from ..schemas import get_schema, project
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register

PAGE_MAX_BYTES = 4_000_000
MIN_DELAY_S = 3.5   # own pause between two pages of one host, on top of the policy's pace and the host's crawl delay
HOSTS = {"arxiv": "arxiv.org", "ted": "ted.europa.eu", "ashby": "jobs.ashbyhq.com", "greenhouse": "job-boards.greenhouse.io"}
ADAPTER = {source: f"page_{source}" for source in HOSTS}      # sample source -> adapter name


def _spec(source: str) -> AdapterSpec:
    return AdapterSpec(
        name=ADAPTER[source], kind="news", hosts=frozenset({HOSTS[source]}), schema="gold_page.v1",
        expected_content_type="text/html", base_interval_s=86400, max_interval_s=86400 * 7, default_tier=3,
        legal_basis="public_business_info", min_delay_s=MIN_DELAY_S, schemas=("gold_page.v1",), on_demand=True,
        questions=(f"Is the page at {HOSTS[source]} one a person may read and keep for scoring an extractor?",))


class _Page:
    """What every page adapter does: plan only the one probe page a person named, and keep none of a page's text."""
    spec: AdapterSpec

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        url = src.params.get("probe_url")
        if not isinstance(url, str) or check_url(url) or host_of(url) not in self.spec.hosts:
            return []
        return [FetchPlan(url=url, key=f"page:{url}", max_bytes=PAGE_MAX_BYTES, expected_content_type="text/html",
                          purpose="admission probe of a page source")]

    def plan_problems(self, src: SourceConfig) -> list[str]:
        if self.plan(src, {}, 0.0):
            return []
        host = sorted(self.spec.hosts)[0]
        return [f"params.probe_url must be the https address of one real page on {host}; the checklist reads that page "
                "once (e.g. --param probe_url=https://...)"]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        shown = fetched.final_url or fetched.plan.url
        proj = project([{"url": shown}], get_schema("gold_page.v1"), now, allowlisted_hosts=tuple(sorted(self.spec.hosts)))
        return ParseResult(items=[], projection=proj, notes=["a page source stores nothing a page says; `gold build` asks for pages"])


for _source in HOSTS:
    register(type(f"Page{_source.title()}", (_Page,), {"spec": _spec(_source)}))
