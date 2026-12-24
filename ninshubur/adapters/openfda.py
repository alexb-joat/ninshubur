# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""US drug labels and recalls from openFDA (Tier 0): what the label itself says about interactions, for a short list of active
ingredients.

The texts are kept and shown as openFDA gives them, with the label's date and a link to it. Nothing here rates, sums up or
interprets them, and no model does (``items.NO_MODEL_KINDS``). One request per ingredient and endpoint, on one fixed host."""
from __future__ import annotations

import re
from urllib.parse import quote

from ..config import SourceConfig
from ..detectors import Finding
from ..items import Item, apply_taint, item_uid
from ..schemas import Projection, get_schema, parse_when, project, sanitize_str, written_day
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register

HOST = "api.fda.gov"
WARNING = "Do not rely on openFDA to make decisions regarding medical care."  # openFDA's own words
MAX_INGREDIENTS = 10
RECALLS = 20  # the newest ones per ingredient
MAX_BYTES = 4_000_000  # one label can hold long tables, each also as HTML
SECTIONS = {"drug_interactions": "drug interactions", "contraindications": "contraindications", "boxed_warning": "boxed warning"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 -]{0,59}")
# The schema takes what stands between < and > for an HTML tag, so "if below <30 or above >60" would lose its middle. A < before
# a number is a comparison and never opens a tag: it passes the schema as a look-alike and is written back after it.
_LESS = re.compile(r"(?:<|&lt;)(?=\s*[=\d.])")
_LESS_KEPT = "\uff1c"
_TAG = re.compile(r"<[^>]{0,500}>")


def ingredients(params: dict) -> tuple[list[str], list[str]]:
    """(usable ingredient names in lower case, problems in plain words). A name goes into a search query, so only plain letters,
    digits, spaces and hyphens are taken; repeats count once, and at most MAX_INGREDIENTS are used."""
    raw = params.get("ingredients")
    if raw is None:
        return [], ["params.ingredients is missing: list the active ingredients, e.g. ingredients: [first name, second name]"]
    if not isinstance(raw, list):
        raw = [raw]
    names: list[str] = []
    problems: list[str] = []
    for given in raw:
        name = given.strip(" ").lower() if isinstance(given, str) else ""
        if not _NAME.fullmatch(name):
            problems.append(f"ingredient {str(given)[:60]!r} refused: only plain letters, digits, spaces and hyphens, at most 60")
        elif name in names:
            continue
        elif len(names) >= MAX_INGREDIENTS:
            problems.append(f"ingredient {name!r} ignored: at most {MAX_INGREDIENTS} per source")
        else:
            names.append(name)
    return names, problems


def _name_in(name: str) -> re.Pattern[str]:
    """``name`` as whole words, whatever the case; a space or hyphen in it matches either."""
    words = r"[\s-]+".join(w for w in re.split(r"[ -]+", name) if w)
    return re.compile(rf"(?<![A-Za-z0-9]){words}(?![A-Za-z0-9])", re.IGNORECASE)


def _url(endpoint: str, search: str, sort: str = "", limit: int = 1) -> str:
    return f"https://{HOST}/drug/{endpoint}.json?search={quote(search, safe=':')}" + (f"&sort={sort}:desc&limit={limit}" if sort else "")


def _joined(value, sep: str):
    """openFDA gives a text as a list of strings. Anything else goes on as it is, for the schema to refuse."""
    return sep.join(value) if isinstance(value, list) and all(isinstance(v, str) for v in value) else value


def _comparisons(value):
    return _LESS.sub(_LESS_KEPT, value) if isinstance(value, str) else value


def _whole(raw: dict, field: str) -> str:
    """The field's text as the schema cleans it, without its length limit."""
    value = raw.get(field)
    return (sanitize_str(value, len(value) + 1) or "") if isinstance(value, str) else ""


def _kept(row: dict, field: str) -> str | None:
    text = row.get(field)
    return text.replace(_LESS_KEPT, "<") if text else None


def _flat(rec: dict) -> dict:
    """The label with its texts as strings, so the schema scans every one of them (it does not scan lists)."""
    names = rec.get("openfda") if isinstance(rec.get("openfda"), dict) else {}
    return {**rec, **{s: _comparisons(_joined(rec.get(s), "\n")) for s in SECTIONS},
            "brand_names": _joined(names.get("brand_name"), ", "), "generic_names": _joined(names.get("generic_name"), ", "),
            "active_ingredients": _joined(names.get("substance_name"), ", ")}


def _cut(raw: dict, row: dict, fields) -> list[str]:
    """The fields whose text is longer than what the schema kept."""
    return [f for f in fields if row.get(f) and len(_whole(raw, f)) > len(row[f])]


def _total(data: dict, at_least: int) -> int:
    try:
        n = data["meta"]["results"]["total"]
    except (KeyError, TypeError):
        n = 0
    return max(n, at_least) if isinstance(n, int) and not isinstance(n, bool) else at_least


