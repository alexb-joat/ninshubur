# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""US drug labels and recalls from openFDA (Tier 0): what the label itself says about interactions, for a short list of active
ingredients.

The texts are kept and shown as openFDA gives them, with the label's date and a link to it. Nothing here rates, sums up or
interprets them, and no model does (``items.NO_MODEL_KINDS``). One request per ingredient and endpoint, on one fixed host,
and one more for the recalls of a name listed with its salt."""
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
# openFDA's names for the parts of a label, prescription and non-prescription. Written from general knowledge of its field list, not
# checked against the service, so nothing rests on it but the words printed: a part with any other name is read all the same.
KNOWN = frozenset("""abuse accessories active_ingredient adverse_reactions animal_pharmacology_and_or_toxicology ask_doctor
    ask_doctor_or_pharmacist boxed_warning carcinogenesis_and_mutagenesis_and_impairment_of_fertility clinical_pharmacology
    clinical_studies components contraindications controlled_substance dependence description do_not_use dosage_and_administration
    dosage_forms_and_strengths drug_abuse_and_dependence drug_and_or_laboratory_test_interactions drug_interactions
    general_precautions geriatric_use how_supplied inactive_ingredient indications_and_usage information_for_patients
    instructions_for_use keep_out_of_reach_of_children labor_and_delivery laboratory_tests mechanism_of_action microbiology
    nonclinical_toxicology nonteratogenic_effects nursing_mothers other_safety_information overdosage
    package_label_principal_display_panel patient_medication_information pediatric_use pharmacodynamics pharmacogenomics
    pharmacokinetics precautions pregnancy pregnancy_or_breast_feeding purpose questions recent_major_changes references risks
    route safe_handling_warning spl_medguide spl_patient_package_insert spl_product_data_elements spl_unclassified_section
    stop_use storage_and_handling teratogenic_effects use_in_specific_populations user_safety_warnings warnings
    warnings_and_cautions when_using""".split())
NOT_TEXT = frozenset({"id", "set_id", "version", "effective_time", "openfda"})  # a label's numbers and names; all else is a section
METALS = frozenset("aluminum ammonium calcium magnesium potassium sodium zinc".split())
SALTS = METALS | frozenset("""acetate adipate anhydrous arginine ascorbate aspartate benzathine benzoate besylate besilate bicarbonate
    bisulfate bitartrate borate bromide camsylate carbonate chloride choline citrate decanoate dihydrate dihydrochloride
    diphosphate dipotassium dipropionate disodium edisylate enanthate epolamine estolate ethylsuccinate fumarate furoate gluceptate
    gluconate glutamate hbr hcl hemihydrate hippurate hyclate hydrate hydrobromide hydrochloride iodide isethionate
    lactate lactobionate lysine malate maleate meglumine mesylate mesilate monohydrate mononitrate mucate napsylate nitrate olamine
    oleate orotate oxalate palmitate pamoate pentahydrate phosphate polistirex propionate salicylate sesquihydrate stearate
    succinate sulfate sulphate tannate tartrate tosylate trihydrate trihydrochloride trisodium tromethamine valerate
    xinafoate axetil butyrate caproate cilexetil cypionate etexilate medoxomil mofetil proxetil undecanoate""".split())
# ^ general knowledge, not a full list: a name with another ending is looked for as listed only
OXIDES = frozenset({"oxide", "hydroxide"})  # part of a plain substance's name (zinc oxide, nitrous oxide), not a salt of the word before
# What can be left when a salt is taken off and is still no medicine's name: chemical groups (methyl salicylate, ethyl chloride),
# recognised by their ending, and elements. A search for one of these finds other medicines. In doubt the name stays whole.
GROUP_ENDINGS = ("yl", "ylene", "ic", "ous")
YL_MEDICINES = frozenset({"fentanyl", "carfentanyl"})
NO_NAME_ALONE = METALS | frozenset("""barium bismuth carbon chromium cobalt copper gallium hydrogen indium iron isosorbide lanthanum
    manganese nitrogen rubidium samarium silver strontium sulfur technetium thallium titanium""".split())
NAMES = "names"  # the product names and active ingredients, which openFDA keeps under "openfda"
OTHER = "other"
READING = 2  # what a stored item's attributes hold; one stored by an older reader is not shown, because it knows less
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .'\u2018\u2019-]{0,59}")
_APOSTROPHES = "'\u2018\u2019\u02bc\u00b4\u2032"  # as typed, curly, and the marks that stand in for them
_BARE = str.maketrans("", "", _APOSTROPHES)
# The schema takes what stands between < and > for an HTML tag, so "if below <30 or above >60" would lose its middle. A < before
# a number is a comparison and never opens a tag: it passes the schema as a look-alike and is written back after it.
_LESS = re.compile(r"(?:<|&lt;)(?=\s*[=\d.])")
_LESS_KEPT = "\uff1c"
_DASHES = r"[\s\-\u2010-\u2015\u2212]+"
_TAG = re.compile(r"<[^>]{0,500}>")


def ingredients(params: dict) -> tuple[list[str], list[str]]:
    """(usable ingredient names in lower case, problems in plain words). A name goes into a search query, so only plain letters,
    digits, spaces, hyphens, full stops and apostrophes are taken; repeats count once, also in another spelling of those marks,
    and at most MAX_INGREDIENTS are used."""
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
            problems.append(f"ingredient {str(given)[:60]!r} refused: only plain letters, digits, spaces, hyphens, "
                            "full stops and apostrophes, at most 60")
        elif "".join(_split(name)) in ["".join(_split(n)) for n in names]:
            continue
        elif len(names) >= MAX_INGREDIENTS:
            problems.append(f"ingredient {name!r} ignored: at most {MAX_INGREDIENTS} per source")
        else:
            names.append(name)
    return names, problems


def _name_in(name: str) -> re.Pattern[str]:
    """``name`` as whole words, whatever the case; a space or hyphen in it matches either, and any dash, and where the name has a
    hyphen the two parts may also be joined. Apostrophes and hyphens inside a word don't count (John's, co-trimoxazole for
    cotrimoxazole), nor does a full stop behind a word of up to three letters (St. John); behind a longer one it ends a sentence.
    A digit right behind a word of four letters or more is a footnote mark (betarin1), behind a shorter one it is part of the name
    (vitamin b12)."""
    parts = re.split(r"([ .-]+)", name.lower().translate(_BARE).strip(" .-"))
    inside = rf"[{_APOSTROPHES}\-\u2010\u2011]?"
    pattern = ""
    for i, part in enumerate(parts):
        if i % 2 == 0:
            pattern += "".join((inside if k and c.isalpha() and part[k - 1].isalpha() else "") + c for k, c in enumerate(part))
        elif not part.strip("-"):
            pattern += _DASHES[:-1] + "*"
        else:
            pattern += rf"(?:\.(?:{_DASHES[:-1]}*)|{_DASHES})" if len(parts[i - 1]) <= 3 else _DASHES
    end = "A-Za-z" if re.fullmatch(r"[a-z]{4,}", parts[-1]) else "A-Za-z0-9"
    return re.compile(rf"(?<![A-Za-z0-9]){pattern}(?![{end}])", re.IGNORECASE)


def _split(name: str) -> list[str]:
    """The words of a name, the same for every spelling of its apostrophes, full stops and hyphens."""
    return [w for w in re.split(r"[ .-]+", name.lower().translate(_BARE)) if w]


def _plain(name: str) -> str:
    """The name without the salt or ester around it (betarin for betarin sodium), which is how one label often names another
    medicine. A name of nothing but such words (potassium chloride), or one that would be cut to a word that can't stand as a
    medicine's name (ethyl chloride), stays whole."""
    words = _split(name)
    while len(words) > 1 and words[-1] in SALTS:
        words.pop()
    if len(words) > 1 and words[0] in METALS:
        words = words[1:]
    left = words[-1] if words else ""
    group = left in NO_NAME_ALONE or left.endswith(GROUP_ENDINGS) and left not in YL_MEDICINES
    whole = words == _split(name) or group or all(w in SALTS or w in OXIDES for w in words)
    return name if whole else " ".join(words)


