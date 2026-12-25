# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Orders on four topics whose pages and wanted values were written by someone who had not seen the reading code.

``tests/samples/third_rehearsal`` holds the pages as they came. The scoring below was written before the first count (they are in one
commit, so git cannot show it): a cell may be empty or
hold the page's words where the page says only "price on request", "offers", "to be confirmed" or "not stated"; a record without a page of
its own may link to its list page, with or without an anchor; every other empty or different cell is wrong. The first count, before any
fix, was 0 right rows on all four; residencies had found 9 rows, fonts 11 and dogs 10, all wrong, so the test committed with it, which
expected no rows found, failed on those three. The link check was loosened later (a missing last slash is accepted), which changed no
count. The fixes since were made for causes seen on telescopes and residencies only; fonts and dogs test them. Fonts had 7 right rows
until 25 December 2026 and has none since: its order asks for a designer, who is a person, and no person's name is read. The wanted values are
kept as they came, so each of its rows now has that cell wrong."""
from __future__ import annotations

import datetime
import json
import os
import re
from pathlib import Path

import pytest

from ninshubur import bench
from ninshubur.schemas import unregister_order
from tests import test_order_any_topic as any_topic
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_order_any_topic import MUCH, MUST, _how, sheet_of
from tests.test_order_unseen_topics import QueryWeb

SAMPLES = Path(__file__).parent / "samples" / "third_rehearsal"


def _order(oid: str, title: str, question: str, sites: list[str], kind: str, fields: dict[str, tuple[str, str | None]]) -> dict:
    """An order as a person types it after a try of one page of each site. A field whose value the try does not list has no path."""
    how = _how(kind, {"name": "name", "url": "url", **{f: path for f, (_, path) in fields.items() if path}})
    return {"id": oid, "title": title, "question": question, "fields": {**MUST, **{f: {"type": t} for f, (t, _) in fields.items()}},
            "where": {"sites": [f"https://{s}" for s in sites], "search": [], "sources": []}, "how": how, "much": MUCH}


ORDERS = {
    "telescopes": _order("telescopes", "Second-hand telescopes", "Second-hand telescopes for sale",
                         ["www.fernhollowoptics.example/collections/used-telescopes", "tarnbrookastro.example/sales"], "Product",
                         {"aperture": ("str", None), "price": ("money", "offers.price"), "condition": ("str", None), "place": ("str", None)}),
    "residencies": _order("residencies", "Residencies", "Artist and writer residencies open for applications",
                          ["www.lanternfold.example/residencies/", "quillandkiln.example/open-calls"], "EducationalOccupationalProgram",
                          {"place": ("str", None), "length_of_stay": ("str", None), "fee_or_stipend": ("str", None),
                           "application_deadline": ("date", "applicationDeadline")}),
    "fonts": _order("fonts", "Free typefaces", "Which typefaces are free for commercial use?",
                    ["www.quillmarktype.example/fonts/", "freefaces.lanternhill.example/", "otterby.example/type/"], "Product",
                    {"designer": ("str", None), "licence": ("str", None), "styles": ("str", None), "writing_systems": ("str", None)}),
    "dogs": _order("dogs", "Dogs looking for a home", "Which dogs in shelters are looking for a home?",
                   ["www.brackenfold-rescue.example/our-animals/", "animals.veltham-council.example/dogs", "www.secondlead.example/dogs"], "Product",
                   {"age": ("str", None), "sex": ("str", None), "size_or_breed": ("str", None), "cats": ("str", None), "town": ("str", None)}),
}
COLUMN = {"stay": "length_of_stay", "money": "fee_or_stipend", "deadline": "application_deadline", "scripts": "writing_systems", "size_breed": "size_or_breed"}
MAY_BE_EMPTY = {"price on request", "offers", "to be confirmed", "not stated", "not known"}
SIGNS = {"GBP": "£", "EUR": "€", "USD": "$"}
# sites that put schema.org data on a record's own page
STRUCTURED = {"www.fernhollowoptics.example", "www.lanternfold.example", "www.quillmarktype.example", "www.brackenfold-rescue.example"}


def norm(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("\u00a0", " ")
    return " ".join(text.split()).casefold()


def day(text: str) -> str:
    for form in ("%Y-%m-%d", "%d %B %Y", "%B %d, %Y", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(text, form).date().isoformat()
        except ValueError:
            pass
    return norm(text)


def amount(text: str) -> str:
    for code, sign in SIGNS.items():
        text = text.replace(code, sign)
    number = re.fullmatch(r"\D*([\d,]+(?:\.\d+)?)\D*", text)
    sign = re.search("[£€$]", text)
    return f"{float(number[1].replace(',', '')):.10g}{sign[0] if sign else ''}" if number else norm(text)


def same(field: str, got: str, value: str) -> bool:
    """Whether the sheet's cell says what a person would copy. More of the page's own words around it, as in ``18 (9 weights)``, is right too."""
    if not value or norm(value) in MAY_BE_EMPTY:
        if field == "cats":
            return norm(got) in ("", "?", "—", "-", "not known", "not tested")
        return not got or norm(got) == norm(value) or norm(got) in MAY_BE_EMPTY
    if field == "deadline":
        return day(got) == day(value)
    if field == "price":
        return amount(got) == amount(value)
    if field == "sex":
        return norm(got)[:1] == norm(value)[:1]
    if field == "cats":
        return re.match(r"\w*", norm(got))[0] == norm(value)
    return re.search(rf"(?<!\w){re.escape(norm(value))}(?!\w)", norm(got)) is not None


def same_page(got: str, w: dict) -> bool:
    urls = [w["values"]["url"], *w.get("also", [])]
    if got in urls or got + "/" in urls:   # the Results table shows a link without its last slash
        return True
    return any("#" in u and got.partition("#")[0] == u.partition("#")[0] for u in urls) or ("/sales" in urls[0] and got.partition("#")[0] == urls[0])


def judge(wanted: list[dict], head: list[str], row: list[str], seen: set[str]) -> tuple[str, list[str]]:
    """The wanted record this row is, and what is wrong with it; nothing when it is right."""
    got = dict(zip(head, row, strict=True))
    found = [w for w in wanted if norm(w["name"]) == norm(got["name"])]
    wrong = []
    if not found:
        found = [w for w in wanted if w["values"]["url"] == got["url"]]
        wrong = [f"name: {got['name']!r}"]
    if not found:
        return got["name"], [f"no such thing on the pages: {got['name']!r}"]
    [w] = found
    if not w["asked"]:
        wrong.append(f"not asked for: {w['why']}")
        return w["name"], wrong
    if w["name"] in seen:
        wrong.append("a second row for the same thing")
    seen.add(w["name"])
    fields = [f for f in {f for x in wanted for f in x["values"]} if f != "url"]
    for field in sorted(fields):
        cell, value = got[COLUMN.get(field, field)], w["values"].get(field, "")
        if not same(field, cell, value):
            wrong.append(f"{field}: {cell or 'empty'}, the page has {value or 'none'}")
    if not same_page(got["url"], w):
        wrong.append(f"link: {got['url']}, the page has {w['values']['url']}")
    return w["name"], wrong


def count(m, topic: str, tmp_path, days: int = 14) -> dict:
    body = ORDERS[topic]
    wanted = json.loads((SAMPLES / topic / "wanted.json").read_text(encoding="utf-8"))["topics"][topic]
    assert m.post("/api/order/preview", {"order": body, "new": True})["ok"] is True
    m.start(body)
    before, still = None, 0
    for _ in range(days * 24):
        m.hour()
        table = m.get(f"/api/order/results?id={body['id']}")["table"]
        now = sorted(json.dumps(r["fields"], sort_keys=True) for r in table["rows"])
        still = still + 1 if now == before else 0
        before = now
        if len(now) >= 20 and still >= 72:
            break
    out = {"found": len(before), "on_sheet": 0, "right": 0, "wrong": {}, "sheet": [], "all_right": {}, "asked": {}}
    for w in wanted:
        host = w["values"]["url"].split("/")[2]
        out["asked"][host] = out["asked"].get(host, 0) + bool(w["asked"])
        out["all_right"].setdefault(host, 0)
    if before:
        head, *rows = sheet_of(m, body, tmp_path)
        seen: set[str] = set()
        judged = [judge(wanted, head, r, seen) for r in rows]
        wrong = {f"{n}: {name}": why for n, (name, why) in enumerate(judged) if why}
        out |= {"on_sheet": len(rows), "right": len(rows) - len(wrong), "wrong": wrong, "sheet": [head, *rows]}
        # every row of the table, for the count per site
        seen = set()
        for r in table["rows"]:
            f = {k: "" if v is None else str(v) for k, v in r["fields"].items()}
            f["url"] = f["url"] if f["url"].startswith("http") else f"https://{f['url']}"
            if "[link]" in f["url"]:   # the table hides a long address; the sheet has it, and the rows of the sheet are judged on it
                f["url"] = next((w["values"]["url"] for w in wanted if norm(w["name"]) == norm(f["name"])), f["url"])
            names = [n for n in ("name", "url", *body["fields"]) if n in body["fields"]]
            names = list(dict.fromkeys(names))
            name, why = judge(wanted, names, [f.get(n, "") for n in names], seen)
            if not why:
                host = next(w["values"]["url"] for w in wanted if w["name"] == name).split("/")[2]
                out["all_right"][host] += 1
            else:
                out.setdefault("table_wrong", {})[f"{name} ({f['url']})"] = why
    if os.environ.get("OUT"):
        (Path(os.environ["OUT"]) / f"{topic}.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


@needs_bwrap
@pytest.mark.parametrize(("topic", "found", "good"), [("telescopes", 28, 7), ("residencies", 24, 6), ("fonts", 11, 0), ("dogs", 21, 0)])
def test_this_many_rows_of_the_sheet_are_right(machine, request, tmp_path, topic, found, good):
    request.addfinalizer(lambda: unregister_order(ORDERS[topic]["id"]))
    out = count(machine, topic, tmp_path)
    assert out["right"] == good, out["wrong"]
    if good:
        assert out["found"] == found
    else:
        assert out["found"] <= found   # none of these rows is right, so fewer is better: the count is a ceiling, not what is wanted


@pytest.fixture
def machine(request, monkeypatch):
    topic = request.node.callspec.params["topic"]
    monkeypatch.setattr(any_topic, "SAMPLES", SAMPLES / topic)
    monkeypatch.setattr(bench, "Web", QueryWeb)
    return request.getfixturevalue("any_machine")


any_machine = pytest.fixture(name="any_machine")(any_topic.machine.__wrapped__) if hasattr(any_topic.machine, "__wrapped__") else any_topic.machine
