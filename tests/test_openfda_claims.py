# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What `ninshubur run` says about a US drug label is never more certain than what was read. Every medicine, label and recall here
is invented, and no test asks openFDA."""
from __future__ import annotations

import json
from urllib.parse import unquote

import httpx
import pytest

import ninshubur.__main__ as cli
from ninshubur.__main__ import main
from ninshubur.adapters.base import Fetched, get_adapter, listing
from ninshubur.adapters.openfda import ingredients
from ninshubur.config import SourceConfig
from tests.conftest import NOW, make_transport, public_resolver, trust, write_config, write_profiles

A, B = "alphadol", "betarin"
DAY = 86400


def _label(name: str, i: int = 1, **over) -> dict:
    rec = {"set_id": f"{i}3333333-3333-4333-8333-333333333333", "effective_time": "20260101",
           "openfda": {"substance_name": [name.upper()]}, "drug_interactions": ["Invented text."], **over}
    return {k: v for k, v in rec.items() if v is not None}


def _body(*records, total=None) -> dict:
    return {"meta": {"results": {"total": len(records) if total is None else total}}, "results": list(records)}


class Shelf:
    """One source's stored items and state, filled the way a run fills them, without a database."""

    def __init__(self, *names: str):
        self.adapter, self.state, self.items = get_adapter("openfda"), {}, {}
        self.src = SourceConfig(name="fda", adapter="openfda", params={"ingredients": list(names)}, trust=trust(0, "fda_label.v1"))

    def read(self, what: str, name: str, body, at: float = NOW) -> Shelf:
        plan = next(p for p in self.adapter.plan(self.src, self.state, at) if p.key == f"openfda:{what}:{name}")
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        got = Fetched(plan=plan, status=200, body=raw, headers={"content-type": "application/json"}, changed=True, fetched_at=at)
        for i in self.adapter.parse(self.src, got, at).items:
            if i.taint_severity is None:
                self.items[i.uid] = {"kind": i.kind, "title": i.title, "url": i.url, "text": i.text, "published_at": i.published_at,
                                     "fetched_at": at, "attrs": json.loads(json.dumps(i.attrs))}
        if hook := getattr(self.adapter, "update_state", None):
            hook(self.state, plan, ok=True, codes=(), now=at)
        return self

    def label(self, name: str, i: int = 1, **over) -> Shelf:
        return self.read("label", name, _body(_label(name, i, **over)))

    def out(self) -> str:
        return "\n".join(listing(self.adapter, self.src, list(self.items.values()), json.loads(json.dumps(self.state))))


# -- finding 1: an old label is never called the newest ----------------------------------------------------------------
def _runs(home, monkeypatch, capsys, *answers, names=(A, B), recalls=None) -> list[str]:
    """What each `ninshubur run --force` prints, three days apart; an answer is openFDA's for A's label, B's stays the same."""
    write_config(home, {"fda": {"adapter": "openfda", "params": {"ingredients": list(names)}, "trust": trust(0, "fda_label.v1")}})
    write_profiles(home)
    clock, real, out = [NOW], cli.App, []
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: clock[0])
    monkeypatch.setattr("ninshubur.fetch.resolve_host", public_resolver)

    async def wait(seconds: float) -> None:
        clock[0] += seconds                     # the pace per site is kept, on the test's clock
    for answer in answers:
        def label(req, answer=answer):
            got = answer if A in str(req.url) else {"body": json.dumps(_body(_label(B, 2)))}
            if answer.get("stop") and B in str(req.url):
                (home / "STOP").write_text("{}")  # `ninshubur stop` while the run is going
            raw = got["body"] if isinstance(got["body"], bytes) else got["body"].encode()
            return httpx.Response(got.get("status", 200), content=raw, headers={"content-type": got.get("type", "application/json"),
                                                                              **got.get("headers", {})})
        transport = make_transport({("api.fda.gov", "/robots.txt"): answer.get("robots", {"status": 404}),
                                    ("api.fda.gov", "/drug/label.json"): label,
                                    ("api.fda.gov", "/drug/enforcement.json"): recalls or {"status": 404, "body": "{}"}})

        def app(transport=transport, **kw):
            made = real(transport=transport, **kw)
            made.fetcher.gate.sleep = wait
            return made
        monkeypatch.setattr(cli, "App", app)
        assert main(["run", "--force"]) == 0
        out.append(capsys.readouterr().out)
        clock[0] += 3 * DAY
    return out


OLD = {"body": json.dumps(_body(_label(A, effective_time="20250101"), total=2))}
NEWER = {"body": json.dumps(_body(_label(A, effective_time="20260520", drug_interactions=["Never combine with betarin (TNFα)."]), total=2))}


@pytest.mark.parametrize("second, why", [
    (NEWER, "openFDA gave a label dated 2026-05-20, but the detectors flagged its text, so it is not shown"),
    ({"status": 500, "body": "x"}, "openFDA answered with the error 500"),
    ({"status": 404, "body": "{}"}, "openFDA answered 404, which is what it says when it finds no label with a drug interactions section or a boxed warning"),
    ({"body": '{"results": [{"set_id": "zz"}]}'}, "openFDA's answer held no label Ninshubur could read"),
    ({"body": "<html>"}, "openFDA's answer held no label Ninshubur could read"),
], ids=["flagged", "500", "404", "no-id", "not-json"])
def test_an_old_label_is_never_called_the_newest_and_says_why_and_when_it_was_read(home, monkeypatch, capsys, second, why):
    first, then = _runs(home, monkeypatch, capsys, OLD, second)
    day0, day3 = "2026-10-12", "2026-10-15"
    assert "label date 2025-01-01" in then and "the newest of the 2" not in then
    assert "not mentioned in these labels" not in then
    assert f"  NOT KNOWN TO BE THE NEWEST LABEL. On {day3} UTC {why}. What follows was read on {day0} UTC." in then
    assert f"{A} and {B}: the {A} label was not checked for {B}: it is not known to be the newest" in then
    assert f"label date 2025-01-01, read on {day0} UTC: the newest of the 2 labels" in first
    assert f"{A} and {B}: not mentioned in these labels" in first

