# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One bad byte or one torn line in a JSONL file does not stop a reader or swallow the next record."""
from __future__ import annotations

from ninshubur import logs

BAD = b'{"n":0,"x":"\xff\xfe"}\n'


def test_read_jsonl_skips_a_line_that_is_not_utf8(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_bytes(b'{"n":1}\n' + BAD + b'{"n":2}\n')
    assert logs.read_jsonl(p) == [{"n": 1}, {"n": 2}]
    assert logs.read_jsonl(p, limit=1) == [{"n": 2}]