def _salted(name: str) -> bool:
    words = _split(name)
    return len(words) > 1 and (words[-1] in SALTS or words[0] in METALS)


def _dropped(name: str) -> str:
    """The words of ``name`` that its plain form is without."""
    plain = _split(_plain(name))
    return " ".join(w for w in _split(name) if w not in plain)


class _Finder:
    """Looks for one listed name in a text, as listed and without its salt. A longer listed name that holds it (ethinyl estradiol
    for estradiol) is another medicine: what stands inside that one does not count as this name, and is told apart."""

    def __init__(self, name: str, listed: list[str]):
        self.name, self.plain = name, _plain(name)
        longer = sorted((o for o in listed if _plain(o) != self.plain and _name_in(self.plain).search(o)), key=len, reverse=True)
        self.names = [*longer, *dict.fromkeys((name, self.plain))]
        self.pattern = re.compile("|".join(f"(?P<n{i}>{_name_in(n).pattern})" for i, n in enumerate(self.names)), re.IGNORECASE)

    def _which(self, m: re.Match[str]) -> str:
        return self.names[int(str(m.lastgroup)[1:])]

    def rank(self, found: str) -> int:
        """0 for the name as listed, 1 for it without its salt, 2 for a longer name."""
        return 0 if found == self.name else 1 if found == self.plain else 2

    def find(self, text: str) -> str | None:
        """What stands there: the name as listed, else the name without its salt, else the longer listed name it stands in. The text
        is also read with joined letters (the one sign for f and i) taken apart."""
        apart = unicodedata.normalize("NFKC", text)
        return min({self._which(m) for t in {text, apart} for m in self.pattern.finditer(t)}, key=lambda n: (self.rank(n), n), default=None)

    def mark(self, text: str) -> str:
        return self.pattern.sub(lambda m: f">>{m.group()}<<" if self.rank(self._which(m)) < 2 else m.group(), text)


def _query(name: str) -> str:
    """The name as it is asked for: with the plain apostrophe, whichever one was typed."""
    return re.sub(f"[{_APOSTROPHES}]", "'", name)


