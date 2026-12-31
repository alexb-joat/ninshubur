# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Hacker News via the Algolia search API. Stories are Tier 2 (pointers); comments are Tier 3
user content and arrive taint-scanned.

The `whoishiring` account posts monthly "Who is hiring?" and "Who wants to be hired?" threads;
the "Freelancer? Seeking freelancer?" thread stopped after October 2025 but is still handled if
it returns. Only hiring and freelancer threads are followed; "Who wants to be hired?" lists
people, not companies, and is skipped. Follow-ups are templated from the story *id*, never from
a URL string in the payload.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from ..boards import board_links
from ..config import SourceConfig
from ..items import DateRef, EntityRef, Item, apply_taint, item_uid
from ..policy import host_of
from ..schemas import sanitize_str
from ..selfoffer import NOT_STORED, hide_phones, is_self_offer, small_talk, sort_comment
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register, run_projection

QUERY_RE = re.compile(r"^[\w .+#-]{1,60}$")
SEEKING_FREELANCER = re.compile(r"\bSEEKING\s+FREELANCER\b", re.IGNORECASE)
WHO_IS_HIRING = re.compile(r"^Ask HN: Who is hiring\b", re.IGNORECASE)
FREELANCER_THREAD = re.compile(r"^Ask HN: Freelancer\b", re.IGNORECASE)
ROLE_TERMS = ("sdr", "bdr", "sales development", "business development", "account executive", "sales", "growth",
              "marketing", "revenue", "demand generation", "partnerships", "customer success")
