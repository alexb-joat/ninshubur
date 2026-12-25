# Releasing

What a Ninshubur version number means, and when a new one is made.

## When there is a release

- **Before 1.0: when the maintainer calls a release, and every release is a patch** (0.3.2, 0.3.3, …), new features included. The middle number moves only when a milestone named before its work started is finished, and the entry's first line names it: `Minor (milestone: Recipes): …`. A breaking change waits for such a milestone, so a patch never breaks a `~=` pin.
- **From 1.0: minor and major when a milestone is finished; a patch only for a bug someone hit in a released version, or a security fix** ([SECURITY.md](SECURITY.md)). A privacy miss counts as a security fix, even when our own tests found it: data that reaches a place the docs promise it won't (the cloud, a log, a file, a third party). Other problems found by our own tests ship with the next milestone.
- **Never for docs alone.** The README on GitHub is always current; the PyPI page catches up at the next release.

Between releases, finished work is on `main` and listed under `## Unreleased` in the [CHANGELOG](CHANGELOG.md).

## Which number

[Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html), read off the changelog's section headings:

| Heading | Grade |
|---|---|
| Breaking (something people rely on removed, renamed or given a new meaning) | major |
| Added, Changed, Deprecated, Removed | minor |
| Fixed, Security, Dependencies | patch |
| Docs, Known, Upgrading | none: a release with only these isn't made |

From 1.0, the strongest heading sets the grade, and the number must match it exactly: a patch can't add anything, and a minor must add or change something. Before 1.0 the headings only tell you what changed: the number is a patch unless the release finishes a named milestone (above), and a Breaking entry is refused until one is named.

## Every release entry

- The heading is `## X.Y.Z - YYYY-MM-DD`. Its first line states the grade and its cause: `Patch: adds ninshubur score and health, …`, or for a milestone `Minor (milestone: Recipes): adds …`
- Sections use only the headings above. This changelog is stricter still: `tests/test_changelog.py` allows Added, Changed, Fixed and Security, in that order (a breaking change before 1.0 goes under Changed, and waits for a named milestone: the check can't see it there, so the maintainer holds it).
- The tag message is `Ninshubur X.Y.Z: <that first line>`.

## Steps (maintainer)

1. `python scripts/release_grade.py --next` prints the number `## Unreleased` needs, and why.
2. Set the version in both `pyproject.toml` and `ninshubur/__init__.py`. Rename `## Unreleased` to `## X.Y.Z - YYYY-MM-DD` and write the grade line.
3. `python scripts/release_grade.py --tag vX.Y.Z` must print `OK`.
4. **Soak, alongside the release.** A release doesn't wait for it. From the tag on, the released version runs in the maintainer's daily use for three days, and a crash, policy failure or wrong result found there is a bug someone hit: it gets a patch ([TESTING.md](TESTING.md)). A patch inside those three days doesn't start them over; a new big version with fundamental changes starts a fresh soak for that version. The soak holds nothing: no release, merge or other work waits for it, and it replaces none of the checks above.
5. Merge with CI green. The macOS checks run in `ci-macos` and may never get a machine at GitHub: read a red one before going on, and say in the release notes if they did not run. Then `git tag -a vX.Y.Z -m "Ninshubur X.Y.Z: …" && git push origin vX.Y.Z`.
6. `.github/workflows/release.yml` checks that the tag and both version fields agree, and runs the same grade check. It builds the sdist and wheel, installs the wheel in a clean venv and checks it, then attaches both files to a draft GitHub release, which a person publishes. It publishes to PyPI only when the repository variable `PYPI_PUBLISH` is `true` and someone approves the `pypi` environment.

## Releases before this policy

Before 3 December 2026, version numbers followed no written rule. `python scripts/release_grade.py --history` grades every past tag by today's rule. Under the 3 December rule 0.3.1 needed a minor (it had Added and Changed entries); since 14 December a patch is right for it, and 0.3.0 shows as over.
