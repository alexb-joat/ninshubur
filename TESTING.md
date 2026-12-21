# Testing

How Ninshubur is checked before it ships, cheapest check first.

## Before every push

```bash
python scripts/check.py            # tests, smoke run on the replay samples, example-config check, Ruff
python scripts/check.py --online   # also audits the installed dependencies for known vulnerabilities (needs the network)
python scripts/check.py --dry-run  # lists the steps, runs nothing
```

These are the steps CI runs, on your machine, with one line per step and the end of the output for any that fails. The exit code is the number of failed steps. `tests/test_check_matches_ci.py` keeps the script in step with `.github/workflows/ci.yml`. The test suite never touches the network: the mock transport answers 599 for any host a test did not route.

To run it on every push: `git config core.hooksPath .githooks` once per clone. `git push --no-verify` skips it for one push.

CI then repeats these steps on every push to `main` and every pull request, with CodeQL and dependency review.

## Between releases

- **Daily use.** The maintainer runs `main` every day: the crawler, the explorer and the page. Errors in their logs are collected every day, and each new one is tracked until it is fixed.
- **Bug hunts.** A hunt covers one area from the list below. Its plan is written before its tests: which inputs to try, and what counts as a bug. Each bug found gets a regression test in the commit that fixes it.

Severity, for issues and hunts: **high** means a crash, data loss, a privacy or policy failure (content reaching code, disk or a model without passing the policy), or a silently wrong result. **Medium** means an error that has a workaround, or a 5xx response. **Low** means a warning or a cosmetic problem.

## Hunt areas

- **policy**: `policy.py`, `policy.yaml`, `fetch.py`, `pace.py`, `detectors.py`, `stopcodes.py`. Hosts outside a source's set, redirects, robots rules, per-host pacing across processes, oversized or odd responses, every stop code.
- **adapters**: `adapters/`, `parse/`, `schemas.py`, `items.py`, `ingest.py`. Malformed feeds and HTML, missing or extra fields, unicode, very large pages, fields that a schema should drop.
- **explorer**: `explorer/`. Frontier order, crawler traps, the gate and sandbox, caps and the kill switch, handoff to sources.
- **orders**: `orders.py`, `boards.py`, `boardcmd.py`. Order files that are invalid or half-written, reading an order's fields from a page, order ids on queued URLs.
- **relevance**: `companies.py`, `profiles.py`, `analyze/`, `score.py`, `results.py`. Duplicate or split companies, wrong rollups, profiles that match too much or nothing, scores computed on the wrong n.
- **store**: `db.py`, `erase.py`, `logs.py`, `lockfile.py`, `home.py`, `control.py`. Migrations from every past schema, two writers at once, a locked or full disk, erasure and the retention sweep, file modes.
- **models**: `llm.py`, `redact.py`, `tryit.py`, `evaluate.py`, `stats.py`, `labelsheet.py`, `learn.py`. Contact details that slip past redaction, model timeouts and bad JSON, empty label sheets.
- **page**: `web.py`, `webscreen.py`, `webstate.py`, `webwrites.py`, `live.py`. Clients that disconnect mid-response or mid-stream, malformed or cross-site POSTs, the page and `status --json` disagreeing.
- **cli**: `__main__.py`, `settings.py`, `sourcectl.py`, `look.py`, `termsafe.py`, `envvars.py`. Every command's exit code and message, control sequences in crawled text, environment-variable overrides.
- **schedule**: `schedule.py`, `heartbeat.py`, `health.py`, `uptime.py`, `uptime_backfill.py`. Sleep and wake, clock changes, a machine offline when a source falls due.
- **exports**: `export.py`, `export_facts.py`, `sinks/`, `runreport.py`. Spreadsheet formula injection, escaping in HTML and calendar files, empty exports.

## Before a release

Nothing waits for a soak, a release included: the released version runs in daily use for three days alongside the work. See "Soak" in [RELEASING.md](RELEASING.md).