def _url(endpoint: str, search: str, sort: str = "", limit: int = 1) -> str:
    return f"https://{HOST}/drug/{endpoint}.json?search={quote(search, safe=':')}" + (f"&sort={sort}:desc&limit={limit}" if sort else "")


def _joined(value, sep: str):
    """openFDA gives a text as a list of strings. Anything else goes on as it is, for the schema to refuse."""
    return sep.join(value) if isinstance(value, list) and all(isinstance(v, str) for v in value) else value


def _comparisons(value):
    return _LESS.sub(_LESS_KEPT, value) if isinstance(value, str) else value


def _text(value, sep: str = "\n"):
    """A text of the label as one string; None stays None. Anything else comes back in a list, which the schema refuses: it would
    take a bare number for text."""
    value = _joined(value, sep)
    return value if value is None or isinstance(value, (str, list, dict)) else [value]


def _parts(rec: dict) -> tuple[list[tuple[str, str]], list[str]]:
    """([(section, its text)], [the sections that can't be read]) of everything in the label that can name a medicine. A field name
    comes from the answer, so one Ninshubur doesn't know is only counted."""
    read: list[tuple[str, str]] = []
    unread: list[str] = []
    names = rec.get("openfda")
    fields = [(k if k in KNOWN or k.removesuffix("_table") in KNOWN else OTHER, v) for k, v in rec.items() if k not in NOT_TEXT]
    if isinstance(names, dict):
        fields += [(NAMES, names.get(k)) for k in ("brand_name", "generic_name", "substance_name")]
    elif names is not None:
        unread.append(NAMES)
    for section, value in fields:
        text = _comparisons(_text(value))
        if text is None or text == "" or text == []:
            continue
        if not isinstance(text, str) or sanitize_str(text) is None:
            unread.append(section)
        elif text.strip():
            read.append((section, text))
    return read, sorted(unread)


def _whole(raw: dict, field: str) -> str:
    """The field's text as the schema cleans it, without its length limit."""
    value = raw.get(field)
    return (sanitize_str(value, len(value) + 1) or "") if isinstance(value, str) else ""


def _tag_lost(raw: dict, field: str) -> bool:
    """Whether the schema's cleaning takes something between < and > out of the field; it looks before and after it decodes &lt;."""
    value = raw.get(field)
    return isinstance(value, str) and bool(_TAG.search(value) or _TAG.search(html.unescape(_TAG.sub(" ", value))))


def _sections(parts: list[tuple[str, str]]) -> list[str]:
    """The sections read, each once; those without a known name as often as there are."""
    found = [section for section, _ in parts]
    return sorted(set(found) - {OTHER}) + [OTHER] * found.count(OTHER)


def _mentions(parts: list[tuple[str, str]], names: list[str], listed: list[str]) -> dict[str, dict[str, dict]]:
    """{name: {section: {"as": ..., "raw": ...}}} for the ``names`` that the label has. "as": the name found, as listed or without
    its salt, or the longer listed name it stands in; "raw": found only with what stands between < and > (a name in there, or one that marks cut in two)."""
    out: dict[str, dict[str, dict]] = {}
    views = []
    for section, text in parts:
        whole = strip_invisible(html.unescape(unicodedata.normalize("NFC", text)))
        views.append((section, sanitize_str(text, len(text) + 1) or "", (whole, _TAG.sub("", whole))))
    for name in names:
        finder = _Finder(name, listed)
        for section, kept, raw in views:
            for text, is_raw in ((kept, False), *((w, True) for w in raw)):
                if got := finder.find(text):
                    was = out.setdefault(name, {}).get(section)
                    if was is None or (finder.rank(got), is_raw) < (finder.rank(was["as"]), was["raw"]):
                        out[name][section] = {"as": got, "raw": is_raw}
    return out


def _kept(row: dict, field: str) -> str | None:
    text = row.get(field)
    return text.replace(_LESS_KEPT, "<") if text else None


def _flat(rec: dict) -> dict:
    """The label with its texts as strings, so the schema scans every one of them (it does not scan lists)."""
    names = rec.get("openfda") if isinstance(rec.get("openfda"), dict) else {}
    return {**rec, **{s: _comparisons(_text(rec.get(s))) for s in SECTIONS},
            "brand_names": _text(names.get("brand_name"), ", "), "generic_names": _text(names.get("generic_name"), ", "),
            "active_ingredients": _text(names.get("substance_name"), ", ")}


def _is_own(rec: dict, name: str) -> bool:
    """Whether one of the label's active ingredients is ``name``, not only holds it: openFDA's search for estradiol can give the
    label of ethinyl estradiol."""
    names = rec.get("openfda")
    given = names.get("substance_name") if isinstance(names, dict) else None
    given = [given] if isinstance(given, str) else given if isinstance(given, list) else []
    return any(_split(_plain(g)) == _split(_plain(name)) for g in given if isinstance(g, str))


def _cut(raw: dict, row: dict, fields) -> list[str]:
    """The fields whose text is longer than what the schema kept."""
    return [f for f in fields if row.get(f) and len(_whole(raw, f)) > len(row[f])]


def _total(data: dict, at_least: int) -> int | None:
    """How many openFDA says it found; None when it doesn't say, or says fewer than it gave."""
    try:
        n = data["meta"]["results"]["total"]
    except (KeyError, TypeError):
        return None
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= at_least else None


