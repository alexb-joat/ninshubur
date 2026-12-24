# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The web page's JSON builder and ``status --json``: they must agree, read only, and leave out what must not leave."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from ninshubur import control
from ninshubur.__main__ import main
from ninshubur.config import load_config
from ninshubur.db import connect, connect_readonly
from ninshubur.explorer import linux_only
from ninshubur.home import ensure_home
from ninshubur.policy import Policy
from ninshubur.webstate import build_state, clean
from tests.conftest import NOW, SAMPLES, write_config, write_profiles

needs_linux = pytest.mark.skipif(linux_only() is not None, reason="the explorer is Linux only")


@pytest.fixture(scope="module")
def populated(tmp_path_factory):
    """A data folder after one replayed run, made once and copied for each test."""
    h = tmp_path_factory.mktemp("populated") / "home"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NINSHUBUR_HOME", str(h))
        mp.setattr("ninshubur.__main__.time.time", lambda: NOW)
        ensure_home(h)
        write_config(h)
        write_profiles(h)
        assert main(["run", "--replay", str(SAMPLES)]) == 0
    return h


@pytest.fixture
def cli(home, populated, capsys, monkeypatch):
    shutil.copytree(populated, home, dirs_exist_ok=True)
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out

    return call


def built(home: Path, now: float = NOW) -> dict:
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy, quiet_overlay=True)
    try:
        conn = connect_readonly(home)
    except FileNotFoundError:
        conn = None
    try:
        return build_state(home, policy, cfg, conn, now, tz="Europe/Lisbon")
    finally:
        if conn is not None:
            conn.close()


def snapshot(root: Path) -> dict[str, tuple]:
    out = {}
    for dirpath, dirs, files in os.walk(root):
        for name in (*dirs, *files):
            p = Path(dirpath) / name
            st = p.lstat()
            out[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size, st.st_mode)
    return out


def test_the_cli_and_the_builder_print_the_same_state(cli, home):
    code, out = cli("status", "--json")
    assert code == 0
    from_cli = json.loads(out)
    assert from_cli == json.loads(json.dumps(built(home)))
    assert from_cli["version"] and from_cli["sources"] and from_cli["budgets"]["bytes"]["cap"]


def test_the_state_carries_the_numbers_the_cli_computes(cli, home):
    state = built(home)
    names = {s["name"] for s in state["sources"]}
    assert {"hn", "confs"} <= names
    assert state["budgets"]["bytes"]["used"] > 0
    _, text = cli("budget")
    assert f"{state['budgets']['bytes']['used']:,.0f} / {state['budgets']['bytes']['cap']:,}" in text
    by = {s["code"]: s for s in state["stops"]}
    assert list(by) == ["S1", "S2", "S3", "S4", "S5", "S6", "E1", "E2", "E3", "E4"]
    assert "ok" in by["S1"]["lens"]["state"] and "MB" in by["S2"]["lens"]["state"]
    assert state["totals"]["items_held"] >= 0 and "suggestions" in state["totals"]


def test_building_the_state_writes_nothing(cli, home):
    before = snapshot(home)
    built(home)
    built(home)
    assert snapshot(home) == before


def test_an_empty_data_folder_says_what_it_cannot_read_and_makes_nothing(home):
    for p in list(home.iterdir()):
        if p.is_file():
            p.unlink()
    before = snapshot(home)
    state = built(home)
    assert snapshot(home) == before, "reading an empty folder must not create a database or a folder"
    assert state["sources"] is None and state["budgets"] is None and state["totals"] is None
    assert any("main database" in g for g in state["gaps"])
    unread = ("cannot be read", "not run yet", "Linux only")
    # nothing is filled with an example value
    assert all(s["lens"]["state"] in unread or s["code"] == "S6" or "—" in s["lens"]["state"] or s["code"] in ("S4", "S5") for s in state["stops"])
    assert state["crawler"]["state"] == "unknown"
    json.dumps(state)


