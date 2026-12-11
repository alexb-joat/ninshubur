# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""A replay reads local files, so it skips the per-host pause and books nothing on the shared clock; the demo keeps both.

Before this, a replay of the shipped samples waited about 11 s (12 pages from one host at one request a second), and
every test that replays paid it.
"""
from __future__ import annotations

import asyncio

from ninshubur import fetch
from ninshubur.__main__ import App, main, use_replay
from ninshubur.home import ensure_home
from ninshubur.pace import pace_path
from ninshubur.replay import replay_resolver, replay_transport
from tests.conftest import SAMPLES, write_config, write_profiles


def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    ensure_home(home)
    write_config(home)
    write_profiles(home)
    return home


def test_a_replay_run_never_pauses_and_books_nothing(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    seen: list[tuple[float, bool, bool]] = []  # (pause computed, slept for real, booked the shared clock)
    real_wait = fetch.HostGate.wait

    async def watched_wait(self, host, min_delay, crawl_delay):
        delay = await real_wait(self, host, min_delay, crawl_delay)
        seen.append((delay, self.sleep is asyncio.sleep, self.shared is not None))
        return delay

    monkeypatch.setattr(fetch.HostGate, "wait", watched_wait)
    assert main(["run", "--replay", str(SAMPLES)]) == 0
    assert len(seen) > 1 and any(delay > 0 for delay, _, _ in seen)  # the gate still works out each pause
    assert not any(slept or booked for _, slept, booked in seen)
    assert not pace_path(home).exists()


def test_the_demo_keeps_the_pause_and_the_shared_clock(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    app = App(quiet_overlay=True)
    use_replay(app, replay_transport(SAMPLES), replay_resolver, pace=True)
    assert app.fetcher.gate.shared is not None and app.fetcher.gate.sleep is asyncio.sleep
    asyncio.run(app.fetcher.aclose())
    use_replay(app, replay_transport(SAMPLES), replay_resolver)
    assert app.fetcher.gate.shared is None and app.fetcher.gate.sleep is not asyncio.sleep
    asyncio.run(app.fetcher.aclose())
