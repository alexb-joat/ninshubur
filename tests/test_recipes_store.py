# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The recipe store and ``ninshubur recipe`` (import, list, show, retire, undo, check): every write keeps a backup and one audit line
under the data folder's own ``recipes`` paths, and nothing else is written."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from ninshubur import recipecli, recipes
from ninshubur.__main__ import main
from tests.conftest import NOW
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_recipes import BENCH, HARLOW, HARLOW_PAGE, ORDER, URL, in_process

PAGE = ("--page", str(BENCH / "fund.harlow.example" / "index.html"), "--url", URL)  # the saved page every import is checked on


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(recipes, "_now", lambda: NOW)


@pytest.fixture
def real_sandbox():
    """Asked for by a test that reads its saved pages through the bwrap sandbox; every other test reads them in this process."""


@pytest.fixture(autouse=True)
def reader(request, monkeypatch):
    if "real_sandbox" not in request.fixturenames:
        monkeypatch.setattr(recipecli, "_reader", lambda home: in_process)


@pytest.fixture
def run(capsys):
    def go(*argv: str) -> tuple[int, str, str]:
        code = main(["recipe", *argv])
        cap = capsys.readouterr()
        return code, cap.out + cap.err, cap.err  # a refusal goes to stderr, as for every verb; --json puts it on stdout
    return go


