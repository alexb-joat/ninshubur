# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""US drug labels and recalls from openFDA (Tier 0): what the label itself says about interactions, for a short list of active
ingredients.

The texts are kept and shown as openFDA gives them, with the label's date and a link to it. Nothing here rates, sums up or
interprets them, and no model does (``items.NO_MODEL_KINDS``). One request per ingredient and endpoint, on one fixed host."""
from __future__ import annotations

import html
import re
import textwrap
import time
import unicodedata
from itertools import combinations, zip_longest
from urllib.parse import quote

from ..config import SourceConfig
from ..detectors import Finding, strip_invisible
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


def _tag_lost(raw: dict, field: str) -> bool:
    """Whether the schema's cleaning takes something between < and > out of the field; it looks before and after it decodes &lt;."""
    value = raw.get(field)
    return isinstance(value, str) and bool(_TAG.search(value) or _TAG.search(html.unescape(_TAG.sub(" ", value))))


def _found_in(raw: dict, field: str, name: re.Pattern[str]) -> str | None:
    """How the field names a medicine: "text", in the words the schema keeps; "raw", only with what stands between < and > (a name
    in there, or one that marks cut in two); None, not at all."""
    value = raw.get(field)
    if not isinstance(value, str):
        return None
    if name.search(_whole(raw, field)):
        return "text"
    whole = strip_invisible(html.unescape(unicodedata.normalize("NFC", value)))
    return "raw" if name.search(whole) or name.search(_TAG.sub("", whole)) else None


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


def _wrapped(text: str, indent: str = "    ") -> list[str]:
    return textwrap.wrap(text, 110, initial_indent=indent, subsequent_indent=indent, break_long_words=False, break_on_hyphens=False)


def _utc_day(at: float) -> str:
    return time.strftime("%Y-%m-%d UTC", time.gmtime(at))


def _what_happened(answer: dict | None) -> str:
    """Why the newest answer about an ingredient's label gave none to show, as one sentence."""
    if not answer:
        return "It is not known when openFDA was last asked for it."
    code, seen = answer["code"], answer["seen"]
    if answer["ok"]:
        if not seen or not seen["made"]:
            what = "openFDA's answer held no label Ninshubur could read"
        else:
            what = f"openFDA gave a label dated {seen['day']}" if seen["day"] else "openFDA gave a label without a usable date"
            what += ", but the detectors flagged its text, so it is not shown" if seen["flagged"] else ", but it is held or was not stored"
    elif code == "http_404":
        what = "openFDA answered 404, which is what it says when it finds no label"
    elif code.startswith("http_"):
        what = f"openFDA answered with the error {code.removeprefix('http_')}"
    elif code.startswith("refused:"):
        what = "Ninshubur did not ask openFDA, because one of its own rules refused the request"
    elif code == "read_error":
        what = "openFDA answered, but Ninshubur failed to read the answer"
    else:
        what = "the request brought no usable answer"
    return f"On {_utc_day(answer['tried'])} {what}."


def _is_newest(row: dict, answer: dict | None) -> bool:
    """Whether the stored label is the one in openFDA's newest answer, and the last request got an answer."""
    seen = answer["seen"] if answer and answer["ok"] else None
    return bool(seen and seen["made"]) and seen["at"] == row["fetched_at"]


def _day_and_count(row: dict, answer: dict | None) -> str:
    """The label's date, when it was read, and whether it is the newest: only a label from openFDA's newest answer is called that."""
    at, newest = row["attrs"], _is_newest(row, answer)
    n = at["labels_found"]
    which = f"the only label openFDA had for {at['ingredient']}" if n == 1 else f"the newest of {n} labels openFDA had for {at['ingredient']}"
    return (f"label date {at['label_date'] or 'not given'}, read on {_utc_day(answer['good'] if newest else row['fetched_at'])}: "
            + (which if newest else "not known to be the newest"))


def _section(row: dict, field: str) -> tuple[str, str]:
    """(the label's words in ``field``, what a reader has to know about them); without words, the second says why."""
    at = row["attrs"]
    text = (row["text"] if field == "drug_interactions" else at.get(field)) or ""
    if field in at["unread"]:
        return "", "openFDA gave this section in a form Ninshubur can't read; open the link"
    if not text and field in at["tags_left_out"]:
        return "", "all of this section stands between < and >, so none of it is shown; open the link"
    if not text:
        return "", "openFDA lists no such section for this label"
    notes = []
    if field in at["cut"]:
        notes.append(f"cut at {len(text):,} characters; the whole section is at the link")
    if field in at["tags_left_out"]:
        notes.append("a part between < and > was left out; the whole section is at the link")
    return text, "; ".join(notes)


