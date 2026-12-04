# Releasing

What a Ninshubur version number means, and when a new one is made.

## When there is a release

- **Minor (and, from 1.0, major): when a milestone is finished.** The milestone is named before its work starts ("0.4.0: …"). Nothing ships just because time has passed or a few commits piled up.
- **Patch: only for a bug someone hit in a released version, or a security fix** ([SECURITY.md](SECURITY.md)). A privacy miss counts as a security fix, even when our own tests found it: data that reaches a place the docs promise it won't (the cloud, a log, a file, a third party). Other problems found by our own tests ship with the next milestone.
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

The strongest heading sets the grade, and the number must match it exactly: a patch can't add anything, and a minor must add or change something. Before 1.0 each grade moves down one place: breaking and minor changes both bump the middle number (0.3.1 → 0.4.0), and patches bump the last one.

## Every release entry

- The heading is `## X.Y.Z - YYYY-MM-DD`. Its first line states the grade and its cause: `Minor: adds ninshubur score and health, …`
- Sections use only the headings above. This changelog is stricter still: `tests/test_changelog.py` allows Added, Changed, Fixed and Security, in that order (a breaking change before 1.0 goes under Changed).
- The tag message is `Ninshubur X.Y.Z: <that first line>`.

## Steps (maintainer)

1. `python scripts/release_grade.py --next` prints the number `## Unreleased` needs, and why.
2. Set the version in both `pyproject.toml` and `ninshubur/__init__.py`. Rename `## Unreleased` to `## X.Y.Z - YYYY-MM-DD` and write the grade line.
3. `python scripts/release_grade.py --tag vX.Y.Z` must print `OK`.
4. **Soak.** The release commit has run in the maintainer's daily use for at least three days, with no new crash, policy failure or wrong result, and no such bug open ([TESTING.md](TESTING.md)). A security fix may skip the wait.
5. Merge with CI green. Then `git tag -a vX.Y.Z -m "Ninshubur X.Y.Z: …" && git push origin vX.Y.Z`.
6. `.github/workflows/release.yml` checks that the tag and both version fields agree, and runs the same grade check. It builds the sdist and wheel, installs the wheel in a clean venv and checks it, then attaches both files to a draft GitHub release, which a person publishes. It publishes to PyPI only when the repository variable `PYPI_PUBLISH` is `true` and someone approves the `pypi` environment.

## Releases before this policy

Before 3 December 2026, version numbers followed no written rule. `python scripts/release_grade.py --history` grades every past tag: 0.3.1 was released as a patch but needed a minor (it had Added and Changed entries).