def test_the_crawler_pill_follows_the_heartbeat_and_the_stop_file(cli, home):
    assert built(home)["crawler"]["state"] == "unknown"
    control.write_heartbeat(home, 30, now=NOW - 20)
    assert built(home)["crawler"]["state"] == "on"
    assert built(home)["crawler"]["last_tick_at"] == NOW - 20
    assert built(home, NOW + 3600)["crawler"]["state"] == "off"
    control.stop(home, "checking the switch", by="alex", now=NOW)
    s = built(home)
    assert s["crawler"]["state"] == "stopped" and s["stop"] == {"active": True, "by": "alex", "at": NOW, "reason": "checking the switch"}
    control.resume(home, now=NOW + 1)
    assert built(home)["stop"]["active"] is False


def test_free_text_loses_contact_details_links_and_control_characters():
    s = clean("see https://x.example/p?token=abc#frag or mail bob@corp.example\x1b[31m now " + "z" * 400)
    assert "token" not in s and "@" not in s and "\x1b" not in s and "[link]" in s and "[email]" in s
    assert len(s) <= 300


def test_a_crawled_reason_with_markup_arrives_as_plain_text(cli, home):
    import sqlite3
    conn = sqlite3.connect(home / "ninshubur.db")
    conn.execute("UPDATE sources SET health='quarantined', health_reason=? WHERE name='hn'",
                 ('<script>alert(1)</script> write to a@b.example via https://e.example/x?y=1',))
    conn.commit()
    conn.close()
    hn = next(s for s in built(home)["sources"] if s["name"] == "hn")
    assert "<script>alert(1)</script>" in hn["reason"]  # kept as text; the page draws it with textContent
    assert "a@b.example" not in hn["reason"] and "y=1" not in hn["reason"]
    assert hn["label"].startswith("quarantined") and not hn["fetchable"]


def test_a_source_without_a_current_admission_record_is_not_fetchable_and_says_why(cli, home):
    # The daemon refuses an enabled source with no current admission record every tick, so the page must not show it as
    # ok, and its stale due time must not become the header's "next fetch" (seen live: a source due 43 days earlier).
    import sqlite3
    conn = sqlite3.connect(home / "ninshubur.db")
    conn.execute("DELETE FROM admissions WHERE source='hn'")
    conn.execute("UPDATE sources SET next_due_at=? WHERE name='hn'", (NOW - 43 * 86400,))
    conn.commit()
    conn.close()
    s = built(home)
    hn = next(x for x in s["sources"] if x["name"] == "hn")
    assert hn["admitted"] is False and not hn["fetchable"]
    assert hn["label"] == "not admitted"
    assert "`ninshubur sources test hn`" in hn["reason"]
    others = [x for x in s["sources"] if x["name"] != "hn" and x["in_config"]]
    assert others and all(x["admitted"] is True for x in others)
    due = [x["next_due_at"] for x in s["sources"] if x["fetchable"] and x["next_due_at"]]
    assert s["crawler"]["next_fetch_at"] == (min(due) if due else None) != NOW - 43 * 86400
    s1 = next(x for x in s["stops"] if x["code"] == "S1")["lens"]["state"]
    assert s1.endswith(" · 1 not admitted") and " · 0 paused" in s1  # switched on, so not counted as paused


def test_a_paused_source_without_an_admission_record_stays_paused(cli, home):
    # Pausing outranks the missing record: the source is off by choice, so its label says that, not "not admitted".
    import sqlite3
    conn = sqlite3.connect(home / "ninshubur.db")
    conn.execute("DELETE FROM admissions WHERE source='hn'")
    conn.execute("UPDATE sources SET enabled=0 WHERE name='hn'")
    conn.commit()
    conn.close()
    hn = next(x for x in built(home)["sources"] if x["name"] == "hn")
    assert hn["label"] != "not admitted" and not hn["fetchable"]