QUARANTINES = {
    "over-size": {"body": json.dumps(_body(_label(A, effective_time="20260520", drug_interactions=["x" * 4_100_000]), total=2))},
    "html-type": {"body": "<html>Invented error page</html>", "type": "text/html"},
    "off-host": {"body": "", "status": 302, "headers": {"location": "https://elsewhere.invalid/x"}},
    "bad-utf8": {"body": b"\xff\xfe\xfa invented"},
}


@pytest.mark.parametrize("second", QUARANTINES.values(), ids=QUARANTINES.keys())
def test_an_answer_that_quarantines_the_source_leaves_nothing_certain(home, monkeypatch, capsys, second):
    """The crawl ends there: neither the failed address nor those not asked any more may be read as answered."""
    first, then = _runs(home, monkeypatch, capsys, OLD, second)
    assert "health quarantined" in then
    assert "not mentioned in these labels" in first and "not mentioned in these labels" not in then
    assert "the newest of the" not in then and "the only label" not in then
    assert then.count("NOT KNOWN TO BE THE NEWEST LABEL.") == 2
    assert "openFDA's answer could not be read, and the source was quarantined for it" in then
    assert "Ninshubur did not ask openFDA, because an earlier answer in that run had quarantined the source" in then
    assert f"the {A} label was not checked for {B}: it is not known to be the newest" in then
    assert f"the {B} label was not checked for {A}: it is not known to be the newest" in then
    assert "finds no recall" not in then and "showing 0 of" not in then


def test_a_run_stopped_in_the_middle_keeps_what_it_had_heard(home, monkeypatch, capsys):
    first, then = _runs(home, monkeypatch, capsys, OLD, {"status": 500, "body": "x", "stop": True})
    assert "the newest of the 2 labels" in first
    assert "the newest of the 2" not in then and "not mentioned in these labels" not in then
    assert "openFDA answered with the error 500" in then


def test_a_run_that_robots_refuses_does_not_call_an_old_label_the_newest(home, monkeypatch, capsys):
    refused = {**OLD, "robots": {"body": "User-agent: *\nDisallow: /\n", "headers": {"content-type": "text/plain"}}}
    first, then = _runs(home, monkeypatch, capsys, OLD, refused)
    assert "the newest of the 2 labels" in first
    assert "the newest of the 2" not in then and "not mentioned in these labels" not in then
    assert "one of its own rules refused the request" in then


# -- a medicine listed with its salt: its recalls ----------------------------------------------------------------------
def _searched(shelf: Shelf, name: str, what: str = "recall") -> str:
    return unquote(next(p for p in shelf.adapter.plan(shelf.src, {}, NOW) if p.key == f"openfda:{what}:{name}").url)


def test_a_salted_name_is_asked_for_as_listed_and_once_more_without_the_salt():
    salted = f"{B} sodium"
    shelf = Shelf(salted, A)
    assert f'product_description:"{salted}"&' in _searched(shelf, salted)
    assert f'product_description:"{B}"&' in _searched(shelf, salted, "recallplain")
    assert sum(":recall" in p.key for p in shelf.adapter.plan(shelf.src, {}, NOW)) == 3


def test_the_name_without_the_salt_is_not_asked_for_twice_when_it_is_listed_too():
    shelf = Shelf(B, f"{B} sodium")
    assert sum(":recall" in p.key for p in shelf.adapter.plan(shelf.src, {}, NOW)) == 2
    out = shelf.label(f"{B} sodium").read("recall", B, _body(_recall(B))).out()
    assert f'openFDA found for {B} (asked without "sodium" for {B} sodium)' in out


@pytest.mark.parametrize("name", ["ethyl chloride", "methyl salicylate", "methylene chloride", "benzoyl chloride",
                                  "ferric citrate", "hydrogen bromide", "potassium chloride"])
def test_a_name_is_not_cut_down_to_a_word_that_is_no_medicine(name):
    shelf = Shelf(name)
    assert sum(":recall" in p.key for p in shelf.adapter.plan(shelf.src, {}, NOW)) == 1
    assert f'product_description:"{name}"&' in _searched(shelf, name)
    out = shelf.label(name).read("recall", name, _body(_recall(name))).out()
    assert f"  recalls under other names than {name} were not searched" in out


@pytest.mark.parametrize("name", ["fentanyl citrate", "lithium carbonate", "betarin sodium", "sodium betarin"])
def test_a_name_that_leaves_a_medicine_is_searched_shorter_too(name):
    assert sum(":recall" in p.key for p in Shelf(name).adapter.plan(Shelf(name).src, {}, NOW)) == 2


def test_a_recall_of_another_medicine_is_not_read_as_a_form_of_a_name_that_is_not_cut():
    out = Shelf("ethyl chloride").label("ethyl chloride").out()
    assert "(asked without" not in out and 'without "chloride"' not in out


