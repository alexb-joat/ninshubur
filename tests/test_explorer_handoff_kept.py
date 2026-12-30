# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page counts as handed over only once its records are safely in the hand-off file. The explorer is killed (SIGKILL, in a process
of its own) before every statement it sends to its database, before every file call, and in the middle of every line; the disk is
full; the day's file is full. Each time the next run gives main every record once."""
from __future__ import annotations

import errno
import json
import os
import shutil
import signal
import sqlite3

import pytest

from ninshubur.explorer import handoff
from ninshubur.home import ensure_home
from ninshubur.logs import read_jsonl
from ninshubur.policy import Policy
from tests.conftest import NOW
from tests.test_look_again import DAY, Shop, make, shelf_page

HOUR = 3600
fork = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")


def once(ppd: int = 24, **kw):
    """An order that reads each page one time (no ``look_again``)."""
    return make(much={"pages_per_day": ppd, "budget_share": 0.1}, **kw)


def seats_order(look: str = "7d"):
    """An order that requires a number which is no part of the thing's name: a change of it gives the record another id."""
    return make(look, fields={"name": {"type": "str", "required": True}, "seats": {"type": "int", "required": True}},
                how={"structured": {"types": ["Dataset"], "map": {"name": "name", "seats": "seats"}}})


def seats_page(**seats: int) -> str:
    ld = json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "Dataset", "name": n, "seats": str(v)} for n, v in seats.items()]})
    return f"<html><head><title>Shelf</title><script type='application/ld+json'>{ld}</script></head><body>x</body></html>"


def event_page(*names: str) -> str:
    ld = "".join(f"<script type='application/ld+json'>{json.dumps({'@type': 'Event', 'name': n, 'startDate': '2027-05-01'})}</script>"
                 for n in names)
    return f"<html><head><title>Calendar</title>{ld}</head><body><a href='/more'>more</a></body></html>"


def open_shop(home, pages, order=None, at: float = NOW) -> Shop:
    """The same data folder opened again, as the next program does."""
    s = Shop(home, Policy.load(home), pages, order)
    s.e.clock.t = at
    return s


def titles(s: Shop) -> list[str]:
    return sorted(r[0] for r in s.main.execute("SELECT title FROM items"))


