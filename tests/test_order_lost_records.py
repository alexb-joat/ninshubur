# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Records a detector keeps out of an order are counted, and the losses panel, the command line and the table agree on how many and why."""
from __future__ import annotations

import json
import shutil

import pytest

import tests.test_order_any_topic as t
from ninshubur import ordercli, orders, results, webstate
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store
from ninshubur.explorer.reach import orders as orderreach
from tests.conftest import needs_linux
from tests.test_order_any_topic import machine  # noqa: F401
from tests.test_order_hostile_names import LEFT_OUT, SITE, STOPPED, printed, ran


@needs_linux
def test_entries_that_would_not_be_records_are_not_counted(tmp_path, monkeypatch, request, capsys):
    samples = tmp_path / "samples"
    shutil.copytree(t.SAMPLES, samples)
    page = samples / "looms.carrow.example" / "floor.html"
    names = ",".join(json.dumps({"@type": "Product", "name": f"Menu entry {n}"}) for n in range(5))
    text = page.read_text(encoding="utf-8")
    end = text.rindex("]</script>")
    page.write_text(text[:end] + "," + names + text[end:], encoding="utf-8")
    monkeypatch.setattr(t, "SAMPLES", samples)
    run = tmp_path / "run"
    run.mkdir()
    m = ran(run, monkeypatch, request, STOPPED["markup"][0])
    out = capsys.readouterr().out
    assert m.get(f"/api/order?id={t.LOOMS['id']}")["losses"]["lost"]["records"] == 6
    (line,) = [x for x in out.splitlines() if "detector found" in x and "/floor;" in x]
    assert "6 records not kept" in line and "active HTML" in line
    assert "taint_high" not in line and "codes=" not in line


@pytest.mark.parametrize("status", [404, 429])
def test_the_count_stays_when_the_next_reading_fails(tmp_path, status):
    url = "https://carrow.example/a"
    conn = store.connect(tmp_path)
    fr = frontier.Frontier(conn, ordercli._policy(tmp_path), tmp_path)
    conn.execute("""INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, order_id, status, outcome, fetched_at)
                    VALUES (?, 'carrow.example', 'carrow.example', '/', 0, 1000, 'looms', 'queued',
                            'taint_high lost=6 codes=active_html', 1000)""", (url,))
    conn.commit()
    for _ in range(2):
        fr.record(url, status=status, body=b"", outcome=f"http_{status}", useful=False)
    fr.stop_site("carrow.example", "no_yield: nothing new")
    (site,) = results.stopped_sites(tmp_path, "looms")
    assert site["records"] == 6
    (step,) = webstate.order_trace(tmp_path, "looms", 2000.0)["steps"]
    assert "lost=" not in json.dumps(step)
    conn.execute("UPDATE explorer_frontier SET status='queued' WHERE url=?", (url,))
    conn.commit()
    fr.record(url, status=200, body=b"<p>new</p>", outcome="ok", useful=True)
    assert results.stopped_sites(tmp_path, "looms") == []
    conn.close()


def agree(m, capsys, tmp_path) -> tuple[int, list[str]]:
    """The number and the lines, once they are the same in every view."""
    oid = t.LOOMS["id"]
    table = json.loads(printed(capsys, "results", oid, "--json")[0])
    lost = m.get(f"/api/order?id={oid}")["losses"]["lost"]
    assert lost["records"] == table["records_lost"]
    assert m.get(f"/api/order/results?id={oid}")["table"]["records_lost"] == lost["records"]
    for args in (("results", oid), ("show", oid), ("sheet", oid, "--out", str(tmp_path / "s.csv"))):
        out = "".join(printed(capsys, *args))
        assert all(line in out for line in lost["lines"]), (args, out)
    assert all(line in printed(capsys, "results", oid, "--csv")[1] for line in lost["lines"])
    return lost["records"], lost["lines"]


@needs_linux
def test_a_stopped_page_counts_its_records_in_every_view(tmp_path, monkeypatch, request, capsys):
    name, code = STOPPED["markup"]
    m = ran(tmp_path, monkeypatch, request, name)
    n, lines = agree(m, capsys, tmp_path)
    assert n == 6      # the records of the one page; the site's other pages are not read, so nothing is known of them
    (line,) = lines
    assert SITE in line and code in line and "6 records" in line
    causes = {c["cause"]: c["pages"] for c in m.get(f"/api/order?id={t.LOOMS['id']}")["losses"]["causes"]}
    assert causes["taint_high"] == 1
    assert "gave nothing, as a detector" in printed(capsys, "show", t.LOOMS["id"])[0]


@needs_linux
def test_the_count_stays_after_the_site_is_reopened(tmp_path, monkeypatch, request, capsys):
    m = ran(tmp_path, monkeypatch, request, STOPPED["markup"][0])
    assert main(["explore", "reopen", SITE]) == 0
    n, lines = agree(m, capsys, tmp_path)
    assert n == 6 and "was stopped" not in lines[0]


@needs_linux
def test_flagged_records_are_in_the_panel_too(tmp_path, monkeypatch, request, capsys):
    m = ran(tmp_path, monkeypatch, request, LEFT_OUT)
    n, lines = agree(m, capsys, tmp_path)
    assert n == 4 and SITE in lines[0]


def test_the_trace_does_not_call_a_dropped_page_waiting(tmp_path):
    conn = store.connect(tmp_path)
    frontier.Frontier(conn, ordercli._policy(tmp_path), tmp_path)
    conn.execute("""INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, order_id, status, outcome)
                    VALUES ('https://carrow.example/a', 'carrow.example', 'carrow.example', '/', 0, 1000, 'looms', 'dropped',
                            'site stopped: taint: high-severity content (active_html)')""")
    conn.commit()
    conn.close()
    (step,) = webstate.order_trace(tmp_path, "looms", 2000.0)["steps"]
    assert step["step"] == "dropped" and "waiting" not in step["result"] and step["loss"].startswith("site stopped")


def test_an_entry_the_writer_would_refuse_is_not_counted():
    records = [{"name": "Oak loom", "url": "https://carrow.example/oak"},
               {"name": "very long " * 60, "url": "https://carrow.example/long"}]
    assert orderreach.stored_count(orders.parse(json.dumps(t.LOOMS)), records) == 1
