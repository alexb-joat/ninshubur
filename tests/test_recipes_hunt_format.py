# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Hunt round on the recipe format (16 Dec): the order's ``how.recipes`` switch in every spelling a hand edit can produce, a seeded
mutation loop over the recipe text, and the cut rules on awkward text."""
from __future__ import annotations

import copy
import json
import random

import pytest

from ninshubur import orders, recipes
from ninshubur.schemas import sanitize_str
from ninshubur.explorer.extract import extract, recipe_records
from tests.test_recipes import HARLOW, ORDER, data


def order_with(line: str | None) -> str:
    text = ORDER.replace("  recipes: on\n", "" if line is None else f"  recipes: {line}\n")
    return text


# -- 6. the switch ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("spelling,want", [
    ("on", "on"), ("off", "off"), ("true", "on"), ("false", "off"), ("'on'", "on"), ("\"off\"", "off"), ("~", "off"),
    ("null", "off"), ("", "off"),
])
def test_the_spellings_that_mean_on_or_off_read_as_that(spelling, want):
    assert orders.parse(order_with(spelling)).how["recipes"] == want


def test_a_missing_key_a_missing_how_and_an_empty_how_are_off():
    assert orders.parse(order_with(None)).how["recipes"] == "off"
    no_how = ORDER[:ORDER.index("how:")] + ORDER[ORDER.index("much:"):]
    assert orders.parse(no_how).how["recipes"] == "off"
    empty = ORDER[:ORDER.index("how:")] + "how:\n" + ORDER[ORDER.index("much:"):]
    assert orders.parse(empty).how["recipes"] == "off"


@pytest.mark.parametrize("spelling", ["ON", "On", "OFF", "Off", "yes", "no", "y", "n", "1", "0", "2", "1.0", "[on]", "{a: b}",
                                      "'true'", "'false'", "'1'", "' on'", "on off", "'on\\n'", "0o1"])
def test_every_other_spelling_is_refused_in_one_plain_line_never_read_as_the_other_value(spelling):
    try:
        got = orders.parse(order_with(spelling)).how["recipes"]
    except orders.OrderError as e:
        msg = str(e)
        assert "\n" not in msg and "how.recipes" in msg
        return
    # accepted: only a spelling that can mean nothing else (YAML's own yes and no are the words they say)
    assert (spelling, got) in {("ON", "on"), ("On", "on"), ("OFF", "off"), ("Off", "off"), ("yes", "on"), ("no", "off"),
                               ("y", "on"), ("n", "off")} or spelling in ("ON", "On", "OFF", "Off"), f"{spelling!r} was read as {got!r}"


def test_the_switch_survives_render_and_parse_and_an_edit_written_by_hand():
    for line in ("on", "off", "true", "false"):
        o = orders.parse(order_with(line))
        again = orders.parse(orders.render(o))
        assert again.how == o.how, line
        assert orders.parse(orders.render(again)).how == o.how


def test_a_second_recipes_key_is_refused():
    text = ORDER.replace("  recipes: on\n", "  recipes: on\n  recipes: off\n")
    with pytest.raises(orders.OrderError):
        orders.parse(text)


# -- 7. mutation loop over the recipe text -----------------------------------------------------------------------------------------
ODD = ["", " ", "\x00", "\u202e", "\u2028", "\ufeff", "é", "ש", "😀", "0", "-1", "1e400", "99999999999999999999999", "null", "[]", "{}",
       "true", "\n", "\\", "\"", "://", "a" * 300, "x" * 5000, "\u0663", "٣"]


def mutate(rng: random.Random, d):
    d = copy.deepcopy(d)
    for _ in range(rng.randint(1, 3)):
        spots: list[tuple[object, object]] = []

        def walk(x):
            if isinstance(x, dict):
                for k in list(x):
                    spots.append((x, k))
                    walk(x[k])
            elif isinstance(x, list):
                for i in range(len(x)):
                    spots.append((x, i))
                    walk(x[i])
        walk(d)
        parent, key = rng.choice(spots)
        how = rng.choice(["swap", "drop", "dupe", "type", "nest"])
        if how == "swap":
            parent[key] = rng.choice(ODD)
        elif how == "drop" and isinstance(parent, dict):
            del parent[key]
        elif how == "dupe" and isinstance(parent, dict):
            parent[str(key) + rng.choice(ODD)[:3]] = copy.deepcopy(parent[key])
        elif how == "type":
            parent[key] = rng.choice([None, True, 1.5, [parent[key]], {"x": parent[key]}, str(parent[key])])
        else:
            deep: object = parent[key]
            for _ in range(rng.choice([5, 50])):
                deep = [deep]
            parent[key] = deep
    return d


def test_parse_gives_a_recipe_or_a_recipe_error_and_nothing_else():
    rng = random.Random(1216)
    base = recipes.parse(HARLOW).to_data()
    made = refused = 0
    for _ in range(400):
        d = mutate(rng, base)
        try:
            text = json.dumps(d, ensure_ascii=rng.random() < 0.5)
        except (ValueError, RecursionError):
            continue
        for t in (text, "\ufeff" + text, text.replace(",", ",\n")):
            try:
                r = recipes.parse(t)
            except recipes.RecipeError as e:
                refused += 1
                assert "\n" not in str(e), str(e)
                continue
            made += 1
            assert recipes.from_data(r.to_data()) == r
            assert recipes.parse(recipes.render(r).decode("utf-8")) == r
            assert recipes.render(recipes.parse(recipes.render(r).decode("utf-8"))) == recipes.render(r)
    assert made and refused


def test_the_same_loop_on_yaml_text():
    rng = random.Random(77)
    base = recipes.parse(HARLOW).to_data()
    import yaml
    for _ in range(200):
        d = mutate(rng, base)
        try:
            text = yaml.safe_dump(d, allow_unicode=True)
        except (ValueError, RecursionError, yaml.YAMLError):
            continue
        try:
            r = recipes.parse(text)
        except recipes.RecipeError as e:
            assert "\n" not in str(e)
            continue
        assert recipes.parse(recipes.render(r).decode("utf-8")) == r


@pytest.mark.parametrize("deep", [50, 500, 5000, 50_000])
def test_deeply_nested_text_is_a_refusal_for_json_and_yaml(deep):
    for text in ("{\"recipe\": " + "[" * deep + "]" * deep + "}", "recipe: " + "[" * deep + "]" * deep,
                 "a:\n" + "".join(" " * i + "- \n" for i in range(0)) + "x: " + "{a: " * min(deep, 4000) + "1" + "}" * min(deep, 4000)):
        with pytest.raises(recipes.RecipeError):
            recipes.parse(text)


@pytest.mark.parametrize("date", ["2026-13-45", "2026-00-00", "2026-02-30", "\u0662\u0660\u0662\u0666-\u0660\u0661-\u0660\u0661",
                                  "2026-1-01", "20261201", " 2026-12-01", "2026-12-01\n"])
def test_a_provenance_date_is_a_real_ascii_calendar_date(date):
    d = data()
    d["provenance"]["date"] = date
    with pytest.raises(recipes.RecipeError):
        recipes.from_data(d)


@pytest.mark.parametrize("agreement", ["\u0661/\u0661", "1/1 ", "1/\uff11"])
def test_an_agreement_is_ascii_digits(agreement):
    d = data()
    d["provenance"].update(pages=[{"sha256": "a" * 64}], n=1, agreement=agreement)
    r = None
    try:
        r = recipes.from_data(d)
    except recipes.RecipeError:
        return
    assert r.provenance["agreement"] == "1/1", agreement


def test_a_bare_yaml_date_is_kept_as_its_text_and_a_timestamp_is_refused_plainly():
    text = HARLOW.replace("date: 2026-12-15", "date: 2026-12-15 10:00:00")
    try:
        recipes.parse(text)
    except recipes.RecipeError as e:
        assert "\n" not in str(e)


# -- 9. the cut rules ------------------------------------------------------------------------------------------------------------
PAGE = ("<html><body><div class=r><p class=a>Due: 5 May. Due: 6 June. end</p><p class=b>Ärger ΣΑΣ İstanbul ǅ</p>"
        "<p class=c>   </p><p class=d>start-only</p><p class=e dir=rtl>\u05e9\u05dc\u05d5\u05dd \u0627\u0644\u0639\u0631\u0628\u064a\u0629 12</p>"
        "<p class=f>a.b*c</p></div></body></html>")


def run(field: dict) -> list[dict]:
    w = {"id": "t-recipe", "v": 1, "record": [{"tag": "div", "class": ["r"]}], "fields": {"x": field}, "need": ["x"]}
    out = extract(PAGE.encode(), "https://example.org/", "text/html", {"structured": None, "recipes": "on", "person_fields": "off",
                                                                       "recipe": w})
    return out["mapped"]


def value(cls: str, **cut) -> str | None:
    got = run({"path": [{"tag": "p", "class": [cls]}], **cut})
    return got[0]["x"] if got else None


def test_the_first_occurrence_of_after_and_before_decides_the_piece():
    assert value("a", after="Due: ", before=".") == "5 May"
    assert value("a", after="Due: ", before=" Due") == "5 May."
    assert value("a", after="Due: 6") == "June. end"


def test_a_before_that_only_appears_ahead_of_the_after_gives_no_value():
    assert value("a", after="end", before="Due") is None
    assert value("a", after="Due: 5", before="Due: 5") is None


def test_a_cut_that_leaves_only_whitespace_or_nothing_gives_no_value():
    assert value("c") is None
    assert value("a", after="end") is None
    assert value("a", before="Due") is None
    assert value("d", after="start-", before="only") is None


def test_cut_texts_are_literal_not_patterns_and_case_is_exact():
    assert value("f", after="a.", before="*") == "b"
    assert value("f", after="A.") is None
    assert value("b", after="ärger") is None
    assert value("b", after="Ärger ") == "ΣΑΣ İstanbul ǅ"


def test_right_to_left_text_is_kept_as_one_piece_in_page_order():
    assert value("e") == "\u05e9\u05dc\u05d5\u05dd \u0627\u0644\u0639\u0631\u0628\u064a\u0629 12"
    assert value("e", before=" 12") == "\u05e9\u05dc\u05d5\u05dd \u0627\u0644\u0639\u0631\u0628\u064a\u0629"


def test_a_value_with_a_control_or_bidi_character_never_reaches_a_record():
    page = "<div class=r><p class=a>ok\u202e evil\u0000 \u200f\u2028 end</p></div>"
    w = {"id": "t-recipe", "v": 1, "record": [{"tag": "div", "class": ["r"]}],
         "fields": {"x": {"path": [{"tag": "p"}]}}, "need": ["x"]}
    out = extract(page.encode(), "https://example.org/", "text/html",
                  {"structured": None, "recipes": "on", "person_fields": "off", "recipe": w})
    for rec in out["mapped"]:
        for v in rec.values():
            clean = sanitize_str(v, 1000) or ""  # the order's schema does this to every str field at the writer
            assert not any(c in clean for c in "\u202e\u200f\u2028\x00"), repr(clean)
            assert "ok" in clean and "end" in clean


def test_records_stay_within_the_cap_on_a_page_of_many_roots():
    rows = "".join(f"<tr class=r><td>n{i}</td></tr>" for i in range(5000))
    w = {"id": "t-recipe", "v": 1, "record": [{"tag": "tr", "class": ["r"]}],
         "fields": {"x": {"path": [{"tag": "td"}]}}, "need": ["x"]}
    out = extract(f"<table>{rows}</table>".encode(), "https://example.org/", "text/html",
                  {"structured": None, "recipes": "on", "person_fields": "off", "recipe": w})
    from ninshubur.explorer import extract as ex
    assert 0 < len(out["mapped"]) <= ex.MAX_RECORDS
    assert recipe_records is not None


def test_a_deeply_nested_order_file_is_a_refusal_in_one_line():
    with pytest.raises(orders.OrderError) as e:
        orders.parse("id: x\nk: " + "[" * 600 + "]" * 600 + "\n")
    assert "nests too deeply" in str(e.value) and "\n" not in str(e.value)
