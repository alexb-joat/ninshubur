# Contributing

Ninshubur fetches from the open internet and stores what it finds, so the bar for changes is
"small, tested, and no new way for content to reach code, disk or a model without passing the
policy".

## Workflow

1. **Set up**
   ```bash
   python3 -m venv .venv && source .venv/bin/activate     # Windows: .\.venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   ```
2. **Make the change** and add tests in `tests/`. The mock transport answers 599 for any host a
   test did not route, so a stray fetch fails loudly.
3. **Check** before pushing:
   ```bash
   pip install --require-hashes --no-deps -r requirements-lint.txt   # once: the ruff version CI runs
   python scripts/check.py     # CI's steps on your machine: tests, smoke, example config, ruff (--online adds the audit)
   git config core.hooksPath .githooks   # once per clone: runs the check before every push
   ```
   The same steps one at a time, to rerun only the one that failed:
   ```bash
   python -m pytest -q
   python scripts/smoke.py
   NINSHUBUR_CONFIG=config.example.yaml python -m ninshubur check
   ruff check .
   ```
   [TESTING.md](TESTING.md) has how bugs are hunted between releases.
4. **Open a pull request** and tick the contributor agreement box in it (see below). CI, CodeQL and dependency review run automatically.

## Adding a source

Every adapter needs: an `AdapterSpec` with a fixed `hosts` set, a schema in `schemas.py` that
names only the fields a declared business question needs, a trust block in the config with all
H1-H8 fields, a trimmed synthetic sample (under 10 KB) in `tests/samples/<adapter>/`, and a test
that proves no follow-up URL comes from content. `ninshubur sources test NAME` must pass.

## Ground rules

- **Network.** Only `fetch.py` opens connections. Adapters are pure; no new network paths.
- **Content is data.** Never store a raw body, never fetch a URL found in a payload, never send
  tainted text to a model, never log prompt or response text. The explorer's one exception: links from a page
  (and redirect targets) may only be *offered* to its frontier, which checks them like any candidate; nothing
  else in the code acts on a URL from a payload.
- **No** `subprocess`, `eval`, `pickle`, browser automation or CAPTCHA/paywall tooling: tests fail on them.
  The one exception is `ninshubur/explorer/sandbox.py`, which starts `bwrap` for the parser sandbox; a test pins
  down exactly what it may start.
- **Dependencies.** A new package needs a justification. Lockfiles (hash-pinned, via `uv pip
  compile --universal --generate-hashes`) arrive in Phase 5.
- **Secrets** live in environment variables named by the config, never in files or tests.
- **Security issues** go to the Security tab, not public issues.

## How contributions are licensed

- Ninshubur is under the [GNU AGPL-3.0-or-later](LICENSE) with the additional terms in [NOTICE](NOTICE), and your
  contribution is distributed under them.
- Code and documentation also need the [contributor agreement](CLA.md): you keep your copyright and give the maintainer
  a licence to use, distribute and sublicense what you contribute. Read it, then tick its box in your first pull
  request. It covers your later ones too.
- A pull request without the tick is not merged. Reporting a bug or suggesting a change in an issue needs no agreement.

## Releasing (maintainer)

When a release is made, which number it gets and the steps are in [RELEASING.md](RELEASING.md). `scripts/release_grade.py` checks the number against the changelog, and the release workflow runs it on every tag.

## Style

Small functions, type hints, plain names. Match the code around you.
