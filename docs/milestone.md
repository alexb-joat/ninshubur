# Where the code is short of the README

The [README](../README.md) describes the milestone Ninshubur is heading for. This page lists each README claim the code doesn't fully meet yet: what the code does today, and what would close the gap. When a gap closes, its row is removed in the same change. Row numbers like G17 point to [docs/guardrails.md](guardrails.md), which names the function and the test for each rule.

| README says | Today | What closes it |
|---|---|---|
| **Three rules:** "Links found in content become *candidates* for a human, never fetch targets." | Two fenced exceptions. The event-sites adapter follows up to 4 links per event homepage, on the same site, whose path or text names speakers, sponsors, exhibitors, partners, the lineup or the agenda (G17). The explorer follows links up to 2 hops and 20 per page, and only after you start it (G42). Every other link found in a page becomes a candidate. | Either the two exceptions go, or the README sentence names them. |
| **Layout:** "`fetch.py` the ONLY network gate". | Every request to a website goes through `fetch.py`. Other connections: the model endpoints in `config.yaml` (`llm.py`, `tryit.py`), Unix sockets on this machine for the live page (`live.py`, `webscreen.py`), and a loopback self-test of the explorer's sandbox (`explorer/sandbox.py`). [SECURITY.md](../SECURITY.md) lists them, and `tests/test_guardrails.py` holds the package to that list. | Either those connections go through one gate too, or the README line says "the gate every request to a website goes through". |