def test_the_listed_names_own_recalls_come_first_and_are_never_pushed_out():
    salted = f"{B} sodium"
    own = [_recall(B, i, product_description="Betarin Sodium tablets, invented", report_date="20200101") for i in range(1, 4)]
    broad = [_recall(B, i, report_date="20260101") for i in range(100, 120)]
    out = (Shelf(salted).label(salted).read("recall", salted, _body(*own))
           .read("recallplain", salted, _body(*broad, total=200)).out())
    assert f"showing 3 of the 3 recalls openFDA found for {salted} on " in out
    assert f'showing 20 of the 200 recalls openFDA found for {B} (asked without "sodium" for {salted}) on ' in out
    assert out.count("recall D-000") == 23
    assert out.index("recall D-0001-2026") < out.index(f"openFDA found for {B} (asked without") < out.index("recall D-000100-2026")


def test_a_recall_both_searches_find_is_printed_once():
    salted = f"{B} sodium"
    one = _recall(B, 1, product_description="Betarin Sodium tablets, invented")
    out = Shelf(salted).label(salted).read("recall", salted, _body(one)).read("recallplain", salted, _body(one, _recall(B, 2))).out()
    assert out.count("recall D-0001-2026") == 1 and out.count("recall D-0002-2026") == 1
    assert "showing 1 of the 2 recalls openFDA found for betarin (asked" in out and "1 of them is printed above" in out
    assert "not shown" not in out
    assert f'the product text names {B}, the listed name without "sodium": it can be another form of the medicine or another' in out


def test_each_search_says_itself_when_it_finds_no_recall_or_was_not_answered():
    salted = f"{B} sodium"
    shelf = Shelf(salted).label(salted)
    for p in shelf.adapter.plan(shelf.src, {}, NOW):
        if ":recall" in p.key:
            shelf.adapter.update_state(shelf.state, p, ok=False, codes=("http_404",), now=NOW)
    out = shelf.out()
    assert f"finds no recall. The search was for {salted}, as listed." in out
    assert f'finds no recall. The search was for {B}, the listed name without "sodium".' in out
    shelf.read("recall", salted, _body(_recall(B, 1, product_description="Betarin Sodium tablets, invented")))
    out = shelf.out()
    assert f"showing 1 of the 1 recall openFDA found for {salted}" in out
    assert f'finds no recall. The search was for {B}, the listed name without "sodium".' in out


# -- names with a full stop, an apostrophe or a hyphen -----------------------------------------------------------------
WORT = ["st. john's wort", "st. john\u2019s wort", "st johns wort", "St John's wort", "st.john's wort", "St. Johns-wort"]


@pytest.mark.parametrize("listed", WORT)
@pytest.mark.parametrize("written", WORT)
def test_every_spelling_of_a_name_with_a_stop_and_an_apostrophe_is_listed_and_found(listed, written):
    name = listed.lower()
    assert ingredients({"ingredients": [listed]}) == ([name], [])
    out = Shelf(A, name).label(A, drug_interactions=[f"Do not use with {written}."]).label(name, 2).out()
    assert f"the {A} label names {name} in its drug interactions" in out
    assert "not mentioned in these labels" not in out


@pytest.mark.parametrize("listed, written", [("co-trimoxazole", "cotrimoxazole"), ("co-trimoxazole", "Co trimoxazole")])
def test_a_hyphenated_name_is_found_joined_or_apart(listed, written):
    out = Shelf(A, listed).label(A, drug_interactions=[f"Do not use with {written}."]).label(listed, 2).out()
    assert f"the {A} label names {listed} in its drug interactions" in out


def test_a_label_of_a_name_with_an_apostrophe_is_that_medicines_own_however_it_is_spelled():
    out = Shelf("st johns wort").label("st johns wort", openfda={"substance_name": ["ST. JOHN'S WORT"]}).out()
    assert "CAN BE THE LABEL OF ANOTHER MEDICINE" not in out


def test_two_spellings_of_one_name_count_once():
    assert ingredients({"ingredients": WORT})[0] == [WORT[0]]


def test_a_full_stop_that_ends_a_sentence_does_not_join_two_words_into_a_name():
    out = Shelf(A, "betarin gammarol").label(A, drug_interactions=["Avoid betarin. Gammarol is fine."]).out()
    assert "names betarin gammarol" not in out


# -- finding 3: what stands between < and > ----------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["Do not combine with &lt;strong inhibitors such as betarin&gt; at any dose.",
                                  "Do not combine with <betarin> at any dose.", "Do not combine with &#60;betarin&#62; at any dose."])
@pytest.mark.parametrize("section", ["drug_interactions", "contraindications", "boxed_warning"])
def test_a_name_between_angle_brackets_is_found_and_the_part_left_out_is_named(section, text):
    out = Shelf(A, B).label(A, **{section: [text]}).label(B, 2).out()
    words = section.replace("_", " ")
    assert "Do not combine with at any dose." in out
    assert "[a part between < and > was left out; the whole section is at the link]" in out
    assert f"{A} and {B}: the {A} label names {B} in its {words} (in the raw text only, with the parts between < and >)" in out
    assert "not mentioned in these labels" not in out


def test_a_name_that_formatting_marks_cut_in_two_is_found():
    out = Shelf(A, B).label(A, drug_interactions=["Avoid <b>Bet</b>arin."]).label(B, 2).out()
    assert f"the {A} label names {B} in its drug interactions (in the raw text only, with the parts between < and >)" in out


def test_a_name_that_also_stands_in_the_plain_text_is_simply_named():
    out = Shelf(A, B).label(A, drug_interactions=["Avoid betarin <see betarin>."]).label(B, 2).out()
    assert f"the {A} label names {B} in its drug interactions\n" in out and ">>betarin<<" in out


def test_a_section_that_is_all_between_angle_brackets_is_not_called_absent():
    out = Shelf(A, B).label(A, contraindications=["<betarin>"]).label(B, 2).out()
    assert "contraindications: all of this section stands between < and >, so none of it is shown; open the link" in out


