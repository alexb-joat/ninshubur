# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a visitor sees before scrolling README.md: the one-line pitch, the one command that starts the demo, its
recording, and one line with the measured result. The full measurement, the Crawler screen's picture and three offline
lines that really run sit further down. Nothing on the first screen may promise what the changelog does not list."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from ninshubur.__main__ import build_parser

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
FIRST = README[:README.index("## What it looks like")]
CASE = (ROOT / "docs" / "case-study.md").read_text(encoding="utf-8")
SUMMARY = CASE[CASE.index("<!-- gen:summary -->"):CASE.index("<!-- /gen -->")]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def visible(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def section(heading: str) -> str:
    start = README.index(f"\n## {heading}\n") + 1
    return README[start:README.index("\n## ", start)]


def measured(text: str, lead: str) -> str:
    m = re.search(rf"^\*\*{re.escape(lead)}\*\* .+$", text, re.M)
    assert m, f"no paragraph starts with {lead!r}"
    return m.group(0)


def try_block() -> list[str]:
    m = re.search(r"\*\*Try the CLI offline\*\*.*?```bash\n(.*?)```", section("Quick start"), re.S)
    assert m, "the quick start needs the offline CLI block"
    return [x for x in m.group(1).splitlines() if x.strip()]


def test_the_pitch_names_the_four_policies_in_one_line():
    pitch = next(x for x in FIRST.splitlines() if x.startswith("**A general, policy-first crawler"))
    for words in ("allowlisted sources", "trust tiers", "declared fields only", "raw pages never stored by a crawl", "input a detector flags held back"):
        assert words in pitch, words


def test_the_readme_names_the_one_command_that_keeps_pages():
    """The pitch says a crawl stores no raw page; `gold build` does keep pages, so the README has to say so itself,
    with where they sit, for how long, and that `forget` reaches them."""
    line = next(x for x in README.splitlines() if "`ninshubur gold build`" in x)
    for words in ("only under `gold/`", "at most 90 days", "`ninshubur forget person|company NAME`", "section 8g"):
        assert words in line, words
    assert "raw pages never stored," not in README and "Raw bodies never touch disk" not in README


def test_the_first_screen_goes_pitch_command_recording_result():
    """People try what runs at once and leave over a long README, so nothing long stands before the command; the weak
    result stays on the first screen, in one short line."""
    order = [FIRST.index(x) for x in ("**A general, policy-first crawler", "pipx run ninshubur demo",
                                      "docs/img/look-now-light.gif", "**Measured: not yet as a filter.**")]
    assert order == sorted(order)
    assert FIRST.count("```bash") == 1 and FIRST.count("<picture>") == 2, "the banner and the recording, one command"
    line = measured(FIRST, "Measured: not yet as a filter.")
    assert len(line) < 300 and "not shown better" in line and "always says \"no\"" in line, line


def test_every_number_in_the_measured_result_is_the_case_studys_own():
    short = measured(FIRST, "Measured: not yet as a filter.")
    line = measured(section("Status"), "The model step, measured: not yet as a filter.")
    for text in (short, line):
        numbers = re.findall(r"[-+$]?\d+(?:\.\d+)?", text.replace("Opus 5.5", ""))
        assert numbers, text
        for n in numbers:
            assert n in SUMMARY, f"{n} is not in docs/case-study.md's summary"
        assert "](docs/case-study.md)" in text
    for words in ("not shown better", "pre-registered prompt", "per company assessed at list price", "always says \"no\""):
        assert words in line and words in SUMMARY, words
    assert "Short answer: not yet as a filter." in CASE


def test_the_crawler_screen_picture_is_in_the_page_section_in_both_themes_and_says_where_it_came_from():
    m = re.search(r'<picture>\s*<source media="\(prefers-color-scheme: dark\)" srcset="([^"]+)">\s*'
                  r'<img alt="([^"]+)" src="([^"]+)"[^>]*>\s*</picture>\s*<sub>(.+?)</sub>', section("The page"), re.S)
    assert m, "the page's section needs the Crawler screen picture, a dark source and a caption"
    dark, alt, light, caption = m.groups()
    assert (dark, light) == ("docs/img/crawler-screen-dark.png", "docs/img/crawler-screen-light.png")
    assert alt.startswith("The Crawler screen after a Look now") and len(alt) > 150, "the alt text says what the picture shows"
    assert "demo data home" in caption and "invented companies" in caption and "not from live data" in caption
    assert "`ninshubur demo`" in caption and (ROOT / "ninshubur" / "demo.py").is_file()


def test_every_readme_picture_exists_and_is_under_400_kb():
    srcs = re.findall(r'(?:srcset|src)="(docs/img/[^"]+)"', README)
    assert len([s for s in srcs if s.endswith(".png")]) == 6, srcs
    for src in srcs:
        assert (ROOT / src).is_file(), src
        if src.endswith(".png"):
            assert (ROOT / src).stat().st_size < 400 * 1024, src


def test_the_first_screen_promises_nothing_the_changelog_lacks():
    shown = visible(FIRST).lower()
    listed = CHANGELOG.lower()
    for feature in ("crawler screen", "look now", "ninshubur demo", "pypi"):
        if feature in shown:
            assert feature in listed, feature
    assert "/home/" not in FIRST and "/Users/" not in FIRST


def test_the_three_offline_lines_name_real_files_and_commands_the_cli_accepts():
    lines = try_block()
    assert len(lines) == 3, lines
    env_line, *commands = lines
    for name in re.findall(r"=(\S+\.yaml)", env_line):
        assert (ROOT / name).is_file(), name
    for line in commands:
        argv = shlex.split(re.sub(r"\s+#.*$", "", line))
        assert argv[0] == "ninshubur", line
        build_parser().parse_args(argv[1:])  # SystemExit on a command the CLI refuses
    assert (ROOT / "tests" / "samples").is_dir()


def test_the_three_offline_lines_really_run_in_a_temporary_home(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("NINSHUBUR_")}
    env.update(PYTHONPATH=str(ROOT), NINSHUBUR_HOME=str(tmp_path),
               NINSHUBUR_CONFIG="config.example.yaml", NINSHUBUR_PROFILES="profiles.example.yaml")
    outs = []
    for line in try_block()[1:]:
        argv = shlex.split(re.sub(r"\s+#.*$", "", line))
        p = subprocess.run([sys.executable, "-m", *argv], env=env, cwd=ROOT, capture_output=True, text=True, timeout=300)
        assert p.returncode == 0, p.stdout + p.stderr
        outs.append(p.stdout)
    assert "suggestions:" in outs[0]
    assert re.search(r"^#\d+ \[", outs[1], re.M), outs[1]


def test_the_one_command_demo_is_on_the_first_screen_and_the_cli_accepts_it():
    m = re.search(r"\*\*Try it in one command\.\*\*(.*?)```bash\n(.*?)```", FIRST, re.S)
    assert m, "the first screen needs the one-command demo"
    prose, block = m.groups()
    assert "nothing connects beyond this machine" in prose and "invented companies" in prose and "never read" in prose
    line = block.strip()
    argv = shlex.split(re.sub(r"\s+#.*$", "", line))
    assert argv[:3] == ["pipx", "run", "ninshubur"], line
    build_parser().parse_args(argv[3:])
    for flag in re.findall(r"--[a-z-]+", line):
        assert flag in _demo_help(), flag


def _demo_help() -> str:
    import contextlib
    import io
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        build_parser().parse_args(["demo", "--help"])
    return out.getvalue()