def _label_lines(name: str, row: dict, answer: dict | None) -> list[str]:
    at = row["attrs"]
    old = [] if _is_newest(row, answer) else [f"  NOT KNOWN TO BE THE NEWEST LABEL. {_what_happened(answer)} What follows was read on "
                                              f"{_utc_day(row['fetched_at'])}."]
    out = [f"{name}: {row['title']}", *old, f"  active ingredients on the label: {at['active_ingredients'] or 'not given'}",
           f"  {_day_and_count(row, answer)}", f"  link: {row['url']}", f"  openFDA's warning: {at['warning']}"]
    for field in ("boxed_warning", "drug_interactions", "contraindications"):
        text, note = _section(row, field)
        out.append(f"  {SECTIONS[field]}, in the label's own words:" if text else f"  {SECTIONS[field]}: {note}")
        out += _wrapped(text)
        if text and note:
            out.append(f"    [{note}]")
    return out


def _recall_lines(row: dict) -> list[str]:
    at = row["attrs"]
    names = {"product_description": "product", "reason_for_recall": "reason"}
    notes = [*(f"{names[f]} cut at 1,000 characters" for f in at["cut"]),
             *(f"{names[f]}: a part between < and > was left out" for f in at["tags_left_out"])]
    reason = row["text"] or ("all of it stands between < and >" if "reason_for_recall" in at["tags_left_out"] else "not given")
    return [f"  recall {at['recall_number']}, {at['classification'] or 'class not given'}, {at['report_date'] or 'no date given'}",
            *_wrapped(f"product: {at['product']}"), *_wrapped(f"reason: {reason}"), *([f"    [{'; '.join(notes)}; see the link]"] if notes else []),
            f"    link: {row['url']}", f"    openFDA's warning: {at['warning']}"]


def _column(name: str, row: dict, other: str, answer: dict | None) -> list[str]:
    text, note = _section(row, "drug_interactions")
    marked = _name_in(other).sub(lambda m: f">>{m.group()}<<", text)
    parts = [f"{name}: drug interactions", _day_and_count(row, answer), row["url"], "", marked, f"[{note}]" if note else ""]
    return [line for i, part in enumerate(parts) for line in (textwrap.wrap(part, 54) or ([""] if i == 3 else []))]


def _named_in(where: dict[str, str]) -> str:
    raw = " (in the raw text only, with the parts between < and >)"
    return " and ".join(SECTIONS[s] + (raw if how == "raw" else "") for s, how in where.items())


def _unchecked(name: str, other: str, row: dict, answer: dict | None) -> list[str]:
    """Why finding nothing in ``name``'s label does not show that ``other`` isn't mentioned there; empty when it does."""
    at = row["attrs"]
    why = []
    if other not in at["looked_for"]:
        why.append(f"it was read before {other} was listed; run again with --force")
    if not _is_newest(row, answer):
        why.append("it is not known to be the newest")
    if at["unread"]:
        why.append("a section of it could not be read")
    return why


