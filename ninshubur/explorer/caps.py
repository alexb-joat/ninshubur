# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The explorer's record caps: the longest each record field may be, in characters. This is the one table for the
parser inside the sandbox (``extract.py`` clips to it), the parent's output check and clean step (``sandbox.py``)
and main Ninshubur's hand-off check (``handoff.py``, which adds its own keys), so the three can't drift apart and
the explorer can't hand off a line main refuses.

Plain constants that import nothing: ``extract.py`` loads this module inside the bwrap sandbox. Changing a number
here changes all three at once; ``tests/test_explorer_record_caps.py`` pins today's numbers so that is deliberate.
"""

RECORD_CAPS = {"name": 200, "url": 2048, "start": 40, "end": 40, "place": 160, "org": 160, "published": 40, "status": 12}
# The keys a record may leave out: ``published`` (the date the page states it was published) is there only when the page
# says one, so a record without it is exactly what it was before the field existed. ``status`` likewise: only an event the page
# calls cancelled or postponed has it, and it stays in the explorer (no hand-off line carries it).
OPTIONAL_KEYS = frozenset({"published", "status"})
