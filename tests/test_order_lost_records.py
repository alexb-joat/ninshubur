"""Records a detector keeps out of an order are counted, and the losses panel, the command line and the table agree on how many and why."""
from __future__ import annotations

import json

import tests.test_order_any_topic as t
from ninshubur import ordercli, webstate
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store
from tests.test_order_any_topic import machine  # noqa: F401
from tests.test_order_hostile_names import LEFT_OUT, SITE, STOPPED, printed, ran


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


def test_the_count_stays_after_the_site_is_reopened(tmp_path, monkeypatch, request, capsys):
    m = ran(tmp_path, monkeypatch, request, STOPPED["markup"][0])
    assert main(["explore", "reopen", SITE]) == 0
    n, lines = agree(m, capsys, tmp_path)
    assert n == 6 and "was stopped" not in lines[0]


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