@register
class OpenFda:
    spec = AdapterSpec(
        name="openfda", kind="news", hosts=frozenset({HOST}), schema="fda_label.v1", schemas=("fda_label.v1", "fda_recall.v1"),
        expected_content_type="application/json", base_interval_s=24 * 3600, max_interval_s=7 * 24 * 3600, default_tier=0,
        legal_basis="public_business_info",
        questions=("What does the newest US label of a medicine say about interactions?",
                   "Was a product with it recalled in the US, when and why?"),
    )
    read_params = ("ingredients",)  # a name added to the list is looked for in the labels already read

    def plan_problems(self, src: SourceConfig) -> list[str]:
        return ingredients(src.params)[1]

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        out = []
        for n in ingredients(src.params)[0]:
            out.append(FetchPlan(url=_url("label", f'openfda.substance_name:"{n}"', "effective_time"), key=f"openfda:label:{n}",
                                 purpose=f"newest US label with {n}", max_bytes=MAX_BYTES))
            out.append(FetchPlan(url=_url("enforcement", f'product_description:"{n}"', "report_date", RECALLS), key=f"openfda:recall:{n}",
                                 purpose=f"US recalls of products with {n}", max_bytes=MAX_BYTES, schema="fda_recall.v1"))
        return out

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        _, what, name = fetched.plan.key.split(":", 2)
        try:
            data = fetched.json()
        except (ValueError, UnicodeDecodeError) as e:
            p = Projection()
            p.findings.append(Finding("high", "not_json", str(e)[:80]))
            return ParseResult(projection=p)
        return (self._recalls if what == "recall" else self._labels)(src, name, data, now)

    def _labels(self, src: SourceConfig, name: str, data, now: float) -> ParseResult:
        """One item for the ingredient: its newest label, with how many labels openFDA has."""
        raw: dict = {}
        found = data.get("results") if isinstance(data, dict) else None
        if isinstance(found, list) and (labels := [r for r in found if isinstance(r, dict)]):
            raw = _flat(max(labels, key=lambda r: parse_when(r.get("effective_time")) or 0))
            data = {**data, "results": [raw]}
        proj = project(data, get_schema("fda_label.v1"), now, allowlisted_hosts=(HOST,))
        res = ParseResult(projection=proj)
        for row in proj.rows:
            day = written_day(raw.get("effective_time")) if row.get("effective_time") else None
            others = [n for n in ingredients(src.params)[0] if n != name]
            mentions = {o: where for o in others if (where := [s for s in SECTIONS if _name_in(o).search(_whole(raw, s))])}
            item = Item(
                uid=item_uid(src.name, f"label:{name}"), source=src.name, kind="drug_label",
                title=f"{row.get('brand_names') or row.get('generic_names') or name}: US drug label, {day or 'no date given'}",
                url=f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={row['set_id']}", text=_kept(row, "drug_interactions") or "",
                published_at=row.get("effective_time"),
                attrs={"ingredient": name, "set_id": row["set_id"], "label_date": day, "labels_found": _total(data, 1),
                       **{k: row.get(k) for k in ("brand_names", "generic_names", "active_ingredients")},
                       **{k: _kept(row, k) for k in ("contraindications", "boxed_warning")},
                       "cut": _cut(raw, row, SECTIONS), "unread": [s for s in SECTIONS if raw.get(s) is not None and s not in row],
                       "tags_left_out": [s for s in SECTIONS if s in row and _TAG.search(raw[s])],
                       "looked_for": others, "mentions": mentions, "warning": WARNING},
                legal_basis=src.legal_basis,
            )
            res.items.append(apply_taint(item, row))
        return res

    def _recalls(self, src: SourceConfig, name: str, data, now: float) -> ParseResult:
        """One item per recall. A product with two of the listed ingredients comes in both answers and is the same item."""
        raws: dict[str, dict] = {}
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            texts = ("product_description", "reason_for_recall")
            rows = [{**r, **{t: _comparisons(r.get(t)) for t in texts}} if isinstance(r, dict) else r for r in data["results"]]
            data = {**data, "results": rows}
            raws = {r["recall_number"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("recall_number"), str)}
        proj = project(data, get_schema("fda_recall.v1"), now, allowlisted_hosts=(HOST,))
        res = ParseResult(projection=proj)
        for row in proj.rows:
            number = row["recall_number"]
            raw = raws.get(number, {})
            day = written_day(raw.get("report_date")) if row.get("report_date") else None
            product, reason = _kept(row, "product_description") or "", _kept(row, "reason_for_recall") or ""
            of = [n for n in ingredients(src.params)[0] if _name_in(n).search(_whole(raw, "product_description"))] or [name]
            item = Item(
                uid=item_uid(src.name, f"recall:{number}"), source=src.name, kind="drug_recall",
                title=f"{row.get('classification') or 'Unclassified'} recall, {day or 'no date given'}: {product[:120]}",
                url=_url("enforcement", f'recall_number:"{number}"'), text=reason, published_at=row.get("report_date"),
                attrs={"ingredients": of, "recall_number": number, "report_date": day, "classification": row.get("classification"),
                       "product": product, "cut": _cut(raw, row, ("product_description", "reason_for_recall")), "warning": WARNING},
                legal_basis=src.legal_basis,
            )
            res.items.append(apply_taint(item, row))
        if (total := _total(data, len(proj.rows))) > len(proj.rows):
            res.notes.append(f"{name}: the newest {len(proj.rows)} of {total} recalls are kept")
        return res
