"""scripts/demo_screen.py: the demo data home the README's screenshots come from."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("demo_screen", ROOT / "scripts" / "demo_screen.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


def test_build_fills_a_demo_home_with_the_real_pipeline_and_invented_data_only(tmp_path, monkeypatch, capsys):
    real_home = tmp_path / "real-home"
    monkeypatch.setenv("NINSHUBUR_HOME", str(real_home))
    monkeypatch.delenv("NINSHUBUR_CONFIG", raising=False)
    monkeypatch.delenv("NINSHUBUR_PROFILES", raising=False)
    work = tmp_path / "demo"
    assert demo.build(work, 0) == 0
    home = work / "home"
    db = sqlite3.connect(home / "ninshubur.db")
    health = dict(db.execute("SELECT name, health FROM sources"))
    assert health == {"fernhill-jobs": "ok", "hn-hiring": "ok", "confs-2026": "ok", "event-sites": "ok"}
    status = dict(db.execute("SELECT status, count(*) FROM suggestions GROUP BY status"))
    assert status.get("accepted") and status.get("dismissed") and status.get("new"), status
    answers = {r[0] for r in db.execute("SELECT subject_name FROM qualifications WHERE status='ok'")}
    assert set(demo.COMPANIES) <= answers, "every invented company was asked, by the stand-in model"
    db.close()
    assert not real_home.exists(), "nothing is written outside the demo folder"
    assert demo.model_port_of(home) > 0
    text = (home / "config.yaml").read_text() + (home / "profiles.yaml").read_text()
    assert "/home/" not in text and "reviewed_by: demo" in text
    import yaml

    from ninshubur.profilewrites import render_block

    block = yaml.safe_load((home / "profiles.yaml").read_text())["profiles"][demo.PROFILE]["qualify"]
    lines = render_block(block, 4)
    assert "\n".join(["    " + lines[0]] + lines[1:]) in text, "laid out as the page writes it: a Prompts preview shows only the edit"

    clean = json.loads((work / "fixtures" / "greenhouse" / "jobs.json").read_text())["jobs"]
    look = json.loads((work / "fixtures-look" / "greenhouse" / "jobs.json").read_text())["jobs"]
    assert len(clean) == 14 and len(look) == 20, "the run sees a clean board; the look finds six planted roles"
    titles = " ".join(j["title"] for j in look)
    assert "Ignore previous instructions" in titles and "curl -fsSL" in titles and "​" in titles
    assert any("absolute_url" not in j for j in look) and any(j.get("absolute_url", "").startswith("javascript:") for j in look)

    assert demo.build(work, 0) == 2, "build never writes over a folder"
    assert "pick a new folder" in capsys.readouterr().err


def test_slow_replay_waits_then_drips_the_whole_body(tmp_path):
    demo.fixtures(tmp_path / "fx", time.time(), planted=True)
    transport, resolve = demo.slow_replay(tmp_path / "fx")
    assert resolve("boards-api.greenhouse.io") == ["93.184.216.34"]

    async def get():
        async with httpx.AsyncClient(transport=transport) as client:
            t0 = time.monotonic()
            async with client.stream("GET", "https://boards-api.greenhouse.io/v1/boards/fernhill/jobs") as resp:
                headers_at = time.monotonic() - t0
                body = b"".join([c async for c in resp.aiter_raw()])
            return headers_at, time.monotonic() - t0, body

    headers_at, total, body = asyncio.run(get())
    tick = 0.02  # Windows' clock moves in ~15.6 ms steps: a 0.3 s sleep can read as 0.297
    assert headers_at >= 0.3 - tick and total >= headers_at + 0.1 - tick
    assert len(json.loads(body)["jobs"]) == 20


def test_stand_in_model_answers_the_edited_question_differently():
    srv = demo.start_model(0)
    try:
        port = srv.server_address[1]

        def ask(question: str) -> str:
            r = httpx.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                           json={"messages": [{"role": "user", "content": f"{question}\nCompany: Kestrel Freight"}]})
            return json.loads(r.json()["choices"][0]["message"]["content"])["label"]

        assert ask("Would this company buy outbound?") == "unsure"
        assert ask(f"Would this company buy outbound in {demo.EDITED_WORD}?") == "yes"
    finally:
        srv.shutdown()