def killed(work, step: int) -> bool:
    """``work()`` in a process of its own, which is killed at its ``step``-th step; False when it had fewer steps and ended. ``work``
    gets the function that starts the count: it takes the database connection to watch."""
    pid = os.fork()
    if pid:
        _, status = os.waitpid(pid, 0)
        assert os.WIFSIGNALED(status) or os.waitstatus_to_exitcode(status) == 0, "the child failed"
        return os.WIFSIGNALED(status)
    done = 0

    def tick(*_):
        nonlocal done
        done += 1
        if done == step:
            os.kill(os.getpid(), signal.SIGKILL)

    def ticking(real):
        def call(*a, **kw):
            tick()
            return real(*a, **kw)
        return call

    def watch(conn: sqlite3.Connection) -> None:
        conn.set_trace_callback(tick)
        write = os.write

        def in_two(fd, data):
            tick()
            if done == step - 1:          # the next step is the middle of this write
                write(fd, data[:len(data) // 2])
            tick()
            return write(fd, data)
        os.write = in_two
        for name in ("open", "fsync", "unlink"):
            setattr(os, name, ticking(getattr(os, name)))
    try:
        work(watch)
        os._exit(0)
    except BaseException:
        import traceback
        traceback.print_exc()
        os._exit(1)


def each_step(tmp_path):
    """A fresh data folder for each step to kill at."""
    step = 0
    while True:
        step += 1
        shutil.rmtree(tmp_path / f"h{step - 1}", ignore_errors=True)
        home = ensure_home(tmp_path / f"h{step}")
        os.environ["NINSHUBUR_HOME"] = str(home)
        yield step, home


@fork
@pytest.mark.parametrize("kind", ["read_once", "look_again", "events"])
def test_killed_at_any_step_the_next_run_gives_every_record_once(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    names, order_id = ["east", "north", "south"], None if kind == "events" else "tides"
    page = event_page(*names) if kind == "events" else shelf_page(dict.fromkeys(names, "A"), links=("/more",))
    order = once() if kind == "read_once" else make("7d")
    lost, steps = [], 0
    for step, home in each_step(tmp_path):
        pages = {"/first": "<html><head><title>x</title></head><body>hello</body></html>", "/list": page}

        def work(watch, home=home, pages=pages):
            s = open_shop(home, pages, order)
            s.offer("/first", order=order_id)
            s.run(0)             # the site is in trial now, so another page may be read the same day
            s.offer("/list", order=order_id)
            watch(s.e.fr.conn)
            s.run(HOUR)
        if not killed(work, step):
            break
        steps = step
        s = open_shop(home, pages, at=NOW + 2 * HOUR)
        s.run(HOUR)
        got, asked = titles(s), list(s.asked)
        s.run(HOUR)
        if got != names or titles(s) != names or [p for p, _ in s.asked if p == "/list"]:
            lost.append((step, got, asked, s.asked))
        s.main.close()
        s.e.fr.conn.close()
    assert steps > 40 and lost == []


@fork
def test_killed_at_any_step_of_a_second_read_the_new_value_replaces_the_old_row(tmp_path, monkeypatch):
    """``seats`` is required, so its change gives the record another id: the retry must still replace the row."""
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    order = seats_order()
    wrong = []
    for step, home in each_step(tmp_path):
        def work(watch, home=home):
            pages = {"/list": seats_page(north=1)}
            s = open_shop(home, pages, order)
            s.offer("/list")
            s.run(0)
            pages["/list"] = seats_page(north=2)
            watch(s.e.fr.conn)
            s.run(7 * DAY)
        if not killed(work, step):
            break
        s = open_shop(home, {"/list": seats_page(north=3)}, at=NOW + 7 * DAY)
        asked = s.run(HOUR)
        if s.rows() != [{"name": "north", "seats": 3 if asked else 2}]:      # not asked: the second read had handed its record off
            wrong.append((step, asked, s.rows()))
        s.main.close()
        s.e.fr.conn.close()
    assert step > 40 and wrong == []


# -- a disk or a file that is full -----------------------------------------------------------------------------------
def full_disk(monkeypatch, after: int = 0, half: bool = False):
    """The hand-off file takes ``after`` lines, then (with ``half``) half of the next, then nothing, as a full disk does."""
    real, seen = os.write, []

    def write(fd, data):
        if data.startswith((b'{"v": 1', b'{"v": 2')) or seen and seen[-1] == "half":
            if len(seen) >= after:
                if half and "half" not in seen:
                    seen.append("half")
                    return real(fd, data[:len(data) // 2])
                raise OSError(errno.ENOSPC, "No space left on device")
            seen.append("line")
        return real(fd, data)
    monkeypatch.setattr(handoff.os, "write", write)


@pytest.mark.parametrize("events", [False, True], ids=["order", "events"])
@pytest.mark.parametrize(("after", "half"), [(0, False), (0, True), (1, False), (2, True)])
def test_a_page_whose_records_met_a_full_disk_is_read_again_the_next_run(home, monkeypatch, after, half, events):
    names = ["east", "north", "south"]
    pages = {"/list": event_page(*names) if events else shelf_page(dict.fromkeys(names, "A"))}
    s = open_shop(home, pages, once())
    s.offer("/list", order=None if events else "tides")
    with monkeypatch.context() as m:
        full_disk(m, after, half)
        s.run()
    assert len(titles(s)) == after
    assert s.run() == ["/list"] and titles(s) == names
    assert s.run() == [] and s.run(DAY) == []        # once is enough
    s.main.close()


def test_an_error_that_shows_only_at_the_sync_counts_as_not_written(home, monkeypatch):
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, once())
    s.offer("/list")
    with monkeypatch.context() as m:
        def broken(fd):
            raise OSError(errno.EIO, "Input/output error")
        m.setattr(handoff.os, "fsync", broken)
        s.run()
    assert s.row("/list")["owed"] is not None
    assert s.run() == ["/list"] and titles(s) == ["north"]
    s.main.close()


def test_a_disk_that_stays_full_costs_the_site_two_requests_a_day_at_most(home, monkeypatch):
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, once(), at=NOW - NOW % DAY)
    s.offer("/list")
    with monkeypatch.context() as m:
        full_disk(m)
        assert [s.run() for _ in range(20)].count(["/list"]) == 2
    s.run(DAY)
    assert titles(s) == ["north"]
    s.main.close()


def test_the_records_a_full_file_left_out_come_the_next_day(home, monkeypatch):
    names = ["east", "north", "south"]
    s = open_shop(home, {"/list": shelf_page(dict.fromkeys(names, "A"))}, make("7d"), at=NOW - NOW % DAY)
    s.offer("/list")
    with monkeypatch.context() as m:
        m.setattr(handoff, "MAX_FILE", 500)
        s.run()
        assert 0 < len(titles(s)) < 3
        assert s.run() == s.run() == []              # the file stays full until the day is over
    s.run(DAY)
    assert titles(s) == names
    s.main.close()


def test_a_page_whose_records_the_order_refuses_is_not_read_again(home):
    """A line that is refused for what it says is refused tomorrow too: the page owes nothing."""
    order = once(fields={"name": {"type": "str", "required": True}, "publisher": {"type": "str", "required": True}},
                 how={"structured": {"types": ["Dataset"], "map": {"name": "name", "publisher": "publisher.name"}}})
    s = open_shop(home, {"/list": shelf_page({"north": None})}, order)
    s.offer("/list")
    assert s.run() == ["/list"] and s.row("/list")["owed"] is None
    assert s.run() == s.run(DAY) == [] and titles(s) == []
    s.main.close()


def test_a_full_disk_under_the_explorers_database_keeps_the_page(home, monkeypatch):
    """SQLite says ``database or disk is full`` in the middle of a page's work: this machine's trouble, so the page stays to be read."""
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, once())
    s.offer("/list")
    with monkeypatch.context() as m:
        def full(*a, **kw):
            e = sqlite3.OperationalError("database or disk is full")
            e.sqlite_errorcode = sqlite3.SQLITE_FULL
            raise e
        m.setattr("ninshubur.explorer.ladder.Ladder.after_fetch", full)
        s.run()
    assert [x.code for x in s.rep.lines] == ["cycle_error:OperationalError"]
    s.run(DAY)
    assert titles(s) == ["north"]
    s.main.close()


# -- limits a retry keeps to ------------------------------------------------------------------------------------------
def test_a_retry_counts_for_the_site_and_the_order_and_waits_for_a_paused_order(home, monkeypatch):
    from tests.test_order_run import write_order
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, once(ppd=24), at=NOW - NOW % DAY)
    s.offer("/list")
    with monkeypatch.context() as m:
        full_disk(m)
        s.run()
    write_order(home, once(state="paused"))
    assert s.run() == [] and s.run(DAY) == []
    write_order(home, once())
    s.e.clock.t -= DAY + HOUR
    from ninshubur.explorer.reach import orders as reach_orders
    assert s.run() == ["/list"] and titles(s) == ["north"]
    assert reach_orders.running(home, s.e.fr.conn, s.e.clock.now()).left == {"tides": 22}
    site = s.e.fr.conn.execute("SELECT pages_day FROM explorer_sites WHERE site='shelf.example'").fetchone()[0]
    assert site == 2
    s.main.close()


@pytest.mark.parametrize("n", [29, 31])
def test_pages_read_again_for_their_records_do_not_stop_the_site(home, monkeypatch, n):
    """The records of a retry are known already. Thirty pages in a row with nothing new stop a site, but these are no new pages."""
    pages = {f"/p{i}": shelf_page({f"thing-{i:02}": "A"}) for i in range(n)}
    s = Shop(home, Policy.load(home), pages, once(100), pages_per_site_day=200, trial_pages_per_day=200, pages_per_shape=200)
    s.e.clock.t = NOW - NOW % DAY
    s.offer(*pages)
    with monkeypatch.context() as m:
        full_disk(m)
        while s.e.fr.conn.execute("SELECT 1 FROM explorer_frontier WHERE status='queued'").fetchone():
            assert s.run(1)
    assert titles(s) == []
    for _ in range(2 * n):
        s.run(HOUR)
    assert (s.e.fr.conn.execute("SELECT status FROM explorer_sites WHERE site='shelf.example'").fetchone()[0], titles(s)) == (
        "open", [f"thing-{i:02}" for i in range(n)])
    s.main.close()


def test_a_page_that_owes_its_records_is_not_read_sooner_by_look_again(home, monkeypatch):
    """After its second failure of the day a page waits for the next day, also when its order reads pages again every hour."""
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, make("1h"), at=NOW - NOW % DAY)
    s.offer("/list")
    s.run(60)
    s.pages["/list"] = shelf_page({"north": "B"})
    with monkeypatch.context() as m:
        full_disk(m)
        assert [s.run(HOUR) for _ in range(12)].count(["/list"]) == 2
    s.run(DAY)
    assert [r["publisher"] for r in s.rows()] == ["B"]
    s.main.close()


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP])
def test_a_file_system_that_cannot_sync_is_no_failed_write(home, monkeypatch, code):
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, once())
    s.offer("/list")

    def no_sync(fd):
        raise OSError(code, os.strerror(code))
    monkeypatch.setattr(handoff.os, "fsync", no_sync)
    s.run()
    assert titles(s) == ["north"] and s.row("/list")["owed"] is None and s.run() == []
    s.main.close()