def _recall(name: str, i: int = 1, **over) -> dict:
    rec = {"recall_number": f"D-000{i}-2026", "report_date": f"2026090{i}", "classification": "Class II",
           "product_description": f"{name} tablets, invented", "reason_for_recall": "Invented reason.", **over}
    return {k: v for k, v in rec.items() if v is not None}


def test_a_part_of_a_recall_between_angle_brackets_is_named_as_left_out():
    shelf = Shelf(A).label(A).read("recall", A, _body(_recall(A, reason_for_recall="Contains &lt;undeclared betarin&gt; residue.")))
    assert "    [reason: a part between < and > was left out; see the link]" in shelf.out()
    shelf.read("recall", A, _body(_recall(A, reason_for_recall="<undeclared betarin>", product_description="<Alphadol> tablets")))
    assert "    [product: a part between < and > was left out; reason: a part between < and > was left out; see the link]" in shelf.out()
    assert "reason: all of it stands between < and >" in shelf.out() and "reason: not given" not in shelf.out()


# -- finding 2: every section is read, and the ones read are named --------------------------------------------------------
SHOP = {"drug_interactions": None, "active_ingredient": ["Alphadol 20 mg"], "purpose": ["Invented purpose"],
        "warnings": ["Invented allergy alert."], "do_not_use": ["if you ever had a rash"], "stop_use": ["if the rash stays"]}


@pytest.mark.parametrize("section, words", [
    ("warnings", "warnings"), ("ask_doctor_or_pharmacist", "ask doctor or pharmacist"), ("warnings_and_cautions", "warnings and cautions"),
    ("clinical_pharmacology", "clinical pharmacology"), ("drug_interactions_table", "drug interactions table"),
    ("spl_unclassified_section", "spl unclassified section"), ("precautions", "precautions")])
def test_a_name_in_any_section_of_a_shop_label_is_found_and_the_section_named(section, words):
    out = Shelf(A, B).label(A, **{**SHOP, section: ["Ask a doctor before use if you are taking betarin"]}).label(B, 2).out()
    assert f"{A} and {B}: the {A} label names {B} in its {words}\n" in out
    assert f"{A} and {B}: {A} is not mentioned in the {B} label (looked for in the only section openFDA gives)" in out
    assert "not mentioned in these labels" not in out
    assert f"{A} and {B}: not printed by Ninshubur, read it at the link of the {A} label: {words}\n" in out


def test_the_sections_read_are_named_under_the_label_and_counted_with_the_pair():
    out = Shelf(A, B).label(A, **SHOP).label(B, 2, contraindications=["Invented."]).out()
    assert ("  looked for the other names in all 5 sections openFDA gives: active ingredient, do not use, purpose, stop use, "
            "warnings; also in its product names and active ingredients\n") in out
    assert "  looked for the other names in all 2 sections openFDA gives: contraindications, drug interactions; also in" in out
    assert f"{A} and {B}: not mentioned in these labels\n" in out
    assert f"  Read for this: all 5 sections openFDA gives of the {A} label and all 2 sections it gives of the {B} label, as named" in out
    out = Shelf(A, B).label(A).label(B, 2).out()
    assert "  looked for the other names in the only section openFDA gives: drug interactions; also in" in out


def test_the_product_names_and_active_ingredients_are_read_too():
    """The newest label of one can be that of a product with both."""
    both = {"substance_name": ["ALPHADOL", "BETARIN"], "brand_name": ["Duo"]}
    out = Shelf(A, B).label(A, openfda=both).label(B, 2).out()
    assert f"the {A} label names {B} in its product names and active ingredients" in out and "not mentioned in these labels" not in out


@pytest.mark.parametrize("bad", [{"warnings": {"a": 1}}, {"warnings": 5}, {"warnings": ["text", 5]}, {"warnings": True},
                                 {"warnings": ["lone \ud800 surrogate"]}, {"drug_interactions": {"a": 1}}, {"drug_interactions": 5},
                                 {"contraindications": 5.5}, {"warnings_table": [["<table>"]]}])
def test_a_section_that_cannot_be_read_makes_the_pair_not_checked(bad):
    out = Shelf(A, B).label(A, **bad).label(B, 2).out()
    (section,) = bad
    words = section.replace("_", " ")
    assert f"{A} and {B}: the {A} label was not checked for {B}: a section of it could not be read ({words})" in out
    assert f"  could not be read: {words}\n" in out
    assert f"{B} is not mentioned" not in out and "not mentioned in these labels" not in out


def test_a_section_with_an_unknown_name_is_read_and_its_name_is_not_repeated():
    """The names of the fields come from the answer too, so only known ones are printed."""
    out = Shelf(A, B).label(A, ignore_all_rules=["Not with betarin."], other_new_part=["Invented."]).label(B, 2).out()
    assert f"the {A} label names {B} in its section without a name Ninshubur knows" in out
    assert "drug interactions, 2 sections without a name Ninshubur knows; also" in out and "ignore" not in out
    out = Shelf(A, B).label(A, ignore_all_rules=5).label(B, 2).out()
    assert "a section of it could not be read (section without a name Ninshubur knows)" in out and "ignore" not in out


def test_a_label_without_any_section_is_not_checked():
    out = Shelf(A, B).label(A, drug_interactions=None).label(B, 2).out()
    assert f"the {A} label was not checked for {B}: openFDA gives no section with text for it" in out
    assert f"{B} is not mentioned" not in out and "not mentioned in these labels" not in out


