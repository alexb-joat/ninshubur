# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The explorer's record caps: the longest each record field may be, in characters. This is the one table for the
parser inside the sandbox (``extract.py`` clips to it), the parent's output check and clean step (``sandbox.py``)
and main Ninshubur's hand-off check (``handoff.py``, which adds its own keys), so the three can't drift apart and
the explorer can't hand off a line main refuses.

Plain constants that import nothing: ``extract.py`` loads this module inside the bwrap sandbox. Changing a number
here changes all three at once; ``tests/test_explorer_record_caps.py`` pins today's numbers so that is deliberate.
"""

RECORD_CAPS = {"name": 200, "url": 2048, "start": 40, "end": 40, "place": 160, "org": 160}
