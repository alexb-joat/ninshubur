# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""JSON that starts with a byte order mark, found by the policy hunt of 9 Dec 2026: ``json.loads`` accepts it as bytes, but
``load_json`` decoded it as plain UTF-8 and refused a feed that the standard library reads."""
from __future__ import annotations

import pytest

from ninshubur import detectors


@pytest.mark.parametrize("data,value", [
    (b"\xef\xbb\xbf{}", {}), (b"\xef\xbb\xbf[1, 2]", [1, 2]), ("﻿[1]", [1]), (b'\xef\xbb\xbf"caf\xc3\xa9"', "café"),
    (b" \n\xef\xbb\xbf".strip() + b"1", 1),
])
def test_a_byte_order_mark_before_json_is_skipped(data, value):
    assert detectors.load_json(data) == value


@pytest.mark.parametrize("data", [b"\xef\xbb\xbf", b"\xef\xbb\xbf\xef\xbb\xbf{}", b" \xef\xbb\xbf{}", b"{}\xef\xbb\xbf", "﻿﻿{}"])
def test_a_mark_anywhere_else_is_still_an_error_and_only_a_value_error(data):
    with pytest.raises(ValueError):
        detectors.load_json(data)