_ROLE_RES = [(t, re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", re.IGNORECASE)) for t in ROLE_TERMS]
TERM_RE = re.compile(r"^[a-z0-9][a-z0-9 .+#/-]{0,39}$")
FRESH_THREAD_S = 45 * 86400
COMMENT_PAGE = 200    # Algolia hits per page, and hn_comment.v1's max_items
MAX_COMMENT_PAGES = 5  # Sep–Nov 2026 hiring threads had 377–387 comments; 1,000 is the most read
URL_IN_NAME = re.compile(r"\(\s*https?://[^)]*\)|https?://\S+")
# A recruiter's post: "Jane Example | Talent Sourcer @ Acme | ..." names the poster first and the company after "@".
# The "@" must stand alone (a space before it), so an address such as jobs@acme.example never matches.
ROLE_AT = re.compile(r"^[^@|]{2,80}?\s@\s*([^@|]{2,80})$")
# A first segment that is a job title, not a name ("Full Stack Engineer | Ajax | ..."): level and field words, then a job noun, and
# nothing after it but a comma, "+", "&" or "/" part; or "Head of ...", "VP of ...". A name with another word in it stays a name.
_JOB_FIELD = (r"(?:senior|sr\.?|junior|jr\.?|staff|principal|lead|founding|chief|technical|full|stack|front|back|end|frontend|backend|"
              r"fullstack|software|hardware|platform|product|data|machine|learning|ml|ai|web|mobile|cloud|devops|security|systems|"
              r"infrastructure|solutions?|sales|marketing|growth|account|business|development|customer|success|research|design|qa|test)")
JOB_TITLE = re.compile(rf"^(?:(?:{_JOB_FIELD}[\s/-]+)+(?:engineer|developer|manager|designer|scientist|architect|analyst|executive|"
                       r"representative|director|researcher|recruiter)s?(?:\s*[,+&/].*)?|(?:head|vp|vice president|director)\s+of\s.+)$", re.IGNORECASE)
CLOSED_POST = re.compile(r"\bno longer (?:accepting|hiring)\b|\bposition (?:is |has been )?filled\b", re.IGNORECASE)
APPLY_PREFIX = re.compile(r"^apply(?: here| now)?\s*:\s*", re.IGNORECASE)
LEGAL_END = re.compile(r"(?<!\w)(?:inc|co|ltd|corp)\.$", re.IGNORECASE)  # a final dot that ends a name, not a sentence
HN_ITEM = "https://news.ycombinator.com/item?id="
BASE = "https://hn.algolia.com/api/v1/search_by_date"
COMPANY_SLUG = re.compile(r"[^a-z0-9]+")


@register
class HackerNews:
    spec = AdapterSpec(
        name="hn", kind="service_requests", hosts=frozenset({"hn.algolia.com"}), schema="hn_story.v1",
        schemas=("hn_story.v1", "hn_comment.v1"), expected_content_type="application/json",
        base_interval_s=2 * 3600, max_interval_s=12 * 3600, default_tier=2, legal_basis="public_business_info",
        questions=("Which companies say publicly that they are hiring sales, growth or marketing roles, and since when?",
                   "Who is publicly asking for the kind of service we sell, and how do they want to be contacted?",
                   "Which new tools or launches match the problems our profiles care about?"),
    )

    read_params = ("role_terms", "keep_talk")  # decide which posts are kept, and as what, so a change reads the threads again (schedule.py)

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        plans: list[FetchPlan] = []
        if src.params.get("whoishiring", True):
            plans.append(FetchPlan(url=f"{BASE}?tags=story,author_whoishiring&hitsPerPage=6", key="hn:whoishiring:latest",
                                   purpose="latest who-is-hiring threads"))
        if src.params.get("freelancer_threads", True):
            plans.append(FetchPlan(url=f"{BASE}?tags=story,author_whoishiring&query=freelancer&hitsPerPage=10",
                                   key="hn:whoishiring:freelancer", purpose="freelancer threads"))
        for q in src.params.get("show_hn_queries", []):
            q = str(q)
            if QUERY_RE.match(q):
                plans.append(FetchPlan(url=f"{BASE}?tags=show_hn&query={quote(q)}&hitsPerPage=50", key=f"hn:show:{q}", purpose=f"Show HN {q}"))
        for q in src.params.get("queries", []):
            q = str(q)
            if QUERY_RE.match(q):
                plans.append(FetchPlan(url=f"{BASE}?tags=story&query={quote(q)}&hitsPerPage=50", key=f"hn:story:{q}", purpose=f"stories {q}"))
        return plans

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        if fetched.plan.schema == "hn_comment.v1":
            return self._parse_comments(src, fetched, now)
        return self._parse_stories(src, fetched, now)

    def _parse_stories(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        proj = run_projection(fetched, "hn_story.v1", now, spec=self.spec)
        res = ParseResult(projection=proj)
        thread_search = fetched.plan.key.startswith("hn:whoishiring:")
        for row in proj.rows:
            sid = row["objectID"]
            item = Item(
                uid=item_uid(src.name, f"story:{sid}"), source=src.name, kind="thread", title=row["title"],
                url=row.get("url") or f"{HN_ITEM}{sid}", text="", published_at=row["created_at"],
                dates=[DateRef("posted", row["created_at"])],
                attrs={"hn_id": sid, "author": row.get("author"), "points": row.get("points"),
                       "num_comments": row.get("num_comments"), "hn_url": f"{HN_ITEM}{sid}"},
                legal_basis=src.legal_basis, tier=2,
            )
            apply_taint(item, row)
            res.items.append(item)
            if row.get("url"):
                h = host_of(row["url"])
                if h and h != "news.ycombinator.com":
                    res.candidates.append((h, row["url"], "linked from HN story"))
            title = row["title"]
            kind = "hiring" if WHO_IS_HIRING.match(title) else ("freelancer" if FREELANCER_THREAD.match(title) else None)
            if thread_search and kind and now - row["created_at"] < FRESH_THREAD_S:
                # every page the story's comment count needs, built from the story id and a counter only
                pages = min(MAX_COMMENT_PAGES, max(1, -(-int(row.get("num_comments") or 0) // COMMENT_PAGE)))
                for n in range(pages):
                    res.followups.append(FetchPlan(
                        url=f"{BASE}?tags=comment,story_{sid}&hitsPerPage={COMMENT_PAGE}&page={n}",
                        key=f"hn:comments:{sid}" + (f":p{n}" if n else ""), schema="hn_comment.v1",
                        purpose=f"{kind} thread {sid} comments" + (f", page {n + 1} of {pages}" if pages > 1 else "")))
        return res

    def _parse_comments(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        proj = run_projection(fetched, "hn_comment.v1", now, spec=self.spec)
        res = ParseResult(projection=proj)
        role_res = role_patterns(src.params.get("role_terms"))
        keep_talk = src.params.get("keep_talk") is True  # any other value is no: it lets more people's comments in
        for row in proj.rows:
            written = row.get("comment_text") or ""
            sort, text = sort_comment(written), hide_phones(written)
            cid = row["objectID"]
            common = dict(source=src.name, url=f"{HN_ITEM}{cid}", text=text, published_at=row["created_at"],
                          dates=[DateRef("posted", row["created_at"])], legal_basis=src.legal_basis, tier=3)
            attrs = {"hn_id": cid, "story_id": row.get("story_id"), "author": row.get("author")}
            if sort == "neither" and not (keep_talk and small_talk(written)):  # labelled here; the storage gate (``ingest``) drops it
                item = Item(uid=item_uid(src.name, f"comment:{cid}"), kind="social", title=text[:80] or f"HN comment {cid}",
                            attrs={**attrs, "classification": "SEEKING_WORK" if is_self_offer(written) else "UNCLEAR"}, **common)
            elif SEEKING_FREELANCER.search(text):
                item = Item(uid=item_uid(src.name, f"comment:{cid}"), kind="service_request", title=text[:80] or f"HN comment {cid}",
                            attrs={**attrs, "classification": "SEEKING_FREELANCER"}, **common)
            else:
                company = company_of(text)
                roles = [t for t, rx in role_res if rx.search(text)]
                if company and roles:
                    slug = COMPANY_SLUG.sub("-", company.lower()).strip("-")[:40]
                    item = Item(uid=item_uid(src.name, f"comment:{cid}"), kind="hiring",
                                title=f"{company}: {', '.join(roles[:3])}",
                                entities=[EntityRef(type="company", name=company, key=f"company:{slug}")],
                                attrs={**attrs, "classification": "HIRING", "company": company, "roles": roles, "board": slug},
                                **common)
                else:
                    item = Item(uid=item_uid(src.name, f"comment:{cid}"), kind="social", title=text[:80] or f"HN comment {cid}",
                                attrs={**attrs, "classification": "OTHER"}, **common)
            apply_taint(item, row)
            res.items.append(item)
            if item.attrs["classification"] not in NOT_STORED and not item.tainted:
                # job boards the comment links become board candidates for a person (never fetched from here)
                company = item.attrs.get("company") or company_of(text)
                res.boards.extend((b.platform, b.board, common["url"], company) for b in board_links(text))
        return res


def role_patterns(terms) -> list[tuple[str, re.Pattern]]:
    """The role terms that make a hiring-thread comment a hiring item: the source's `role_terms` param when it
    is a list (lowercase words, as in config), else the built-in sales and growth terms. Malformed terms are
    dropped, and a list with none left falls back to the built-in terms rather than matching nothing."""
    if isinstance(terms, list):
        picked = [t for t in (str(x).strip().lower() for x in terms) if TERM_RE.match(t)]
        if picked:
            return [(t, re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", re.IGNORECASE)) for t in dict.fromkeys(picked)]
    return _ROLE_RES


def company_of(text: str) -> str | None:
    """'Company | Role | Location | ...' convention of the hiring threads: the first segment, sanitised, with any
    link in it removed ("Acme ( https://acme.example )" is Acme). When the second segment reads "Role @ Company",
    the first is the poster, not the company, and the name after "@" is taken instead. Returns None when there is no pipe or the
    segment looks like a sentence, is a job title, or says the post is closed. Asterisks around the name, an "Apply here:" before it
    and a colon after it are dropped."""
    if "|" not in text:
        return None
    parts = text.split("|", 2)
    at = ROLE_AT.match((sanitize_str(parts[1].split("\n", 1)[0], 200) or "").strip())
    head = sanitize_str(at.group(1) if at else parts[0], 200)
    head = sanitize_str(URL_IN_NAME.sub(" ", head), 80) if head else None
    if not head or CLOSED_POST.search(head):
        return None
    head = APPLY_PREFIX.sub("", head.strip("* ")).strip("* ").rstrip(": ")
    if len(head) < 2 or len(head.split()) > 8 or head.endswith(("?", "!")) or (head.endswith(".") and not LEGAL_END.search(head)) or JOB_TITLE.match(head):
        return None
    return head
