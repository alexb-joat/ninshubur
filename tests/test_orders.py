# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Orders (ninshubur/orders.py): the file format of docs/design/orders/SPEC.md section 1, its checks (one test per rule,
each showing the exact refusal), the write path with its backup, audit line and undo, and the schema an order registers.
Fixtures are invented and sit on reserved example hosts."""
from __future__ import annotations

import copy
import json
import os

import pytest
import yaml

from ninshubur import orders, schemas
from ninshubur.orders import OrderError, parse
from tests.conftest import NOW

COURSES = """\
# written by `order apply`, never by hand-off or a run
id: courses-ml
title: Free machine-learning courses
question: Which free online machine-learning courses start in the next three months?
fields:
  name:     {type: str, required: true}
  provider: {type: str}
  starts:   {type: date}
  price:    {type: float}
  language: {type: str}
  url:      {type: url, required: true}
where:
  sites: [learn.alder.example, courses.birchwood.example]
  search: ["free machine learning course"]
  sources: []
how:
  structured:
    types: [Course]
    map: {name: name, provider: provider.name, starts: hasCourseInstance.startDate,
          price: offers.price, language: inLanguage, url: url}
  recipes: off
  person_fields: off
much:
  pages_per_day: 40
  budget_share: 0.20
  stop: {records: 200, days: 30}
  look_again: 7d
