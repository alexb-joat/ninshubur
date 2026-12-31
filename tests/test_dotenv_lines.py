# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""How a line of a ``.env`` is read: as a shell and other tools read the common ones."""
import os

import pytest

from ninshubur.envvars import load_dotenv


@pytest.mark.parametrize("line, value", [
    ("SAMPLE=v2", "v2"),
    ("SAMPLE=v2 # my key", "v2"),
    ("SAMPLE=v2\t# my key", "v2"),
    ("SAMPLE= # not filled in yet", ""),
    ("SAMPLE=v#2", "v#2"),
    ("SAMPLE=#2", "#2"),
    ('SAMPLE="v 2 # x"', "v 2 # x"),
    ("SAMPLE='v 2 # x'  # a note, isn't it", "v 2 # x"),
    ('SAMPLE="it\'s"', "it's"),
    ("export SAMPLE=v1", "v1"),
    ("  export\tSAMPLE = v1", "v1"),
    ("SAMPLE=a=b", "a=b"),
    ("SAMPLE=/x/my data", "/x/my data"),
])
def test_a_line_gives_its_name_and_value(tmp_path, monkeypatch, line, value):
    monkeypatch.setattr(os, "environ", {})
    f = tmp_path / ".env"
    f.write_text(f"# a comment\n{line}\n", encoding="utf-8")
    f.chmod(0o600)
    assert load_dotenv(f) == 1
    assert os.environ == {"SAMPLE": value}


def test_a_name_that_only_starts_with_export_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    (tmp_path / ".env").write_text("exported=1\nexport=2\n", encoding="utf-8")
    load_dotenv(tmp_path / ".env")
    assert os.environ == {"exported": "1", "export": "2"}