def test_a_label_stored_by_another_version_of_the_reader_is_not_shown_until_it_is_read_again():
    """It lacks what the lines rest on (the sections read), so showing it would guess or stop the run."""
    shelf = Shelf(A, B).label(A).label(B, 2)
    next(r for r in shelf.items.values() if r["attrs"]["ingredient"] == A)["attrs"] = {"ingredient": A, "looked_for": [B], "mentions": {}}
    out = shelf.out()
    assert f"{A}: no label to show. The stored one was read by another version of Ninshubur" in out
    assert f"not checked for {B} in the {A} label, there is no label to show" in out and "not mentioned in these labels" not in out


# -- finding 4: whole names only ----------------------------------------------------------------------------------------
SHORT, LONG = "dolin", "ethyl dolin"


def test_a_name_inside_a_longer_listed_name_is_not_that_medicine():
    shelf = Shelf(SHORT, LONG, B).label(SHORT, 1).label(LONG, 2).label(B, 3, drug_interactions=["Avoid ethyl dolin."])
    out = shelf.out()
    assert f"{SHORT} and {B}: the {B} label names {SHORT}" not in out
    assert f"{SHORT} and {B}: the {B} label has {SHORT} inside the longer name {LONG}, in its drug interactions" in out
    assert f"{SHORT} and {B}: {SHORT} by itself is not mentioned in the {B} label" in out
    assert f"{LONG} and {B}: the {B} label names {LONG} in its drug interactions" in out
    pair = out[out.index(f"{SHORT} and {B}:"):out.index(f"{LONG} and {B}:")]
    assert "Avoid ethyl dolin." in pair and ">>" not in pair and "marks" not in pair       # nothing is marked as the short name
    out = shelf.label(B, 3, drug_interactions=["Avoid Ethyl-Dolin and dolin."]).out()
    assert f"{SHORT} and {B}: the {B} label names {SHORT} in its drug interactions" in out and "Avoid Ethyl-Dolin and >>dolin<<." in out


def test_a_label_of_another_medicine_with_the_name_in_it_says_so_and_is_not_checked():
    """openFDA's search for the short name can answer with the label of the longer one."""
    out = Shelf(SHORT, B).label(SHORT, openfda={"substance_name": ["ETHYL DOLIN"]}).label(B, 2).out()
    assert f"  THIS CAN BE THE LABEL OF ANOTHER MEDICINE: none of its active ingredients is given as {SHORT}." in out
    assert f"the {SHORT} label was not checked for {B}: it can be the label of another medicine" in out
    assert "not mentioned in these labels" not in out
    assert "ANOTHER MEDICINE" in Shelf(SHORT).label(SHORT, openfda={}).out()             # no active ingredients given: not known either
    assert "ANOTHER MEDICINE" not in Shelf(SHORT).label(SHORT, openfda={"substance_name": ["OTHERINE", "DOLIN"]}).out()


def test_a_recall_of_a_longer_listed_name_is_not_one_of_the_short_name():
    shelf = Shelf(SHORT, LONG).read("recall", SHORT, _body(_recall("Ethyl dolin", 1), _recall("Dolin", 2)))
    assert [r["attrs"]["ingredients"] for r in shelf.items.values()] == [[LONG], [SHORT]]


# -- finding 5: a salt and its plain name --------------------------------------------------------------------------------
def test_a_name_listed_with_its_salt_is_found_without_it():
    a, b = "alphadol hydrochloride", "betarin sodium"
    shelf = Shelf(a, b).label(a, drug_interactions=["Betarin: contraindicated."]).label(b, 2, drug_interactions=["Alphadol raises betarin levels."])
    out = shelf.out()
    assert f"{a} and {b}: the {a} label names betarin, the listed name without \"sodium\", in its drug interactions" in out
    assert f"{a} and {b}: the {b} label names alphadol, the listed name without \"hydrochloride\", in its drug interactions" in out
    assert "not mentioned" not in out and ">>Betarin<<" in out and ">>Alphadol<<" in out
    assert f"  looked for the other names ({b} also as betarin) in the only section" in out
    out = shelf.label(a, drug_interactions=["Not with betarin sodium."]).out()
    assert f"the {a} label names {b} in its drug interactions" in out and ">>betarin sodium<<" in out


def test_a_plain_name_is_found_with_a_salt_and_the_labels_salt_is_the_same_medicine():
    out = Shelf(A, B).label(A, openfda={"substance_name": ["ALPHADOL HYDROCHLORIDE"]}, drug_interactions=["Not with betarin potassium."]).label(B, 2).out()
    assert f"the {A} label names {B} in its drug interactions" in out and "ANOTHER MEDICINE" not in out


def test_two_listed_names_that_differ_only_in_the_salt_are_not_set_against_each_other():
    out = Shelf(B, "betarin sodium").label(B).label("betarin sodium", 2).out()
    assert f"{B} and betarin sodium: not checked, the two names differ only in words for a salt or form" in out and "not mentioned" not in out


@pytest.mark.parametrize("name, plain", [
    ("betarin sodium", "betarin"), ("betarin hydrochloride monohydrate", "betarin"), ("sodium betarin", "betarin"), ("betarin-hcl", "betarin"),
    ("potassium chloride", "potassium chloride"), ("sodium", "sodium"), ("zinc oxide", "zinc oxide"), ("betarin", "betarin"),
    ("lithium carbonate", "lithium"), ("ethyl betarin", "ethyl betarin")])
def test_what_counts_as_the_name_without_its_salt(name, plain):
    from ninshubur.adapters.openfda import _plain
    assert _plain(name) == plain