def test_the_json_leaves_out_guardrail_values_urls_and_emails(cli, home):
    state = built(home)
    text = json.dumps(state)
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", text), "no e-mail address in the state"
    assert "http://" not in text and "https://" not in text, "no URL in the state"
    assert load_config(home).user_agent not in text and "contact:" not in text
    assert "user_agent" in {g["key"] for g in state["settings"]["guardrails"]}
    assert all(set(g) == {"key", "source"} for g in state["settings"]["guardrails"])
    assert {"learnable", "guardrails", "lock_reason", "undo_id", "log"} <= set(state["settings"])
    assert all(s["key"] not in {g["key"] for g in state["settings"]["guardrails"]} for s in state["settings"]["learnable"])


def test_settings_show_where_each_value_comes_from_and_what_can_be_undone(cli, home):
    assert built(home)["settings"]["undo_id"] is None
    code, _ = cli("settings", "apply", "base_value_usd.tool_outage=70", "--yes")
    assert code == 0
    st = built(home)["settings"]
    row = next(r for r in st["learnable"] if r["key"] == "base_value_usd.tool_outage")
    assert row["value"] == 70 and row["source"] == "overlay" and row["default"] == 50
    assert st["undo_id"] == 1 and st["log"][-1]["keys"][0]["new"] == 70
    cli("settings", "undo")
    assert built(home)["settings"]["undo_id"] is None


def test_an_explorer_folder_holding_only_the_crawlers_pace_db_reads_as_never_run_without_a_warning(home):
    (home / "explorer").mkdir(exist_ok=True)
    (home / "explorer" / "pace.db").write_bytes(b"")  # the shared per-host clock (G44) lives here before the explorer ever runs
    state = built(home)
    if state["explorer"]["available"]:  # Linux; elsewhere the section only says the explorer is not available here
        assert state["explorer"]["present"] is False and state["explorer"]["ladder"] is None
    assert not any("explorer" in g for g in state["gaps"]), state["gaps"]


@needs_linux
def test_the_explorer_section_reads_the_ladder_the_stop_file_and_the_tripwire_without_making_anything(cli, home):
    from ninshubur.explorer import killswitch, store
    from ninshubur.explorer.frontier import ensure_schema
    folder_before = sorted(p.name for p in (home / "explorer").glob("*"))  # the crawler's pace.db may already be there
    assert built(home)["explorer"]["present"] is False  # never run: nothing is made by looking
    assert not (home / "explorer" / store.DB_NAME).exists()
    assert sorted(p.name for p in (home / "explorer").glob("*")) == folder_before
    conn = store.connect(home)
    ensure_schema(conn)
    for i, (stage, status) in enumerate([("candidate", "open")] * 3 + [("trial", "open")] * 2 + [("trial", "stopped")]):
        conn.execute("INSERT INTO explorer_sites(site, first_seen, stage, status) VALUES (?,?,?,?)", (f"s{i}.example", NOW, stage, status))
    conn.commit()
    conn.close()
    before = snapshot(home)
    ex = built(home)["explorer"]
    assert snapshot(home) == before
    assert ex["state"] == "on" and ex["ladder"]["candidate"] == 3 and ex["ladder"]["trial"] == 2 and ex["ladder"]["stopped"] == 1
    assert ex["tripwire"]["count"] == 0 and ex["tripwire"]["limit"] == 3 and ex["handoff"] == {"files": 0, "lines_newest": None}
    assert ex["disk_bytes"] > 0 and ex["bytes_24h"] == 0
    killswitch.stop(home, "tripwire: 3 attempts to reach denied addresses", by="tripwire", now=NOW)
    ex = built(home)["explorer"]
    assert ex["state"] == "breaker_open" and ex["stop"]["by"] == "tripwire"
    killswitch.resume(home, now=NOW + 5)
    killswitch.stop(home, "paused by hand", by="alex", now=NOW)
    assert built(home)["explorer"]["state"] == "stopped"