# -- a store from before ----------------------------------------------------------------------------------------------
def test_a_store_of_0_3_2_works_on(home, monkeypatch):
    """The tables as v0.3.2 made them, with one page read, one waiting, and the hand-off line main took."""
    s = open_shop(home, {"/old": shelf_page({"old": "A"})}, once())
    s.offer("/old")
    s.run()
    c = s.e.fr.conn
    for col in ("gave_at", "misses", "earlier_today", "read_as", "ended", "owed"):
        c.execute(f"ALTER TABLE explorer_frontier DROP COLUMN {col}")
    c.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, order_id) "
              "VALUES ('https://shelf.example/list','shelf.example','shelf.example','/list',0,?,'tides')", (NOW,))
    c.close()
    s.main.close()
    s = open_shop(home, {"/old": shelf_page({"old": "A"}), "/list": shelf_page({"north": "A"})}, at=NOW + 2 * HOUR)
    with monkeypatch.context() as m:
        full_disk(m)
        assert s.run() == ["/list"]
    assert s.run() == ["/list"] and titles(s) == ["north", "old"] and s.run(DAY) == []
    assert not [r for r in read_jsonl(home / "explorer" / "logs" / "explorer.jsonl") if r["event"] == "cycle_error"]
    s.main.close()


# -- main's side: killed while it reads the file ------------------------------------------------------------------------
@fork
def test_main_killed_at_any_step_reads_on_without_an_old_row(tmp_path, monkeypatch):
    """Two readings of one page wait in the file, and ``seats`` is required, so the second line takes the row of the first. Read
    again from the start, the first line would find no row of its own and add the old value as a second one."""
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    order = seats_order("1h")
    away = type("Away", (), {"read": lambda self, cfg: None})()
    want = [{"name": "east", "seats": 1}, {"name": "north", "seats": 2}]
    wrong = []
    for step, home in each_step(tmp_path):
        def work(watch, home=home):
            pages = {"/list": seats_page(north=1, east=1)}
            s = open_shop(home, pages, order, at=NOW - NOW % DAY)
            s.offer("/list")
            inbox, s.inbox = s.inbox, away
            s.run(0)
            pages["/list"] = seats_page(north=2, east=1)
            s.run(2 * HOUR)            # the same day, so both readings stand in one file
            watch(s.main)
            inbox.read(s.cfg)
        if not killed(work, step):
            break
        s = open_shop(home, {}, at=NOW + DAY)
        s.inbox.read(s.cfg)
        size = sum(p.stat().st_size for p in (home / "explorer" / "out").iterdir())
        read = s.main.execute("SELECT SUM(offset), SUM(lines), SUM(stored) FROM explorer_inbox").fetchone()
        if sorted(s.rows(), key=str) != want or tuple(read) != (size, 4, 4):
            wrong.append((step, s.rows(), tuple(read)))
        s.main.close()
        s.e.fr.conn.close()
    assert step > 20 and wrong == []
