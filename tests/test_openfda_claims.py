# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What `ninshubur run` says about a US drug label is never more certain than what was read. Every medicine, label and recall here
is invented, and no test asks openFDA."""
from __future__ import annotations

import json

import httpx
import pytest

import ninshubur.__main__ as cli
from ninshubur.__main__ import main
from ninshubur.adapters.base import Fetched, get_adapter, listing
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
def _runs(home, monkeypatch, capsys, *answers, names=(A, B)) -> list[str]:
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
            return httpx.Response(got.get("status", 200), text=got["body"], headers={"content-type": "application/json"})
        transport = make_transport({("api.fda.gov", "/robots.txt"): {"status": 404}, ("api.fda.gov", "/drug/label.json"): label,
                                    ("api.fda.gov", "/drug/enforcement.json"): {"status": 404, "body": "{}"}})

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
    ({"status": 404, "body": "{}"}, "openFDA answered 404, which is what it says when it finds no label"),
    ({"body": '{"results": [{"set_id": "zz"}]}'}, "openFDA's answer held no label Ninshubur could read"),
    ({"body": "<html>"}, "openFDA's answer held no label Ninshubur could read"),
], ids=["flagged", "500", "404", "no-id", "not-json"])
def test_an_old_label_is_never_called_the_newest_and_says_why_and_when_it_was_read(home, monkeypatch, capsys, second, why):
    first, then = _runs(home, monkeypatch, capsys, OLD, second)
    day0, day3 = "2026-10-12", "2026-10-15"
    assert "label date 2025-01-01" in then and "the newest of 2" not in then
    assert "not mentioned in these labels" not in then
    assert f"  NOT KNOWN TO BE THE NEWEST LABEL. On {day3} UTC {why}. What follows was read on {day0} UTC." in then
    assert f"{A} and {B}: the {A} label was not checked for {B}: it is not known to be the newest" in then
    assert f"label date 2025-01-01, read on {day0} UTC: the newest of 2 labels" in first
    assert f"{A} and {B}: not mentioned in these labels" in first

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
