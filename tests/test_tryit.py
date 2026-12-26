# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Try it and the prompt editor's routes: an unsaved question asked about five sample companies on the local model, streamed one
line per company, with nothing written to the database; and the qualify block's preview, apply and undo over HTTP.
The model is a mock transport; nothing here needs a model or the network."""
from __future__ import annotations

import json
import os

import httpx
import pytest

from ninshubur import profilewrites as pw
from ninshubur import tryit, web
from ninshubur.db import connect, connect_readonly, j
from tests.conftest import NOW, write_config
from tests.test_web import Page

PROFILES = """\
# demo profiles (tests only)
profiles:
  demo:
    keywords: [platform, kubernetes]
    qualify:
      question: Is this company a fit for a platform engineering pilot?
      labels: [fit, not_fit, unsure]
"""
BLOCK = {"question": "Would this company take a two-week platform pilot?", "must": ["It runs software in production."],
         "labels": ["fit", "not_fit", "unsure"]}
MODEL = "qwen2.5:7b"


def _items(conn, companies: int = 7) -> None:
    for c in range(1, companies + 1):
        for k in range(2):
            conn.execute("""INSERT INTO items(uid, source, kind, title, text, first_seen_at, last_seen_at, attrs, legal_basis, url)
                            VALUES (?,?,?,?,?,?,?,?,?,?)""",
                         (f"demo-{c}-{k}", "board", "hiring", f"Platform engineer {k}", "Kubernetes, on call, Terraform",
                          NOW - c * 60 - k, NOW, j({"company": f"Demo Co {c}", "domain": f"demo{c}.example"}), "public_job_posting",
                          f"https://demo{c}.example/jobs/{k}"))


@pytest.fixture
def demo(home):
    write_config(home, {})
    (home / "profiles.yaml").write_bytes(PROFILES.encode())  # LF on every system: the page hashes the bytes
    conn = connect(home)
    _items(conn)
    conn.close()
    return home


class FakeModel:
    """The local server: lists ``models`` and answers every chat with ``label`` citing line 1."""

    def __init__(self, models=(MODEL,), label="fit", chat_status=200):
        self.models, self.label, self.chat_status = list(models), label, chat_status
        self.chats: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": m, "owned_by": "library"} for m in self.models]})
        if request.url.path.endswith("/api/show"):
            return httpx.Response(404, text="404 page not found")  # a server that has no such page
        self.chats.append(json.loads(request.content))
        if self.chat_status != 200:
            return httpx.Response(self.chat_status, json={"error": {"message": f"model '{MODEL}' not found"}})
        text = json.dumps({"label": self.label, "evidence": [1], "reason": "It runs Kubernetes in production."})
        return httpx.Response(200, json={"model": MODEL, "choices": [{"message": {"content": text}}],
                                         "usage": {"prompt_tokens": 400, "completion_tokens": 30}})


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(tryit, "TRANSPORT", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def page(demo):
    p = Page(demo)
    yield p
    p.close()


def _counts(home) -> dict[str, int]:
    conn = connect_readonly(home)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {n: conn.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0] for n in names}  # noqa: S608 - table names from sqlite_master
    finally:
        conn.close()


def _post(page: Page, path: str, payload: dict, **kw) -> tuple[int, dict]:
    status, _, body = page.post(path, payload, **kw)
    return status, json.loads(body)


def _stream(page: Page, url: str, *, token="auto", origin=None, host=None) -> tuple[int, list[dict]]:  # noqa: S107
    headers = {}
    if token is not None:
        headers[web.TOKEN_HEADER] = page.site.token if token == "auto" else token
    if origin is not None:
        headers["Origin"] = origin
    status, head, body = page.get(url, headers=headers, host=host)
    if status == 200:
        assert head["content-type"].startswith("application/x-ndjson")
    return status, [json.loads(x) for x in body.decode().splitlines() if x.strip()]


def _try(page: Page, payload: dict | None = None) -> tuple[int, list[dict]]:
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True, **(payload or {})})
    assert status == 200, out
    return _stream(page, out["stream"])


# --- Try it ------------------------------------------------------------------------------------------
def test_tryit_preview_names_the_companies_and_model_and_starts_nothing(page, model):
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK})
    assert status == 200 and out["written"] is False and "ticket" not in out
    assert len(out["companies"]) == 5 and out["of"] == 7 and out["model"] == MODEL and out["slot"] == "local"
    assert model.chats == []
    again = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK})[1]
    assert again["companies"] == out["companies"]  # the same sample each time


def test_tryit_streams_five_lines_and_writes_nothing_to_the_database(page, model, demo):
    before, db_bytes = _counts(demo), (demo / "ninshubur.db").read_bytes()
    status, lines = _try(page, {"compare": False})  # the edit alone: one call per company
    assert status == 200 and len(lines) == 5
    for line in lines:
        assert line["kind"] == "result" and line["status"] == "ok" and line["label"] == "fit" and line["model"] == MODEL
        assert line["tokens_in"] == 400 and line["tokens_out"] == 30 and isinstance(line["ms"], int)
        assert line["company"].startswith("Demo Co ") and line["reason"] == "It runs Kubernetes in production."
    assert len({x["company"] for x in lines}) == 5
    assert len(model.chats) == 5 and all(c["model"] == MODEL for c in model.chats)
    assert BLOCK["question"] in model.chats[0]["messages"][1]["content"]  # the unsaved question was asked
    assert _counts(demo) == before and (demo / "ninshubur.db").read_bytes() == db_bytes
    assert (demo / "profiles.yaml").read_text() == PROFILES
    log = (demo / "logs" / "llm.jsonl").read_text().splitlines()
    assert len(log) == 5 and "pilot" not in "".join(log) and "Kubernetes" not in "".join(log)


def test_tryit_a_ticket_works_once(page, model):
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True})
    assert _stream(page, out["stream"])[0] == 200
    status, lines = _stream(page, out["stream"])
    assert status == 404 and lines[0]["error"].startswith("this try has expired or was used")


@pytest.mark.parametrize("slot", ["router", "cloud"])
def test_tryit_refuses_a_cloud_slot(page, model, slot):
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "slot": slot, "confirm": True})
    assert status == 403 and "local model only" in out["error"] and "ticket" not in out
    assert model.chats == []


def test_tryit_reports_a_missing_model_in_one_line_and_pulls_nothing(page, monkeypatch):
    fake = FakeModel(models=("llama3.2:3b",))
    monkeypatch.setattr(tryit, "TRANSPORT", httpx.MockTransport(fake))
    status, lines = _try(page)
    assert status == 200 and len(lines) == 1
    line = lines[0]
    assert line["code"] == "model_missing" and line["model"] == MODEL and line["config_key"] == "llm.local.model"
    assert f"`llm.local.model: {MODEL}`" in line["message"] and "Nothing is pulled automatically" in line["message"]
    assert fake.chats == []


def test_tryit_a_404_from_the_chat_is_reported_as_the_missing_model(page, monkeypatch):
    fake = FakeModel(models=(), chat_status=404)  # a server with an empty model list: the call itself says it
    monkeypatch.setattr(tryit, "TRANSPORT", httpx.MockTransport(fake))
    status, lines = _try(page)
    assert [x["code"] for x in lines] == ["model_missing"]


def test_tryit_refuses_a_block_the_loader_refuses(page, model):
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": dict(BLOCK, prompt="x"), "confirm": True})
    assert status == 422 and "unknown key(s) prompt" in out["error"]


def test_tryit_wrong_host_gets_421(page, model):
    status, _ = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK}, host="evil.example:80")
    assert status == 421
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True})
    assert _stream(page, out["stream"], host="evil.example")[0] == 421


def test_tryit_missing_token_gets_403(page, model):
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True}, token=None)
    assert status == 403 and "token" in out["error"]
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True})
    assert _stream(page, out["stream"], token=None)[0] == 403
    assert _stream(page, out["stream"], token="wrong")[0] == 403
    assert model.chats == []


def test_tryit_foreign_origin_gets_403(page, model):
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True}, origin="http://evil.example")
    assert status == 403
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True})
    assert _stream(page, out["stream"], origin="http://evil.example")[0] == 403
    assert model.chats == []


def test_tryit_sample_is_seeded_and_capped():
    from ninshubur.analyze.qualify import Subject
    subs = [Subject(key=f"company:c{i}", name=f"C{i}", lines=("x",), item_ids=(i,), total=1) for i in range(9)]
    a, b = tryit.sample(subs, "demo"), tryit.sample(list(reversed(subs)), "demo")
    assert [s.key for s in a] == [s.key for s in b] and len(a) == 5
    assert len(tryit.sample(subs[:3], "demo")) == 3


# --- the qualify block over HTTP --------------------------------------------------------------------------
def test_tryit_qualify_get_needs_the_token_and_shows_the_block(page, demo):
    status, _, _ = page.get("/api/qualify?profile=demo")
    assert status == 403
    status, _, body = page.get("/api/qualify?profile=demo", headers={web.TOKEN_HEADER: page.site.token})
    out = json.loads(body)
    assert status == 200 and out["profiles"] == ["demo"] and out["block"]["question"].startswith("Is this company a fit")
    assert out["hash"] == pw.sha(PROFILES.encode())


def test_tryit_qualify_preview_apply_and_undo_over_http(page, demo):
    status, out = _post(page, "/api/qualify/preview", {"profile": "demo", "block": BLOCK})
    assert status == 200 and out["written"] is False and "+      must:" in out["diff"]
    assert (demo / "profiles.yaml").read_text() == PROFILES
    status, out2 = _post(page, "/api/qualify", {"profile": "demo", "block": BLOCK})  # no confirm: the same preview
    assert status == 200 and out2["written"] is False and out2["diff"] == out["diff"]
    status, done = _post(page, "/api/qualify", {"profile": "demo", "block": BLOCK, "confirm": True, "expect": out["before"]})
    assert status == 200 and done["written"] is True and done["id"] == 1
    assert "two-week platform pilot" in (demo / "profiles.yaml").read_text()
    status, undo = _post(page, "/api/qualify/undo", {})
    assert status == 200 and undo["written"] is False and undo["id"] == 1
    assert _post(page, "/api/qualify/undo", {"confirm": True})[0] == 422  # which change? only the preview says
    status, undo = _post(page, "/api/qualify/undo", {"confirm": True, "id": undo["id"]})
    assert status == 200 and undo["written"] is True
    assert (demo / "profiles.yaml").read_text() == PROFILES


def test_tryit_qualify_write_needs_a_fresh_preview(page, demo):
    _, out = _post(page, "/api/qualify/preview", {"profile": "demo", "block": BLOCK})
    status, refused = _post(page, "/api/qualify", {"profile": "demo", "block": BLOCK, "confirm": True})
    assert status == 422 and "preview first" in refused["error"]
    (demo / "profiles.yaml").write_text(PROFILES + "# hand edit\n", encoding="utf-8")
    status, refused = _post(page, "/api/qualify", {"profile": "demo", "block": BLOCK, "confirm": True, "expect": out["before"]})
    assert status == 409 and "changed since you previewed it" in refused["error"]


def test_tryit_qualify_routes_keep_the_write_checks(page, demo):
    payload = {"profile": "demo", "block": BLOCK, "confirm": True, "expect": "0" * 64}
    assert _post(page, "/api/qualify", payload, token=None)[0] == 403
    assert _post(page, "/api/qualify", payload, origin="http://evil.example")[0] == 403
    assert _post(page, "/api/qualify", payload, host="evil.example:80")[0] == 421
    assert (demo / "profiles.yaml").read_text() == PROFILES


def test_tryit_stops_at_its_time_limit_with_one_line(page, monkeypatch):
    import asyncio

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        await asyncio.sleep(5)
        return httpx.Response(500)
    monkeypatch.setattr(tryit, "TRANSPORT", httpx.MockTransport(slow))
    monkeypatch.setattr(tryit, "TIMEOUT_S", 0.2)
    status, lines = _try(page)
    assert status == 200 and [x["code"] for x in lines] == ["timeout"]
    assert not tryit._RUNNING.locked()


# --- decided samples, saved beside the edit, one row again --------------------------------------------------
class TwoQuestions(FakeModel):
    """Answers ``not_fit`` to the saved question and ``fit`` to the edit, so every row changes."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/models"):
            self.label = "fit" if BLOCK["question"] in request.content.decode() else "not_fit"
        return super().__call__(request)