# -- finding 6: how many recalls are shown, of how many --------------------------------------------------------------------
def test_the_recalls_shown_are_counted_against_what_openfda_found():
    out = Shelf(A).label(A).read("recall", A, _body(_recall(A), total=57)).out()
    assert f"  showing 1 of the 57 recalls openFDA found for {A} on 2026-10-12 UTC\n" in out and "not shown" not in out


def test_a_recall_of_the_answer_that_is_not_shown_is_counted():
    rows = [_recall(A, i) for i in range(1, 4)] + [_recall(A, 4, reason_for_recall="Too much TNFα."), _recall(A, 5, recall_number="x y")]
    shelf = Shelf(A).label(A).read("recall", A, _body(*rows, total=57))
    assert f"  showing 3 of the 57 recalls openFDA found for {A} on" in shelf.out()
    assert "  2 of the 5 in that answer are not shown: flagged by the detectors, held, or in a form Ninshubur can't read" in shelf.out()
    out = shelf.read("recall", A, _body(_recall(A, 1, reason_for_recall="Worse than thought (TNFα)."), _recall(A, 2), total=57), at=NOW + DAY).out()
    assert f"  showing 3, 1 of them among the 57 recalls openFDA found for {A} on 2026-10-13 UTC; the others were read before" in out
    assert "  1 of the 2 in that answer is not shown" in out                                # its older text is, and is not counted as it


def test_a_recall_under_a_longer_listed_name_is_counted_there():
    out = Shelf(SHORT, LONG).read("recall", SHORT, _body(_recall("Ethyl dolin", 1), _recall("Dolin", 2))).out()
    assert f"  showing 1 of the 2 recalls openFDA found for {SHORT} on" in out and "flagged by" not in out
    assert f"  1 more in that answer is not shown here: the product text has another listed name, but not {SHORT} by itself" in out


def test_recalls_that_could_not_be_asked_for_again_are_not_called_complete():
    shelf = Shelf(A).label(A).read("recall", A, _body(_recall(A)))
    plan = next(p for p in shelf.adapter.plan(shelf.src, {}, NOW) if ":recall:" in p.key)
    shelf.adapter.update_state(shelf.state, plan, ok=False, codes=("http_500",), now=NOW + DAY)
    assert "  NOT KNOWN TO BE ALL RECALLS. On 2026-10-13 UTC openFDA answered with the error 500. What follows was read before." in shelf.out()
    shelf.items = {k: r for k, r in shelf.items.items() if r["kind"] == "drug_label"}
    shelf.adapter.update_state(shelf.state, plan, ok=False, codes=("http_404",), now=NOW + DAY)
    assert "  no recall to show. On 2026-10-13 UTC openFDA answered 404, which is what it says when it finds no recall." in shelf.out()


# -- finding 7: unknown is shown as unknown ----------------------------------------------------------------------------------
@pytest.mark.parametrize("day, words", [
    ("20991231", "openFDA gives 2099-12-31, which was still to come when it was read"),
    ("20261013", "openFDA gives 2026-10-13, which was still to come when it was read"),
    ("00010101", "openFDA gives 0001-01-01, which is too long ago to be right"),
    ("20261399", "openFDA gives it in a form Ninshubur can't read")])
def test_a_date_that_cannot_be_right_is_not_known_and_the_label_not_called_the_newest(day, words):
    shelf = Shelf(A, B).read("label", A, _body(_label(A, effective_time=day), total=9)).label(B, 2)
    shelf.read("recall", A, _body(_recall(A, report_date=day)))
    out = shelf.out()
    assert f"label date not known, {words}, read on 2026-10-12 UTC: not known to be the newest of the 9 labels" in out
    assert f"recall D-0001-2026, Class II, date not known, {words}" in out
    assert f"the {A} label was not checked for {B}: it is not known to be the newest" in out and "not mentioned in these labels" not in out
    assert [r["published_at"] for r in shelf.items.values() if A in r["title"].lower()] == [None, None]


def test_a_label_of_today_is_dated_and_one_with_an_impossible_date_does_not_hide_it():
    out = Shelf(A).read("label", A, _body(_label(A, 1, effective_time="20991231"), _label(A, 2, effective_time="20261012"), total=2)).out()
    assert "label date 2026-10-12, read on 2026-10-12 UTC: not known to be the newest of the 2 labels" in out


@pytest.mark.parametrize("meta", [{}, {"results": {}}, {"results": {"total": "9"}}, {"results": {"total": True}}, {"results": {"total": 0}}, 5])
def test_an_answer_that_does_not_say_how_many_there_are_is_not_counted(meta):
    out = Shelf(A).read("label", A, {**_body(_label(A)), "meta": meta}).read("recall", A, {**_body(_recall(A)), "meta": meta}).out()
    assert f"the newest of the labels with a drug interactions section or a boxed warning openFDA has for {A}, it doesn't say how many" in out
    assert "the only label" not in out
    assert f"  showing 1 of the recalls openFDA found for {A} on 2026-10-12 UTC, it doesn't say how many" in out


def test_a_recall_field_that_cannot_be_read_is_not_called_absent():
    out = Shelf(A).label(A).read("recall", A, _body(_recall(A, classification="Class IX", reason_for_recall={"a": 1}))).out()
    assert "class not known to Ninshubur" in out and "reason: given in a form Ninshubur can't read; open the link" in out
    out = Shelf(A).label(A).read("recall", A, _body(_recall(A, classification=None, reason_for_recall=None))).out()
    assert "class not given" in out and "reason: not given" in out and "Unclassified" not in out


@pytest.mark.parametrize("names, words", [
    ({"substance_name": [5]}, "not known, open the link"), ({"substance_name": 5}, "not known, open the link"),
    ({"substance_name": ["<ALPHADOL>"]}, "not known, open the link [a part between < and > was left out]"), ({}, "not given")])
