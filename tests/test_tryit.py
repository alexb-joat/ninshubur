"""Try it and the prompt editor's routes: an unsaved question asked about five sample companies on the local model, streamed one
line per company, with nothing written to the database; and the qualify block's preview, apply and undo over HTTP.
The model is a mock transport; nothing here needs a model or the network."""
from __future__ import annotations

import json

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
    (home / "profiles.yaml").write_text(PROFILES, encoding="utf-8")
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
    status, lines = _try(page)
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
    status, undo = _post(page, "/api/qualify/undo", {"confirm": True})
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