"""


def dump(d: dict) -> str:
    return yaml.safe_dump(d, sort_keys=False)


def data() -> dict:
    return yaml.safe_load(COURSES)


def refusal(mutate, **kw) -> str:
    """The refusal text for the example order after ``mutate`` changed its data."""
    d = data()
    mutate(d)
    with pytest.raises(OrderError) as e:
        parse(dump(d), **kw)
    return str(e.value)


# --- the example of the spec loads as written ---------------------------------------------------------------------
def test_the_example_order_of_the_spec_loads():
    o = parse(COURSES, file_id="courses-ml")
    assert (o.id, o.state, o.title) == ("courses-ml", "draft", "Free machine-learning courses")
    assert list(o.fields) == ["name", "provider", "starts", "price", "language", "url"]
    assert o.required == ["name", "url"]
    assert o.fields["price"] == {"type": "float"}
    assert o.where == {"sites": ["learn.alder.example", "courses.birchwood.example"], "search": ["free machine learning course"],
                       "sources": []}
    assert o.how["structured"]["types"] == ["Course"] and o.how["structured"]["map"]["provider"] == "provider.name"
    assert o.how["recipes"] == "off" and o.how["person_fields"] == "off"
    assert o.much == {"pages_per_day": 40, "budget_share": 0.2, "stop": {"records": 200, "days": 30}, "look_again": "7d"}


# --- one test per rule ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["Courses", "co", "1courses", "courses_ml", "x" * 41, "courses ml", "", None, 7])
def test_an_id_is_3_to_40_lower_case_characters_starting_with_a_letter(bad):
    assert refusal(lambda d: d.update(id=bad)) == (
        f"id {bad!r} must be 3 to 40 characters: a lower-case letter, then lower-case letters, digits or hyphens")


def test_the_longest_and_the_shortest_id_pass():
    for oid in ("abc", "a" + "b-1" * 13):
        d = data()
        d["id"] = oid
        assert parse(dump(d)).id == oid
    assert len("a" + "b-1" * 13) == 40


def test_the_ids_of_the_two_bundled_orders_are_taken():
    assert refusal(lambda d: d.update(id="hiring")) == "id 'hiring' is a bundled order made in code; choose another id"
    assert refusal(lambda d: d.update(id="events")) == "id 'events' is a bundled order made in code; choose another id"


def test_the_file_name_and_the_id_inside_must_agree():
    assert refusal(lambda d: None, file_id="other-name") == "the file is named other-name.yaml but its id is 'courses-ml'"


def test_a_field_count_of_zero_or_over_thirty_is_refused():
    assert refusal(lambda d: d.update(fields={})) == "fields must list 1 to 30 fields, got 0"
    assert refusal(lambda d: d.update(fields={f"f{i}": {"type": "str"} for i in range(31)})) == "fields must list 1 to 30 fields, got 31"
    assert refusal(lambda d: d.update(fields=["name"])) == "fields must list 1 to 30 fields, got list"
    d = data()
    d["fields"] = {f"f{i}": {"type": "str", "max": 20} for i in range(30)}
    d["how"]["structured"]["map"] = {}
    assert len(parse(dump(d)).fields) == 30


def test_a_field_type_must_be_one_of_those_the_schemas_know():
    assert refusal(lambda d: d["fields"].update(price={"type": "price"})) == (
        "field price: type 'price' is not one of bool, date, datetime, enum, float, host, int, list_str, money, str, url")
    assert refusal(lambda d: d["fields"].update(price={})) == (
        "field price: type None is not one of bool, date, datetime, enum, float, host, int, list_str, money, str, url")
    d = data()
    d["fields"] = {f"f{i}": {"type": t, **({"values": ["a"]} if t == "enum" else {})}
                   for i, t in enumerate(["str", "date", "datetime", "int", "float", "money", "bool", "enum", "url", "host", "list_str"])}
    d["how"]["structured"]["map"] = {}
    assert len(parse(dump(d)).fields) == 11


def test_a_map_may_only_name_declared_fields():
    # the required fields are marked on the fields themselves, so "required is inside the fields" holds by construction;
    # what can still point outside the fields is the map, and a list of required names would be an unknown key
    assert refusal(lambda d: d["how"]["structured"]["map"].update(salary="offers.price")) == (
        "how.structured.map: 'salary' is not a declared field (fields: name, provider, starts, price, language, url)")
    assert refusal(lambda d: d.update(required=["name"])) == (
        "the order: unknown key 'required' (allowed: id, title, question, state, fields, leave_out, keep, where, how, much)")
    assert refusal(lambda d: d["fields"]["name"].update(required="yes")) == "field name: required must be true or false, got 'yes'"


@pytest.mark.parametrize("path", ["a.b.c.d.e.f.g", "", ".name", "a..b", "a b", 5])
def test_a_map_path_is_a_dotted_name_of_at_most_six_parts(path):
    assert refusal(lambda d: d["how"]["structured"]["map"].update(name=path)) == (
        f"how.structured.map.name: {path!r} must be a dotted name of 1 to 6 parts such as offers.price")


def test_a_map_path_of_six_parts_passes():
    d = data()
    d["how"]["structured"]["map"]["name"] = "a.b.c.d.e.f"
    assert parse(dump(d)).how["structured"]["map"]["name"] == "a.b.c.d.e.f"


def test_person_fields_on_is_refused_as_not_built_yet():
    assert refusal(lambda d: d["how"].update(person_fields=True)) == "how.person_fields: on is not built yet; leave it off"
    assert refusal(lambda d: d["how"].update(person_fields="on")) == "how.person_fields: on is not built yet; leave it off"
    assert refusal(lambda d: d["how"].update(person_fields="maybe")) == (
        "how.person_fields must be off (it is not built yet), got 'maybe'")


def test_recipes_takes_on_or_off_and_a_bare_off_is_still_off():
    assert refusal(lambda d: d["how"].update(recipes="maybe")) == "how.recipes must be on or off, got 'maybe'"
    assert "recipes: off" in COURSES and parse(COURSES).how["recipes"] == "off"  # YAML reads a bare off as false: still off
    assert parse(COURSES.replace("recipes: off", "recipes: on")).how["recipes"] == "on"  # and a bare on as true: on


@pytest.mark.parametrize("n", [0, -5, 481, 10_000, 40.5, True, "40", None])
def test_pages_per_day_stays_inside_the_explorers_ceiling(n):
    assert refusal(lambda d: d["much"].update(pages_per_day=n)) == (
        "much.pages_per_day must be a whole number from 1 to 480 (the explorer reads at most 20 pages a run, once an hour), "
        f"got {n!r}")


def test_pages_per_day_of_one_and_of_the_ceiling_pass_and_the_ceiling_is_the_explorers_own():
    for n in (1, 480):
        d = data()
        d["much"]["pages_per_day"] = n
        assert parse(dump(d)).much["pages_per_day"] == n
    from ninshubur import score
    assert orders.MAX_PAGES_PER_DAY == score.PAGES_PER_RUN * 24


@pytest.mark.parametrize("share", [0, 0.0, -0.1, 1.01, 2, True, "0.2", None, float("nan"), float("inf")])
def test_budget_share_is_above_zero_and_at_most_one(share):
    assert refusal(lambda d: d["much"].update(budget_share=share)) == (
        f"much.budget_share must be above 0 and at most 1 (a share of the daily byte budget), got {share!r}")


def test_budget_share_of_one_and_of_a_sliver_pass():
    for s in (1, 1.0, 0.001):
        d = data()
        d["much"]["budget_share"] = s
        assert parse(dump(d)).much["budget_share"] == float(s)


@pytest.mark.parametrize("state", ["Running", "stop", "", 3, None])
def test_a_state_key_is_one_of_five(state):
    assert refusal(lambda d: d.update(state=state)) == f"state {state!r} must be one of draft, running, paused, done, stopped"


def test_all_five_states_pass_and_no_state_means_draft():
    for s in orders.STATES:
        d = data()
        d["state"] = s
        assert parse(dump(d)).state == s
    assert parse(COURSES).state == "draft"


# --- the rest of the shape ----------------------------------------------------------------------------------------
def test_an_unknown_key_is_refused_wherever_it_is():
    assert refusal(lambda d: d.update(colour="red")) == (
        "the order: unknown key 'colour' (allowed: id, title, question, state, fields, leave_out, keep, where, how, much)")
    assert refusal(lambda d: d["much"].update(burst=5)) == (
        "much: unknown key 'burst' (allowed: pages_per_day, budget_share, stop, look_again)")
    assert refusal(lambda d: d["where"].update(proxy="x")) == "where: unknown key 'proxy' (allowed: sites, search, sources)"
    assert refusal(lambda d: d["how"].update(code="x")) == "how: unknown key 'code' (allowed: structured, recipes, person_fields)"
    assert refusal(lambda d: d["fields"]["name"].update(path="x")) == (
        "field name: unknown key 'path' (allowed: type, required, values, max, max_items, means_yes, means_no)")


def test_string_and_list_sizes_are_capped_by_what_the_order_may_ask():
    assert refusal(lambda d: d["fields"].update(name={"type": "str", "max": 501})) == (
        "field name: max must be a whole number from 1 to 500, got 501")
    assert refusal(lambda d: d["fields"].update(tags={"type": "list_str", "max_items": 21})) == (
        "field tags: max_items must be a whole number from 1 to 20, got 21")
    assert refusal(lambda d: d["fields"].update(tags={"type": "list_str", "max": 201})) == (
        "field tags: max must be a whole number from 1 to 200, got 201")
    assert refusal(lambda d: d["fields"].update(price={"type": "float", "max": 5})) == (
        "field price: max belongs to types str and list_str only")
    assert refusal(lambda d: d["fields"].update(price={"type": "float", "max_items": 5})) == (
        "field price: max_items belongs to type list_str only")
    assert refusal(lambda d: d["fields"].update(price={"type": "float", "values": ["a"]})) == (
        "field price: values belongs to type enum only")
    assert refusal(lambda d: d["fields"].update(kind={"type": "enum"})) == (
        "field kind: an enum needs values: 1 to 20 different texts of 1 to 40 characters")


def test_a_site_is_a_public_host_or_an_https_url():
    assert parse(dump({**data(), "where": {"sites": ["https://learn.alder.example/courses"]}})).where["sites"] == [
        "https://learn.alder.example/courses"]
    for bad, code in [("127.0.0.1", "url_ip_literal"), ("http://learn.alder.example/", "not_a_host_or_https_url"),
                      ("learn.alder.example/path", "not_a_host_or_https_url"), ("localhost", "url_single_label"),
                      ("https://user@learn.alder.example/", "url_userinfo")]:
        assert refusal(lambda d, bad=bad: d["where"].update(sites=[bad])) == (
            f"where.sites: {bad!r} is not a public host name or https URL ({code})")
    assert refusal(lambda d: d["where"].update(sites=[f"s{i}.alder.example" for i in range(31)])) == "where.sites lists 31; at most 30"


def test_search_terms_and_sources_are_checked():
    assert refusal(lambda d: d["where"].update(search=["x" * 101])) == "where.search must list texts of 1 to 100 characters on one line"
    assert refusal(lambda d: d["where"].update(search=["a"] * 11)) == "where.search lists 11; at most 10"
    assert refusal(lambda d: d["where"].update(sources=["bad id"])) == (
        "where.sources must list source ids (letters, digits, dots, hyphens, underscores)")


def test_the_stop_rule_and_look_again_are_checked():
    assert refusal(lambda d: d["much"]["stop"].update(records=0)) == "much.stop.records must be a whole number from 1 to 1,000,000, got 0"
    assert refusal(lambda d: d["much"]["stop"].update(days=4000)) == "much.stop.days must be a whole number from 1 to 3,650, got 4000"
    assert refusal(lambda d: d["much"]["stop"].update(weeks=2)) == "much.stop: unknown key 'weeks' (allowed: records, days)"
    for bad in ("0d", "7", "7w", "400d", "d", 7):
        assert refusal(lambda d, bad=bad: d["much"].update(look_again=bad)) == (
            f"much.look_again must be a number of hours or days such as 12h or 7d (at most 365d), got {bad!r}")
    d = data()
    del d["much"]["stop"], d["much"]["look_again"]
    o = parse(dump(d))
    assert o.much["stop"] is None and o.much["look_again"] == "7d"


def test_structured_types_are_named_like_schema_org_types():
    assert refusal(lambda d: d["how"]["structured"].update(types=[])) == (
        "how.structured.types must list 1 to 10 type names such as Course (letters and digits)")
    assert refusal(lambda d: d["how"]["structured"].update(types=["bad type"])) == (
        "how.structured.types must list 1 to 10 type names such as Course (letters and digits)")


def test_title_and_question_are_required_text():
    assert refusal(lambda d: d.pop("title")) == "title must be text of 1 to 120 characters, got nothing"
    assert refusal(lambda d: d.update(question="  ")) == "question must be text of 1 to 500 characters without control characters"
    assert refusal(lambda d: d.update(question="x" * 501)) == "question must be text of 1 to 500 characters without control characters"
    assert refusal(lambda d: d.update(title="a\x00b")) == "title must be text of 1 to 120 characters without control characters"


def test_much_must_be_there():
    assert refusal(lambda d: d.pop("much")) == (
        "much.pages_per_day must be a whole number from 1 to 480 (the explorer reads at most 20 pages a run, once an hour), got None")


# --- the file itself ------------------------------------------------------------------------------------------------
def test_a_yaml_alias_a_repeated_key_and_a_non_mapping_are_refused():
    aliased = COURSES.replace("search: [\"free machine learning course\"]", "search: &s [\"free machine learning course\"]").replace(
        "sources: []", "sources: *s")
    with pytest.raises(OrderError, match=r"the file uses a YAML alias"):
        parse(aliased)
    with pytest.raises(OrderError, match=r"is written twice"):
        parse(COURSES + "title: again\n")
    with pytest.raises(OrderError, match=r"the file must be a mapping of keys, got list"):
        parse("- a\n- b\n")
    with pytest.raises(OrderError, match=r"the file is not valid YAML \(line 2\)"):
        parse("id: [unclosed\n")
    with pytest.raises(OrderError, match=r"the file must be a mapping of keys, got nothing"):
        parse("")


def test_a_python_object_tag_is_refused_not_run():
    with pytest.raises(OrderError, match=r"not valid YAML"):
        parse(COURSES.replace("title: Free machine-learning courses", "title: !!python/object/apply:os.getcwd []"))


def test_a_file_over_64_kb_is_refused():
    with pytest.raises(OrderError, match=r"the file is over 65,536 bytes"):
        parse(COURSES + "# " + "x" * 70_000 + "\n")


# --- the folder ----------------------------------------------------------------------------------------------------
def put(home, oid: str, text: str) -> None:
    (home / "orders").mkdir(parents=True, exist_ok=True)
    (home / "orders" / f"{oid}.yaml").write_text(text, encoding="utf-8")


def test_load_reads_the_file_named_for_the_id(tmp_path):
    put(tmp_path, "courses-ml", COURSES)
    assert orders.load(tmp_path, "courses-ml").title == "Free machine-learning courses"
    with pytest.raises(OrderError, match=r"courses-nope.yaml cannot be opened"):
        orders.load(tmp_path, "courses-nope")


def test_an_id_that_escapes_the_folder_is_refused_before_any_path_is_made(tmp_path):
    for bad in ("../x", "a/b", "..", "/etc/passwd"):
        with pytest.raises(OrderError, match=r"must be 3 to 40 characters"):
            orders.path_for(tmp_path, bad)


def _link(tmp_path):
    (tmp_path / "orders").mkdir()
    real = tmp_path / "real.yaml"
    real.write_text(COURSES)
    try:
        os.symlink(real, tmp_path / "orders" / "linked-one.yaml")
    except OSError as e:  # Windows without the right to make links
        pytest.skip(f"cannot make a symbolic link here ({e.strerror})")


def test_a_link_is_never_read(tmp_path):
    _link(tmp_path)
    with pytest.raises(OrderError, match=r"linked-one.yaml cannot be opened"):
        orders.load(tmp_path, "linked-one")


def test_a_link_is_never_read_where_the_system_has_no_o_nofollow(tmp_path, monkeypatch):
    """Windows has no O_NOFOLLOW; there the link is looked for before the file is opened. Linux stands in by dropping the flag."""
    _link(tmp_path)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    with pytest.raises(OrderError, match=r"linked-one.yaml cannot be opened"):
        orders.load(tmp_path, "linked-one")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are a POSIX notion")
def test_a_pipe_is_never_read(tmp_path):
    (tmp_path / "orders").mkdir()
    os.mkfifo(tmp_path / "orders" / "piped-one.yaml")
    with pytest.raises(OrderError, match=r"piped-one.yaml is not a regular file"):
        orders.load(tmp_path, "piped-one")


def test_a_big_file_is_never_read(tmp_path):
    put(tmp_path, "big-one", COURSES + "# " + "x" * 70_000)
    with pytest.raises(OrderError, match=r"big-one.yaml is over 65,536 bytes"):
        orders.load(tmp_path, "big-one")


def test_load_all_lists_the_good_and_names_the_refused_without_hiding_the_good(tmp_path):
    put(tmp_path, "courses-ml", COURSES)
    put(tmp_path, "broken-one", COURSES.replace("id: courses-ml", "id: broken-one").replace("40", "4000"))
    put(tmp_path, "wrong-name", COURSES)
    good, bad = orders.load_all(tmp_path)
    assert [o.id for o in good] == ["courses-ml"]
    assert set(bad) == {"broken-one.yaml", "wrong-name.yaml"}
    assert "pages_per_day" in bad["broken-one.yaml"] and "wrong-name.yaml but its id is 'courses-ml'" in bad["wrong-name.yaml"]
    assert orders.load_all(tmp_path / "nowhere") == ([], {})


def test_the_parsed_order_does_not_share_state_with_its_input():
    d = data()
    before = copy.deepcopy(d)
    parse(dump(d))
    assert d == before


# --- the write path -------------------------------------------------------------------------------------------------
def lines(home) -> list[dict]:
    p = home / "logs" / "orders.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def edited(**much) -> orders.Order:
    d = data()
    d["much"].update(much)
    return parse(dump(d))


def test_render_reads_back_as_the_same_order_and_looks_like_the_spec():
    o = parse(COURSES)
    text = orders.render(o)
    assert parse(text, file_id="courses-ml") == o
    assert "  name: {type: str, required: true}" in text and "  price: {type: float}" in text
    assert "  sites: [learn.alder.example, courses.birchwood.example]" in text
    assert "  recipes: off\n  person_fields: off\n" in text
    assert text.splitlines()[0].startswith("# An order for Ninshubur")


def test_apply_writes_the_file_one_audit_line_and_nothing_else(tmp_path):
    o = parse(COURSES)
    out = orders.preview(o, home=tmp_path)
    assert out.code == 2 and not out.refusals and out.before == "" and "+id: courses-ml" in out.diff
    assert not (tmp_path / "orders").exists() and not (tmp_path / "logs").exists()  # a preview writes nothing
    out = orders.apply(o, home=tmp_path, expect="", now=NOW, note="first try")
    assert out.code == 0 and out.record["id"] == 1
    assert orders.load(tmp_path, "courses-ml") == o
    got = lines(tmp_path)
    assert len(got) == 1
    assert got[0] == {"id": 1, "ts": got[0]["ts"], "event": "apply", "order": "courses-ml", "file": "courses-ml.yaml",
                      "state": "draft", "before": None, "after": out.after, "note": "first try"}
    assert "Free machine-learning" not in json.dumps(got) and "alder" not in json.dumps(got)  # no order text in the log
    assert sorted(p.name for p in (tmp_path / "orders").iterdir()) == ["courses-ml.yaml"]  # no temp file left
    if os.name == "posix":
        assert (tmp_path / "orders" / "courses-ml.yaml").stat().st_mode & 0o777 == 0o600


def test_a_change_keeps_a_backup_and_one_line_each_and_the_same_order_again_writes_nothing(tmp_path):
    first = parse(COURSES)
    orders.apply(first, home=tmp_path, now=NOW)
    assert orders.apply(first, home=tmp_path, now=NOW).nothing is True
    assert len(lines(tmp_path)) == 1
    second = edited(pages_per_day=60)
    out = orders.apply(second, home=tmp_path, now=NOW)
    assert out.code == 0 and out.record["id"] == 2 and out.record["before"] == orders.preview(first, home=tmp_path).after
    assert "-  pages_per_day: 40" in out.diff and "+  pages_per_day: 60" in out.diff
    assert orders.load(tmp_path, "courses-ml").much["pages_per_day"] == 60
    assert (tmp_path / "backups" / "orders" / "2.yaml").read_bytes() == orders.render(first).encode()
    assert [r["id"] for r in lines(tmp_path)] == [1, 2]


def test_undoing_a_met_stop_rule_runs_the_order_again_from_the_undo_and_it_is_not_set_done_at_once(tmp_path):
    # An undo line used to log no state, so the stretch kept its first start, the stop rule stayed met and the next
    # `order list` or explorer run set the order done again: the undo silently did nothing.
    t0 = 1_796_000_000.0
    d = orders.skeleton("abc-order").to_data()
    d["much"]["stop"] = {"days": 1}
    o = orders.parse(yaml.safe_dump(d), file_id="abc-order")
    orders.apply(o, home=tmp_path, now=t0, expect="")
    orders.apply(orders.with_state(o, "running"), home=tmp_path, now=t0)
    assert [x.id for x, _, _ in orders.finish_met(tmp_path, t0 + 2 * 86400)] == ["abc-order"]
    assert orders.load(tmp_path, "abc-order").state == "done"
    u = orders.undo(home=tmp_path, now=t0 + 2 * 86400 + 60)
    assert u.code == 0 and u.record["state"] == "running"
    back = orders.load(tmp_path, "abc-order")
    assert back.state == "running" and orders.running_since(tmp_path, back) == t0 + 2 * 86400 + 60
    assert orders.stop_met(back, tmp_path, t0 + 2 * 86400 + 61) is None and orders.finish_met(tmp_path, t0 + 2 * 86400 + 61) == []
    assert orders.stop_met(back, tmp_path, t0 + 3 * 86400 + 60) is not None   # a day after the undo the rule is met again


def test_a_change_that_lands_while_a_stop_rule_is_judged_is_kept_and_the_done_write_is_refused(tmp_path, monkeypatch):
    # finish_met loaded the order, judged its rule (reading every hand-off file kept), then wrote "done" with no expect: an edit
    # made in between was replaced by the stale content plus done.
    t0 = 1_796_000_000.0
    d = orders.skeleton("abc-order").to_data()
    d["much"]["stop"] = {"days": 1}
    o = orders.parse(yaml.safe_dump(d), file_id="abc-order")
    orders.apply(o, home=tmp_path, now=t0, expect="")
    orders.apply(orders.with_state(o, "running"), home=tmp_path, now=t0)
    edited = orders.edited(orders.load(tmp_path, "abc-order"), ["much.pages_per_day=7"])
    real = orders.stop_met

    def judged_while_edited(order, home, now):
        orders.apply(edited, home=home, now=now)          # a person's `order edit … --yes` lands here
        return real(order, home, now)
    monkeypatch.setattr(orders, "stop_met", judged_while_edited)
    [(_, why, res)] = orders.finish_met(tmp_path, t0 + 2 * 86400)
    assert why and res.code != 0 and res.refusals
    kept = orders.load(tmp_path, "abc-order")
    assert kept.state == "running" and kept.much["pages_per_day"] == 7


def test_an_undo_logged_without_a_state_starts_the_stretch_again(tmp_path):
    t0 = 1_796_000_000.0
    o = orders.skeleton("abc-order")
    orders.apply(o, home=tmp_path, now=t0, expect="")
    orders.apply(orders.with_state(o, "running"), home=tmp_path, now=t0)
    orders.apply(orders.with_state(o, "paused"), home=tmp_path, now=t0 + 10)
    orders.undo(home=tmp_path, now=t0 + 20)
    log = tmp_path / orders.AUDIT
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    lines[-1].pop("state")
    log.write_text("".join(json.dumps(x) + "\n" for x in lines))
    assert orders.running_since(tmp_path, orders.load(tmp_path, "abc-order")) == t0 + 20


def test_undo_puts_back_the_earlier_file_and_undoing_a_new_file_removes_it(tmp_path):
    first = parse(COURSES)
    orders.apply(first, home=tmp_path, now=NOW)
    orders.apply(edited(pages_per_day=60), home=tmp_path, now=NOW)
    out = orders.undo(home=tmp_path, now=NOW)
    assert out.code == 0 and out.target == 2 and out.record["event"] == "undo" and out.record["undoes"] == 2
    assert orders.load(tmp_path, "courses-ml") == first
    out = orders.undo(home=tmp_path, now=NOW)  # the latest apply that is not undone is now #1: the order was new
    assert out.code == 0 and out.target == 1
    assert not (tmp_path / "orders" / "courses-ml.yaml").exists()
    assert [(r["id"], r["event"]) for r in lines(tmp_path)] == [(1, "apply"), (2, "apply"), (3, "undo"), (4, "undo")]
    out = orders.undo(home=tmp_path, now=NOW)
    assert out.code == 2 and out.refusals == ["nothing to undo: no order change is logged in logs/orders.jsonl"]
    assert orders.load_running(tmp_path) == []
    orders.apply(first, home=tmp_path, now=NOW)  # written again after being undone: a fresh line, a fresh id
    assert lines(tmp_path)[-1]["id"] == 5 and orders.load(tmp_path, "courses-ml") == first


def test_undo_by_audit_id_and_the_preview_of_an_undo_writes_nothing(tmp_path):
    orders.apply(parse(COURSES), home=tmp_path, now=NOW)
    other = parse(COURSES.replace("courses-ml", "tools-rust"))
    orders.apply(other, home=tmp_path, now=NOW)
    seen = orders.undo(1, home=tmp_path, write=False, now=NOW)
    assert seen.code == 2 and not seen.refusals and seen.target == 1 and "-id: courses-ml" in seen.diff and len(lines(tmp_path)) == 2
    out = orders.undo(1, home=tmp_path, now=NOW)
    assert out.code == 0 and not (tmp_path / "orders" / "courses-ml.yaml").exists() and orders.load(tmp_path, "tools-rust") == other
    assert orders.undo(1, home=tmp_path, now=NOW).refusals == [
        "nothing to undo: change #1 is not logged in logs/orders.jsonl or is already undone"]
    assert orders.undo(9, home=tmp_path, now=NOW).code == 2


def test_undo_is_refused_when_the_file_was_changed_by_hand_since(tmp_path):
    orders.apply(parse(COURSES), home=tmp_path, now=NOW)
    orders.apply(edited(pages_per_day=60), home=tmp_path, now=NOW)
    p = tmp_path / "orders" / "courses-ml.yaml"
    p.write_text(p.read_text() + "# hand edit\n")
    out = orders.undo(home=tmp_path, now=NOW)
    assert out.code == 2 and out.refusals == ["courses-ml.yaml changed since change #2 (by hand or by another tool), so it is not put "
                                              "back; edit it by hand instead"]
    assert len(lines(tmp_path)) == 2


def test_undo_is_refused_when_the_backup_is_gone_or_altered(tmp_path):
    orders.apply(parse(COURSES), home=tmp_path, now=NOW)
    orders.apply(edited(pages_per_day=60), home=tmp_path, now=NOW)
    b = tmp_path / "backups" / "orders" / "2.yaml"
    b.write_text("id: tampered\n")
    assert orders.undo(home=tmp_path, now=NOW).refusals == ["the backup of change #2 does not match its logged hash; nothing is put back"]
    b.unlink()
    assert orders.undo(home=tmp_path, now=NOW).refusals == [
        "the backup of change #2 is missing from backups/orders; nothing can be put back"]
    assert orders.load(tmp_path, "courses-ml").much["pages_per_day"] == 60 and len(lines(tmp_path)) == 2


def test_apply_with_a_stale_preview_writes_nothing(tmp_path):
    orders.apply(parse(COURSES), home=tmp_path, now=NOW)
    seen = orders.preview(edited(pages_per_day=60), home=tmp_path).before
    p = tmp_path / "orders" / "courses-ml.yaml"
    p.write_text(p.read_text() + "# hand edit\n")
    out = orders.apply(edited(pages_per_day=60), home=tmp_path, expect=seen, now=NOW)
    assert out.code == 2 and out.refusals == ["courses-ml.yaml changed since you previewed it; preview again"]
    assert len(lines(tmp_path)) == 1 and orders.load(tmp_path, "courses-ml").much["pages_per_day"] == 40
    assert orders.apply(parse(COURSES), home=tmp_path, expect="", now=NOW).refusals[0].startswith("courses-ml.yaml changed since")


def test_a_failed_rename_is_withdrawn_by_a_failed_line_and_leaves_the_old_file(tmp_path, monkeypatch):
    orders.apply(parse(COURSES), home=tmp_path, now=NOW)
    before = (tmp_path / "orders" / "courses-ml.yaml").read_bytes()

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(orders.os, "replace", boom)
    out = orders.apply(edited(pages_per_day=60), home=tmp_path, now=NOW)
    assert out.code == 1 and "nothing was changed" in out.error and out.record is None
    assert (tmp_path / "orders" / "courses-ml.yaml").read_bytes() == before
    assert [p.name for p in (tmp_path / "orders").iterdir()] == ["courses-ml.yaml"]
    assert lines(tmp_path)[-1] == {"id": 2, "ts": lines(tmp_path)[-1]["ts"], "event": "failed", "of": "apply"}
    monkeypatch.undo()
    assert orders.undo(home=tmp_path, now=NOW).target == 1  # the failed line is not a change: the first apply is the latest


def test_a_write_holding_the_lock_makes_a_second_one_wait_with_a_plain_refusal(tmp_path):
    with orders.exclusive(tmp_path):
        out = orders.apply(parse(COURSES), home=tmp_path, now=NOW)
        assert out.code == 2 and out.refusals[0].startswith("another order write is running")
        assert orders.undo(home=tmp_path, now=NOW).refusals[0].startswith("another order write is running")
    assert not (tmp_path / "orders" / "courses-ml.yaml").exists()


def test_load_running_returns_only_running_orders(tmp_path):
    states = {"draft-one": "draft", "run-one": "running", "paused-one": "paused", "done-one": "done", "stopped-one": "stopped",
              "run-two": "running"}
    for oid, st in states.items():
        d = data()
        d["id"], d["state"] = oid, st
        orders.apply(parse(dump(d)), home=tmp_path, now=NOW)
    (tmp_path / "orders" / "junk-one.yaml").write_text("id: junk-one\nstate: running\n")  # refused, so never "running"
    assert [o.id for o in orders.load_running(tmp_path)] == ["run-one", "run-two"]
    assert len(lines(tmp_path)) == 6


def test_an_order_write_changes_only_its_own_files(tmp_path):
    for name in ("config.yaml", "policy.yaml", "profiles.yaml", "sources.yaml"):
        (tmp_path / name).write_text(f"# {name}\nbudgets: {{daily_bytes: 50000000}}\n")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "fetch.jsonl").write_text('{"x": 1}\n')

    def snapshot() -> dict[str, bytes]:
        return {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}

    before = snapshot()
    orders.apply(parse(COURSES), home=tmp_path, now=NOW)
    orders.apply(edited(pages_per_day=60), home=tmp_path, now=NOW)
    orders.undo(home=tmp_path, now=NOW)
    orders.undo(home=tmp_path, now=NOW)
    after = snapshot()
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed == {"logs/orders.jsonl", "backups/orders/2.yaml"}  # the order's file was made and then unmade by the two undos
    assert all(after[k] == before[k] for k in before)                  # config, policy, profiles, sources and the fetch log: byte for byte


# --- the schema an order registers (G29 applies unchanged) -------------------------------------------------------------
@pytest.fixture
def registered():
    o = parse(COURSES)
    sid = orders.register(o)
    yield sid
    schemas.unregister_order(o.id)


def test_an_order_registers_order_id_v1_and_the_registry_still_loads(registered):
    assert registered == "order.courses-ml.v1"
    assert registered in schemas.check_registry()
    s = schemas.get_schema(registered)
    assert s["required"] == ["name", "url"] and s["max_items"] == 1
    assert s["fields"]["name"] == {"type": "str", "max": 200, "text": True}
    assert s["fields"]["price"] == {"type": "float"} and s["fields"]["starts"] == {"type": "date"}
    schemas.unregister_order("courses-ml")
    assert registered not in schemas.SCHEMAS
    schemas.unregister_order("courses-ml")  # twice is fine


def test_an_undeclared_key_is_dropped_by_the_projection(registered):
    rec = {"name": "Intro to ML", "url": "https://learn.alder.example/ml", "price": "0", "salary": "999", "email": "a@b.example",
           "_taint": ["x"]}
    p = schemas.project(rec, schemas.get_schema(registered), NOW)
    assert len(p.rows) == 1
    row = p.rows[0]
    assert set(row) == {"name", "url", "price", "_taint", "_severity"}
    assert row["price"] == 0.0 and row["_taint"] == ()   # a key the order does not declare, and a forged taint field, never get in


def test_a_long_string_and_a_long_list_are_capped(registered, monkeypatch):
    monkeypatch.setattr(orders, "ENFORCE_LINE_FIT", False)   # the storage cap holds on its own, whatever the line check let through
    rec = {"name": "n" * 5000, "url": "https://learn.alder.example/ml", "language": "l" * 900}
    row = schemas.project(rec, schemas.get_schema(registered), NOW).rows[0]
    assert len(row["name"]) == 200 and len(row["language"]) == 200
    d = data()
    d["fields"]["tags"] = {"type": "list_str"}
    d["fields"]["notes"] = {"type": "str", "max": 500}
    d["fields"]["short"] = {"type": "list_str", "max": 5, "max_items": 2}
    o = parse(dump(d))
    sid = orders.register(o)
    try:
        row = schemas.project({"name": "x", "url": "https://learn.alder.example/ml", "tags": [f"t{i}" * 40 for i in range(50)],
                               "notes": "z" * 9000, "short": ["abcdefgh", "b", "c"]}, schemas.get_schema(sid), NOW).rows[0]
    finally:
        schemas.unregister_order(o.id)
    assert len(row["tags"]) == 10 and all(len(t) <= 100 for t in row["tags"])
    assert len(row["notes"]) == 500
    assert row["short"] == ["abcde", "b"]


def test_a_record_without_a_required_field_is_dropped_and_a_bad_value_is_not_coerced(registered):
    s = schemas.get_schema(registered)
    for rec in ({"url": "https://learn.alder.example/ml"}, {"name": "ok", "url": "http://127.0.0.1/x"}):
        p = schemas.project(rec, s, NOW)
        assert p.rows == [] and p.dropped_rows == 1
    assert schemas.project([{"name": "a", "url": "https://learn.alder.example/a"}] * 2, s, NOW).findings[0].code == "too_many_items"
    row = schemas.project({"name": "ok", "url": "https://learn.alder.example/ml", "price": "free", "starts": "someday"}, s, NOW).rows[0]
    assert "price" not in row and "starts" not in row


def test_an_orders_date_may_be_of_any_year_and_an_adapters_schema_keeps_its_window(registered):
    # five years back to three ahead is when a job board or a feed posts; an order may ask when something was built
    def starts(text, schema):
        rows = schemas.project({"name": "ok", "url": "https://learn.alder.example/ml", "starts": text}, schema, NOW).rows
        return rows[0].get("starts")
    s = schemas.get_schema(registered)
    for text in ("1874-06-01", "2024-05-04", "2061-07-28"):
        assert starts(text, s) == schemas.parse_when(text)
    assert starts("someday", s) is None
    assert not any("any_date" in v for k, v in schemas.SCHEMAS.items() if not k.startswith("order."))
    assert starts("1874-06-01", {k: v for k, v in s.items() if k != "any_date"}) is None


def test_an_order_cannot_register_over_an_adapters_schema_or_with_a_bad_id():
    before = dict(schemas.SCHEMAS)
    for bad in ("provider_model.v1", "../x", "Bad", "ab", "x" * 41, None):
        with pytest.raises(schemas.SchemaError):
            schemas.register_order(bad, {"name": {"type": "str"}})
    assert schemas.SCHEMAS == before
    schemas.unregister_order("provider_model.v1")
    assert schemas.SCHEMAS == before


def test_the_audit_file_has_exactly_one_line_per_write(tmp_path):
    o = parse(COURSES)
    orders.apply(o, home=tmp_path, now=NOW)
    orders.apply(o, home=tmp_path, now=NOW)                      # nothing to change: no line
    orders.preview(edited(pages_per_day=9), home=tmp_path)        # a preview: no line
    orders.apply(edited(pages_per_day=9), home=tmp_path, now=NOW)
    orders.undo(home=tmp_path, now=NOW, write=False)              # a preview of undo: no line
    orders.undo(home=tmp_path, now=NOW)
    assert [(r["id"], r["event"]) for r in lines(tmp_path)] == [(1, "apply"), (2, "apply"), (3, "undo")]


# --- what has to fit: one hand-off line, and the sandbox's request line (REVIEW.md, Questions, for the switch) -----------------------
def str_fields(*sizes: int, names: str = "abcdefgh") -> dict:
    return {names[i]: {"type": "str", "max": m} for i, m in enumerate(sizes)}


def test_the_room_is_the_line_less_an_envelope_sized_from_the_frontiers_url_limit():
    from ninshubur.explorer.extract import HANDOFF_MAX_LINE, LINE_ENVELOPE
    from ninshubur.explorer.frontier import Limits
    assert Limits().max_url_len == 512
    assert orders.line_room() == HANDOFF_MAX_LINE - (LINE_ENVELOPE - 2048 + 512) == 2621    # the cycle's own drop still uses 2,048 (1,085)


def test_the_bound_counts_one_byte_a_character_quotes_keys_commas_and_braces():
    # {"a": "<100>", "b": "<167>"} written as json.dumps writes it: 2 braces, 2 keys of 3 bytes, 2 colons+spaces, 1 comma+space,
    # 2 values of 2 quotes + 1 byte a character
    worst, each = orders.line_bound(str_fields(100, 167))
    assert each == {"a": 3 + 2 + 2 + 100, "b": 3 + 2 + 2 + 167}
    assert worst == 2 + sum(each.values()) + 2 == 285
    assert len(json.dumps({"a": "x" * 100, "b": "x" * 167}, ensure_ascii=False).encode()) == 285       # the bound is reached for ASCII


def test_the_other_types_have_their_own_worst_cases():
    f = {"d": {"type": "date"}, "h": {"type": "host"}, "u": {"type": "url"}, "e": {"type": "enum", "values": ["x", "long-one"]},
         "l": {"type": "list_str", "max_items": 3, "max": 10}, "b": {"type": "bool"}, "i": {"type": "int"}, "n": {"type": "float"}}
    _, each = orders.line_bound(f)
    assert each == {"d": 3 + 2 + 42, "h": 3 + 2 + 255, "u": 3 + 2 + 502, "e": 3 + 2 + 10, "l": 3 + 2 + (2 + 3 * 12 + 4), "b": 3 + 2 + 5,
                    "i": 3 + 2 + 17, "n": 3 + 2 + 24}


def test_the_example_of_the_spec_fits_and_its_bound_is_a_real_worst_record():
    d = data()
    worst, each = orders.line_bound(d["fields"])
    assert worst == 1244 <= orders.line_room() and orders.line_fit(d["fields"]) is None
    assert parse(COURSES).id == "courses-ml"
    record = {"name": "n" * 200, "provider": "p" * 200, "starts": "s" * 40, "price": -1.2345678901234567e+17, "language": "l" * 200,
              "url": "u" * 500}
    assert len(json.dumps(record, ensure_ascii=False).encode()) == worst - 1     # the float is counted at 24 characters, its longest is 23
    assert each == {"name": 210, "provider": 214, "starts": 52, "price": 33, "language": 214, "url": 509}


def test_one_byte_under_the_line_loads_and_one_byte_over_is_refused_with_the_line():
    room = orders.line_room()
    d = data()
    d["how"] = {"recipes": "off", "person_fields": "off"}
    d["fields"] = str_fields(500, 500, 500, 500, 500, 67, names="abcdef")        # 6 one-letter keys: 9 * 6 + 2,567
    assert orders.line_bound(d["fields"])[0] == room == 2621
    assert parse(dump(d)).id == "courses-ml"                                     # at the line: loads
    d["fields"] = {**str_fields(500, 500, 500, 500, 500, names="abcde"), "fg": {"type": "str", "max": 67}}   # one byte more: a longer key
    assert orders.line_bound(d["fields"])[0] == room + 1
    with pytest.raises(OrderError) as e:
        parse(dump(d))
    msg = str(e.value)
    assert "1 over the 2,621 that fit" in msg and "shrink a (507 bytes)" in msg and "\n" not in msg
    d["fields"]["fg"]["max"] = 66
    assert parse(dump(d))


def test_the_refusal_names_the_fields_to_shrink_largest_first():
    msg = refusal(lambda d: d["fields"].update(tags={"type": "list_str", "max_items": 20, "max": 200}))
    assert "the declared fields can take up to 5,334 bytes" in msg and "2,713 over the 2,621 that fit" in msg
    assert "shrink tags (4,088 bytes)" in msg and "counting 1 byte a character" in msg


def test_the_switch_is_on():
    assert orders.ENFORCE_LINE_FIT is True


def sent(structured: dict) -> dict:
    """The whole how block the cycle sends for an order with this structured part (``OrderRead.of(order).how``)."""
    return {"structured": structured, "recipes": "off", "person_fields": "off"}


def how_of(nbytes: int) -> dict:
    """An order's ``how.structured`` block whose request line, with the whole how block the cycle sends, is exactly ``nbytes``
    long: n map paths of four 59-character parts and a last part of
    1 to 60 characters (60 is the most a part may have); the last parts make up the difference (seven fields are declared for them)."""
    seg = "a" * 59

    def made(ks: list[int]) -> dict:
        return {"types": ["Course"], "map": {f"f{i}": ".".join([seg] * 4 + ["a" * k]) for i, k in enumerate(ks)}}
    for n in range(1, 8):
        if orders.request_bytes(sent(made([1] * n))) <= nbytes <= orders.request_bytes(sent(made([60] * n))):
            ks, left = [1] * n, nbytes - orders.request_bytes(sent(made([1] * n)))
            for i in range(n):
                step = min(59, left)
                ks[i] += step
                left -= step
            return made(ks)
    raise AssertionError("no how of that size can be made")


def with_how(how: dict) -> str:
    d = data()
    d["fields"] = {f"f{i}": {"type": "str", "max": 10} for i in range(7)}
    d["how"] = {"structured": how, "recipes": "off", "person_fields": "off"}
    return dump(d)


def test_the_request_line_one_byte_under_the_sandbox_header_loads_and_one_over_is_refused():
    from ninshubur.explorer.sandbox import MAX_HEADER
    under = how_of(MAX_HEADER - 1)
    assert orders.request_bytes(sent(under)) == MAX_HEADER - 1 and parse(with_how(under))      # one byte under: loads
    at = how_of(MAX_HEADER)
    assert orders.request_bytes(sent(at)) == MAX_HEADER and parse(with_how(at))                # exactly the header: loads
    over = how_of(MAX_HEADER + 1)
    with pytest.raises(OrderError) as e:
        parse(with_how(over))
    assert str(e.value) == (f"how.structured makes the sandbox's request line up to {MAX_HEADER + 1:,} bytes, 1 over the {MAX_HEADER:,} it reads "
                            "(with a 2,048-character URL); shrink how: fewer types or mapped fields, or shorter paths")


def test_the_request_line_bound_is_the_line_the_sandbox_writes():
    # measured on the how block the cycle really sends for a loaded order, not on its structured part (that was 58 bytes short,
    # so an order up to 58 bytes over the sandbox's header loaded and then read every page without its how)
    from ninshubur.explorer.cycle import OrderRead
    from ninshubur.explorer.sandbox import MAX_HEADER
    from ninshubur.fetch import HARD_CAP
    for nbytes in (MAX_HEADER - 1, MAX_HEADER):
        how = OrderRead.of(parse(with_how(how_of(nbytes)))).how
        line = json.dumps({"url": "u" * 2048, "content_type": "c" * orders.CONTENT_TYPE_WORST, "max_bytes": HARD_CAP, "how": how}).encode() + b"\n"
        assert orders.request_bytes(how) == len(line) == nbytes


def test_the_order_of_the_spec_fits_the_request_line():
    assert orders.request_bytes(parse(dump(data())).how) < 4096


def test_the_stretches_an_order_ran_come_from_the_audit_log(home):
    def line(n, state, t, oid="a", event="apply", **kw):
        ts = orders.now_iso(NOW + t) if isinstance(t, int) else t
        return {"id": n, "ts": ts, "event": event, "order": oid, "state": state, **kw}
    log = home / orders.AUDIT
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        line(1, "running", 0), line(2, "running", 5), line(3, "paused", 10), line(4, "paused", 12),            # an edit starts and ends nothing
        line(5, "running", 20), {"id": 6, "ts": orders.now_iso(NOW + 21), "event": "failed", "of": "apply"},
        line(6, "paused", 21), line(7, "paused", 30, event="undo", undoes=5),                                  # the pause that failed is skipped
        line(8, "running", "not a time"), line(9, "paused", 50), line(10, "running", 60), line(11, "paused", None),
        line(12, "running", 70),
        line(13, "running", 0, oid="b"), line(14, "stopped", 10, oid="b"), line(15, "running", 20, oid="b"), line(16, "paused", 30, oid="b"),
        line(17, "running", 0, oid="c"), {"id": 18, "ts": orders.now_iso(NOW + 9), "event": "undo", "order": "c"},   # an older log's undo: no state
        line(19, "running", 0, oid=["d"]), {"id": 20, "event": "apply"},
    ]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"id": 21, "ord')
    t = float(int(NOW))
    assert orders.ran_stretches(home) == {"a": [(t, t + 10), (t + 20, t + 30)], "b": [(t + 20, t + 30)], "c": [(t, t + 9)]}


def test_with_no_audit_log_no_order_has_a_stretch(home):
    assert orders.ran_stretches(home) == {}


def test_a_pause_that_failed_does_not_start_the_stop_rule_clock_again_at_the_next_edit(tmp_path, monkeypatch):
    run = orders.with_state(parse(COURSES), "running")                    # stop: {records: 200, days: 30}
    assert orders.apply(run, home=tmp_path, expect="", now=NOW).code == 0
    with monkeypatch.context() as m:
        m.setattr(orders.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError(13, "file in use")))
        out = orders.apply(orders.with_state(run, "paused"), home=tmp_path, now=NOW + 5 * 86400)
    assert out.code == 1 and "nothing was changed" in out.error and orders.load(tmp_path, "courses-ml").state == "running"
    assert orders.running_since(tmp_path, run) == NOW
    renamed = orders.edited(run, ["title=Another title"])
    assert orders.apply(renamed, home=tmp_path, now=NOW + 6 * 86400).code == 0
    assert orders.running_since(tmp_path, renamed) == NOW
    assert orders.stop_met(renamed, tmp_path, NOW + 30 * 86400 - 1) is None and "days" in orders.stop_met(renamed, tmp_path, NOW + 30 * 86400)


def test_a_resume_that_failed_does_not_count_as_the_start_of_the_stretch(tmp_path, monkeypatch):
    run = orders.with_state(parse(COURSES), "running")
    paused = orders.with_state(run, "paused")
    assert orders.apply(run, home=tmp_path, expect="", now=NOW).code == 0
    assert orders.apply(paused, home=tmp_path, now=NOW + 100).code == 0
    with monkeypatch.context() as m:
        m.setattr(orders.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError(13, "file in use")))
        assert orders.apply(run, home=tmp_path, now=NOW + 200).code == 1
    assert orders.apply(run, home=tmp_path, now=NOW + 300).code == 0
    assert orders.running_since(tmp_path, run) == NOW + 300


def test_a_done_that_could_not_be_written_leaves_the_clock_and_the_rule_as_they_were(tmp_path, monkeypatch):
    """The explorer's service may not be able to write the orders folder: it tries at each run, and none of these tries starts the count again."""
    run = orders.with_state(parse(COURSES), "running")
    assert orders.apply(run, home=tmp_path, expect="", now=NOW).code == 0
    with monkeypatch.context() as m:
        m.setattr(orders.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError(13, "read-only")))
        for hour in range(3):
            ((_, why, out),) = orders.finish_met(tmp_path, NOW + 30 * 86400 + hour * 3600)
            assert out.code == 1 and "days" in why
    assert orders.running_since(tmp_path, run) == NOW and orders.running_unmet(tmp_path, NOW + 31 * 86400) == []
    ((_, _, out),) = orders.finish_met(tmp_path, NOW + 31 * 86400)
    assert out.code == 0 and orders.load(tmp_path, "courses-ml").state == "done"