def _pair_lines(a: str, b: str, labels: dict[str, dict], answers: dict[str, dict]) -> list[str]:
    """What the two labels say of each other, by name only, looked for both ways: one label can name a medicine whose own label
    says nothing back, and then the silent one is named too. It never says that two medicines go together: finding no name is
    reported as finding no name, and only for the newest label, read whole. Anything less is "not checked"."""
    head = f"{a} and {b}: "
    out, silent = [], []
    for n, o in ((a, b), (b, a)):
        if n not in labels:
            out.append(f"{head}not checked for {o} in the {n} label, there is no label to show")
        elif where := labels[n]["attrs"]["mentions"].get(o):
            out.append(f"{head}the {n} label names {o} in its {_named_in(where)}")
        elif why := _unchecked(n, o, labels[n], answers.get(n)):
            out.append(f"{head}the {n} label was not checked for {o}: {'; '.join(why)}")
        else:
            silent.append(f"{head}{o} is not mentioned in the {n} label")
    if len(silent) == 2:
        out = [f"{head}not mentioned in these labels",
               "  This says only that neither name was found. A label can name a group of medicines instead of each one."]
    else:
        out += silent
    if a in labels and b in labels:
        columns = (_column(n, labels[n], o, answers.get(n)) for n, o in ((a, b), (b, a)))
        both = [f"  {x:<54} | {y}".rstrip() for x, y in zip_longest(*columns, fillvalue="")]
        out += both
        if any(">>" in line for line in both):
            out.append("  The marks >> << were added by Ninshubur; the words are the label's.")
    return [*out, f"  openFDA's warning: {WARNING}"]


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

    def __init__(self) -> None:
        self._seen: dict[str, dict] = {}  # by plan key: what the answer just parsed held, until ``update_state`` keeps it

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

    def update_state(self, state: dict, plan: FetchPlan, *, ok: bool, codes: tuple[str, ...], now: float) -> None:
        """Keep how the last request for each address went, so that a stored label is called the newest only when it is: a newer
        one can fail to load or be dropped while the old one stays stored."""
        answers = state.setdefault("answers", {})
        was, seen = answers.get(plan.key) or {}, self._seen.pop(plan.key, None)
        answers[plan.key] = {"tried": now, "ok": ok, "code": "" if ok else (codes or ("",))[0], "good": now if ok else was.get("good"),
                             "seen": (seen if ok else None) or was.get("seen")}  # without a new answer the last one still holds

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        res = self._parse(src, fetched, now)
        first = res.items[0] if res.items else None
        self._seen[fetched.plan.key] = {"at": fetched.fetched_at or now, "made": len(res.items),
                                        "flagged": bool(first and first.taint_severity), "day": first.attrs.get("label_date") if first else None}
        return res

    def _parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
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
            day = written_day(row.get("effective_time"))
            others = [n for n in ingredients(src.params)[0] if n != name]
            mentions = {o: where for o in others if (where := {s: how for s in SECTIONS if (how := _found_in(raw, s, _name_in(o)))})}
            item = Item(
                uid=item_uid(src.name, f"label:{name}"), source=src.name, kind="drug_label",
                title=f"{row.get('brand_names') or row.get('generic_names') or name}: US drug label, {day or 'no date given'}",
                url=f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={row['set_id']}", text=_kept(row, "drug_interactions") or "",
                published_at=parse_when(row.get("effective_time")),
                attrs={"ingredient": name, "set_id": row["set_id"], "label_date": day, "labels_found": _total(data, 1),
                       **{k: row.get(k) for k in ("brand_names", "generic_names", "active_ingredients")},
                       **{k: _kept(row, k) for k in ("contraindications", "boxed_warning")},
                       "cut": _cut(raw, row, SECTIONS), "unread": [s for s in SECTIONS if raw.get(s) is not None and s not in row],
                       "tags_left_out": [s for s in SECTIONS if s in row and _tag_lost(raw, s)],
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
            day = written_day(row.get("report_date"))
            product, reason = _kept(row, "product_description") or "", _kept(row, "reason_for_recall") or ""
            of = [n for n in ingredients(src.params)[0] if _name_in(n).search(_whole(raw, "product_description"))] or [name]
            item = Item(
                uid=item_uid(src.name, f"recall:{number}"), source=src.name, kind="drug_recall",
                title=f"{row.get('classification') or 'Unclassified'} recall, {day or 'no date given'}: {product[:120]}",
                url=_url("enforcement", f'recall_number:"{number}"'), text=reason, published_at=parse_when(row.get("report_date")),
                attrs={"ingredients": of, "recall_number": number, "report_date": day, "classification": row.get("classification"),
                       "product": product, "cut": _cut(raw, row, ("product_description", "reason_for_recall")),
                       "tags_left_out": [f for f in ("product_description", "reason_for_recall") if f in row and _tag_lost(raw, f)],
                       "warning": WARNING},
                legal_basis=src.legal_basis,
            )
            res.items.append(apply_taint(item, row))
        if (total := _total(data, len(proj.rows))) > len(proj.rows):
            res.notes.append(f"{name}: the newest {len(proj.rows)} of {total} recalls are kept")
        return res

    def listing(self, src: SourceConfig, rows: list[dict], state: dict) -> list[str]:
        """What `ninshubur run` prints of this source's stored items: each label, its recalls, then every two of the labels
        side by side. ``state`` is the source's, where ``update_state`` keeps how the last requests went."""
        names = ingredients(src.params)[0]
        kept = state.get("answers") or {}
        answers = {n: kept.get(f"openfda:label:{n}") for n in names}
        labels = {r["attrs"]["ingredient"]: r for r in rows if r["kind"] == "drug_label"}
        out: list[str] = []
        for n in names:
            out += ["", *(_label_lines(n, labels[n], answers[n]) if n in labels else [f"{n}: no label to show. {_what_happened(answers[n])}"])]
            recalls = [r for r in rows if r["kind"] == "drug_recall" and n in r["attrs"]["ingredients"]]
            for r in sorted(recalls, key=lambda r: r["published_at"] or 0, reverse=True)[:RECALLS]:
                out += _recall_lines(r)
            if not recalls:
                out.append(f"  recalls of products with {n}: none stored (openFDA found none, or was not asked, or they were dropped or are held)")
        for a, b in combinations(names, 2):
            out += ["", *_pair_lines(a, b, labels, answers)]
        return out
