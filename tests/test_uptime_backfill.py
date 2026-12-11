# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The uptime backfill: hourly pseudo-beats from ``explorer_frontier.fetched_at`` (a fake database, a fake clock)."""
from __future__ import annotations

import json
import os
import sqlite3

import pytest

from ninshubur import heartbeat, uptime
from ninshubur import uptime_backfill as ub
from ninshubur.__main__ import main

T0 = 1_800_000_000.0 - (1_800_000_000.0 % 3600)   # on the hour
H = 3600.0


def frontier(rows):
    """A fake explorer database holding only the columns the reader uses. rows: (added_at, status, fetched_at)."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE explorer_frontier (url TEXT PRIMARY KEY, added_at REAL NOT NULL, status TEXT NOT NULL, "
                 "fetched_at REAL)")
    for i, (added, status, got) in enumerate(rows):
        conn.execute("INSERT INTO explorer_frontier VALUES (?,?,?,?)", (f"https://x.test/{i}", added, status, got))
    return conn


def run(beats, cutoff):
    """The uptime of the reconstructed beats up to the cutoff, as ``uptime.read`` counts them."""
    return uptime.compute(beats, cutoff, (cutoff - beats[0]["at"]) / 86400 + 1e-6)


def test_a_day_with_a_fetch_every_hour_is_all_worked():
    rows = [(T0 + h * H, "fetched", T0 + h * H + 600) for h in range(24)]
    beats = ub.reconstruct(frontier(rows), T0 + 24 * H)
    assert [b["at"] for b in beats] == [T0 + h * H for h in range(24)]
    assert all(b["reconstructed"] is True and b["who"] == "explorer" and b["worked"] and b["due"] for b in beats)
    st = run(beats, T0 + 24 * H).streams["explorer"]
    assert (st.worked, st.lost, st.n, st.share) == (24, 0, 24, 1.0)


def test_a_gap_with_urls_waiting_is_lost_cycles_with_a_reason():
    rows = [(T0 + h * H, "fetched", T0 + h * H + 600) for h in range(6)]
    rows += [(T0 + 5 * H, "queued", None)]                              # waiting from hour 5 on, nothing fetched
    rows += [(T0 + 12 * H, "fetched", T0 + 12 * H + 60)]                # then one more page at hour 12
    beats = ub.reconstruct(frontier(rows), T0 + 14 * H)
    rep = run(beats, T0 + 14 * H)
    st = rep.streams["explorer"]
    # worked: hours 0-5 and 12. The queued row waits through hours 6-11 and 13, so those seven are lost, none idle.
    assert (st.worked, st.lost, st.n, st.idle) == (7, 7, 14, 0)
    assert rep.why_lost == {"no_fetch": 7}


def test_hours_with_nothing_waiting_are_not_counted():
    rows = [(T0, "fetched", T0 + 60), (T0 + 5 * H, "fetched", T0 + 5 * H + 60)]   # one URL at a time, queue empty between
    beats = ub.reconstruct(frontier(rows), T0 + 7 * H)
    assert [(b["due"], b["worked"]) for b in beats] == [(True, True)] + [(False, False)] * 4 + [(True, True), (False, False)]
    st = run(beats, T0 + 7 * H).streams["explorer"]
    assert (st.worked, st.lost, st.idle) == (2, 0, 5)


def test_a_dropped_row_is_not_waiting():
    rows = [(T0, "fetched", T0 + 60), (T0 + H, "dropped", None)]
    beats = ub.reconstruct(frontier(rows), T0 + 4 * H)
    assert [b["due"] for b in beats] == [True, False, False, False]


def test_the_count_starts_at_the_first_fetch_not_at_the_window():
    """A window that starts before the first fetch: nothing before the first page is made up."""
    rows = [(T0 - 10 * H, "queued", None), (T0 + 3 * H + 5, "fetched", T0 + 3 * H + 60)]
    beats = ub.reconstruct(frontier(rows), T0 + 5 * H)
    assert beats[0]["at"] == T0 + 3 * H
    rep = uptime.compute(beats, T0 + 5 * H, 30)         # a 30 day window reaching far before the first fetch
    assert rep.since == T0 + 3 * H
    assert rep.streams["explorer"].n == 2


def test_the_cutoff_hour_is_left_out_and_no_fetch_at_all_gives_nothing():
    rows = [(T0, "fetched", T0 + 60)]
    assert [b["at"] for b in ub.reconstruct(frontier(rows), T0 + 2.5 * H)] == [T0, T0 + H]
    assert ub.reconstruct(frontier(rows), T0 + 0.5 * H) == []
    assert ub.reconstruct(frontier([(T0, "queued", None)]), T0 + 9 * H) == []


def test_the_cutoff_is_the_first_real_explorer_beat(tmp_path):
    assert ub.cutoff(tmp_path, T0 + 9 * H) == T0 + 9 * H
    heartbeat.beat(tmp_path, "daemon", now=T0 + 2 * H, due=True, worked=True, period_s=30.0)
    assert ub.cutoff(tmp_path, T0 + 9 * H) == T0 + 9 * H      # a daemon beat is not the explorer's
    heartbeat.explorer_beat(tmp_path, now=T0 + 6 * H, due=True, worked=True)
    heartbeat.explorer_beat(tmp_path, now=T0 + 7 * H, due=True, worked=True)
    assert ub.cutoff(tmp_path, T0 + 9 * H) == T0 + 6 * H


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_real_beat_files_are_byte_identical_before_and_after(tmp_path):
    for h in range(6, 9):
        heartbeat.explorer_beat(tmp_path, now=T0 + h * H, due=True, worked=h != 7, why="" if h != 7 else "tripwire")
    before = tree(heartbeat.beat_dir(tmp_path, "explorer"))
    rows = [(T0 + h * H, "fetched", T0 + h * H + 60) for h in range(4)]
    path = ub.write(tmp_path, ub.reconstruct(frontier(rows), ub.cutoff(tmp_path, T0 + 10 * H)))
    assert tree(heartbeat.beat_dir(tmp_path, "explorer")) == before
    assert before  # the explorer's real beats are there to compare
    assert path.parent == tmp_path / ub.DIR
    assert path.parent not in (tmp_path / heartbeat.DIR, heartbeat.beat_dir(tmp_path, "explorer"))
    assert not list((tmp_path / ub.DIR).glob("*.tmp"))
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name != "posix", reason="symlinks need POSIX here")
def test_a_planted_tmp_symlink_is_removed_not_written_through(tmp_path):
    """A .tmp link pointing at a real beat file must not overwrite it (review, 2 Dec)."""
    heartbeat.explorer_beat(tmp_path, now=T0 + 6 * H, due=True, worked=True, why="")
    before = tree(heartbeat.beat_dir(tmp_path, "explorer"))
    real = next(p for p in heartbeat.beat_dir(tmp_path, "explorer").rglob("*") if p.is_file())
    (tmp_path / ub.DIR).mkdir(parents=True, exist_ok=True)
    os.symlink(real, ub.path(tmp_path).with_name(ub.path(tmp_path).name + ".tmp"))
    ub.write(tmp_path, ub.reconstruct(frontier([(T0, "fetched", T0 + 60)]), T0 + 2 * H))
    assert tree(heartbeat.beat_dir(tmp_path, "explorer")) == before
    assert ub.load(tmp_path)


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name != "posix", reason="symlinks need POSIX here")
def test_a_symlinked_reconstructed_folder_is_refused(tmp_path):
    (tmp_path / heartbeat.DIR).mkdir(parents=True, exist_ok=True)
    ub.path(tmp_path).parent.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(tmp_path / heartbeat.DIR, ub.path(tmp_path).parent)
    with pytest.raises(OSError, match="symlink"):
        ub.write(tmp_path, ub.reconstruct(frontier([(T0, "fetched", T0 + 60)]), T0 + 2 * H))
    assert not list((tmp_path / heartbeat.DIR).iterdir())


def test_written_beats_load_back_and_a_rerun_replaces_them(tmp_path):
    rows = [(T0 + h * H, "fetched", T0 + h * H + 60) for h in range(3)]
    beats = ub.reconstruct(frontier(rows), T0 + 3 * H)
    ub.write(tmp_path, beats)
    assert ub.load(tmp_path) == beats
    ub.write(tmp_path, beats[:1])
    assert ub.load(tmp_path) == beats[:1]


def test_load_skips_broken_lines_and_lines_not_marked_reconstructed(tmp_path):
    p = ub.path(tmp_path)
    p.parent.mkdir(parents=True)
    good = {"at": T0, "who": "explorer", "period_s": 3600.0, "due": True, "worked": True, "reconstructed": True}
    real = dict(good, at=T0 + H, reconstructed=False)
    p.write_text("\n".join([json.dumps(good), "{not json", json.dumps(real), json.dumps({"at": 1})]) + "\n", encoding="utf-8")
    assert ub.load(tmp_path) == [good]
    assert ub.load(tmp_path / "nowhere") == []


# ---- how `ninshubur uptime` shows it ----------------------------------------------------------------------------------


def stored(home, rows, cut):
    ub.write(home, ub.reconstruct(frontier(rows), cut))


def test_uptime_counts_reconstructed_hours_apart_from_the_real_beats(tmp_path):
    rows = [(T0 + h * H, "fetched", T0 + h * H + 60) for h in range(4)] + [(T0 + 3 * H, "queued", None)]
    stored(tmp_path, rows, T0 + 8 * H)                          # hours 0-3 worked, 4-7 waiting and lost
    for h in (8, 9):
        heartbeat.explorer_beat(tmp_path, now=T0 + h * H, due=True, worked=True)
    rep = uptime.read(tmp_path, T0 + 9.5 * H, 2)
    real = rep.streams["explorer"]
    assert (real.worked, real.lost, rep.since) == (2, 0, T0 + 8 * H)      # the real count is only the real beats
    rec = rep.reconstructed.streams["explorer"]
    assert (rec.worked, rec.lost, rec.n) == (4, 4, 8)
    assert rep.reconstructed.why_lost == {"no_fetch": 4}
    j = rep.as_json()
    assert j["streams"]["explorer"]["n"] == 2
    assert j["reconstructed"]["streams"]["explorer"]["n"] == 8 and j["reconstructed"]["awake_known"] is False
    assert j["reconstructed"]["source"] == "explorer_frontier.fetched_at"


def test_the_printed_report_says_reconstructed_on_its_own_line(tmp_path):
    rows = [(T0, "fetched", T0 + 60), (T0, "queued", None)]
    stored(tmp_path, rows, T0 + 4 * H)
    heartbeat.explorer_beat(tmp_path, now=T0 + 4 * H, due=True, worked=True)
    text = "\n".join(uptime.lines(uptime.read(tmp_path, T0 + 4.5 * H, 1)))
    assert "RECONSTRUCTED, not heartbeats" in text
    assert "reconstructed: 4 cycles, 3 lost" in text and "upper bound" in text
    real = text.split("RECONSTRUCTED")[0]
    assert "worked 1 of 1 due cycles (n=1, lost 0)" in real and "reconstructed" not in real.lower()


def test_with_no_real_beat_yet_the_reconstruction_is_all_there_is(tmp_path):
    stored(tmp_path, [(T0, "fetched", T0 + 60), (T0, "queued", None)], T0 + 3 * H)
    rep = uptime.read(tmp_path, T0 + 3 * H, 2)
    assert rep.streams == {} and rep.since is None
    text = "\n".join(uptime.lines(rep))
    assert "no heartbeat yet" in text and "reconstructed: 3 cycles, 2 lost" in text


def test_reconstructed_hours_inside_a_shorter_window_are_cut_to_it(tmp_path):
    stored(tmp_path, [(T0, "fetched", T0 + 60), (T0, "queued", None)], T0 + 48 * H)
    rep = uptime.read(tmp_path, T0 + 48 * H, 1)               # only the last 24 hours
    assert rep.reconstructed.streams["explorer"].n == 24
    assert rep.reconstructed.since == T0 + 24 * H


def test_real_explorer_beats_older_than_the_window_mean_nothing_is_rebuilt(tmp_path):
    stored(tmp_path, [(T0, "fetched", T0 + 60), (T0, "queued", None)], T0 + 20 * H)
    heartbeat.explorer_beat(tmp_path, now=T0 + 20 * H, due=True, worked=True)
    heartbeat.explorer_beat(tmp_path, now=T0 + 30 * H, due=True, worked=True)
    assert uptime.read(tmp_path, T0 + 30.5 * H, 0.2).reconstructed is None   # the last 4.8 hours: all real


def test_the_command_previews_then_writes(home, capsys, monkeypatch):
    from ninshubur.explorer import store
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: T0 + 9 * H)
    from ninshubur.explorer.frontier import SCHEMA
    conn = store.connect(home)
    with conn:
        for stmt in SCHEMA:
            conn.execute(stmt)
        for i in range(3):
            conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at) "
                         "VALUES (?, 's', 'h', 'p', 0, ?, 'fetched', ?)", (f"https://x.test/{i}", T0 + i * H, T0 + i * H + 60))
    conn.close()
    assert main(["uptime-backfill"]) == 0
    out = capsys.readouterr().out
    assert "9 hours" in out and "3 with a page read" in out and "preview only" in out
    assert not ub.path(home).exists()
    assert main(["uptime-backfill", "--write"]) == 0
    assert "wrote" in capsys.readouterr().out and len(ub.load(home)) == 9
    assert not (home / heartbeat.DIR).exists()


def test_the_command_without_an_explorer_database_says_so(home, capsys):
    assert main(["uptime-backfill", "--write"]) == 1
    assert "no explorer database" in capsys.readouterr().err
    assert not ub.path(home).exists()
