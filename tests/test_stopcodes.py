"""The stop table (ninshubur/stopcodes.py): every code has a row, a code with no row is a stop that waits for Alex."""
import ast
import re
from pathlib import Path

import pytest

from ninshubur import stopcodes
from ninshubur.explorer import ladder
from ninshubur.stopcodes import ENVIRONMENT, SAFETY, TABLE, classify

ROOT = Path(stopcodes.__file__).parent
STOP_SITES = ("explorer/frontier.py", "explorer/ladder.py", "explorer/gate.py", "explorer/tripwire.py", "explorer/cycle.py")
# strings in those files that start like a stop reason (`word:`) but are not one; each says why
NOT_A_STOP = {"cycle_error": "per-URL outcome, has its own row `cycle_error`",
              "redirect_refused": "a fetch outcome for one URL (the redirect target was not queued); no site is stopped by it",
              "refused": "the fetcher's `refused:<code>` error text, a refusal of one request",
              "explore": "the `explore run` command's own messages", "https": "a URL"}


def _prefixes(path: Path):
    """The leading static text of every string literal and f-string in a module."""
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.JoinedStr):
            lead = ""
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    lead += part.value
                else:
                    break
            yield lead


def _found_in_code() -> set[str]:
    out: set[str] = set()
    for name in STOP_SITES:
        for text in _prefixes(ROOT / name):
            m = re.match(r"([a-z][a-z_0-9]*):", text)
            if m:
                out.add(m.group(1))
    return out


def test_every_row_has_a_known_class_and_a_reason():
    for code, row in TABLE.items():
        assert row.code == code and row.cls in (SAFETY, ENVIRONMENT), code
        assert row.why.endswith("."), code


def test_environment_rows_have_a_backoff_and_say_so_when_they_have_no_cap():
    no_cap = {"offline", "byte_budget", "lock_stale", "lock_busy", "handoff_torn", "handoff_write_failed"}
    for code, row in TABLE.items():
        if row.cls == ENVIRONMENT:
            assert row.backoff_s and all(b >= 0 for b in row.backoff_s), code
            assert (row.cap is None) == (code in no_cap), code
            assert row.cap is None or row.cap >= 1, code
        else:
            assert not row.backoff_s and row.cap is None, code  # a safety row has nothing to wait for


def test_every_stop_reason_written_in_the_explorer_has_a_row():
    missing = sorted(c for c in _found_in_code() - set(NOT_A_STOP) if c not in TABLE)
    assert not missing, f"stop reasons with no row in stopcodes.TABLE: {missing}"
    assert {"ssrf_connect", "ssrf_redirect"} <= TABLE.keys()  # gate.py writes f"ssrf_{via}: {code}"


def test_the_ladder_and_detector_code_sets_have_rows():
    for code in ladder.INTEGRITY | ladder.PARSER_STOPS:
        assert code in TABLE, code
    text = (ROOT / "detectors.py").read_text()
    codes = set(re.findall(r'Finding\("(?:high|medium|integrity)", "(\w+)"', text)) | {"url_ip_literal", "url_punycode", "url_userinfo"}
    assert len(codes) >= 15 and not [c for c in codes if c not in TABLE], [c for c in codes if c not in TABLE]
    assert "schema_drift" in TABLE


def test_a_code_with_no_row_is_safety():
    assert classify("some_new_stop: a reason") is stopcodes.UNKNOWN and stopcodes.UNKNOWN.cls == SAFETY
    assert classify("") is stopcodes.UNKNOWN and classify(None) is stopcodes.UNKNOWN
    assert classify("probe_no_answer: 3 probes without an answer (last: ConnectTimeout)").cls == ENVIRONMENT
    assert classify("taint: high-severity content (x) on https://a.example/").cls == SAFETY


def test_a_new_stop_reason_in_the_code_fails_this_table(tmp_path):
    """The scan itself: a module that writes a reason with no row is reported."""
    mod = tmp_path / "m.py"
    mod.write_text('def f(fr):\n    fr.stop_site("a.example", f"brand_new_stop: {1}")\n')
    found = {m.group(1) for t in _prefixes(mod) if (m := re.match(r"([a-z][a-z_0-9]*):", t))}
    assert found == {"brand_new_stop"} and "brand_new_stop" not in TABLE


@pytest.mark.parametrize("note,code", [({"by": "alex"}, "stop_alex"), ({"by": "tripwire"}, "tripwire"), ({"by": "stopcodes"}, "stopcodes"),
                                       ({"by": "?"}, "stop_file"), (None, "stop_file"), ({"by": "the web page"}, "stop_alex")])
def test_a_stop_file_is_classed_by_who_wrote_it(note, code):
    assert stopcodes.stop_code(note) == code and classify(code).cls == SAFETY