def _day(raw, at: float) -> tuple[str | None, str]:
    """(the day openFDA gives, or None when there is none to rely on; that day or the reason there is none, in words)."""
    if raw is None:
        return None, "not given"
    text = str(raw)
    day = written_day(text) if re.fullmatch(r"\d{8}", text, re.ASCII) and not isinstance(raw, bool) else None
    if day is None:
        return None, "not known, openFDA gives it in a form Ninshubur can't read"
    if day > time.strftime("%Y-%m-%d", time.gmtime(at)):
        return None, f"not known, openFDA gives {day}, which was still to come when it was read"
    if day < "1900":
        return None, f"not known, openFDA gives {day}, which is too long ago to be right"
    return day, day


def _wrapped(text: str, indent: str = "    ") -> list[str]:
    return textwrap.wrap(text, 110, initial_indent=indent, subsequent_indent=indent, break_long_words=False, break_on_hyphens=False)


def _utc_day(at: float) -> str:
    return time.strftime("%Y-%m-%d UTC", time.gmtime(at))


def _what_happened(answer: dict | None, asked: str = "label") -> str:
    """Why the last request for an ingredient's label (or its recalls) gave nothing to show, as one sentence."""
    if not answer:
        return "It is not known when openFDA was last asked for it."
    code, seen = answer["code"], answer["seen"]
    if answer["ok"]:
        if not seen:
            what = "openFDA answered, but what it gave is not known"
        elif not seen["made"]:
            what = f"openFDA's answer held no {asked} Ninshubur could read"
        else:
            what = f"openFDA gave a label dated {seen['day']}" if seen["day"] else "openFDA gave a label without a usable date"
            what += ", but the detectors flagged its text, so it is not shown" if seen["flagged"] else ", but it is held or was not stored"
    elif code == "http_404":
        what = "openFDA answered 404, which is what it says when it finds no " + asked
        what += " with a drug interactions section or a boxed warning" if asked == "label" else ""
    elif code.startswith("http_"):
        what = f"openFDA answered with the error {code.removeprefix('http_')}"
    elif code.startswith("refused:"):
        what = "Ninshubur did not ask openFDA, because one of its own rules refused the request"
    elif code == "quarantined":
        what = "openFDA's answer could not be read, and the source was quarantined for it"
    elif code == "not_asked":
        what = "Ninshubur did not ask openFDA, because an earlier answer in that run had quarantined the source"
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
    n, name = at["labels_found"], at["ingredient"]
    many = (f"the {n} labels with a drug interactions section or a boxed warning openFDA found for {name}" if n
            else f"the labels with a drug interactions section or a boxed warning openFDA has for {name}, it doesn't say how many")
    which = ("not known to be the newest" if not newest
             else f"the only label with a drug interactions section or a boxed warning openFDA found for {name}" if n == 1
             else f"the newest of {many}" if at["dates_known"] else f"not known to be the newest of {many}, because a label date is not known")
    return f"label date {at['date_words']}, read on {_utc_day(answer['good'] if newest else row['fetched_at'])}: {which}"


def _section(row: dict, field: str) -> tuple[str, str]:
    """(the label's words in ``field``, what a reader has to know about them); without words, the second says why."""
    at = row["attrs"]
    text = (row["text"] if field == "drug_interactions" else at.get(field)) or ""
    if field in at["unread"]:
        return "", "openFDA gave this section in a form Ninshubur can't read; open the link"
    if not text and field in at["tags_left_out"]:
        return "", "all of this section stands between < and >, so none of it is shown; open the link"
    if not text:
        return "", "openFDA gives no text for this section"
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
    other = [] if at["own"] else [f"  THIS CAN BE THE LABEL OF ANOTHER MEDICINE: none of its active ingredients is given as {name}."]
    notes = ["cut at 600 characters"] if "active_ingredients" in at["cut"] else []
    notes += ["a part between < and > was left out"] if "active_ingredients" in at["tags_left_out"] else []
    given = at["active_ingredients"] or ("not known, open the link" if notes or at["ingredients_unread"] else "not given")
    out = [f"{name}: {row['title']}", *old, f"  active ingredients, as openFDA gives them: {given}{f' [{chr(59).join(notes)}]' if notes else ''}", *other,
           f"  {_day_and_count(row, answer)}", f"  link: {row['url']}", f"  openFDA's warning: {at['warning']}"]
    for field in ("boxed_warning", "drug_interactions", "contraindications"):
        text, note = _section(row, field)
        out.append(f"  {SECTIONS[field]}, in the label's own words:" if text else f"  {SECTIONS[field]}: {note}")
        out += _wrapped(text)
        if text and note:
            out.append(f"    [{note}]")
    return out + _read_lines(at)