@needs_linux
def test_an_open_breaker_lists_the_attempts_that_tripped_it_cleaned_and_cut_short(home):
    import json

    from ninshubur.explorer import killswitch
    from ninshubur.explorer.frontier import Limits
    from ninshubur.explorer.tripwire import check, log_path
    p = log_path(home)
    p.parent.mkdir(parents=True)
    urls = [("https://u:pw@a.example/contact/someone@mail.example?token=s3cret", "a.example", "connect"),
            ("https://b.example/go", "b.example", "redirect"),
            ("https://169.254.169.254/latest/meta-data/<script>", "169.254", "connect")]
    p.write_text("".join(json.dumps({"event": "ssrf_attempt", "url": u, "site": s, "via": v, "at": NOW - 60 + 10 * i}) + "\n"
                         for i, (u, s, v) in enumerate(urls)))
    assert built(home)["explorer"]["tripwire"]["tripped"] is None  # counted, not tripped
    assert check(home, Limits(), now=NOW)
    before = snapshot(home)
    tw = built(home)["explorer"]["tripwire"]
    assert snapshot(home) == before  # read only
    assert tw["count"] == 0 and tw["tripped"]["at"] == NOW and tw["tripped"]["missing"] is None and tw["tripped"]["error"] is None
    assert tw["tripped"]["attempts"] == [
        {"at": NOW - 60, "site": "a.example", "via": "connect", "url": "a.example/contact/[email]?…"},
        {"at": NOW - 50, "site": "b.example", "via": "redirect", "url": "b.example/go"},
        {"at": NOW - 40, "site": "169.254.169.254", "via": "connect", "url": "169.254.169.254/latest/meta-data/<script>"}]
    killswitch.resume(home, now=NOW + 5)
    assert built(home)["explorer"]["tripwire"]["tripped"] is None  # closed: the panel no longer explains a stop
    killswitch.stop(home, "tripwire: 3 attempts", by="tripwire", now=NOW + 10)
    p.chmod(0)
    try:
        tripped = built(home)["explorer"]["tripwire"]["tripped"]
        assert tripped["attempts"] == [] and "can't read" in tripped["error"]
    finally:
        p.chmod(0o600)


@pytest.mark.parametrize("text, want", [
    ("10.0.0.7:8080/admin", "10.0.0.7:8080/admin"),
    ("[::1]:8443/x", "[::1]:8443/x"),
    ("::1", "::1"),
    ("169.254.169.254/call 555 123 4567", "169.254.169.254/call [phone]"),
    ("192.168.1.1:8a/a", None),  # not a numeric port: cleaned like any text
    ("a.example/x", "a.example/x"),
    ("10.0.0.7/" + "p" * 100, "10.0.0.7/" + "p" * 70 + "…"),
])
def test_clean_addr_keeps_an_ip_address_and_cleans_the_rest(text, want):
    from ninshubur.webstate import clean_addr
    assert clean_addr(text) == (want if want is not None else clean(text, 80))


# --- the learning loop's proposals -------------------------------------------------------------
def _decide(home: Path, kind: str, n: int, *, dismiss: int = 0) -> None:
    """Record ``n`` accepts and ``dismiss`` dismissals on fresh suggestions of ``kind``, through feedback.py."""
    from ninshubur.db import connect
    from ninshubur.feedback import Feedback
    conn = connect(home)
    try:
        fb = Feedback(conn, [], now=lambda: NOW)
        for i in range(n + dismiss):
            sid = conn.execute(
                """INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value, est_cost,
                   expires_at, status, created_at, updated_at) VALUES (?, ?, 'p', 't', '[]', '[]', '[]', 0.5, 10, 5, ?, 'new', ?, ?)""",
                (f"learn-{kind}-{i}", kind, NOW + 86400, NOW, NOW)).lastrowid
            if i < n:
                fb.accept(sid)
            else:
                fb.dismiss(sid)
        conn.commit()
    finally:
        conn.close()


