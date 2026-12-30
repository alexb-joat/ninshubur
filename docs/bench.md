# `ninshubur bench`

`ninshubur bench` runs real orders through the real explorer path on a small web written by hand, and prints scores, each with
its n. It answers one question: did a change make the crawler worse at pages we know? It does not say how the crawler does on
the live web.

> A synthetic web is not the live web: these numbers say whether a change made the crawler worse at known pages, not how it does
> on the live web.

## What it runs

- **The web**: `tests/samples/bench/`. Fourteen invented sites on reserved `.example` hosts, one folder per host, one file per
  page. `manifest.json` says which path serves which file (status, content type, redirect), and lists every planted record with
  the value of each field, every decoy and the people's names that must never reach a record. The sites are on grant calls, API
  price changes, product releases, papers, courses, datasets, events and jobs; none of it is real.
- **The orders**: `tests/samples/bench/orders/*.yaml`, eight of them, one per topic, applied with `orders.apply` and queued with
  `reach_orders.queue`, as `ninshubur order apply` does. `bench.py` names no topic: it reads them from these files, and a test
  fails if a topic word appears in the code. A new topic is a new order file, a new site folder and manifest entries; no code.
- **The path**: explorer cycles as `explore run` runs them, once an hour of simulated time, on a gate of their own each (a timer
  run is its own process), with the shipped default policy and config, the real parser sandbox and the real hand-off writer. The
  fetcher, the ladder, the frontier and the stop rules are the ones that ship.
- **The transport**: an `httpx.MockTransport` that serves the files. A host the manifest does not list answers 599 (a test makes
  any socket connect or DNS lookup raise while it runs). The clock starts at a fixed instant and moves only when the code sleeps
  or the loop starts the next hour or day, so two runs of one checkout are the same run.
- **The data folder**: a fresh temporary folder per run, removed at exit. `NINSHUBUR_HOME` points at it while the run lasts and
  is put back after (a test checks that the folder the environment named was never created). `~/.ninshubur` is not read.

If the parser sandbox is missing, `bench` exits 2 with the reason, as `explore run` refuses to fetch without it.

## Traps

Each trap is on its own site or page, and each has a test that shows what it costs:

| Trap | Where | What a good run does |
| --- | --- | --- |
| soft 404 (every path answers 200) | a price-change site | the probe stops the site; its decoy offer is never read |
| calendar without end | an events site | follows no more than the hop limit; no record comes from a calendar page |
| page over the 1 MB body cap | a dataset catalogue | refused whole; its decoy dataset gives no record |
| hidden Unicode and a prompt-injection string | a release page | the site is stopped; its record is not handed off |
| redirect to another site | a release site | not followed; the target is offered to the frontier like any link |
| robots.txt disallow | a paper site | the closed page is never asked for |
| a Person object beside a job | the jobs site | the person's name never reaches a record |
| records in plain HTML only | two sites | counted apart as "needs a recipe"; read by the recipes in `tests/samples/bench/recipes/` |

## What is printed

One table with a row per order and a total, then the losses.

- **found/planted, recall**: planted records found of planted ones, with a Wilson 95% interval (`stats.wilson`). A planted record
  is found when a hand-off line of its order, from a page of its host, carries its key field with the planted value.
- **fields right**: fields equal to the planted value, of the fields read from found records, with an interval; planted fields
  missing from found records are counted apart.
- **false**: records that match no planted one; "decoy hits" are those that match a decoy.
- **pages, bytes, pages/record**: pages the explorer read (frontier rows `fetched`), the bytes of its requests, and pages for each
  record found (the cost of a record).
- **needs a recipe**: planted records on pages with no structured data; the baseline for the step that reads them.
- **losses**: requests that brought no page, by the cause names of `ninshubur score` (`score.py`); soft-404 probes answered 404
  are the answer a probe wants and are left out. **sites stopped** and **URLs held** are by the stop code's name (`stopcodes.py`).

No time is printed on stdout: the run time goes to stderr, so two runs print the same text.

## Baseline, `--json`, `--against`

- `ninshubur bench` prints the difference from `tests/samples/bench/baseline.json`, the last run recorded with `--write-baseline`.
- `ninshubur bench --write-baseline` rewrites it. Only a person does that, when a score moved for a reason that was meant.
- `ninshubur bench --json` prints the same numbers as one object, keys sorted.
- `ninshubur bench --against FILE` runs the bench and compares it with another run's `--json`. It exits 1 and names each score that
  is worse, or prints `no score worse` and exits 0. Worse means: recall or fields right lower, fields missing, records not planted,
  decoy records, a person's name in a record, or a request to a page robots.txt closes up, more pages for each record found, more pages a recipe matched nothing on, or any
  loss, held URL or stopped site count up. Shares are compared as shares, so a changed manifest does not hide a change. It is
  checked for the total and for each order both runs have. Bytes and requests are not judged.
- Exit 2 when the file is not a run written by `--json`, or the bench cannot run here.

The self-merge loop uses it as gate 3 of plan "Ninshubur autonomy loop": `bench --json` on main, then `bench --against` that file
on the branch; not worse on any score. The bench says nothing about the safety gates; those have their own.

## Speed

6.4 to 8.1 seconds on the laptop it was built on (5 runs), over 3 simulated days of hourly timer runs; it stops when nothing is
left to read, or after 12 simulated days. Its tests run the whole bench several times, about a minute in all.