def _recalls_head(name: str, shown: list[dict], every: list[dict], answer: dict | None, wider: bool = False,
                  above: frozenset[str] = frozenset()) -> list[str]:
    """How many recalls are shown, of how many openFDA found, and which of its last answer are missing here. ``wider``: the answer
    of the search without the salt, whose recalls stand after those of the listed name (``above``: the numbers already printed)."""
    seen = answer["seen"] if answer and answer["ok"] else None
    plain = _plain(name)
    searched = f'{plain}, the listed name without "{_dropped(name)}"' if wider else f"{name}, as listed"
    if not seen or "rows" not in seen:
        why = _what_happened(answer, "recall") + (f" The search was for {searched}." if answer and plain != name else "")
        out = [f"  NOT KNOWN TO BE ALL RECALLS. {why} What follows was read before." if shown else f"  no recall to show. {why}"]
    else:
        day, numbers = _utc_day(answer["good"]), set(seen["numbers"])
        here = {r["attrs"]["recall_number"] for r in shown}
        asked = f'{plain} (asked without "{_dropped(name)}" for {name})' if wider else name
        found = f"{seen['total']} {'recall' if seen['total'] == 1 else 'recalls'} openFDA found for {asked} on {day}"
        if seen["total"] is None:
            found = f"recalls openFDA found for {asked} on {day}, it doesn't say how many"
        if here <= numbers:
            out = [f"  showing {len(here)} of the {found}"]
        else:
            out = [f"  showing {len(here)}, {len(here & numbers)} of them among the {found}; the others were read before or for another name"]
        if printed := len(above & numbers):
            out.append(f"  {printed} of them {'is' if printed == 1 else 'are'} printed above")
        others = {r["attrs"]["recall_number"] for r in every if r["attrs"]["named"] and name not in r["attrs"]["ingredients"]} & numbers
        others -= above
        if others:
            out.append(f"  {len(others)} more in that answer {'is' if len(others) == 1 else 'are'} not shown here: the product text has "
                       f"another listed name, but not {name} by itself")
        if missing := seen["rows"] - len((here | above) & numbers) - len(others):
            out.append(f"  {missing} of the {seen['rows']} in that answer {'is' if missing == 1 else 'are'} not shown: flagged by the "
                       "detectors, held, or in a form Ninshubur can't read")
    if plain == name and _salted(name):
        out.append(f"  recalls under other names than {name} were not searched")
    return out


def _recall_lines(row: dict) -> list[str]:
    at = row["attrs"]
    names = {"product_description": "product", "reason_for_recall": "reason"}
    notes = [*(f"{names[f]} cut at 1,000 characters" for f in at["cut"]),
             *(f"{names[f]}: a part between < and > was left out" for f in at["tags_left_out"])]
    unread = "given in a form Ninshubur can't read; open the link"
    reason = row["text"] or ("all of it stands between < and >" if "reason_for_recall" in at["tags_left_out"]
                             else unread if "reason_for_recall" in at["unread"] else "not given")
    grade = at["classification"] or ("class not known to Ninshubur" if "classification" in at["unread"] else "class not given")
    product = at["product"] or "all of it stands between < and >"
    return [f"  recall {at['recall_number']}, {grade}, date {at['date_words']}", *_wrapped(f"product: {product}"),
            *_wrapped(f"reason: {reason}"), *([f"    [{'; '.join(notes)}; see the link]"] if notes else []),
            f"    link: {row['url']}", f"    openFDA's warning: {at['warning']}"]


def _named_by(row: dict, finder: _Finder) -> list[str]:
    """Which of a salted medicine's two names the recall's product text has; nothing to say for a name without a salt."""
    name, plain = finder.name, finder.plain
    if plain == name:
        return []
    got = finder.find(row["attrs"]["product"])
    if got == name:
        return [f"    the product text names {name}"]
    if got == plain:
        return [f'    the product text names {plain}, the listed name without "{_dropped(name)}": it can be another form of the medicine or another medicine']
    return [f"    the product text, as shown here, has neither {name} nor {plain} by itself"]


def _column(name: str, row: dict, other: _Finder, answer: dict | None) -> list[str]:
    text, note = _section(row, "drug_interactions")
    parts = [f"{name}: drug interactions", _day_and_count(row, answer), row["url"], "", other.mark(text), f"[{note}]" if note else ""]
    return [line for i, part in enumerate(parts) for line in (textwrap.wrap(part, 54) or ([""] if i == 3 else []))]


def _words(section: str) -> str:
    return {NAMES: "product names and active ingredients", OTHER: "section without a name Ninshubur knows"}.get(section, section.replace("_", " "))


def _listed(sections: list[str]) -> str:
    """The sections by name, those without a known one last and counted."""
    known, others = sorted({_words(s) for s in sections if s != OTHER}), sections.count(OTHER)
    return ", ".join(known + ([f"{others} sections without a name Ninshubur knows" if others > 1 else _words(OTHER)] if others else []))


def _all(n: int) -> str:
    return "the only section" if n == 1 else f"all {n} sections"


def _read_lines(at: dict) -> list[str]:
    """Which sections of the label the other listed names were looked for in, and which could not be read."""
    out = []
    if at["looked_for"]:
        sections = [s for s in at["sections"] if s != NAMES]
        bad = sum(s != NAMES for s in at["unread"])
        some = f"{len(sections)} of the {len(sections) + bad} sections" if bad else _all(len(sections))
        where = [f"in {some} openFDA gives: {_listed(sections)}"] if sections else []
        where += ["in its product names and active ingredients"] if NAMES in at["sections"] else []
        short = ", ".join(f"{o} also as {_plain(o)}" for o in at["looked_for"] if _plain(o) != o)
        out.append("  looked for the other names " + (f"({short}) " if short else "")
                   + ("; also ".join(where) or "nowhere: openFDA gives no text for this label that Ninshubur can read"))
    if at["unread"]:
        out.append(f"  could not be read: {_listed(at['unread'])}")
    return out