def test_the_state_carries_each_proposal_beside_its_setting_as_settings_propose_does(cli, home):
    _decide(home, "cfp_submit", 6)
    _decide(home, "tool_outage", 1, dismiss=1)
    st = built(home)["settings"]
    pr = st["proposals"]
    assert pr["available"] and pr["problem"] is None and pr["step"] == 0.25 and pr["min_decisions"] == 5
    row = {r["key"]: r for r in st["learnable"]}
    cfp = row["base_value_usd.cfp_submit"]["proposal"]
    assert cfp["status"] == "proposal" and cfp["proposed"] == 1000
    assert cfp["preview"] == "ninshubur settings preview base_value_usd.cfp_submit=1000" and "6 of 6 votes yes" in cfp["why"]
    assert row["base_value_usd.tool_outage"]["proposal"]["why"] == "not enough decisions yet (2 of 5)"
    assert row["exploration_share"]["proposal"] is None and row["budgets.hourly_rate_usd"]["proposal"] is None
    code, out = cli("settings", "propose", "--json")
    by_cli = {k["key"]: k for k in json.loads(out)["keys"]}
    assert code == 0 and set(by_cli) == set(pr["keys"])
    for key, p in pr["keys"].items():
        assert (p["status"], p["proposed"], p["preview"]) == (by_cli[key]["status"], by_cli[key]["proposed"], by_cli[key]["preview"])
    code, out = cli("status", "--json")
    assert json.loads(out)["settings"]["proposals"] == json.loads(json.dumps(pr))


def test_proposals_without_a_database_say_so_and_propose_nothing(home):
    st = built(home)["settings"]
    assert st["proposals"]["available"] is False and "could not be opened" in st["proposals"]["problem"]
    assert all(r["proposal"] is None for r in st["learnable"])


def test_decisions_on_a_kind_no_setting_covers_are_counted_out_loud_on_the_page(cli, home):
    _decide(home, "conference_trip", 1)
    pr = built(home)["settings"]["proposals"]
    assert pr["decisions"] == 1 and pr["uncovered"] == {"conference_trip": 1}
    app = (Path(__file__).resolve().parents[1] / "ninshubur" / "static" / "app.js").read_text(encoding="utf-8")
    assert "' decided on a kind no setting covers ('" in app and "so none comes from below the cut." in app


def _s1(state: dict) -> str:
    return next(x for x in state["stops"] if x["code"] == "S1")["lens"]["state"]


def test_a_fresh_folder_does_not_call_its_sources_paused(home):
    # It said "0 ok · 5 paused" while the list below said "not run yet" five times.
    write_config(home)
    connect(home).close()
    state = built(home)
    on = [x for x in state["sources"] if x["enabled"]]
    assert on and {x["label"] for x in on} == {"not run yet"}
    assert _s1(state) == f"0 ok · {len(state['sources']) - len(on)} paused · {len(on)} not run yet"


def test_a_quarantined_source_is_not_counted_as_paused(cli, home):
    import sqlite3
    before = _s1(built(home))
    conn = sqlite3.connect(home / "ninshubur.db")
    conn.execute("UPDATE sources SET health='quarantined' WHERE name='hn'")
    conn.commit()
    after = _s1(built(home))
    assert " · 0 paused" in before and after.endswith(" · 0 paused · 1 quarantined")
    conn.execute("DELETE FROM admissions WHERE source<>'hn'")  # more than one reason: the map has room for one
    conn.commit()
    conn.close()
    state = built(home)
    off = sum(1 for x in state["sources"] if x["enabled"] and not x["fetchable"] and not x["hand_off_only"])
    assert off > 1 and _s1(state).endswith(f" · 0 paused · {off} cannot be fetched")