def _decide(home, decisions: dict[int, str]) -> dict[int, str]:
    """Give companies ``Demo Co N`` a suggestion of profile demo and your decision on it. Returns N -> company key."""
    from ninshubur.companies import Resolver, companies
    from ninshubur.profiles import load_profiles
    conn = connect(home)
    keys = {c.name: c.key for c in companies(conn, Resolver.load(None, load_profiles(home), home))}
    out = {}
    for n, status in decisions.items():
        key = keys[f"Demo Co {n}"]
        out[n] = key
        cur = conn.execute("""INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value,
                                                      est_cost, expires_at, status, created_at, updated_at, entity_keys, item_ids)
                              VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (f"fp-{n}", "hiring_signal_outreach", "demo", f"Demo Co {n} is hiring", "[]", "[]", "[]", 0.5, 100.0, 10.0,
                            NOW + 86400 * 30, status, NOW - 3600, NOW - 3600, j([key]), "[]"))
        conn.execute("INSERT INTO feedback(suggestion_id, at, status) VALUES (?,?,?)", (cur.lastrowid, NOW - 60, status))
    conn.commit()
    conn.close()
    return out


@pytest.fixture
def two(monkeypatch):
    fake = TwoQuestions()
    monkeypatch.setattr(tryit, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def test_tryit_samples_companies_you_decided_and_says_which_version_agrees(page, two, demo):
    keys = _decide(demo, {1: "accepted", 2: "accepted", 3: "accepted", 4: "accepted", 5: "dismissed", 6: "dismissed", 7: "done"})
    decided = {k: ("accepted" if n in (1, 2, 3, 4, 7) else "dismissed") for n, k in keys.items()}
    before = (demo / "ninshubur.db").read_bytes()
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK})
    assert status == 200 and out["compare"] is True and out["samples"] == "decided"
    got = [x["decided"] for x in out["subjects"]]
    assert got == ["accepted"] * 3 + ["dismissed"] * 2  # about half each, the accepted get the odd one
    assert "5 you decided (3 accepted, 2 dismissed)" in out["lines"][0] and "Asks the saved question too" in out["lines"][1]
    status, lines = _stream(page, _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "confirm": True})[1]["stream"])
    assert status == 200 and len(lines) == 5 and len(two.chats) == 10  # the saved question, then the edit, per company
    for line in lines:
        assert line["decided"] == decided[line["key"]]
        assert line["label"] == "fit" and line["saved"]["label"] == "not_fit" and line["saved"]["from"] == "asked"
        assert line["changed"] is True and line["positive"] == "fit" and line["saved"]["positive"] == "fit"
        accepted = line["decided"] == "accepted"
        assert line["agrees"] is accepted and line["saved"]["agrees"] is (not accepted)
    assert (demo / "ninshubur.db").read_bytes() == before


def test_tryit_uses_the_stored_answer_of_the_saved_question(page, two, demo):
    from ninshubur.analyze import qualify as Q
    from ninshubur.profiles import load_profiles
    _decide(demo, {1: "accepted", 2: "dismissed"})
    first = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK})[1]["subjects"][0]
    prep = tryit.prepare(demo, tryit._config(page.site)[1], connect_readonly(demo), "demo", BLOCK)
    subject = next(x for x in prep.subjects if x.key == first["key"])
    conn = connect(demo)
    conn.execute("INSERT INTO llm_runs(task, profile, slot, model, prompt_hash, started_at) VALUES ('qualify','demo','local',?,?,?)",
                 (MODEL, "h", NOW))
    conn.execute("""INSERT INTO qualifications(run_id, profile, subject_key, subject_name, model, prompt_hash, evidence_hash, status,
                                               label, reason, input_tokens, output_tokens, latency_ms, created_at)
                    VALUES (1,'demo',?,?,?,?,?,'ok','unsure','Stored earlier.',300,20,900,?)""",
                 (subject.key, subject.name, MODEL, Q.prompt_hash(load_profiles(demo)["demo"].qualify), subject.evidence_hash, NOW))
    conn.commit()
    conn.close()
    status, lines = _try(page)
    by = {x["key"]: x for x in lines}
    assert status == 200 and len(two.chats) == 9  # one saved answer came from the database
    assert by[first["key"]]["saved"] == {"label": "unsure", "reason": "Stored earlier.", "from": "stored", "status": "ok", "error": None,
                                         "tokens_in": 300, "tokens_out": 20, "ms": 900, "positive": "fit", "agrees": False}


def test_tryit_asks_one_row_again(page, two, demo):
    keys = _decide(demo, {3: "accepted"})
    status, lines = _try(page, {"only": keys[3]})
    assert status == 200 and len(lines) == 1 and lines[0]["key"] == keys[3] and lines[0]["decided"] == "accepted"
    assert len(two.chats) == 1 and lines[0]["saved"] is None and lines[0]["agrees"] is True  # the edit alone
    status, out = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "only": "company:nowhere.example"})
    assert status == 404 and "no usable evidence" in out["error"]
    assert _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "only": 7})[0] == 422


def test_tryit_any_samples_ignore_your_decisions_and_bad_modes_are_refused(page, model, demo):
    undecided = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK})[1]["subjects"]
    assert all(x["decided"] is None for x in undecided)  # no decision yet: the plain seeded draw
    _decide(demo, {1: "accepted", 2: "dismissed"})
    plain = _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "samples": "any"})[1]
    assert plain["samples"] == "any" and [x["key"] for x in plain["subjects"]] == [x["key"] for x in undecided]
    assert _post(page, "/api/tryit", {"profile": "demo", "block": BLOCK, "samples": "best"})[0] == 422


def test_tryit_pick_decided_balances_and_fills():
    subjects = [type("S", (), {"key": f"k{i}", "name": f"n{i}"})() for i in range(12)]
    acc = {f"k{i}": "accepted" for i in range(0, 6)}
    one_dis = {**acc, "k6": "dismissed"}
    assert [acc.get(s.key, "-") for s in tryit.pick_decided(subjects, acc, "x")] == ["accepted"] * 5
    picked = tryit.pick_decided(subjects, one_dis, "x")
    assert [one_dis.get(s.key, "-") for s in picked] == ["accepted"] * 4 + ["dismissed"]
    few = {"k0": "accepted", "k1": "dismissed"}
    assert [few.get(s.key, "-") for s in tryit.pick_decided(subjects, few, "x")] == ["accepted", "dismissed", "-", "-", "-"]
    assert tryit.pick_decided(subjects, one_dis, "x") == picked  # seeded


def test_tryit_agrees_reads_the_first_label_as_yes():
    assert tryit.agrees("fit", "fit", "accepted") is True and tryit.agrees("unsure", "fit", "accepted") is False
    assert tryit.agrees("not_fit", "fit", "dismissed") is True and tryit.agrees("fit", "fit", "dismissed") is False
    assert tryit.agrees("fit", "fit", None) is None and tryit.agrees(None, "fit", "accepted") is None


def test_tryit_previewing_the_unchanged_question_says_nothing_to_change(page, demo):
    _, out = _post(page, "/api/qualify/preview", {"profile": "demo", "block": BLOCK})
    status, _ = _post(page, "/api/qualify", {"profile": "demo", "block": BLOCK, "confirm": True, "expect": out["before"]})
    saved = (demo / "profiles.yaml").read_text()
    assert status == 200 and "two-week platform pilot" in saved
    for path in ("/api/qualify/preview", "/api/qualify"):  # /api/qualify without confirm answers with the preview
        status, out = _post(page, path, {"profile": "demo", "block": BLOCK})
        assert status == 200 and out["written"] is False and out["nothing"] is True and out["title"] == "Nothing to change"
        assert out["lines"] == ["The saved question already reads exactly like this; the file is left as it is."] and out["diff"] == ""
    assert (demo / "profiles.yaml").read_text() == saved


def test_tryit_a_save_refused_by_a_live_lock_names_the_lock_file(page, demo):
    _, out = _post(page, "/api/qualify/preview", {"profile": "demo", "block": BLOCK})
    (demo / pw.LOCK).write_text(f"pid {os.getpid()}\n")  # a write in progress, in a process that is alive
    status, refused = _post(page, "/api/qualify", {"profile": "demo", "block": BLOCK, "confirm": True, "expect": out["before"]})
    assert status == 409 and str(demo / pw.LOCK) in refused["error"] and "Try again in a moment" in refused["error"]
    assert (demo / "profiles.yaml").read_text() == PROFILES


def test_tryit_the_block_get_returns_previews_as_nothing_to_change(page, demo):
    _, _, body = page.get("/api/qualify?profile=demo", headers={web.TOKEN_HEADER: page.site.token})
    block = json.loads(body)["block"]  # PROFILES writes the labels as a flow list; the block spells them as a list
    status, out = _post(page, "/api/qualify/preview", {"profile": "demo", "block": block})
    assert status == 200 and out["nothing"] is True and out["title"] == "Nothing to change" and out["diff"] == ""
    status, out = _post(page, "/api/qualify/preview", {"profile": "demo", "block": {**block, "question": "Is it a fit?"}})
    assert status == 200 and not out.get("nothing") and "+      question: Is it a fit?" in out["diff"]
    assert (demo / "profiles.yaml").read_text() == PROFILES