def _named_in(where: dict[str, dict]) -> str:
    raw = " (in the raw text only, with the parts between < and >)"
    return " and ".join(_words(s) + (raw if how["raw"] else "") for s, how in where.items())


def _unchecked(name: str, other: str, row: dict, answer: dict | None) -> list[str]:
    """Why finding nothing in ``name``'s label does not show that ``other`` isn't mentioned there; empty when it does."""
    at = row["attrs"]
    why = []
    if other not in at["looked_for"]:
        why.append(f"it was read before {other} was listed; run again with --force")
    if not _is_newest(row, answer) or not (at["dates_known"] or at["labels_found"] == 1):
        why.append("it is not known to be the newest")
    if not at["own"]:
        why.append("it can be the label of another medicine")
    if at["unread"]:
        why.append(f"a section of it could not be read ({_listed(at['unread'])})")
    if not any(s != NAMES for s in at["sections"]) and not at["unread"]:
        why.append("openFDA gives no section with text for it")
    return why


def _count(row: dict) -> int:
    return sum(s != NAMES for s in row["attrs"]["sections"])


def _one_way(n: str, o: str, row: dict, answer: dict | None) -> tuple[list[str], str | None]:
    """(what ``n``'s label says of ``o``, or why that is not known; the sentence that ``o`` isn't mentioned, when that is known)."""
    where = row["attrs"]["mentions"].get(o) or {}
    by: dict[str, dict[str, dict]] = {}
    for section, how in where.items():
        by.setdefault(how["as"], {})[section] = how
    out = [f"the {n} label names {o} in its {_named_in(by[o])}"] if o in by else []
    if (plain := _plain(o)) != o and plain in by:
        out.append(f'the {n} label names {plain}, the listed name without "{_dropped(o)}", in its {_named_in(by[plain])}')
    named = {**by.get(o, {}), **by.get(plain, {})}
    if not named:
        out += [f"the {n} label has {plain} inside the longer name {longer}, in its {_named_in(by[longer])}" for longer in sorted(by)]
    if elsewhere := [s for s in named or where if s not in SECTIONS and s != NAMES]:
        out.append(f"not printed by Ninshubur, read it at the link of the {n} label: {_listed(elsewhere)}")
    if named:
        return out + ([] if row["attrs"]["own"] else [f"the {n} label can be the label of another medicine"]), None
    if why := _unchecked(n, o, row, answer):
        return [*out, f"the {n} label was not checked for {o}{' by itself' if where else ''}: {'; '.join(why)}"], None
    return out, f"{o}{' by itself' if where else ''} is not mentioned in the {n} label (looked for in {_all(_count(row))} openFDA gives)"