@pytest.fixture
def setup(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    """The order on disk, and the bench's Harlow recipe as a file to import."""
    (home / "orders").mkdir(parents=True, exist_ok=True)
    (home / "orders" / "grant-calls.yaml").write_text(ORDER)
    f = tmp_path / "harlow.yaml"
    f.write_text(HARLOW)
    return home, f


def files(home: Path) -> dict[str, bytes]:
    return {p.relative_to(home).as_posix(): p.read_bytes() for p in sorted(home.rglob("*")) if p.is_file()}


def bump(f: Path, version: int) -> None:
    f.write_text(f.read_text().replace("version: 1", f"version: {version}"))


def test_import_without_yes_shows_the_write_and_writes_nothing(setup, run):
    home, f = setup
    before = files(home)
    code, out, _ = run("import", str(f), *PAGE)
    assert code == 2 and "would write recipes/harlow-open-calls.json" in out and "--yes" in out
    assert files(home) == before


def test_import_writes_the_recipe_one_audit_line_and_nothing_else(setup, run):
    home, f = setup
    before = files(home)
    code, out, err = run("import", str(f), *PAGE, "--yes")
    assert code == 0, err
    after = files(home)
    changed = {k for k in after if before.get(k) != after[k]}
    assert changed == {"recipes/harlow-open-calls.json", "logs/recipes.jsonl"}
    [line] = recipes.read_audit(home)
    assert line["event"] == "apply" and line["verb"] == "import" and line["recipe"] == "harlow-open-calls" and line["before"] is None
    assert set(line) == {"id", "ts", "event", "verb", "recipe", "order", "file", "version", "before", "after"}
    stored = recipes.load(home, "harlow-open-calls")
    assert stored == recipes.parse(HARLOW).with_provenance(pages=[hashlib.sha256(HARLOW_PAGE).hexdigest()], agreement=(1, 1))


def test_a_new_version_keeps_the_old_file_as_its_backup_and_undo_puts_it_back(setup, run):
    home, f = setup
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    first = (home / "recipes" / "harlow-open-calls.json").read_bytes()
    code, out, _ = run("import", str(f), *PAGE, "--yes")
    assert code == 2 and "version 1 is not above the current version 1" in out
    bump(f, 2)
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    assert (home / "backups" / "recipes" / "2.json").read_bytes() == first
    assert recipes.load(home, "harlow-open-calls").version == 2
    code, out, _ = run("undo", "--yes")
    assert code == 0
    assert (home / "recipes" / "harlow-open-calls.json").read_bytes() == first
    assert [r["event"] for r in recipes.read_audit(home)] == ["apply", "apply", "undo"]


def test_retire_removes_the_recipe_with_a_backup_and_undo_brings_it_back(setup, run):
    home, f = setup
    run("import", str(f), *PAGE, "--yes")
    kept = (home / "recipes" / "harlow-open-calls.json").read_bytes()
    code, out, _ = run("retire", "harlow-open-calls")
    assert code == 2 and (home / "recipes" / "harlow-open-calls.json").exists()
    assert run("retire", "harlow-open-calls", "--yes")[0] == 0
    assert not (home / "recipes" / "harlow-open-calls.json").exists()
    assert (home / "backups" / "recipes" / "2.json").read_bytes() == kept
    assert recipes.current(home, "grant-calls", "harlow.example", "/") is None
    assert run("undo", "--yes")[0] == 0
    assert recipes.current(home, "grant-calls", "harlow.example", "/").id == "harlow-open-calls"


def test_undo_is_refused_when_the_file_was_changed_by_hand_since(setup, run):
    home, f = setup
    run("import", str(f), *PAGE, "--yes")
    p = home / "recipes" / "harlow-open-calls.json"
    p.write_text(p.read_text().replace('"version": 1', '"version": 9'))
    code, out, _ = run("undo", "--yes")
    assert code == 2 and "changed since" in out


def test_a_second_recipe_for_the_same_order_site_and_shape_is_refused(setup, run, tmp_path):
    home, f = setup
    run("import", str(f), *PAGE, "--yes")
    g = tmp_path / "other.yaml"
    g.write_text(HARLOW.replace("id: harlow-open-calls", "id: harlow-other"))
    code, out, _ = run("import", str(g), *PAGE, "--yes")
    assert code == 2 and "harlow-open-calls already reads grant-calls on harlow.example, shape /" in out


def test_import_refuses_a_recipe_for_an_order_that_does_not_exist(home, run, tmp_path):
    f = tmp_path / "r.yaml"
    f.write_text(HARLOW)
    code, out, _ = run("import", str(f), *PAGE, "--yes")
    assert code == 2 and "grant-calls" in out and not (home / "recipes").exists()


def test_import_refuses_a_bad_file_with_one_plain_line(setup, run, tmp_path):
    home, _ = setup
    g = tmp_path / "bad.yaml"
    g.write_text(HARLOW + "script: run\n")
    code, out, _ = run("import", str(g), *PAGE, "--yes")
    assert code == 2 and "unknown key 'script'" in out
    assert not (home / "recipes").exists()


def test_list_and_show_read_and_every_verb_takes_json(setup, run):
    home, f = setup
    code, out, _ = run("import", str(f), *PAGE, "--yes", "--json")
    assert code == 0 and json.loads(out)["written"] is True
    code, out, _ = run("list", "--json")
    [row] = json.loads(out)["recipes"]
    assert row == {"id": "harlow-open-calls", "order": "grant-calls", "site": "harlow.example", "shape": "/", "version": 1,
                   "by": "hand", "agreement": "1/1"}
    code, out, _ = run("list")
    assert "harlow-open-calls" in out and "grant-calls" in out
    code, out, _ = run("show", "harlow-open-calls", "--json")
    assert json.loads(out)["recipe"]["id"] == "harlow-open-calls"
    code, out, _ = run("show", "nothing-here")
    assert code == 2
    assert json.loads(run("retire", "harlow-open-calls", "--json")[1])["written"] is False
    assert json.loads(run("undo", "--json")[1])["written"] is False


@needs_bwrap
def test_import_with_pages_records_their_hashes_and_agreement_and_no_page_text(setup, run, tmp_path, real_sandbox):
    home, f = setup
    saved = tmp_path / "harlow.html"
    saved.write_bytes(HARLOW_PAGE)
    code, out, err = run("import", str(f), "--page", str(saved), "--url", URL, "--yes")
    assert code == 0, out + err
    r = recipes.load(home, "harlow-open-calls")
    assert r.provenance["pages"] == [{"sha256": hashlib.sha256(HARLOW_PAGE).hexdigest()}]
    assert r.provenance["n"] == 1 and r.provenance["agreement"] == "1/1"
    stored = (home / "recipes" / "harlow-open-calls.json").read_text()
    assert "Community Orchard" not in stored and "Village Hall" not in stored


@needs_bwrap
def test_check_reads_a_saved_page_through_the_sandbox_and_prints_each_field(setup, run, tmp_path, real_sandbox):
    home, f = setup
    saved = tmp_path / "harlow.html"
    saved.write_bytes(HARLOW_PAGE)
    before = files(home)
    code, out, err = run("check", str(f), "--page", str(saved), "--url", URL)
    assert code == 0, out + err
    assert "name: Community Orchard Grant" in out and "amount: 5000" in out and "deadline: 2027-06-10" in out
    assert files(home) == before
    code, out, _ = run("check", str(f), "--page", str(saved), "--url", URL, "--json")
    assert json.loads(out)["pages"][0]["records"][1]["name"] == "Village Hall Roof Grant"


def test_check_needs_a_page_and_an_address(setup, run):
    _, f = setup
    with pytest.raises(SystemExit):
        main(["recipe", "check", str(f)])


def test_recipe_files_are_read_only_as_regular_files(setup, run, tmp_path):
    home, f = setup
    run("import", str(f), *PAGE, "--yes")
    p = home / "recipes" / "harlow-open-calls.json"
    target = tmp_path / "elsewhere.json"
    target.write_bytes(p.read_bytes())
    p.unlink()
    os.symlink(target, p)
    with pytest.raises(recipes.RecipeError):
        recipes.load(home, "harlow-open-calls")
    assert recipes.current(home, "grant-calls", "harlow.example", "/") is None


@needs_bwrap
def test_the_bench_recipes_import_against_the_bench_orders(home, run, real_sandbox):
    (home / "orders").mkdir(parents=True, exist_ok=True)
    for name in ("grant-calls", "papers"):
        text = (BENCH / "orders" / f"{name}.yaml").read_text().replace("recipes: off", "recipes: on")
        (home / "orders" / f"{name}.yaml").write_text(text)
    pages = {"harlow-open-calls": "fund.harlow.example", "quenby-latest": "journal.quenby.example"}  # each checked on its page
    for p in sorted((BENCH / "recipes").glob("*.yaml")):
        host = pages[p.stem]
        code, out, err = run("import", str(p), "--page", str(BENCH / host / "index.html"), "--url", f"https://{host}/", "--yes")
        assert code == 0, out + err
    assert {r.id: r.provenance["agreement"] for r in recipes.load_all(home)} == {"harlow-open-calls": "1/1", "quenby-latest": "1/1"}


def test_import_without_a_saved_page_is_refused_and_writes_nothing(setup, run):
    """A recipe is stored only after it read at least one saved page: one never checked against a page would say agreement 0/0."""
    home, f = setup
    before = files(home)
    code, out, _ = run("import", str(f), "--yes")
    assert code == 2 and "--page" in out and "--url" in out
    assert files(home) == before


def test_a_saved_page_over_the_explorers_body_cap_or_not_a_regular_file_is_refused(setup, run, tmp_path):
    home, f = setup
    big = tmp_path / "big.html"
    with big.open("wb") as fh:
        fh.truncate(recipecli.page_cap(home) + 1)  # sparse: nothing that size is written to disk
    for page in (big, Path(os.devnull)):
        code, out, _ = run("check", str(f), "--page", str(page), "--url", URL)
        assert code == 2 and page.name in out, out
        code, out, _ = run("import", str(f), "--page", str(page), "--url", URL, "--yes")
        assert code == 2 and page.name in out, out
    assert "bytes" in run("check", str(f), "--page", str(big), "--url", URL)[1]
    assert not (home / "recipes").exists()


def test_the_store_is_parsed_once_until_a_file_in_it_changes(setup, run, monkeypatch):
    """The cycle asks for the current recipe on every page it reads: the store's files are parsed again only when one changed."""
    home, f = setup
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    parsed = []
    real = recipes.parse
    monkeypatch.setattr(recipes, "parse", lambda text: parsed.append(1) or real(text))
    for _ in range(5):
        assert recipes.current(home, "grant-calls", "harlow.example", "/").version == 1
    assert len(parsed) <= 1
    bump(f, 2)
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    assert recipes.current(home, "grant-calls", "harlow.example", "/").version == 2
    p = home / "recipes" / "harlow-open-calls.json"
    p.write_text(p.read_text().replace('"version": 2', '"version": 12'))  # by hand
    assert recipes.current(home, "grant-calls", "harlow.example", "/").version == 12


def test_audit_lines_are_appended_where_the_system_has_no_pread(tmp_path, monkeypatch):
    """Windows has no ``os.pread``: the look at the file's last byte must not need it, or no second change is ever logged there."""
    monkeypatch.delattr(os, "pread", raising=False)
    p = tmp_path / "logs" / "recipes.jsonl"
    recipes._append_line(p, {"n": 1})
    recipes._append_line(p, {"n": 2})
    with open(p, "ab") as f:
        f.write(b'{"n":')  # a line cut off by a kill
    recipes._append_line(p, {"n": 3})
    assert p.read_bytes() == b'{"n":1}\n{"n":2}\n{"n":\n{"n":3}\n'