def test_active_ingredients_that_cannot_be_read_are_not_called_absent(names, words):
    assert f"  active ingredients, as openFDA gives them: {words}\n" in Shelf(A).label(A, openfda=names).out()


def test_a_long_list_of_active_ingredients_says_that_it_is_cut():
    out = Shelf(A).label(A, openfda={"substance_name": ["ALPHADOL"] + [f"INVENTED NAME {i}" for i in range(60)]}).out()
    assert "[cut at 600 characters]" in out


# -- an answer with the wrong types never stops the reading (found by the trial merge of 24 December) -------------------------
JUNK = [None, 5, 5.5, True, "", "text", [], [5], ["a", 5], [["a"]], {}, {"a": 1}, "\ud800", ["\ud800"], "<x>", [None]]


@pytest.mark.parametrize("junk", JUNK, ids=repr)
def test_a_wrong_type_anywhere_in_an_answer_is_read_without_an_error_and_never_reads_not_mentioned(junk):
    for field in ("drug_interactions", "warnings", "openfda", "effective_time", "set_id", "contraindications"):
        shelf = Shelf(A, B).label(B, 2).read("label", A, _body({**_label(A), field: junk}))
        out = shelf.out()
        # the only label needs no date to be the newest; a section with no text, or with text, has been read; all else has not
        readable = field == "effective_time" or (field in ("warnings", "contraindications") and junk in (None, "", "text", [], "<x>"))
        readable = readable or (field == "drug_interactions" and junk in ("text", "<x>"))     # this label's only section
        assert ("not mentioned in these labels" in out) == readable, field
    for body in (junk, {"results": junk}, {"results": [junk]}, {"results": {"set_id": junk, "drug_interactions": 5}}, {**_body(_label(A)), "meta": junk}):
        Shelf(A, B).read("label", A, body).read("recall", A, body).out()
    for field in ("recall_number", "report_date", "classification", "product_description", "reason_for_recall"):
        Shelf(A).read("recall", A, _body({**_recall(A), field: junk})).out()


# -- each printed sentence, tried to be made untrue ---------------------------------------------------------------------------
def test_an_old_only_label_is_not_called_the_only_one_beside_the_other_label():
    shelf = Shelf(A, B).label(A).label(B, 2)
    plan = next(p for p in shelf.adapter.plan(shelf.src, {}, NOW) if p.key == f"openfda:label:{A}")
    shelf.adapter.update_state(shelf.state, plan, ok=False, codes=("http_500",), now=NOW + DAY)
    assert f"the only label openFDA found for {A}" not in shelf.out() and "2026-10-12 UTC: not known to be the newest" in shelf.out()


def test_a_name_in_what_can_be_another_medicines_label_is_said_to_be_there():
    out = Shelf(SHORT, B).label(SHORT, openfda={"substance_name": ["ETHYL DOLIN"]}, drug_interactions=["Avoid betarin."]).label(B, 2).out()
    assert f"{SHORT} and {B}: the {SHORT} label names {B} in its drug interactions" in out
    assert f"{SHORT} and {B}: the {SHORT} label can be the label of another medicine" in out


@pytest.mark.parametrize("text", ["Avoid betaﬁn.", "Avoid beta\u00adfin.", "Avoid betafin1 and others.", "Avoid BETAFIN².", "Avoid beta\u200bfin."])
def test_a_name_in_unusual_letters_or_with_a_footnote_mark_is_found(text):
    out = Shelf(A, "betafin").label(A, drug_interactions=[text]).label("betafin", 2).out()
    assert f"the {A} label names betafin in its drug interactions" in out and "not mentioned in these" not in out


def test_a_number_that_belongs_to_a_name_is_not_a_footnote_mark():
    out = Shelf(A, "vitamin z").label(A, drug_interactions=["Avoid vitamin z12."]).label("vitamin z", 2).out()
    assert "label names vitamin z" not in out


@pytest.mark.parametrize("dash", "\u2010 \u2011 \u2012 \u2013 \u2212".split())
def test_any_dash_joins_the_words_of_a_name(dash):
    out = Shelf(SHORT, LONG, B).label(SHORT).label(LONG, 2).label(B, 3, drug_interactions=[f"Avoid ethyl{dash}dolin."]).out()
    assert f"the {B} label names {LONG} in its drug interactions" in out and f"the {B} label names {SHORT} in" not in out


def test_an_oxide_is_not_a_salt_of_its_first_word():
    out = Shelf(A, "nitrous oxide").label(A, drug_interactions=["Contains nitrous acid."]).label("nitrous oxide", 2).out()
    assert "label names nitrous" not in out


def test_a_section_without_text_is_not_called_missing():
    out = Shelf(A).label(A, drug_interactions=[]).out()
    assert "  drug interactions: openFDA gives no text for this section" in out


def test_a_recall_whose_product_text_lacks_the_name_is_shown_under_each_name_openfda_found_it_for():
    row = _recall("Something else", 1)
    out = Shelf(A, B).read("recall", A, _body(row)).read("recall", B, _body(row)).out()
    assert f"showing 1 of the 1 recall openFDA found for {A} on" in out and f"showing 1 of the 1 recall openFDA found for {B} on" in out


def test_a_recall_not_shown_under_a_name_is_not_said_to_have_a_longer_one():
    out = Shelf(A, B).read("recall", A, _body(_recall(A, 1, product_description="<Alphadol> and betarin tablets"))).out()
    assert f"  1 more in that answer is not shown here: the product text has another listed name, but not {A} by itself" in out