def _pair_lines(a: str, b: str, labels: dict[str, dict], answers: dict[str, dict], listed: list[str]) -> list[str]:
    """What the two labels say of each other, by name only, looked for both ways: one label can name a medicine whose own label
    says nothing back, and then the silent one is named too. It never says that two medicines go together: finding no name is
    reported as finding no name, and only for the newest label, read whole. Anything less is "not checked"."""
    if _plain(a) == _plain(b):
        return [f"{a} and {b}: not checked, the two names differ only in words for a salt or form"]
    out: list[str] = []
    silent: list[str] = []
    for n, o in ((a, b), (b, a)):
        if n not in labels:
            out.append(f"not checked for {o} in the {n} label, there is no label to show")
            continue
        said, not_mentioned = _one_way(n, o, labels[n], answers.get(n))
        out += said
        silent += [not_mentioned] if not_mentioned else []
    if len(silent) == 2 and not out:
        out = ["not mentioned in these labels"]
        more = [f"  Read for this: {_all(_count(labels[a]))} openFDA gives of the {a} label and {_all(_count(labels[b]))} it gives of the "
                f"{b} label, as named under each label.",
                "  This says only that neither name was found. A label can use another name, or name a group of medicines instead of each one."]
    else:
        out, more = out + silent, []
    out = [f"{a} and {b}: {line}" for line in out] + more
    if a in labels and b in labels:
        columns = (_column(n, labels[n], _Finder(o, listed), answers.get(n)) for n, o in ((a, b), (b, a)))
        both = [f"  {x:<54} | {y}".rstrip() for x, y in zip_longest(*columns, fillvalue="")]
        out += both
        if any(">>" in line for line in both):
            out.append("  The marks >> << were added by Ninshubur; the words are the label's. A longer name around a mark can be another medicine.")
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
        names = ingredients(src.params)[0]
        for n in names:
            # Only labels with that section or a boxed warning: the newest of all is often a shop product's, which has neither. The warning
            # is asked for too, so that a medicine whose labels have no interactions section still shows it.
            search = f'openfda.substance_name:"{_query(n)}" AND (_exists_:drug_interactions OR _exists_:boxed_warning)'
            out.append(FetchPlan(url=_url("label", search, "effective_time"),
                                 key=f"openfda:label:{n}", purpose=f"newest US label with {n} and a drug interactions section",
                                 max_bytes=MAX_BYTES))
            plain = _plain(n)
            for key, asked in ((f"openfda:recall:{n}", n), (f"openfda:recallplain:{n}", plain)):
                if key.startswith("openfda:recall:") or plain != n and plain not in names:
                    out.append(FetchPlan(url=_url("enforcement", f'product_description:"{_query(asked)}"', "report_date", RECALLS), key=key,
                                         purpose=f"US recalls of products with {asked}", max_bytes=MAX_BYTES, schema="fda_recall.v1"))
        return out

    def update_state(self, state: dict, plan: FetchPlan, *, ok: bool, codes: tuple[str, ...], now: float) -> None:
        """Keep how the last request for each address went, so that a stored label is called the newest only when it is: a newer
        one can fail to load or be dropped while the old one stays stored."""
        answers = state.setdefault("answers", {})
        was, seen = answers.get(plan.key) or {}, self._seen.pop(plan.key, None)
        answers[plan.key] = {"tried": now, "ok": ok, "code": "" if ok else (codes or ("",))[0], "good": now if ok else was.get("good"),
                             "seen": (seen if ok else None) or was.get("seen")}  # without a new answer the last one still holds

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        _, what, name = fetched.plan.key.split(":", 2)
        res, facts, at = ParseResult(projection=Projection()), {}, fetched.fetched_at or now
        try:
            data = fetched.json()
        except (ValueError, UnicodeDecodeError) as e:
            res.projection.findings.append(Finding("high", "not_json", str(e)[:80]))
        else:
            res, facts = self._recalls(src, name, data, now, at) if what.startswith("recall") else (self._labels(src, name, data, now, at), {})
        first = res.items[0] if res.items else None
        self._seen[fetched.plan.key] = {"at": at, "made": len(res.items), "flagged": bool(first and first.taint_severity),
                                        "day": first.attrs.get("label_date") if first else None, **facts}
        return res

    def _labels(self, src: SourceConfig, name: str, data, now: float, at: float) -> ParseResult:
        """One item for the ingredient: its newest label that has an interactions section or a boxed warning, with how many such labels openFDA has."""
        rec: dict = {}
        raw: dict = {}
        labels: list[dict] = []
        found = data.get("results") if isinstance(data, dict) else None
        if isinstance(found, list) and (labels := [r for r in found if isinstance(r, dict)]):
            rec = max(labels, key=lambda r: _day(r.get("effective_time"), at)[0] or "")
            raw = _flat(rec)
            data = {**data, "results": [raw]}
        proj = project(data, get_schema("fda_label.v1"), now, allowlisted_hosts=(HOST,))
        res = ParseResult(projection=proj)
        parts, unread = _parts(rec)
        for row in proj.rows if rec else []:
            day, words = _day(rec.get("effective_time"), at)
            listed = ingredients(src.params)[0]
            others = [n for n in listed if n != name]
            item = Item(
                uid=item_uid(src.name, f"label:{name}"), source=src.name, kind="drug_label",
                title=f"{row.get('brand_names') or row.get('generic_names') or name}: US drug label, {day or 'date not known'}",
                url=f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={row['set_id']}", text=_kept(row, "drug_interactions") or "",
                published_at=parse_when(day),
                attrs={"ingredient": name, "set_id": row["set_id"], "label_date": day, "date_words": words,
                       "dates_known": all(_day(r.get("effective_time"), at)[0] for r in labels), "labels_found": _total(data, len(labels)),
                       "ingredients_unread": bool(raw.get("active_ingredients")) and not row.get("active_ingredients"),
                       **{k: row.get(k) for k in ("brand_names", "generic_names", "active_ingredients")},
                       **{k: _kept(row, k) for k in ("contraindications", "boxed_warning")},
                       "cut": _cut(raw, row, (*SECTIONS, "active_ingredients")), "unread": unread, "sections": _sections(parts),
                       "tags_left_out": [s for s in (*SECTIONS, "active_ingredients") if s in row and _tag_lost(raw, s)],
                       "looked_for": others, "mentions": _mentions(parts, others, listed), "own": _is_own(rec, name),
                       "reading": READING, "warning": WARNING},
                legal_basis=src.legal_basis,
            )
            res.items.append(apply_taint(item, row))
        return res

    def _recalls(self, src: SourceConfig, name: str, data, now: float, at: float) -> tuple[ParseResult, dict]:
        """One item per recall, and what the answer held: {"rows", "numbers" of the recalls that can be shown, "total"}. A product
        with two of the listed ingredients comes in both answers and is the same item."""
        raws: dict[str, dict] = {}
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            texts = ("product_description", "reason_for_recall")
            rows = [{**r, **{t: _comparisons(_text(r.get(t))) for t in texts}} if isinstance(r, dict) else r for r in data["results"]]
            data = {**data, "results": rows}
            raws = {r["recall_number"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("recall_number"), str)}
        proj = project(data, get_schema("fda_recall.v1"), now, allowlisted_hosts=(HOST,))
        res = ParseResult(projection=proj)
        for row in proj.rows:
            number = row["recall_number"]
            raw = raws.get(number, {})
            day, words = _day(raw.get("report_date"), at)
            product, reason = _kept(row, "product_description") or "", _kept(row, "reason_for_recall") or ""
            listed = ingredients(src.params)[0]
            of = [n for n in listed if _Finder(n, listed).find(_whole(raw, "product_description")) in (n, _plain(n))]
            item = Item(
                uid=item_uid(src.name, f"recall:{number}"), source=src.name, kind="drug_recall",
                title=f"{row.get('classification') or 'US'} recall, {day or 'date not known'}: {product[:120]}",
                url=_url("enforcement", f'recall_number:"{number}"'), text=reason, published_at=parse_when(day),
                attrs={"ingredients": of or [name], "named": bool(of), "recall_number": number, "report_date": day, "date_words": words,
                       "classification": row.get("classification"),
                       "unread": [f for f in ("classification", "reason_for_recall") if raw.get(f) is not None and f not in row],
                       "product": product, "cut": _cut(raw, row, ("product_description", "reason_for_recall")),
                       "tags_left_out": [f for f in ("product_description", "reason_for_recall") if f in row and _tag_lost(raw, f)],
                       "reading": READING, "warning": WARNING},
                legal_basis=src.legal_basis,
            )
            res.items.append(apply_taint(item, row))
        given = data.get("results") if isinstance(data, dict) else None
        if not isinstance(given, list):
            return res, {}
        numbers = [r["recall_number"] for r in given if isinstance(r, dict) and isinstance(r.get("recall_number"), str)]
        facts = {"rows": len(given) - len(numbers) + len(set(numbers)), "total": _total(data, len(given)),  # one given twice is one recall
                 "numbers": sorted({i.attrs["recall_number"] for i in res.items if i.taint_severity is None})}
        if facts["total"] is None or facts["total"] > len(facts["numbers"]):
            res.notes.append(f"{name}: {len(facts['numbers'])} of {facts['total'] or 'an unknown number of'} recalls are kept")
        return res, facts

    def listing(self, src: SourceConfig, rows: list[dict], state: dict) -> list[str]:
        """What `ninshubur run` prints of this source's stored items: each label, its recalls, then every two of the labels
        side by side. ``state`` is the source's, where ``update_state`` keeps how the last requests went."""
        names = ingredients(src.params)[0]
        kept = state.get("answers") or {}
        answers = {n: kept.get(f"openfda:label:{n}") for n in names}
        every = {r["attrs"]["ingredient"]: r for r in rows if r["kind"] == "drug_label"}
        labels = {n: r for n, r in every.items() if r["attrs"].get("reading") == READING}
        recalls = [r for r in rows if r["kind"] == "drug_recall" and r["attrs"].get("reading") == READING]
        out: list[str] = []
        for n in names:
            none = (f"{n}: no label to show. " + ("The stored one was read by another version of Ninshubur, which kept other facts; run again "
                                                  "with --force." if n in every else _what_happened(answers[n])))
            out += ["", *(_label_lines(n, labels[n], answers[n]) if n in labels else [none])]
            plain = _plain(n)
            answer = kept.get(f"openfda:recall:{n}")
            wider = None if plain == n else kept.get(f"openfda:recall:{plain}" if plain in names else f"openfda:recallplain:{n}")
            last, more = (set(((a or {}).get("seen") or {}).get("numbers") or ()) for a in (answer, wider))
            # one whose product text has none of the listed names belongs to every name openFDA found it for
            mine = [r for r in recalls if n in r["attrs"]["ingredients"]
                    or (not r["attrs"]["named"] and r["attrs"]["recall_number"] in last | more)]
            mine.sort(key=lambda r: (r["attrs"]["recall_number"] in last | more, r["published_at"] or 0), reverse=True)
            finder = _Finder(n, names)
            # the listed name's own recalls first, each search up to its own limit, so the shorter name's never push them out
            own = [r for r in mine if r["attrs"]["recall_number"] in last or r["attrs"]["recall_number"] not in more
                   or finder.find(r["attrs"]["product"]) == n]
            groups = [(own, answer, False)] + ([([r for r in mine if r not in own], wider, True)] if plain != n else [])
            printed: set[str] = set()
            for group, said, is_wider in groups:
                shown = sorted(group[:RECALLS], key=lambda r: r["published_at"] or 0, reverse=True)
                out += _recalls_head(n, shown, recalls, said, is_wider, frozenset(printed))
                for r in shown:
                    head, *rest = _recall_lines(r)
                    out += [head, *_named_by(r, finder), *rest]
                    printed.add(r["attrs"]["recall_number"])
        short: list[str] = []
        for a, b in combinations(names, 2):
            pair = _pair_lines(a, b, labels, answers, names)
            out += ["", *pair]
            short += [f"  {line}" for line in pair if line.startswith(f"{a} and {b}: ")]
        if short:
            out += ["", "Every pair in short:", *short,
                    "  Not mentioned says only that the name was not found. A label can name a group of medicines instead of each one."]
        return out
