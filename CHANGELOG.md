# Changelog

Everything notable that changes for a person who uses or runs Ninshubur, written in plain words. The layout follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The release session turns `Unreleased` into the version
heading and its date.

## Unreleased

### Added

- `ninshubur uptime-backfill` (preview; `--write` keeps it) rebuilds the explorer's hourly history before its first heartbeat from the pages it read, in `logs/beats-reconstructed/`; `ninshubur uptime` prints it on its own line marked reconstructed, apart from the real count, with its lost cycles as an upper bound (sleep cannot be known).
- `ninshubur health` says `ok`, `degraded` or `stopped` with a reason and since-when for each of five stand-still rules (a STOP file, no explorer page for 3 awake hours with URLs waiting, a source overdue by two intervals, hand-off files unread, a lock past its lease), and exits 0, 1 or 2. `/healthz` keeps `ok`, `name` and `version` and gains `state`, `since` and `why` (at most 5 rows, no page text, no URL), and the page shows a banner for `degraded` and `stopped`.
- The daemon and every `explore run` write a small heartbeat (awake, online, due, worked, why not) to `logs/beats/`, kept 35 days. `ninshubur uptime --days N` counts them: the share of awake-and-online due cycles that worked, how many cycles that was, and the hours excused because the machine was suspended, offline or off.
- `python scripts/drill.py` replays eight faults offline (no network after a wake, a name that does not resolve, a clock that jumps across a suspend, robots.txt unreachable, a run killed halfway, a stale lock, a half-written hand-off file, a spent byte budget) and prints whether each one recovered.
- `ninshubur sources boards` lists the Greenhouse, Ashby and Lever job boards that "Who is hiring?" comments link, with the company and how often each was linked. None is fetched until you run `--watch ID`, which fetches the board once as a preview, asks, then adds it to `boards.yaml` in the data folder (merged into the source's boards when the config loads; `config.yaml` is left as it is). After upgrading, run `ninshubur sources boards --scan-stored` once to find the links in comments already stored.
- `ninshubur qualify --rank` also asks for `fit`, 0 to 100, with the same question and answers (its own prompt hash; answers asked without it keep theirs). `ninshubur evaluate` then reports how well fit ranks your first-label rows: average precision with its 95% interval, the exact random-order value to compare it with, and recall in the top 20%. A sheet copy passed with `--rater` can carry a `fit` column too. The database gains a `fit` column on its next start.
- A passing `sources test` or `sources add` stores an admission record (the H1 to H8 rows and a hash of the source's adapter, trust block and host-naming params). `ninshubur sources test --all` tests every enabled source in turn, prints a line each and a summary, and exits 1 if any was refused. `status` and `check` list the sources still waiting for a record.
- HN sources take `role_terms`: the role words that make a "Who is hiring?" comment a hiring item. Without it, the built-in sales, growth and marketing terms still apply, so a comment hiring only engineers stays a plain comment unless the source lists engineering terms.
- A `feed` adapter: a site with no adapter of its own but an RSS 2.0 or Atom 1.0 feed can now be read. List its https feed URLs in a source's `params.feeds` (up to 5) and admit it like any source (`ninshubur sources add NAME --adapter feed --param 'feeds=[https://…]' --tier 2 …`; an example is in `config.example.yaml`, the details in docs/USAGE.md). Exactly the hosts you list are read; a link inside an entry to another host only becomes a candidate for you to admit by hand. Per entry it keeps the id, title, https link, dates and a text summary of up to 500 characters, and no author. A feed whose body declares a `<!DOCTYPE` or `<!ENTITY` before its root element is refused before any XML is parsed (a post that quotes `<!DOCTYPE html>` is read) and quarantined like any flagged page (G48). No new dependency: it uses the standard library's XML parser.

### Changed

- Explorer stop follow-up: `explore run` exits 0 after a jumped clock (as when offline), a run without a sandbox counts toward its cap of six, a run over the disk quota writes the STOP file at its first refusal, a run says when its halt wrote the STOP file, and three pages failing in one cycle now retry on the next timer run: only three such halted cycles in a row write the STOP file (an answered cycle starts the count again); the drill also checks the uptime count.
- The explorer separates stops that wait for you from stops that end on their own (`docs/guardrails.md`, "Stops"). A site that did not answer three probes because of a failed lookup, a timeout or a robots.txt that did not answer is reopened after 1, then 3, then 7 days, at most three times, with its URLs back in the queue; a site stopped for what it sent, or that refused, stays stopped. A request cut by a suspend (the clock moved more than 10 minutes during it) ends the cycle and costs its site nothing; a page whose host did not answer stays queued instead of counting as a page without yield. Six runs in a row that cannot start the sandbox, or whose tripwire log cannot be read, and three jumped clocks in a row, write the STOP file; so do three unexpected errors in one cycle. A site's three tries count requests without an answer in a row: an answered request starts the count again.
- The explorer's timer is installed with `Persistent=true`: a run missed during a sleep fires once after the wake. A timer installed earlier keeps its old text until you run `deploy/linux/install-explorer.sh` again.
- **Upgrading: run `ninshubur sources test --all` once.** A source is now fetched only while it has an admission record and none exist yet, so until you do every source stops fetching (the daemon, `run`, `lookup` and Look now say `has no current admission record` and name the fix).
- A source written into `config.yaml` by hand is no longer fetched until `sources test` has passed for it, and changing its trust block (including renewing `reviewed_at`) means testing it again. This makes the README rule "fetched only after a named reviewer admitted it through the H1–H8 checklist" true.
- `ninshubur demo` writes its own admission records, so it streams as before.
- A replay (`run --replay`, `lookup --replay`) needs no admission record, since it opens no connection, and stores none. The README's offline lines work in a fresh data folder.
- `sources test` for an `event_sites` source fetches one stored event page (the one its next run would ask first) instead of nothing, so it can be admitted. With no stored event it is refused and says why.
- `explore reach --only boards` finds boards with the same extractor as `sources boards`: it now reads Greenhouse's embedded board links (`embed/job_board?for=NAME`) and skips names HN cut short with "...".
- An HN hiring thread is read to its end: one request per 200 comments, up to 5, where it used to read the newest 200 only. The September to November 2026 threads had 377 to 387 comments each, so a fresh thread now costs two or three requests per fetch instead of one.
- The admission check H3 (`sources add`, `sources test`) counts the hosts a source's own params name (the feed adapter's listed URLs) as its fixed hosts. Every other adapter is unchanged.
- The test that no adapter fetches a URL taken from content now runs for every registered adapter, not five named ones.

### Fixed

- The explorer's tripwire no longer counts a host name that doesn't resolve as an attempt to reach a denied address. A failed DNS lookup (flaky Wi-Fi, a wake before the network is back) was reported as `AddressRefused`, so three of them in 24 hours stopped the explorer as if it had been steered at private addresses. It is now `NameNotResolved`: nothing is counted, the site is not stopped, and the cycle asks whether the machine is online, as it does for any request that gets no answer.
- `ninshubur status` says when the explorer is stopped (by whom, when, why, and `ninshubur explore resume`), and when all fetching is stopped. Before, it showed the explorer's row as `ok` while its STOP file held every run.
- `sources test` on a data folder the daemon already fetches from no longer refuses a source whose page has not changed since the daemon's last fetch. The test asked with the daemon's ETag, got `304 Not Modified` with no body, and failed H4 and H5. It now always asks for the full page, then leaves the daemon's fetch state (ETag, content hash, last fetch time) as it was. Before, it also erased that state, so the daemon's next fetch of each tested page downloaded it in full.
- A number too large for a whole-number field (JSON `1e400` or `Infinity`) in a fetched payload or a model's reply is now dropped as a bad value; it used to stop the whole page from being read.
- A recruiter's "Who is hiring?" post that opens with their own name ("Jane Example | Talent Sourcer @ Acme | ...") is now Acme's, not a company named after the recruiter.
- `sources add` no longer overwrites a source of the same name without a word: it refuses unless you pass `--replace`, and it first copies `config.yaml` to `config.yaml.bak-<date-time>`. It says that comments in `config.yaml` are not kept.
- A company named with its link in a "Who is hiring?" comment ("Acme ( https://acme.example ) | ...") is now Acme, not the name with the address in it.
- A record fetched again now takes the kind the adapter gives it this time (logged in its change history), where it used to keep the first one: after adding a role term, a comment stored as a plain comment becomes a hiring item on its next fetch.

## 0.3.1 - 2026-11-29

### Added

- `ninshubur demo`: try the page in one command, with nothing to set up (`pipx run ninshubur demo`). It builds a throwaway data folder with invented companies, runs the real pipeline on replay fixtures with a stand-in model on this machine's loopback address, serves the page on a free port (8795 if it is free) and opens it. The real daemon runs beside the page on the same fixtures, as a thread of the demo (no second process), so the page shows a running crawler; Ctrl+C stops it and removes the folder. `--dir DIR` keeps the folder (and reuses it next time), `--no-open` only prints the address, `--check` builds, reports and removes it. Your own data folder is never read, and nothing connects beyond this machine. It replaces `scripts/demo_screen.py`; its two sample fixtures ship in the package (`ninshubur/data/demo/`).

### Changed

- Ninshubur is on PyPI: `pip install ninshubur` or `pipx install ninshubur`. The release check now also runs `ninshubur demo --check` on the built wheel.
- The one-request-a-second limit per host now holds for all the processes on one data folder together, not for each one: the daemon, `run`, `look`, `lookup`, the page's Look now and the explorer book each request's start in one shared clock, `explorer/pace.db`, before sending it. A process that can't use the file keeps its own pace and says so once in its policy log (`pace_shared_unavailable`). See docs/guardrails.md, G44.
- One crawl at a time per data folder: a crawl holds `crawl.lock` while it runs. `ninshubur run` started during the daemon's crawl refuses with exit 2 and names the process holding the lock; a daemon tick that finds another crawl under way skips its crawl and logs `daemon_tick_waits_for_crawl` once (G45).

### Fixed

- `ninshubur run --daemon --replay DIR` no longer checks the real network before a tick: a replay fetches from fixtures, and that check looked up real host names.
- The page no longer warns that the explorer's database could not be opened when the explorer has never run. The shared request clock keeps `explorer/pace.db` in that folder, so the folder now exists before the explorer does; no explorer database still reads as "never run".

### Security

- `ninshubur demo` looks up and connects to this machine's loopback address only, and writes nothing outside its own folder; a test fails `ninshubur demo --check` on any other lookup or connection.
- The shared request clock (`explorer/pace.db`, in a folder only its owner can open) and the crawl lock (`crawl.lock`) are created readable by their owner only on Linux and macOS.

## 0.3.0 - 2026-11-29

### Added

- `ninshubur serve`: Ninshubur's own web page on this machine's loopback address only (default port 8790, `--port` or `serve.port`). It shows whether the crawler runs and when it fetches next, the two lines the data travels with the explorer's breaker, every source with its health and the reason it is paused, the day's budgets, the explorer, and the settings. A number it cannot read says so. It answers only to the loopback address and `localhost`, sends no CORS headers, draws crawled text as text, and opens the database read-only.
- From the page, each with a preview that writes nothing and a confirm: stop and resume all fetching, pause or resume a source (a quarantine stays until `sources review --clear`), close the explorer's breaker, and apply or undo a setting, through the same code, logs and backups as the command line.
- `ninshubur stop "reason"` and `ninshubur resume`: one `STOP` file in the data folder halts all fetching. `run`, `lookup`, `sources test`, `sources add`, the daemon and the explorer refuse while it exists, on any system with or without a service manager; `resume --dry-run` shows who stopped it and why.
- `ninshubur status --json`: everything the page shows as one JSON document, built by the same code as the page so the two always agree.
- The page can be shown inside another page (Lunete's Nodes): `serve.frame_ancestors` names the origins allowed to frame it, `?parent=` adds a crumb back, `?theme=` picks light or dark, and `/healthz` says it is up. The contract is in docs/USAGE.md, section 8b.
- `deploy/linux/ninshubur-web.service`: an example systemd user unit for the page (nothing installs it).
- `ninshubur look SOURCE`: fetch one admitted source now and see every step (robots.txt, request, response, the transport and byte checks, the parse, each field kept or dropped and why, each item kept, held or dropped). It goes through every policy gate and detector, sends no conditional request, and stores nothing: its only write is one line in `logs/fetch.jsonl` marked `look`, counted in the day's byte budget. One look per source per 10 minutes; a refused source prints its refusal as a step and exits 2. `--stream` prints every step as a JSON line, page text included.
- The daemon serves the same live steps on a Unix socket, `run/live.sock` in the data folder: only your user can connect, at most 4 viewers, a viewer that stops reading is dropped, and while someone watches it also carries the page text the crawler parsed, cut at 256 KB. The text is never written to disk. With nobody watching, nothing extra is built. docs/USAGE.md, section 8c.
- The page's server has two routes for this: `POST /api/look` starts a look (a preview naming the source, host and rate limit, then a confirm; one at a time, stopped after 60 seconds) and `GET /api/live` streams the look's steps, or the daemon's, as newline-delimited JSON, with the page's token in a header.
- The Crawler screen on the page: the page text as the crawler saw it (JSON as a foldable tree, HTML as its text tree), with kept fields highlighted, fields never read or dropped struck through with the reason, dropped and held rows shaded, and taint matches outlined; the steps live, each with a bar that splits waiting for the server from receiving bytes; choosing a step outlines what it touched. Following pauses while you read and offers the newer fetches behind a button; keys for all of it (`?` lists them). Look now from the screen, with a preview first. Page text stays in the tab's memory only.
- `ninshubur settings propose`: what your recorded decisions (accept, dismiss, done) suggest for each base value and minutes key, with the counts behind it and the exact `settings preview` line; at most 25% a round, inside the bounds, and nothing for a key with fewer than 5 decisions. The evidence check: a base value moves only when the 95% Wilson interval of its yes share leaves out 50% (5 votes need 5 to 0, 10 need 9 to 1, 20 need 15 to 5), and the reason line shows the interval. It writes nothing; `--json` for scripts. The method is in docs/settings.md.
- The page's settings card shows the same proposals beside each setting, with a Preview button that fills the existing preview; `status --json` carries them under `settings.proposals`.
- `ninshubur suggest` gives a tenth of its list (rounded down) to suggestions from below the cut, the same ones all day, marked `exploring` there, in the exports (a new last CSV column) and on the page. The share is the setting `exploration_share` (0 to 0.5, 0 turns it off); `--plan` and `--held` never explore.
- When the explorer's tripwire stops it, `explore status` and the page's breaker panel list the attempts that tripped it: when, the site, how (connect or redirect) and the URL as plain text without its query, fragment or password, oldest first, read back from the explorer's log. If they are older than the log's last 8 MB, or the log can't be read, both say so. `status --json` carries them under `explorer.tripwire.tripped`.
- Your `policy.yaml` can make the retention sweep run more often (`retention.sweep_every_s`, shipped 3600, down to 60) and lower a tier's `admission.tiers.<n>.review_every_days` and `confidence_cap`.
- `ninshubur check` lists each policy value your `policy.yaml` changed, beside the shipped value.
- Your `policy.yaml` can add trust fields every source must carry (`admission.required_trust_fields`, for example `[contact]`); a source without one is refused when the config loads, with an error that names the source and the field. The shipped list is now the one source loading checks, `rate_limit` included.
- `ninshubur check` says when your `policy.yaml` gave a fraction to a key the code counts in whole numbers, and the number in effect: `in effect: explorer.trial_days 7 (7.5 rounded down; shipped 7)`. It used to round down without a word.
- A profile's qualify question can be changed from the page's routes (`/api/qualify/preview`, `/api/qualify`, `/api/qualify/undo`): a diff first, then the write, which replaces only that profile's `qualify:` lines and leaves every other byte of `profiles.yaml` as it was (comments included). It refuses a block it can't find safely, keeps a backup, logs the file's hashes but never the question to `logs/profiles.jsonl`, and undo puts the previous file back byte for byte.
- A running daemon loads `profiles.yaml` again when it changes (`profiles_reloaded` in `logs/policy.jsonl`), and keeps the profiles it had when the new file doesn't load (`profiles_reload_failed`, with the loader's message).
- Try it (`/api/tryit`): an unsaved question asked about five sample companies on the local model, one streamed line per company with the label, reason, model, tokens and milliseconds. It saves nothing in the database, refuses remote models, says in one line when the configured local model isn't installed, runs one at a time and stops after 120 seconds.
- `/api/results`: one row per company with a description from its postings, why it was suggested, confidence, estimated value and cost, the latest qualify answer, the held reason, the status and the sources behind it.
- Each source gets a scorecard over the last 30 days (fetch success, parse success, taint events, quarantines, freshness, yield, agreement with your decisions, corroboration), every number with its count and window and every share with a 95% interval. Agreement says "not enough decisions yet" under 5 decisions, and a source is marked most reliable only when its intervals clearly beat the next one's. docs/USAGE.md section 8d says how each number is computed.
- The page has Prompts and Results pages beside the overview (`#prompts`, `#results`, links at the top). Prompts edits a profile's question with a live diff, applies it with a backup and undo, and shows the guardrail keys read-only with where to change them. Results lists every company once and carries the source scorecards; a column heading says how it is counted and sorts.
- Try it asks companies you already decided by default (`"samples": "any"` for any company with evidence), gives the saved question's answer beside the edit's on each line (the stored answer when the model, question and evidence match), says whether each agrees with your decision, and can ask one company again (`"only"`). The page tints changed rows and can show only those.
- Each company and source gets a two-part grade after the Admiralty code: a letter from the low end of the 95% agreement interval (A from 80% down to E; F under 5 decisions) and a number for confirmation (1 two or more independent sources, 3 one, 6 no usable item). Corroboration counts independent sources only: copies of one post count once.
- On the Results page every row opens its stored items, and `POST /api/decide` accepts or dismisses a suggestion (preview, then confirm), recording it as `ninshubur accept` / `dismiss` would; `/api/results` takes `?window=7|30|all`.
- `.github/workflows/release.yml`: a `v*` tag builds the sdist and wheel with hash-pinned tools, checks the wheel in a clean venv and attaches both to a draft GitHub release. Publishing to PyPI stays off until the repository variable `PYPI_PUBLISH` is `true`, and then waits for an approval in the `pypi` environment.

### Changed

- A key your `policy.yaml` may not change is ignored with a note that says why (a tier name is a label, a reputation step is a scoring parameter, `fetch.follow_redirects` is read by no code), where it used to say only "not tightenable by the user policy". Every shipped key now has either a tightening rule or a written reason, and a test keeps new keys to that.
- Every number your `policy.yaml` can tighten has a range of values its code reads as a limit. A value outside it (a negative count, a 0 the code reads as no limit) stops `ninshubur check` and every other command with exit code 3 and one line that names the key, the file, the range and the fix. `docs/USAGE.md` lists the ranges.
- `retention.sweep_every_s` below 60 in your `policy.yaml` is refused with the fix, where it used to be ignored with a note.
- The source distribution leaves out `tests/`, which can't run without the repository's samples, and never ships a file named `*.local.*`. A test builds the sdist and the wheel offline and checks both lists.
- A source whose pages answer 401 five times in a row now stops until you clear it with `ninshubur sources review --clear`, as it already did after five 403, 404 or 410 answers. It used to keep retrying 401s with longer waits.
- `config.yaml` refuses to load when a setting would make Ninshubur harder on other people's sites. `budgets.daily_bytes` must be from 1 to 2,000,000,000; 0 used to mean no cap. `scheduler.jitter` must be from 0 to 0.5. `scheduler.per_host_rps` must be above 0 and at most 1; a higher value used to be capped without a word. A source's own `base_interval_s` and `max_interval_s` must be at least 300 seconds, with the max no lower than the base. The message names the key, the limit and why. docs/guardrails.md, G38–G41.
- An event site's homepage gives at most `fetch.derived_links.max_per_document` links to follow (4 as shipped, fewer if your `policy.yaml` says so). A larger `pages_per_event` in `config.yaml` used to raise that number; the extra links are now refused as `derived_too_many` in `logs/policy.jsonl`.
- `fetch.robots.default_crawl_delay_s` is gone from the shipped policy: no code read it. A `policy.yaml` that still sets it loads with a note. A host whose robots.txt gives no `Crawl-delay` still gets at most one request a second.
- `user_agent` in `config.yaml` must start with `Ninshubur/` (for example `Ninshubur/<version> (+https://example.org/contact)` with your own contact URL). Any other value, a browser's name included, now stops every command at load with a line that names the key, what is allowed and why: a site must be able to identify the crawler and block it in robots.txt by name. robots.txt is always read for the product token `Ninshubur`, where it used to take the token from the start of your `user_agent`.

### Fixed

- A `settings.lock` left behind by a `ninshubur settings apply` or `undo` that was killed (SIGKILL, the OOM killer, a power cut) refused every later apply and undo until you deleted it by hand. It is now taken over when the process it names is gone or it is older than 10 minutes; a lock held by a running command is still never removed.
- One page that hit a bug in the explorer ended the whole `explore run` cycle with a traceback: the rest of the batch was never fetched, and the page stayed queued, so the next hourly run broke on it again. Now an unexpected exception ends that page only. The page leaves the queue marked `cycle_error:<ExceptionType>`, nothing counts against its site, and `explorer/logs/explorer.jsonl` gets one `cycle_error` line with the step and exception type (never the message, which can quote the page). Three in one cycle halt it. `explore run` names how many pages failed and where the log is, and exits 1.
- When the explorer's folder was cleared and today's hand-off file written again, main skipped the new file until it grew past where main had stopped, then read it from the middle of a line: the records before that point were lost and the broken piece counted as refused. Main now reads such a file from its start, logs the reset as one `explorer_inbox_reset` line in `logs/policy.jsonl`, and updates records it already had instead of storing them twice. A database from an earlier release keeps where it had read to.
- `explore check` (and `install-explorer.sh`, which runs it before installing) no longer says "NOT fenced" when Ninshubur runs on a Python installed under your home folder (uv, pyenv). That interpreter's folder is bound read-only, so `~` exists inside the sandbox with only the path down to it; the `~` row now reads `interpreter only`, an `interpreter: ~/…` line names the folder, and the verdict is fenced. Anything else visible in your home still reads `readable` and fails the check. What the sandbox can see is unchanged.
- A number in your `policy.yaml` set to `true` counted as 1, and `.inf` on a whole-number key stopped Ninshubur from starting. Both are ignored now, with a note.
- `explorer.max_hops`, `links_per_page`, `trial_pages_per_day`, `trial_days`, `trial_clean_fetches`, `trial_min_clean`, `admitted_stale_days` and `content_shift_bits` were not in the shipped policy, so your `policy.yaml` could set them to any value, looser ones included. The shipped policy now holds each at the value the explorer already used (`max_hops` 2, `trial_days` 7, and so on), so a tighter value is taken and a looser one is ignored with a note.
- An entry that is not a name (a number, an empty string) in a list your `policy.yaml` adds to (`fetch.denied_hosts`, `person_data.forbidden_fields`, `admission.required_trust_fields`) was taken as text. It is ignored now, with a note.
- `explorer.daily_bytes: 0` in your `policy.yaml` turned the explorer's daily byte cap off, and `explorer.links_per_page: -1` followed every link on a page but the last. Both are refused now, with other values that made every fetch fail and counted it against the site or source (a 0 byte cap, parser limit or request deadline).
- A fraction in your `policy.yaml` on a key the code reads as a decimal is kept: `fetch.request_deadline_s: 0.5` used to become 0.

### Security

- The page listens on 127.0.0.1 only and answers only when the request's `Host` is `127.0.0.1:PORT` or `localhost:PORT` (421 otherwise), so a web page that points your browser at this machine under another name gets nothing. It sends no CORS headers, so no other page can read an answer.
- Every change from the page needs the token made when its server started and the page's own `Origin` (403 without them), and shows a preview that writes nothing first. Every page is sent with a `Content-Security-Policy` of `default-src 'self'` and `frame-ancestors` limited to `serve.frame_ancestors`.
- Everything the page shows from a crawl is drawn as text, never as markup. Page text from a look or the live stream exists only in memory and on `run/live.sock`, which only your user can open; none of it is written to disk.
- Try it uses only the `llm.local` slot: it refuses the remote slots (`router`, `cloud`) and a local address that answers as a router, so an edited question and the companies it asks about go only to the model you set as local. Point `llm.local.base_url` at this machine to keep them here.

## 0.2.0 - 2026-11-26

### Added

- Policy-first crawling of admitted sources: a source is fetched only after a named reviewer admitted it through the H1–H8 checklist, only the fields it declared are kept, hostile or malformed input is quarantined, and rules (no model) build timed, costed suggestions, with an ICS calendar sink and a command line. Adapters for confs.tech, Greenhouse, Hacker News and status pages.
- Exports: `ninshubur export digest`, `suggestions` and `items` as Markdown, printable HTML or CSV, and one Markdown digest per profile each ISO week from the daemon; a profile can set its home country, costs come from config, and `profiles check` says which suggestion kinds each profile can feed.
- Hacker News "Who is hiring?" comments become hiring items (the company is read from the post's first line); "Who wants to be hired?" is skipped.
- An operator guide, `docs/USAGE.md`.
- A `provider_docs` adapter that reads LLM providers' own model documentation (prices, context windows, status, retirement dates, effort levels), and `ninshubur export euboulia-facts`, which writes those facts with a source on every figure.
- Event pages: the `event_sites` adapter crawls event home pages from the confs.tech list plus a few same-site speaker, sponsor and exhibitor pages and builds conference-prospecting suggestions; `ninshubur lookup` crawls one event now (`--dry-run` stores nothing), `show` prints the prospect table, and `export prospects` writes a CSV with the page each person or organisation came from.
- Ashby and Lever adapters read public job boards as hiring items; descriptions are never stored.
- `ninshubur companies` lists hiring companies, one row per company key; `--dupes` lists near-miss names of different companies and the alias line that merges each pair.
- A source can record the exact 401 or 403 its host's robots.txt answers, once a person has reviewed the host's terms; the exception covers an adapter's fixed hosts only.
- `ninshubur qualify`: a model answers a profile's own question about each company, and only answers that cite evidence lines it was shown are kept. Profiles gain a `qualify:` block, and `profiles check` names keys nobody reads.
- A language-model client with a router slot, which always counts as a remote model.
- E-mail addresses, links, handles and phone numbers are removed from any text bound for a model or a label sheet.
- `ninshubur export label-sheet` draws a blind, stratified, repeatable sample of companies for labelling by hand; `--exclude` leaves out subjects already on an earlier sheet, and a links column gives the page behind each evidence line.
- `ninshubur qualify --from-sheet` asks a model on a label sheet's own evidence exactly as drawn, and a filled sheet is read back with any edited evidence refused.
- `ninshubur evaluate` scores stored qualify answers, and filled copies of a sheet, against one person's labels: agreement and kappa with intervals, F1 for the positive label, tokens per rater, and list-price cost with `--prices`.
- `docs/case-study.md`: how far to trust the qualifier, with every number rebuilt from the evaluation reports by `scripts/case_study.py`.
- The explorer (Linux only), with its own database: it finds candidate sites from links the crawler already logged, from Hacker News, GitHub and Mastodon searches on a profile's topics and from job-board tokens, and moves each through a trial ladder (candidate, probed, trial, admitted) under per-site budgets and trap rules.
- `ninshubur explore` commands: candidates, reach, offer, queue, frontier, step, run, check, sites, inbox, stop, resume and status; `offer`, `queue`, `frontier` and `step` take `--dry-run`.
- A one-way hand-off from the explorer to the crawler: the explorer appends what it reads on trial and admitted sites to capped JSONL files, and the crawler re-checks every line and stores it held at Tier 3, without ever opening the explorer's database.
- A kill switch for the explorer (`explore stop`, `resume`, `status`, and a STOP file checked before every connection) and a tripwire that stops it after three attempts to reach a denied address.
- A hardened systemd timer and a disk quota for the explorer: `deploy/linux/install-explorer.sh` (`--print` shows what it would install, `--remove` undoes it).
- Operator guide sections on running the explorer: reach, the frontier, the gate, the kill switch, caps and what it never writes.
- A README with a banner, badges and the three rules as a table above the fold.
- `ninshubur export run-report`: one dated page of counts (fetches, refusals and quarantines, items, suggestions, sources, model runs and the explorer ladder) with no title, link, host or name on it, built read-only from the database and rebuilt by one command; `docs/run-report.md` says what each number means and what the page leaves out.
- README: a "What it looks like" block with real output captured by `scripts/readme_sample.py` from the replay of the shipped samples, and a "Known limits" section where each limit points at the test, doc or line that shows it.
- `scripts/private_words.py`: a check that fails when a word on a list of hashes (a former employer, a person) appears in the name or text of any tracked file; it never prints the word.
- `scripts/fresh_clone.py`: rehearses each install path from a clone of the committed HEAD (the README's quick start, CONTRIBUTING's set up and the requirements file), then runs the tests, the smoke script and `ninshubur check` in the CONTRIBUTING clone and prints one result line per step; `--dry-run` shows the plan and runs nothing. The tests line carries the suite's whole final tally (passed, skipped, deselected, xfailed, failed) and the reason for each skipped test.
- `ninshubur settings`: change the numbers that decide how suggestions are valued (what a kind of suggestion is worth, what your hour is worth, what a trip or a task costs; 24 keys, each with bounds) by command. `list` shows each value and where it came from, `preview` shows old and new and writes nothing, `apply --yes` writes a separate `settings.yaml` (your `config.yaml` is never rewritten) and one line in `logs/settings.jsonl`, `undo` puts back what an apply replaced, and `log` prints the lines. Keys that change what is fetched, stored, sent or admitted are shown and never set. A new value takes effect at the next process start. Two `apply --yes` or `undo` commands started at the same moment cannot take the same id or overwrite each other's change: the second refuses with exit status 2 and writes nothing (docs/settings.md, "Undo and log").
- `ninshubur forget person "<name>"` and `ninshubur forget company "<name or domain>"` erase the record and everything that points at it, take the name out of the suggestions, feedback notes and qualify reasons Ninshubur wrote, and keep a salted hash of it so the next crawl does not collect it again. `--dry-run` shows what would go; `--yes` is needed when not typed at a terminal; `--lift` takes a name off the list and restores nothing. The log keeps a hash and counts, never the name.
- An hourly retention sweep enforces `policy.yaml` `retention`: person records past their date, snapshots past `snapshots_days` (the newest of each source stays) and quarantine rows past `quarantine_days`. It runs after `ninshubur run` and on each daemon tick, and `ninshubur status` shows when it last ran.

### Changed

- Hiring suggestions come one per company and profile, not one per posting.
- A hiring role counts as a signal on its own, so a post matches without a profile keyword in its title, and a conference trip whose decide-by date has passed says so instead of printing a past date.
- A suggestion's tier badge shows the highest tier number among its evidence.
- `ninshubur evaluate` opens the database read-only: it never creates, migrates or writes it, and does not hold up a running crawler; a database without the tables it reads is refused with a message.
- Relicensed to AGPL-3.0-or-later, with a naming clause.
- The project's wording is neutral and contact goes through the repository.
- Every `explore` command says the explorer is Linux only and does nothing on another system; the explorer installer names systemd's own failure and checks the sandbox under the unit's own limits.
- Explorer stop rules tightened after review: a certificate error stops a site, a throttled probe is no answer and the cycle does not wait for it, a site that never answers cannot hold up the queue, links are followed only from a page with no taint, an offline machine costs no site anything, and a stopped candidate is rejected or quarantined according to who stopped it.
- The example config disables the status-page source whose host's robots.txt disallows `/api/`; it stays as a commented template.
- A failed connect in the fetch log names the socket's own reason, not the HTTP library's wrapper.
- `config.example.yaml` shows the `llm.router` slot (off, with a commented, unpriced model entry to fill in), and `docs/USAGE.md` says how to turn it on for `--slot router`.
- The default `user_agent`, and the one in `config.example.yaml`, name the running version; a test fails if they drift apart. A `user_agent` line in your own `config.yaml` still overrides the default.
- `PRIVACY.md` quotes what Lever's and Ashby's terms, API documentation and robots.txt say about reading public job postings, and the request limit the Hacker News API page states, each with its URL and the day it was read; the unchecked figures they replace are gone.
- Database schema 5 adds the `forgotten` table; it is created on first open. Deleted rows are overwritten (`PRAGMA secure_delete=ON`).
- The unused `trello`, `google_calendar` and `platform` sink entries are gone from the defaults and the example config.

### Fixed

- A follow-up page on the www twin of an event's host is accepted, and a redirect between a host and its www twin counts as the same site.
- The daemon waits for the network after the machine wakes, instead of failing every due source and backing them off.
- Pausing a source keeps its quarantine, and the running daemon follows edits to the source list.
- A tainted item counts toward its source's taint events once, not once per fetch, so one ordinary post no longer quarantines a growing thread.
- PowerShell counts as a shell fragment only when it is in command shape, not as a word in prose.
- A redirect whose Location cannot be built into a request (`mailto:`, `tel:`, `javascript:`) ends that fetch, not the whole run.
- On Windows the CLI falls back to UTC with a warning when a time zone is missing, and `tzdata` is a runtime dependency there.
- The admission probe no longer records fetch state, so a source's first real run parses the page, and it parses with the adapter itself, so H4 measures real extraction.
- Explorer edge cases: a link that is no page stops nothing, a redirect target counts one hop further and never back to one, a redirect to another scheme counts only when it names an address, only a site's own front page is compared for drift, a taint stop names its detectors, a probe refused for its address is reported as the stop it is, deleting the STOP file by hand does not trip the tripwire again, an event link over the cap costs the link and not the site, an event with an http:// link reaches the crawler, and the explorer's own failures use up no page.
- `pip install -r requirements-dev.in` works from a clean clone: the file named a `requirements.txt` that is not in the repository, and now pulls in the runtime requirements instead.

### Security

- The URL gate allows port 443 only and refuses disguised IP addresses (such as `127.1` or a decimal number) and single-label names before any lookup.
- The fetcher resolves each host first and never contacts loopback, private, link-local or carrier-grade addresses, and the tunnel and translation ranges (NAT64, 6to4, Teredo and others) are denied on every supported Python.
- The fetcher connects to the address it checked, so a changed DNS answer cannot redirect it.
- Every request has one total deadline, so a server that sends one byte at a time cannot hold a fetch; requests to a host never overlap, across sources.
- Gzip is decoded in small steps and encodings nobody asked for are refused; the content type is checked from the headers before the body is read.
- robots.txt fails closed: redirects are followed within the same site only, an oversized file with no newline is never read as "no rules", an unreadable file disallows and is asked again in ten minutes, and it is asked for every redirect target.
- JSON from the network cannot crash a parse by nesting, and the depth is counted on the text before the parser sees it.
- Characters that hide text are flagged and honest invisible ones are removed; a single joiner is plain text and a run of them is flagged.
- Regular expressions on crawled or model text run in linear time (an audit of five, and cases for the explorer's trap rules).
- Terminal control sequences in crawled text cannot reach the CLI's output, a carriage return in crawled text is escaped in the ICS calendar, and CSV cells that start with `=`, `+`, `-` or `@` are guarded.
- The explorer's parser runs in a bubblewrap sandbox with no network, no home folder and no secrets, at bounded cost.
- The crawl invariants are pinned by a test (no bypass or evasion tooling is imported, no private-state file is tracked).
