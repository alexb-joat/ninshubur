# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Hunt round on the recipe store (16 Dec): a damaged audit file, a damaged recipes folder, a held lock, undo past the start, a
recipe whose order is gone, and a seeded loop of store operations checked against a model of the folder."""
from __future__ import annotations

import json
import os
import random
import threading
from pathlib import Path

import pytest

from ninshubur import orders, recipes
from ninshubur.__main__ import main
from tests.conftest import NOW
from tests.test_recipes import HARLOW, ORDER, data, in_process


def put(home: Path, **change) -> recipes.Recipe:
    return recipes.from_data(data(**change))


def audit(home: Path) -> Path:
    return home / recipes.AUDIT


def lines(home: Path) -> list[str]:
    return audit(home).read_text(encoding="utf-8").splitlines()


@pytest.fixture
def r1() -> recipes.Recipe:
    return recipes.from_data(data())


def bump(r: recipes.Recipe, v: int) -> recipes.Recipe:
    return recipes.from_data({**r.to_data(), "version": v})


# -- 1. the audit file ---------------------------------------------------------------------------------------------------------
def test_a_torn_last_audit_line_does_not_swallow_the_next_change(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    with audit(home).open("ab") as f:
        f.write(b'{"id":2,"ts":"2026-')  # a write that was cut off: no closing brace, no newline
    out = recipes.apply(bump(r1, 2), home=home, now=NOW)
    assert out.code == 0
    ids = [r["id"] for r in recipes.read_audit(home)]
    assert ids == [1, 2] or ids == [1, 3], ids  # the new line must be readable on its own
    assert recipes.read_audit(home)[-1]["version"] == 2


def test_invalid_utf8_in_the_audit_file_is_not_a_traceback(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    with audit(home).open("ab") as f:
        f.write(b"\xff\xfe not text\n")
    assert isinstance(recipes.read_audit(home), list)
    out = recipes.apply(bump(r1, 2), home=home, now=NOW)
    assert out.code == 0
    assert recipes.undo(home=home, now=NOW).code in (0, 2)


JUNK = [
    "[]", "3", "null", '"text"', '{"id": "7", "event": "apply"}', '{"id": true, "event": "apply"}', '{"id": -4, "event": "apply"}',
    '{"id": 9, "event": "apply", "recipe": 12}', '{"id": 9, "event": "apply", "recipe": ["a"], "after": 5, "before": 5}',
    '{"id": 9, "event": "undo", "undoes": "x"}', '{"id": 9, "event": "undo", "undoes": 1}', '{"event": "apply"}',
    '{"id": 1e400, "event": "apply"}',
]


@pytest.mark.parametrize("junk", JUNK)
def test_junk_lines_in_the_audit_file_never_crash_a_verb(home, r1, junk):
    audit(home).parent.mkdir(parents=True, exist_ok=True)
    audit(home).write_text(junk + "\n", encoding="utf-8")
    for call in (lambda: recipes.apply(r1, home=home, now=NOW), lambda: recipes.undo(home=home, now=NOW),
                 lambda: recipes.retire(r1.id, home=home, now=NOW), lambda: recipes.undo(1, home=home, now=NOW),
                 lambda: recipes.undo(9, home=home, now=NOW)):
        out = call()
        assert out.code in (0, 1, 2)
    ids = [r["id"] for r in recipes.read_audit(home) if type(r.get("id")) is int]
    assert len(ids) == len(set(ids)) or junk.startswith('{"id": 9') or junk.startswith('{"id": -4')


def test_the_audit_file_being_a_directory_is_a_refusal_not_a_traceback(home, r1):
    audit(home).mkdir(parents=True)
    out = recipes.apply(r1, home=home, now=NOW)
    assert out.code in (1, 2) and not (home / "recipes" / f"{r1.id}.json").exists()


# -- 2. the folder ---------------------------------------------------------------------------------------------------------------
def test_one_bad_file_never_hides_the_good_ones(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    d = home / "recipes"
    (d / "big.json").write_bytes(b"{" + b" " * 20_000)
    (d / "latin.json").write_bytes(b"\xe9\xe8")
    (d / "UPPER.json").write_text("{}")
    (d / ".json").write_text("{}")
    (d / "dir.json").mkdir()
    (d / "link.json").symlink_to(d / r1.id)
    os.symlink(home / "elsewhere", d / "dangling.json")
    (d / "bom.json").write_bytes(b"\xef\xbb\xbf" + recipes.render(r1))
    (d / "mismatch.json").write_bytes(recipes.render(r1))
    if hasattr(os, "mkfifo"):  # named pipes are a POSIX notion
        os.mkfifo(d / "pipe.json")
    good, bad = recipes.scan(home)
    assert [r.id for r in good] == [r1.id]
    assert {"big.json", "latin.json", "UPPER.json", ".json", "dir.json", "link.json", "dangling.json", "bom.json", "mismatch.json",
            *(["pipe.json"] if hasattr(os, "mkfifo") else [])} <= set(bad)
    assert recipes.current(home, r1.order, r1.site, r1.shape) == r1


def test_an_unreadable_recipe_file_is_listed_as_bad(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    p = home / "recipes" / "other-one.json"
    p.write_bytes(recipes.render(r1).replace(b"harlow-open-calls", b"other-one"))
    p.chmod(0)
    try:
        if os.access(p, os.R_OK):
            pytest.skip("this user reads files with mode 0")
        good, bad = recipes.scan(home)
        assert "other-one.json" in bad and [r.id for r in good] == [r1.id]
    finally:
        p.chmod(0o600)


def test_an_unreadable_recipes_folder_is_no_recipe_not_a_traceback(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    d = home / "recipes"
    d.chmod(0)
    try:
        if os.access(d, os.R_OK):
            pytest.skip("this user reads folders with mode 0")
        recipes._SCANNED.clear()
        assert recipes.scan(home) == ([], {}) or isinstance(recipes.scan(home), tuple)
        assert recipes.current(home, r1.order, r1.site, r1.shape) is None
    finally:
        d.chmod(0o700)


def test_the_recipes_folder_being_a_file_or_a_link_is_no_recipe(home, r1, tmp_path):
    (home / "recipes").write_text("not a folder")
    assert recipes.scan(home) == ([], {})
    out = recipes.apply(r1, home=home, now=NOW)
    assert out.code in (1, 2)
    (home / "recipes").unlink()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (home / "recipes").symlink_to(elsewhere)
    assert recipes.scan(home) == ([], {})
    out = recipes.apply(r1, home=home, now=NOW)
    assert out.code in (0, 1, 2)
    if out.code == 0:
        pytest.fail("a recipe was written through a link that replaces the recipes folder")


def test_two_stored_recipes_for_one_order_site_and_shape_are_read_the_same_way_every_time(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    d = home / "recipes"
    (d / "zzz-twin.json").write_bytes(recipes.render(r1).replace(b"harlow-open-calls", b"zzz-twin"))
    (d / "aaa-twin.json").write_bytes(recipes.render(r1).replace(b"harlow-open-calls", b"aaa-twin"))
    first = recipes.current(home, r1.order, r1.site, r1.shape)
    assert first is not None and first.id == "aaa-twin"
    assert recipes.current(home, r1.order, r1.site, r1.shape).id == "aaa-twin"


# -- 3. concurrency --------------------------------------------------------------------------------------------------------------
def test_a_held_lock_refuses_every_write_and_changes_nothing(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    before = {str(p): p.read_bytes() for p in home.rglob("*") if p.is_file()}
    with recipes._exclusive(home):
        for out in (recipes.apply(bump(r1, 2), home=home, now=NOW), recipes.retire(r1.id, home=home, now=NOW),
                    recipes.undo(home=home, now=NOW)):
            assert out.code == 2 and "another recipe write is running" in " ".join(out.refusals)
    after = {str(p): p.read_bytes() for p in home.rglob("*") if p.is_file() and p.name != recipes.LOCK}
    assert {k: v for k, v in before.items() if not k.endswith(recipes.LOCK)} == after


def test_a_held_lock_is_exit_2_on_the_command_line(home, r1, capsys):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    with recipes._exclusive(home):
        assert main(["recipe", "retire", r1.id, "--yes", "--json"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and "another recipe write" in out["error"]


def test_threads_applying_the_same_id_leave_one_winner_and_unique_audit_ids(home, r1):
    results: list[recipes.Outcome] = []

    def go(v: int) -> None:
        results.append(recipes.apply(bump(r1, v), home=home, now=NOW))
    ts = [threading.Thread(target=go, args=(v,)) for v in range(2, 10)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    ids = [r["id"] for r in recipes.read_audit(home)]
    assert len(ids) == len(set(ids))
    stored = recipes.load(home, r1.id)
    done = [o.record["version"] for o in results if o.code == 0]
    assert stored.version == max(done)
    assert all(o.code in (0, 2) for o in results)


# -- 4. undo ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("change", [0, -1, 10**30, 2])
def test_undo_of_a_change_that_does_not_exist_is_refused(home, r1, change):
    out = recipes.undo(change, home=home, now=NOW)
    assert out.code == 2 and "nothing to undo" in out.refusals[0]
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    out = recipes.undo(change if change != 2 else 7, home=home, now=NOW)
    assert out.code == 2


def test_undo_runs_back_to_the_start_and_then_refuses_each_time(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    for v in (2, 3, 4):
        assert recipes.apply(bump(r1, v), home=home, now=NOW).code == 0
    seen = []
    for _ in range(4):
        out = recipes.undo(home=home, now=NOW)
        assert out.code == 0, out.refusals
        seen.append(recipes.load(home, r1.id).version if (home / "recipes" / f"{r1.id}.json").exists() else 0)
    assert seen == [3, 2, 1, 0]
    for _ in range(3):
        assert recipes.undo(home=home, now=NOW).code == 2
    assert not (home / "recipes" / f"{r1.id}.json").exists()


def test_an_undone_change_cannot_be_undone_twice_and_a_deleted_file_blocks_undo(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    assert recipes.apply(bump(r1, 2), home=home, now=NOW).code == 0
    assert recipes.undo(2, home=home, now=NOW).code == 0
    assert recipes.undo(2, home=home, now=NOW).code == 2
    (home / "recipes" / f"{r1.id}.json").unlink()
    out = recipes.undo(1, home=home, now=NOW)
    assert out.code == 2 and "changed since" in out.refusals[0]


def test_a_missing_or_altered_backup_blocks_undo_and_changes_nothing(home, r1):
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    assert recipes.apply(bump(r1, 2), home=home, now=NOW).code == 0
    b = home / recipes.BACKUPS / "2.json"
    keep = b.read_bytes()
    now = (home / "recipes" / f"{r1.id}.json").read_bytes()
    b.write_bytes(keep + b" ")
    assert recipes.undo(home=home, now=NOW).code == 2
    b.unlink()
    assert recipes.undo(home=home, now=NOW).code == 2
    assert (home / "recipes" / f"{r1.id}.json").read_bytes() == now


# -- 5. an order or site that is gone --------------------------------------------------------------------------------------------
def test_a_recipe_whose_order_is_gone_can_still_be_listed_shown_retired_and_undone(home, r1, capsys):
    (home / "orders").mkdir(parents=True, exist_ok=True)
    (home / "orders" / "grant-calls.yaml").write_text(ORDER)
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    (home / "orders" / "grant-calls.yaml").unlink()
    for argv in (["list"], ["show", r1.id], ["list", "--json"], ["show", r1.id, "--json"]):
        assert main(["recipe", *argv]) == 0, argv
        capsys.readouterr()
    f = home / "r.yaml"
    f.write_text(HARLOW)
    page = home / "p.html"
    page.write_text("<p>x</p>")
    assert main(["recipe", "check", str(f), "--page", str(page), "--url", "https://fund.harlow.example/"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "cannot be loaded" in err
    assert main(["recipe", "retire", r1.id, "--yes"]) == 0
    assert main(["recipe", "undo", "--yes"]) == 0
    assert (home / "recipes" / f"{r1.id}.json").exists()


def test_a_cycle_asks_the_store_for_a_recipe_of_an_order_that_is_gone_without_crashing(home, r1):
    from ninshubur.explorer import cycle
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    spec = cycle.OrderRead(how={"recipes": "on", "person_fields": "off", "structured": None}, required=("name",))
    row = {"site": "harlow.example", "order_id": "no-such-order"}
    assert cycle._recipe_for(home, spec, row, "https://fund.harlow.example/") == (None, None)
    row = {"site": "harlow.example", "order_id": r1.order}
    how, rec = cycle._recipe_for(home, spec, row, "https://fund.harlow.example/")
    assert rec is not None and how["recipe"]["id"] == r1.id
    assert cycle._recipe_for(home, spec, {**row, "site": "other.example"}, "https://fund.harlow.example/") == (None, None)
    assert cycle._recipe_for(home, spec, row, "https://evil.example/") == (None, None)
    assert cycle._recipe_for(home, spec, row, "not a url at all") == (None, None)
    assert cycle._recipe_for(home, spec, row, "") == (None, None)
    assert cycle._recipe_for(home, None, row, "https://fund.harlow.example/") == (None, None)
    assert cycle._recipe_for(None, spec, row, "https://fund.harlow.example/") == (None, None)


# -- 12. a model of the store ----------------------------------------------------------------------------------------------------
def test_random_sequences_of_apply_retire_and_undo_match_a_model_of_the_folder(tmp_path):
    rng = random.Random(1216)
    base = recipes.from_data(data())
    for seq in range(60):
        home = tmp_path / f"h{seq}"
        (home / "orders").mkdir(parents=True)
        history: list[tuple[int, bytes | None, bytes | None]] = []  # (change id, before, after) of every change in force
        cur: bytes | None = None
        version = 0
        last_id = 0
        undone: set[int] = set()
        for _ in range(rng.randint(3, 14)):
            op = rng.choice(["apply", "apply", "retire", "undo", "undo_n", "preview"])
            if op == "apply":
                version = max(version, (recipes.load(home, base.id).version if cur else 0)) + rng.randint(1, 3)
                new = recipes.from_data({**base.to_data(), "version": version})
                out = recipes.apply(new, home=home, now=NOW)
                assert out.code == 0, out.refusals
                last_id += 1
                assert out.record["id"] == last_id
                history.append((last_id, cur, recipes.render(new)))
                cur = recipes.render(new)
            elif op == "retire":
                out = recipes.retire(base.id, home=home, now=NOW)
                if cur is None:
                    assert out.code == 2
                else:
                    assert out.code == 0
                    last_id += 1
                    assert out.record["id"] == last_id
                    history.append((last_id, cur, None))
                    cur = None
            elif op == "preview":
                before = (home / "recipes" / f"{base.id}.json").read_bytes() if cur else None
                recipes.apply(recipes.from_data({**base.to_data(), "version": 999}), home=home, now=NOW, write=False)
                recipes.retire(base.id, home=home, now=NOW, write=False)
                recipes.undo(home=home, now=NOW, write=False)
                assert ((home / "recipes" / f"{base.id}.json").read_bytes() if cur else None) == before
            else:
                pending = [h for h in history if h[0] not in undone]
                target = rng.choice(pending) if (op == "undo_n" and pending) else (pending[-1] if pending else None)
                out = recipes.undo(target[0] if op == "undo_n" and target else None, home=home, now=NOW)
                if target is None:
                    assert out.code == 2
                elif target[2] != cur:
                    assert out.code == 2, "the file differs from what that change wrote, so it is not put back"
                else:
                    assert out.code == 0, out.refusals
                    last_id += 1
                    undone.add(target[0])
                    cur = target[1]
            p = home / "recipes" / f"{base.id}.json"
            assert (p.read_bytes() if p.exists() else None) == cur
            ids = [r["id"] for r in recipes.read_audit(home)]
            assert ids == sorted(set(ids)) and (not ids or ids[-1] == last_id)


def test_the_order_loader_and_the_store_agree_on_a_recipe_for_a_real_order(home, r1):
    (home / "orders").mkdir(parents=True, exist_ok=True)
    (home / "orders" / "grant-calls.yaml").write_text(ORDER)
    order = orders.load(home, "grant-calls")
    assert recipes.validate(r1, order, [recipes.PageIn("https://fund.harlow.example/", b"<p>x</p>")], read=in_process).refusals


def test_a_stored_file_too_large_to_be_a_recipe_can_be_retired_and_put_back(home, r1):
    p = home / "recipes" / f"{r1.id}.json"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"x" * 20_000)
    out = recipes.apply(r1, home=home, now=NOW)
    assert out.code == 2 and "retire or fix it first" in out.refusals[0]  # ... so retire must work on it
    out = recipes.retire(r1.id, home=home, now=NOW)
    assert out.code == 0 and not p.exists()
    assert recipes.apply(r1, home=home, now=NOW).code == 0
    assert recipes.undo(home=home, now=NOW).code == 0 and not p.exists()
    assert recipes.undo(home=home, now=NOW).code == 0 and p.read_bytes() == b"x" * 20_000


def test_a_stored_link_is_refused_with_where_to_look_and_a_file_over_a_megabyte_too(home, r1):
    d = home / "recipes"
    d.mkdir(parents=True)
    (d / f"{r1.id}.json").symlink_to(home / "nowhere")
    out = recipes.retire(r1.id, home=home, now=NOW)
    assert out.code == 2 and "by hand" in out.refusals[0]
    (d / f"{r1.id}.json").unlink()
    (d / f"{r1.id}.json").write_bytes(b"x" * (recipes.RETIRE_CAP + 1))
    out = recipes.retire(r1.id, home=home, now=NOW)
    assert out.code == 2 and "by hand" in out.refusals[0]