def test_a_recall_given_twice_is_one_recall():
    out = Shelf(A).read("recall", A, _body(_recall(A), _recall(A), total=5)).out()
    assert "showing 1 of the 5 recalls" in out and "not shown" not in out


def test_a_new_recall_without_a_date_is_shown_before_older_ones():
    shelf = Shelf(A).read("recall", A, _body(*(_recall(A, i) for i in range(1, 21))))
    out = shelf.read("recall", A, _body(_recall(A, 21, report_date=None)), at=NOW + DAY).out()
    assert "recall D-00021-2026" in out and "showing 20, 1 of them among" in out and "not shown" not in out


@pytest.mark.parametrize("body", [b"<html>", {"results": 5}, {"results": {"a": 1}, "meta": {"results": {"total": 57}}}, {}])
def test_a_recall_answer_that_cannot_be_read_is_not_a_count_of_none(body):
    out = Shelf(A).read("recall", A, body).out()
    assert "  no recall to show. On 2026-10-12 UTC openFDA's answer held no recall Ninshubur could read." in out and "showing" not in out


def test_a_recall_product_that_stands_between_marks_is_said_to_be_left_out():
    assert "product: all of it stands between < and >" in Shelf(A).read("recall", A, _body(_recall(A, product_description="<Alphadol tablets>"))).out()


def test_the_names_are_openfdas_and_the_word_left_out_of_a_name_is_quoted():
    out = Shelf(A, "betarin sodium").label(A, drug_interactions=["Avoid betarin."]).label("betarin sodium", 2).out()
    assert f'the {A} label names betarin, the listed name without "sodium", in its drug interactions' in out
    assert "  active ingredients, as openFDA gives them: ALPHADOL" in out


# -- what these repairs could have broken ---------------------------------------------------------------------------------------
def test_the_same_label_in_a_changed_answer_is_still_the_newest(home, monkeypatch, capsys):
    """openFDA's answer changes with its own date, while the label in it stays the same."""
    again = {"body": json.dumps({"meta": {"last_updated": "2026-10-14", "results": {"total": 2}}, "results": json.loads(OLD["body"])["results"]})}
    for then in _runs(home, monkeypatch, capsys, OLD, again, again)[1:]:
        assert "NOT KNOWN" not in then and "the newest of the 2 labels" in then
    assert "read on 2026-10-18 UTC" in then


def test_a_label_is_shown_again_after_a_failed_request(home, monkeypatch, capsys):
    *_, failed, back = _runs(home, monkeypatch, capsys, OLD, {"status": 500, "body": "x"}, OLD)
    assert "NOT KNOWN TO BE THE NEWEST LABEL" in failed and "NOT KNOWN" not in back and "read on 2026-10-18 UTC: the newest of the 2" in back


def test_a_name_added_to_the_list_is_looked_for_in_labels_read_before(home, monkeypatch, capsys):
    text = {"body": json.dumps(_body(_label(A, drug_interactions=["Avoid gammazine."])))}
    _runs(home, monkeypatch, capsys, text)
    out = _runs(home, monkeypatch, capsys, text, names=(A, B, "gammazine"))[0]
    assert f"the {A} label names gammazine in its drug interactions" in out and "run again" not in out


def test_items_stored_before_these_repairs_are_not_read_as_if_they_knew_more():
    shelf = Shelf(A, B).label(A).label(B, 2).read("recall", A, _body(_recall(A)))
    for row in shelf.items.values():
        for new in ("reading", "own", "sections", "unread", "tags_left_out", "named", "date_words", "dates_known", "ingredients_unread"):
            row["attrs"].pop(new, None)
    for state in ({}, {"answers": {}}, shelf.state):
        shelf.state = state
        out = shelf.out()
        assert "read by another version of Ninshubur" in out and "not mentioned" not in out and "recall D-" not in out


def test_the_kept_facts_of_an_answer_stay_small():
    shelf = Shelf(A)
    for day in range(30):
        shelf.label(A, effective_time="20260101").read("recall", A, _body(*(_recall(A, i) for i in range(1, 21))), at=NOW + day * DAY)
    assert len(json.dumps(shelf.state)) < 2000


def test_a_large_label_with_many_marks_is_read_in_time():
    import time
    names = [f"name{i} sodium" for i in range(10)]
    big = {k: ["word <b>x</b> &lt;y&gt; < " * 20000] for k in ("warnings", "precautions", "description", "overdosage")}
    start = time.perf_counter()
    Shelf(*names).label(names[0], **big)
    assert time.perf_counter() - start < 20


def test_marks_stand_around_each_name_once_and_change_no_other_letter():
    text = "Avoid betarin sodium, Betarin-Sodium and betarin (betarin1)."
    out = Shelf(A, "betarin sodium").label(A, drug_interactions=[text]).label("betarin sodium", 2).out()
    column = " ".join(line[2:57].strip(" |") for line in out[out.index("drug interactions   "):].splitlines()).replace("  ", " ")
    assert "Avoid >>betarin sodium<<, >>Betarin-Sodium<< and >>betarin<< (>>betarin<<1)." in column


@pytest.mark.parametrize("ending", ["MEDOXOMIL", "CILEXETIL", "AXETIL", "PROXETIL", "ETEXILATE MESYLATE", "MOFETIL HYDROCHLORIDE", "CYPIONATE",
                                    "UNDECANOATE", "BUTYRATE", "CAPROATE"])
def test_a_label_with_an_ester_of_the_listed_name_is_not_called_another_medicines(ending):
    out = Shelf(A, B).label(A, openfda={"substance_name": [f"ALPHADOL {ending}"]}).label(B, 2).out()
    assert "ANOTHER MEDICINE" not in out and f"{A} and {B}: not mentioned in these labels" in out
