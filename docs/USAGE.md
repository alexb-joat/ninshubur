# Using Ninshubur: the operator guide

Ninshubur watches a short list of approved sources (conference calendars, job boards, public
"who is hiring" threads, provider status pages), keeps only the facts we declared we want, and
turns them into timed suggestions: "this company is hiring sales roles, write to them this week",
"this conference in a client city starts in 40 days, decide by Friday". A person accepts,
dismisses or completes each suggestion. Nothing is sent anywhere automatically.

Everything it stores lives on the machine that runs it, in one folder: `~/.ninshubur/`.

## 1. Install (once per machine)

Only looking? `pipx run ninshubur demo` builds a throwaway data folder with invented companies and opens the page on it (no network after the download, your own data never read; `ninshubur demo --help` lists the options). The steps below set up a real installation.

```bash
git clone https://github.com/alexb-joat/ninshubur.git ~/ninshubur
cd ~/ninshubur
python3 -m venv .venv && source .venv/bin/activate      # Windows: .\.venv\Scripts\Activate.ps1
pip install -e .
mkdir -p ~/.ninshubur
cp config.example.yaml  ~/.ninshubur/config.yaml
cp profiles.example.yaml ~/.ninshubur/profiles.yaml
ninshubur check
```

`check` must end with `ok`. If it says "refusing to run", a config file is malformed; the
message names the line, or the key and what it may hold.

Settings can also stand as `NAME=value` lines in a file named `.env`. The one that counts is in the folder you type the
command in (for an installed service, the folder you cloned), every command but `demo` and `bench` reads it, and a variable
your shell already sets wins. A `NINSHUBUR_HOME` in it names the data folder for `run` and `stop` alike, but not for a
service: export it before you run an installer, which otherwise sets `~/.ninshubur` for the service. `export NAME=value`
works too, and a space and `#` start a comment; put a value that holds them in quotes.

`stop` and `resume` end with the data folder they acted on. When that is not `~/.ninshubur` and `~/.ninshubur` exists
too, `stop` says that it was not touched: a service installed without the variable uses it, so stop it with
`NINSHUBUR_HOME=~/.ninshubur ninshubur stop`.

A `.env` that can't be read may name another data folder than the one your shell does. Then, if your shell sets no
`NINSHUBUR_HOME`, `ninshubur stop` still stops the default folder, says that the file could not be read and ends with exit
code 3; `health`, `uptime`, `score --no-store`, `score --losses` and the `order` and `recipe` commands that only read (`list`, `show` and the like) warn and read the default folder; `resume` and
whatever else would change or start something is refused.

Python 3.11 or newer is required. On Windows the time zone package is installed automatically.

## 2. First run

```bash
ninshubur sources test --all             # the admission checklist against each live source
ninshubur run                            # fetch what is due, build suggestions
ninshubur status                         # source health, counts
ninshubur sweep --dry-run                # what a sweep by hand would delete
ninshubur suggest                        # the ranked queue
```

The first `sources test --all` refuses `event-sites`, the one example source that needs an event another source has stored,
and exits 1. After the first `run`, admit it with `ninshubur sources test event-sites`; the next `run` reads it too.

A source is fetched only while it has an **admission record**: a passing `sources test NAME` (or
`sources add`) stores the H1 to H8 rows with a hash of the source's adapter, its trust block
(including `reviewed_at` and `review_every_days`) and the params that choose a host. Change any of
those in `config.yaml`, or renew a review, and the record no longer matches: the source waits until you run
`sources test NAME` again. `ninshubur sources test --all` tests every enabled source one after another
(same request pace), prints a line each and a summary, and exits 1 if any was refused. A refused checklist
stores nothing.

A source with no current record is not fetched by the daemon, `run`, `lookup` or Look now. They say
`source NAME has no current admission record (never tested, or its trust block changed since); run
`ninshubur sources test NAME``, and `status` and `check` list the waiting sources.

Two cases work differently. A replay (`run --replay DIR`, `lookup --replay DIR`) needs no record: it reads saved
responses from DIR and opens no connection, so the README's offline lines work in a fresh data folder. A replay
also stores no record, so the next live run still waits for `sources test`. `run --replay DIR` adds the rows of the
samples to the data folder and leaves what was there as it was: a source's dates, health and progress, and every stored
job, event, incident, company and person, so no real job is closed or changed. Counts still grow (a company's events,
mentions of candidate hosts and boards, the byte ledger). The source's dates and health are put back when the replay ends
or is stopped with Ctrl-C; a replay that is killed (`kill`, a closed terminal) leaves what it wrote.
Its sample rows stay, so try samples in a folder of their own
(`export NINSHUBUR_HOME=$(mktemp -d)`). An `event_sites` source names no
host of its own (it reads the homepages of events other sources stored), so `sources test` for it fetches the one
event page its next run would ask first, through the same gate a run uses. With no stored event yet it is
refused and says so: run the conference source first.

**After upgrading from 0.3.1 or earlier, run `ninshubur sources test --all` once, or every source stops fetching.**

The first runs can take minutes: requests to one host are spaced at least a second apart, and nothing is printed until the
last source ends. On 23 December 2026 the first `run` took 35 s with four of the example sources, and the next one, the first
to read `event-sites` (53 event pages), 1 min 32 s: one measurement each. That day's tests and runs downloaded about 4 MB.
Later runs ask only what is due. A second `run` right away says
"nothing due": each source has its own cadence (conference data daily, up to weekly while it does not change, Hacker News every 2 to 12
hours). `run --force` fetches anyway, and `run --source NAME` runs one source only; both leave a paused source alone.

## 3. Reading a suggestion

```
#19 [hiring_signal_outreach] Sundream Studio is hiring: growth, partnerships  (T3 unverified)
    value 34 USD  cost 15 USD  roi 1.3  confidence 0.26  profile agency-saas-eu
    due 2026-11-01 (best: 2026-10-04 to 2026-10-23)  expires 2026-11-01
    - hiring for growth, partnerships: roles that imply an outbound need
    - posted 2026-10-02 in Lisbon
```

- **kind** in brackets. Today: `conference_prospecting`, `cfp_submit`, `hiring_signal_outreach`,
  `service_request_lead`, `tool_outage`.
- **T0 to T3** is the trust tier of the evidence. T0 is first party or licensed, T1 curated
  open data, T2 an aggregator, T3 user-generated content. `unverified` means some of the
  evidence is T2 or T3: treat it as a lead to check, not a fact.
- **value / cost / roi**: expected value in USD, your time in USD, and the ratio
  the queue is sorted by. The formula line in `ninshubur show` has every factor, so you can see which setting to
  change when a number looks wrong.
- **due / best window**: when it stops being worth doing, and the window in which doing it
  pays most. These days are the ones in the calendar, the same in every time zone: a day the source gives
  is that day, and a time counts for its UTC day: a deadline of 10 February at 00:00 in Berlin shows as 9 February. The items CSV
  gives a deadline the same day; an event that starts at a time of day is there on the day it is in your `timezone`.

`ninshubur show 19` prints the steps, every reason, and the evidence: the URL, the source, the
tier, when it was fetched and the exact fields that were extracted. Always open the evidence
link before acting on a T2 or T3 suggestion.

## 4. The daily loop

```bash
ninshubur run                                # or let the daemon do it, see section 8
ninshubur suggest --plan 45m                 # the best set for 45 minutes of your time
ninshubur show 19
ninshubur accept 19                          # goes into the calendar feed
ninshubur dismiss 7 --reason "not our market"
ninshubur done 19 --outcome reply --minutes 10
```

Accepted suggestions appear in `~/.ninshubur/feeds/timings.ics`; subscribe to that file from any
calendar app. `dismiss` and `done` are not bookkeeping only: they feed the counters that later
calibrate values per kind, and `ninshubur settings propose` (section 7) turns them into proposed
values and minutes, so record them honestly.

A tenth of `suggest`'s list (rounded down: 2 of the default 20) goes to suggestions from below the
cut, marked `exploring`, so a kind the values underrate still reaches you and your decisions on it
can correct the number. The picks are drawn from the date, so they stay the same all day. The share
is the setting `exploration_share` (0 turns it off); `--plan` and `--held` never explore, and the
exports and the page carry the same mark.

### Held suggestions

```bash
ninshubur suggest --held
```

A suggestion is held, and never exported to a calendar, when its evidence was tainted (the text
contained something that looked like an injected instruction, a script, a key), its source is
under suspicion (a high-severity item or a changed page structure puts a source in `suspect` at once,
a lesser item lowers its reputation until it gets there; new items from a suspect source are held), or a single T2/T3 source claims something worth more than the corroboration threshold.
`ninshubur sources review <name>` shows why a source is suspect or quarantined, with hashes, not
the content; `--clear` restores it after a human looked.

## 5. The weekly review and exports

```bash
ninshubur export digest --profile <client> --format md      # Markdown
ninshubur export digest --profile <client> --format html    # open in a browser, Print to PDF
ninshubur export suggestions --format csv                   # one row per suggestion
ninshubur export items --format csv                         # everything gathered
```

In every CSV export (suggestions, items, prospects), a cell that begins with `=`, `+`, `-` or `@` (or a tab or carriage return) is prefixed with an apostrophe, so crawled text does not run as a spreadsheet formula. Every data cell is quoted, so a `;` or a tab inside a value cannot start a new cell.

Files land in `~/.ninshubur/feeds/`, named by ISO week and profile. The digest has a section per
kind sorted by value, a "Held" section, the sources table and the candidate hosts. It is written
for us: it shows formulas, tiers and held reasons. Do not forward it to a client as is.

Crawled titles are shown as text in it: they can't add an image, a link or a table cell. In every CSV export a
missing date is an empty cell.
The daemon writes one Markdown digest per profile automatically when the ISO week changes.

You can write notes in a file there. The next export of the same week, also the daemon's, keeps a file that was changed under the name
`<name>-kept-1` and says so. That holds for every export, `run-report` and `provider-facts` too. A file you name with `-o` is replaced.
A label sheet is the exception: it is not replaced without `--force`, and `--force` keeps no copy of it.
`~/.ninshubur/exports.json` holds a fingerprint of each file as it was written; without it the next export keeps one copy too many.
When that list can't be saved, an export over a file that may hold notes stops with one line and leaves the file; `-o` still works.

### A feed of the results

```bash
ninshubur export feed                     # every profile and every order
ninshubur export feed --profile <client>  # one profile
```

Each gets two files under `feeds/`: `results-<profile>.atom` and `.jsonl` (the new and accepted suggestions), and
`order-<id>.atom` and `.jsonl` (the rows of the order's table). Once a file is there, `run`, the daemon, `accept`,
`dismiss`, `done`, a decision on the page and `forget` keep it up to date; deleting both files stops that.

- **Following it.** These are files: nothing is served. A reader on this computer that opens `file://` addresses can
  follow one (Newsboat does: put `file:///home/you/.ninshubur/feeds/order-<id>.atom` in its `urls` file). A hosted
  reader needs you to put the file somewhere it can fetch, and whoever can fetch it reads it.
- **What is in it.** At most 100 entries, the last changed first. An entry keeps its id; a new value updates it, and one
  that left the file and comes back is dated the day it came back. A record whose required value changed is taken for
  the same thing when it has the same title, page and address of its own (the field the order's map reads from `url`, or
  every `url` field where the map names none) and the old row was not read again after the new one appeared, unless a date
  of the old row had passed by then (the table still lists both). If the old value then
  comes back, the feed shows two entries, and the second one, which your reader marks as new, holds the value the page
  has dropped. The link is the address the page gave for the thing, which may be on another site than the source. The
  date a source gives is never replaced by the day Ninshubur read the page.
- **Whether your reader tells you of an update** is the reader's choice; some keep a changed entry marked as read.
- **What is not.** Held, dismissed, done and expired suggestions, flagged records, rows your `leave_out` words leave
  out, any entry that mentions a person or company you asked to forget, and the digest's lists of people. A reader that
  already took an entry keeps its copy: a file cannot take it back.
- **The forget filter is wide.** It looks for the name's words anywhere in an entry's title, source name, link or text,
  so a one-word name ("Paris", a company "Nordic") also takes out entries about a place or another company with that
  word, though their rows are kept. `ninshubur forget` lists the entries that will leave before it asks.
- **Your edits are not kept.** Unlike the other exports, a feed file is replaced in place.
- **Order changes** (`order edit`) reach the feed at the next `run` or `export feed`.

One line of a `.jsonl` file is one entry, with these fields (`version` 1; a new field may be added under it, a change
of meaning or a removal raises the number):

| Field | What it holds |
|---|---|
| `version` | 1 |
| `id` | the Atom entry's id |
| `type` | `suggestion` or `order_record` |
| `feed` | the file's name without its ending |
| `kind` | the suggestion's kind, or the order's id |
| `title`, `source` | plain text |
| `link` | an http or https address, or null |
| `due` | a suggestion's due day, `YYYY-MM-DD`, or null |
| `published` | the day the source gives, or null |
| `first_seen`, `updated` | when Ninshubur first had it, and when what the entry shows last changed (UTC) |
| `fields` | an order record's fields as the order's table has them; `{}` for a suggestion |

## 6. Onboarding a client

One profile per client, in `~/.ninshubur/profiles.yaml`. Copy the `client-template` block from
`profiles.example.yaml`, rename it to the client's slug and fill in:

| Field | Feeds | Notes |
|---|---|---|
| `geos.cities`, `geos.countries` | trips, local CFPs | cities first; countries are the fallback |
| `titles` | hiring matches, speakers | the roles the client sells to; found anywhere in a job title, also in a longer word ("Pflege" in "Pflegefachkraft"), but not where a vowel sign or accent follows it, so a Hindi title doesn't find its plural. An abbreviation of up to three letters (`CTO`, `cto`) has to be a word of its own; write a short word with one capital (`Dev`) to find "Developer" too |
| `keywords`, `pains` | relevance of public posts | whole-word matches; keep them specific. In a language without spaces between words (Thai, Chinese, Japanese) a short word is also found inside a longer one |
| `negative_keywords` | what to leave out | whole-word matches; in a language without spaces between words too, a negative keyword has to stand alone, so it doesn't drop more than you meant |
| `topics` | conference categories | confs.tech topics: general, javascript, devops, data, python ... |
| `target_companies` | hiring signals | `name` matches "Who is hiring?" posts; a `greenhouse`, `ashby` or `lever` slug lets you admit their job board |
| `tools_in_use` | outage alerts | providers the client depends on |
| `home_base`, `home_country` | reserved for local-meeting suggestions (later phase) | where the person working this client sits |
| `weights.<kind>` | value multiplier | 1.2 if this client values hiring signals more, and so on |
| `qualify` | `ninshubur qualify`, the label sheet | `question`, `must`, `must_not`, `labels` (the first is the positive answer; default `yes`, `no`, `unsure`), `subject` (default `company`); see section 6c |

A key the code does not know (a misspelling, a retired block) is ignored by the crawler; `ninshubur profiles check`
names it. Inside `qualify:` an unknown key is refused, because a rule that silently dropped out would change every answer.

Then:

```bash
ninshubur profiles check              # which suggestion kinds this profile can feed, and what is missing
ninshubur sources add acme-jobs --adapter greenhouse --param 'boards=[acme]' --tier 0 \
    --owner "Greenhouse Job Board API" --owner-url https://developers.greenhouse.io/job-board.html \
    --terms-url https://developers.greenhouse.io/job-board.html --licence "public API" \
    --rate-limit "ETag; <= 4/day" --reviewed-by <your name>
ninshubur run --force
ninshubur suggest --profile acme
```

An Ashby board (`jobs.ashbyhq.com/<board>`) is added the same way with `--adapter ashby`, plus one more flag.
Ashby's API host answers 401 on `robots.txt`, which Ninshubur reads as "the whole host is off limits" unless you
record that status after reading Ashby's documentation and terms:

```bash
ninshubur sources add acme-ashby --adapter ashby --param 'boards=[acme]' --tier 0 \
    --owner "Ashby public job posting API" --owner-url https://developers.ashbyhq.com/docs/public-job-posting-api \
    --terms-url https://www.ashbyhq.com/resources/terms --licence "public API" \
    --rate-limit "ETag; <= 4/day" --reviewed-by <your name> --robots-reviewed-status 401
```

Only 401 or 403 can be recorded, only that exact answer is let through, and only for that source. The exception
is written to `logs/policy.jsonl` (`robots_reviewed_exception`) and named in H2 of `sources test`.

A site can also disallow its API paths for every crawler in robots.txt while its written terms invite programs to use
that API. If you have read those terms and they say so, record up to three path prefixes and the https URL of the
terms: `--robots-reviewed-path /api --robots-reviewed-terms-url <the terms page>` (repeat the first flag for a second or
third prefix; one without the other is refused). Ninshubur then requests a path under a prefix (`/api` covers `/api/query`,
not `/apiary`) only on the adapter's own hosts, only when robots.txt answered 200 and the rule that disallows the path
is in its `*` group, never when a group names Ninshubur (alone, with a version after it, or inside a
longer name), and never for a link found on a page. A redirect target must meet the same conditions. Each use is
written to `logs/policy.jsonl` (`robots_reviewed_path_exception`, with the prefix and the terms URL), H2 of `sources test`
says "allowed by a reviewed exception" with both, the robots step of the live view names the exception in its reason,
and `ninshubur sources list` lists it. The explorer's probes never get it, also when they borrow the source's trust block.
No shipped source uses it; there is a commented example in `config.example.yaml`.

A Lever site (`jobs.lever.co/<site>`) needs no extra flag: `api.lever.co` serves a robots.txt that allows every
path and asks for one second between requests, which the fetcher keeps.

```bash
ninshubur sources add acme-lever --adapter lever --param 'boards=[acme]' --tier 0 \
    --owner "Lever postings API" --owner-url https://github.com/lever/postings-api \
    --terms-url https://www.lever.co/legal/terms-of-service --licence "public API" \
    --rate-limit "Crawl-delay 1; ETag; <= 4/day per page" --reviewed-by <your name>
```

Lever has no field filter, so every answer carries each posting's full description (about 19 KB a posting).
Ninshubur drops it at projection, and reads each site in pages of 200 so no answer comes near the fetcher's
8 MB cap; a larger answer would quarantine the whole source. Two pages (400 postings) are read by default.
For a bigger site set `--param max_postings=1000` (at most 2000); a run whose last page comes back full says
so in its notes. Sites on Lever's EU instance (`jobs.eu.lever.co`) are not read yet.

Five adapters read a company's own careers site, one per platform, under the same three rules as the job boards above:
a fixed extraction (only the fields the adapter's schema names are kept), a host the code checks, and no retry. Each reads one page
per board or query, at most five a run, about once a day (less often while nothing changes), and says so in its source block; `config.example.yaml` has a commented source for each, with the
trust block filled in. Write the block into `config.yaml` by hand, fill in the trust fields from the terms page you read
yourself, then `ninshubur sources test <name>` shows the admission checks. (`sources add` has no flag for `trust.hosts` yet,
so the three adapters that need it cannot be added with it.)

| Adapter | Platform | What you write | Host rule |
|---|---|---|---|
| `workday` | Workday careers sites | `params.boards: [{host, site, name, domain}]` (up to 5), `params.query`; `trust.hosts` lists each board's host | `{tenant}.wd{digits}.myworkdayjobs.com`; the tenant in the URL path is the host's |
| `eightfold` | Eightfold careers sites | `params.host`, `params.domain`, `params.query` (or up to 5 in `params.queries`), `params.location`; `trust.hosts: [that host]` | exact host in `trust.hosts`; the path `/api/pcsx/search` is fixed |
| `phenom` | Phenom careers sites | `params.host`, `params.location`; `trust.hosts: [that host]` | exact host in `trust.hosts`; the path `/api/jobs` is fixed |
| `atlassian` | Atlassian's careers listing | nothing | `www.atlassian.com`, fixed |
| `google_careers` | Google's careers results | `params.query`, `params.location` | `www.google.com`, fixed; page 1 only |

Eightfold and Phenom sites run on the company's own domain, so no pattern fits them: the host has to be written in
`trust.hosts` exactly (lower case, no wildcard, no `https://`, no user name, no port) and a host that is not there gets no
request. The run's note names what was refused. The items are `hiring` items with a title, a place, a link on the
platform's own host and, where the platform gives one, the posted date; Workday gives only "3 days ago" and "30+ days ago",
so the first becomes a day and the second is left without a date, unless an earlier read knew the day: a known day stays.
Phenom and Atlassian descriptions are reduced to text and
cut at 2000 characters; the others give none. A 429 from a site leaves that run without items from the request and
the fetcher backs the host off; nothing is retried in the same run.

A site with no adapter of its own but an RSS 2.0 or Atom 1.0 feed is read with `--adapter feed`. List the
feed's https URLs in `feeds` (up to 5 per source) and give the site's own owner and terms links:

```bash
ninshubur sources add studio-notes --adapter feed --param 'feeds=[https://blog.example.com/feed.xml]' --tier 2 \
    --owner "Example Studio" --owner-url https://blog.example.com/about \
    --terms-url https://blog.example.com/terms --licence "published for readers" \
    --rate-limit "ETag; one request per feed every 3 h" --reviewed-by <your name>
```

`sources add` and `sources test` fetch every listed feed, one after another, and admit the source only if each one
passes; the first that fails is named and its H1 to H8 rows are shown. Adding or changing a feed URL later means
testing the source again.

What it reads and what it does not:

- **Hosts.** Exactly the hosts of the https URLs you list, and nothing else. A URL with `http`, a user name or password,
  an IP address or a port other than 443 is left out, and `sources add` and `run` say which and why. A link inside
  an entry to another site is never fetched; it shows up as a candidate (`ninshubur sources candidates`) for you to
  admit by hand.
- **Kept per entry:** its id, title, https link, published and updated dates (RFC 822 or RFC 3339; a date nobody can
  read is dropped, not guessed, and counts against H4; an entry dated more than 5 years back or 3 years ahead is left
  out without counting, and the run's note says how many) and a plain-text summary of at most 500 characters (the HTML in `description`,
  `summary` or `content` is reduced to text; script and style content is discarded). Items are stored as `news`.
- **Dropped:** the author, categories, enclosures, images and the full article body. An entry whose only link is
  `http` is dropped and counted.
- **Refused before parsing:** a body that declares a `<!DOCTYPE` or `<!ENTITY` before its root element (the only
  place XML allows one; `<!DOCTYPE html>` quoted inside a post is text and is read), or one that isn't well-formed
  XML. It is quarantined like any
  flagged page (`sources review NAME` shows it) and the source's other feeds are still read (G48).
- **Encoding and size.** A feed is read in UTF-8, or in Latin-1 when its XML declaration says so. One over 1 MB, one in
  UTF-16, or one with bytes that are not UTF-8 and no such declaration is left out: that address only, with no mark
  against the source. The line of `run`, `sources review NAME` and `health` (`feed_unread`) name it. Every other
  transport finding (another content type, a redirect off the site) still quarantines the whole source. A source that
  0.3.x quarantined for a feed's encoding or size stays so until `ninshubur sources review NAME --clear`.
- **Limits.** A feed's newest 100 entries (by date; in the feed's order when it gives none) are read. A feed that
  lists more, such as a site's whole archive, is trimmed to those, with no quarantine record or reputation penalty,
  and the run's note says how many were left out. The admission check H4 asks for 95 % valid fields: a feed where many entries have an `http` link
  or a date format nobody can read (as in some old blogs) fails it, and the refusal says so.
- Hidden characters and instruction-like text in a title or summary taint that entry, as everywhere else.

`sources add` runs the eight admission checks against the live source and refuses to write the
config if any fails, and a pass stores the admission record. That is deliberate: a source nobody vouched for is never fetched.
A name that already exists is refused unless you pass `--replace`; either way `config.yaml` is first copied to
`config.yaml.bak-<date-time>`, and `sources add` rewrites the file, so comments in it are not kept.

A distributed team: profiles are per client *and* per person who works them. If two people in
different countries cover the same client, make two profiles with different home bases.

### US drug labels and recalls

The `openfda` adapter reads what the newest US label of a medicine says about interactions, and the medicine's US recalls, for
up to 10 active ingredients you list. openFDA itself says: "Do not rely on openFDA to make decisions regarding medical care."
That sentence stands under every label and recall Ninshubur prints. It needs no key; no example or default turns it on.

```bash
ninshubur sources add us-drug-labels --adapter openfda --param 'ingredients=[ibuprofen, warfarin]' --tier 0 \
    --owner "openFDA (US Food and Drug Administration)" --owner-url https://open.fda.gov \
    --terms-url https://open.fda.gov/terms/ --licence "CC0, except GMDN device terms" \
    --rate-limit "240 requests a minute and 1,000 a day without a key; 2 per ingredient a day, 3 for a name with its salt" --reviewed-by <your name>
ninshubur run
```

Open both links and read the terms before you add it: they were not opened when this example was written. The adapter has run against the live
service on one day, 24 December 2026, with four medicines, before the repairs described here; its tests use invented samples. `sources add` tests only the label of the first ingredient: if
openFDA has none for it, the source is refused.

What it reads and how it reads:

- **Names.** The active ingredient, not the brand: plain letters, digits, spaces, hyphens, full stops and apostrophes. Any other
  name is left out, and `sources add` and `run` say so. In labels and recalls, St. John's wort is found however its full stop,
  apostrophe and hyphens are written (st johns wort). openFDA itself is asked for the name as you list it, so give the usual
  spelling.
- **Labels.** One per ingredient: the newest one that has a drug interactions section or a boxed warning, with its date and how many such labels
  openFDA has. The newest label of all is often a shop product's with neither; a medicine with no label that has either shows none,
  also when another of its labels has contraindications. A newer label with a boxed warning and no interactions section is shown
  in place of an older one that has the section. It can be the label of a product that
  combines several ingredients; the active ingredients openFDA gives for it are printed. Kept: the names, the date, and the sections on drug
  interactions, contraindications and the boxed warning, each up to its first 10,000 characters. A cut is said, with the link to the
  whole label on DailyMed. What stands between `<` and `>` is not shown, because it reads as HTML; that is said too, and a listed
  name in there is still found.
- **Recalls.** The newest 20 recalls of products that name the ingredient, each with its date, class, product and reason. The first
  line says how many are shown of how many openFDA found, and how many of its last answer are missing here.
- **Whose words.** After `ninshubur run` has read the source it prints the label's own words. Ninshubur adds only the marks `>> <<`
  around a listed name. No model writes, sums up, scores or embeds these texts.
- **Every two ingredients** stand side by side, each label's interactions section with the other name marked. The names are looked
  for both ways: one label can name a medicine whose own label says nothing back, so Ninshubur says which one does and which one
  doesn't. Ten ingredients make 45 pairs, so a long list prints a lot.
- **Where the names are looked for.** In every section openFDA gives of the label, whole, also past a cut, and in its product names
  and active ingredients. Labels of medicines sold without a prescription often have no drug interactions section and name other
  medicines in their warnings. The sections are named under each label. Only three of them are printed; when the name stands in
  another one, the pair names that section, and you read it at the label's link.
- **What is not known is said.** A date that is missing, can't be read, or lies after the day the label was read is "not given" or
  "not known", with the reason, and such a label is not called the newest. The same goes for a count openFDA doesn't give, and for
  active ingredients, recall classes and reasons that can't be read.
- **Salts.** A name listed with its salt (warfarin sodium) is also looked for without it, and the line says which of the two was
  found. Recalls are asked for twice, under the name as listed and without the salt, up to 20 each. Those of the listed name come
  first; each says which of the two its product text names, and one without the salt can be another form of the medicine or
  another medicine. Where what would be left is no medicine's name (ethyl chloride, methyl salicylate), the name stays whole and
  the page says that other names were not searched. Ninshubur knows the common salts and esters,
  not all: list the name without its salt to be sure. Two listed names that differ only in such words are not set against each other.
- **Whole names.** Only the names you list are looked for, as whole words, so a misspelt or a plural name in a label is missed. When one listed name holds another (ethinyl estradiol and
  estradiol), the longer one doesn't count as the shorter one, and the line says so. Ninshubur can't know a longer name you didn't
  list. openFDA can also answer with a label whose active ingredient has the longer name; the label then says that it can be the
  label of another medicine, and its pairs read "not checked".
- **"not mentioned in these labels"** means that neither name was found in the sections named under those two labels, and nothing
  more. It doesn't say that the two can be taken together: a label can use another name, or name a group of medicines instead of
  each one.
- **"not checked"** stands there instead when finding no name would prove nothing: a section came in a form Ninshubur can't read, or
  there is no label or no section to look in. The line says which.
- **No match is an error here.** openFDA answers 404 when it finds nothing, so an ingredient without a recall counts under `errors`
  in the run line. Such an address is asked less and less often, and after five such answers in a row not at all (`health` then says
  that an address is gone). A recall published after that isn't seen until `ninshubur sources review us-drug-labels --clear`.
- **Dropped labels.** The detectors flag a word that mixes Latin and Greek letters, such as TNFα, and a label with one is dropped
  whole. The run line counts it under `dropped`.
- **An older label.** When the newest label is dropped or can't be loaded, the one stored before stays on show. It then starts with
  "NOT KNOWN TO BE THE NEWEST LABEL", the reason, and the day it was read, and its pairs read "not checked" where no name was found.

## 6a. Companies

Every hiring item (a Greenhouse posting, a "Who is hiring?" comment) gets one company key. The
first rule that applies decides it:

1. a domain the item itself carries: a company written as a domain (`Nordash.io`) or followed by
   one in brackets (`Chronoleaf (chronoleaf.pe)`);
2. a domain from `config.yaml` (`params.companies.<board>.domain` of a greenhouse source, `params.boards[].domain` of a workday one,
   `params.company.domain` of a phenom or eightfold one; Atlassian's is known; stored suggestions move from the
   name to the domain once, and not again if you change or remove it) or from a
   profile's `target_companies`, matched by board slug or by the exact name;
3. your aliases file, `~/.ninshubur/company_aliases.yaml`;
4. the name itself, compared after lowercasing, dropping punctuation, a trailing bracket such as
   `(YC S11)` and a trailing unambiguous legal form (`Inc`, `Ltd`, `GmbH`, `S.A.`, ...; a bare `AG`
   or `Co` stays, and `--dupes` lists the pair).

Domains on hosts that give every customer a subdomain (`acme.github.io`) keep the full host; job
boards and social sites (`jobs.lever.co`, `linkedin.com`) never count as a company domain. A domain
or name read from a post only groups it with a company: trust, confidence and the display name come
from your config, profiles and aliases file.

The key is `company:<domain>` when a domain is known, else `company:<name>`. Similar names are never
merged by guesswork: `companies --dupes` lists them with the exact line that would merge each pair.

```
$ ninshubur companies
KEY                    NAME                         POSTINGS CLOSED HELD  FIRST      LAST        SOURCES
company:acme.example   Acme Inc                            3      0    0  2026-09-20 2026-10-01  acme-jobs
company:acme-robotics  Acme Robotics                       1      0    0  2026-10-11 2026-10-11  hn
company:chronoleaf.pe  Chronoleaf                          1      0    0  2026-10-11 2026-10-11  hn
company:nordash        Nordash                             1      0    0  2026-10-11 2026-10-11  hn
company:nordash.io     Nordash.io                          1      0    0  2026-10-11 2026-10-11  hn
5 companies, 7 postings; `ninshubur companies --dupes` lists near-miss names

$ ninshubur companies --dupes
2 near-miss pair(s) among 5 companies; nothing is merged until you say so
  Nordash (company:nordash, 1)  ~  Nordash.io (company:nordash.io, 1)  [same name]
    add to company_aliases.yaml if they are one company:  Nordash: nordash.io
  Acme Robotics (company:acme-robotics, 1)  ~  Acme Inc (company:acme.example, 3)  ['robotics' added]
    add to company_aliases.yaml if they are one company:  Acme Robotics: acme.example
aliases file: /home/you/.ninshubur/company_aliases.yaml
```

`CLOSED` counts the postings that have left their board (Greenhouse and Ashby boards, and Lever boards under 100 jobs); `gone_at` in the items CSV has the day.
An incident that has left its status page has a `gone_at` too. The page does not say how it ended, so its status is `unlisted`, not `resolved`.
A conference has one when it is in none of the confs.tech lists any more that had it; one that got a new date there keeps its record, with the new date. That holds for a new date
at most 183 days from the old one, with the same name and the same city or address, in place of the old date. Two records can still appear when the new date is read in another list while the old one still stands or could not be loaded.

The aliases file maps a name to a company name or a domain, one line each; a value with a dot
and no spaces is a domain. Paste only the lines you agree with:

```yaml
Nordash: nordash.io
Northwnd Labs: Northwind Labs
```

A malformed file never stops crawling: the last good aliases stay in use, the error (file, line,
fix) is printed and logged once, `check` fails and `companies` shows it above the table. Tainted items never
name a company; held items are counted in `HELD`. Both commands take `--json` and write nothing.
Each `run` also refreshes the `signals` table (one row per clean hiring posting, by company key;
postings published in the same second share a row)
and `company_aliases` (the decisions above) for anyone reading the database directly.

Hiring suggestions follow the same keys: one per company and profile, covering every open posting of
the last 30 days that matches the profile (`<Name> is hiring: <n> roles (<most relevant title>)`, the five newest postings as
evidence, the total in the reasons). A posting without a date counts from the day Ninshubur first saw it, and the
suggestion then says "first seen", not "posted". A new posting updates that suggestion instead of adding one.
A dismissal (or accept, or done) sticks until the company posts a role Ninshubur had not seen
when you decided; then a new suggestion starts.

Calls for papers, conferences, service requests and outages get one suggestion per event and profile, for as long as
the event qualifies. What you decide sticks, and the suggestion keeps the text and the dates it had when you decided:
later builds don't move them on, and text that turns tainted or held afterwards doesn't get in. One exception is
a call for papers you accepted whose deadline moves. The suggestion and its calendar entry then follow, up to the day
you accepted it for, as long as the new deadline is at least three days away, and the title, steps and link are brought
up to date with it. While the deadline stays, a changed link or place of an accepted call isn't shown. When the source
or the record is on hold, only an earlier deadline gets in, no text; a later one doesn't. `ninshubur suggest --held`
then lists the call with the day the source gives now, and the text follows once the hold ends. A deadline later than the day you decided on starts a new
suggestion. A conference you accepted that moves to another day, earlier or later, is suggested once more with the new
dates; one you dismissed or marked done only when it moves later. The accepted suggestion keeps its text. When the event now starts before
the deadline you accepted, for a conference or its call for papers, that deadline moves to the new start day and stays there. An undecided
suggestion follows the new date. Where the new date makes a second record, that one gets suggestions of its own.
A conference has two suggestions, one before it and one after it. A renamed profile starts without decisions. Databases from before this change hold a copy per week: the next `run` keeps one, sets the
other undecided copies to `expired` and deletes none.

Databases from before this change hold one hiring suggestion per posting. The next `run` expires
the ones a company suggestion now covers (never the ones you already decided). To see the numbers
first:

```
$ ninshubur suggest --regroup-dry-run
dry run, nothing written: 1 live per-posting hiring suggestion(s)
  1 of them belong to 1 company key(s) and expire on the next `ninshubur run`
  2 per-company suggestion row(s) will be created: agency-eu 1, agency-us 1
  0 live per-company suggestion(s) whose postings moved to another key (an alias) expire
  0 are past their own expiry date and expire on the next run anyway
  0 cover no posting that still qualifies; they stay live until their own expiry date
  1 per-posting suggestion(s) a person accepted, dismissed or marked done stay untouched
```

### Job boards that hiring comments link

"Who is hiring?" comments often link the employer's board on Greenhouse, Ashby or Lever, services Ninshubur
already reads. Each run of an HN source stores those links as *board candidates*: a board name, the company the
comment names, and the comments that linked it. A board candidate is never fetched. You look at them and pick.

```bash
ninshubur sources boards                     # new candidates, most linked first
ninshubur sources boards --all --json        # watched and rejected ones too, as JSON
ninshubur sources boards --watch 12          # one preview fetch of board #12, then it asks
ninshubur sources boards --reject 13         # never list #13 again
ninshubur sources boards --unwatch acme      # stop fetching a board --watch added
ninshubur sources boards --scan-stored       # once after upgrading: links in comments already stored, no fetch
```

`--watch` needs an enabled source with that board's adapter (`job-boards-greenhouse`, say); with none it refuses
and prints the `sources add` line that admits one through the H1-H8 checklist. With several, name one with
`--into SOURCE`. The preview goes through that source's gate (robots.txt, its rate limit, size cap) and shows the
number of open postings and the first titles; nothing from it is stored. On `y` the board goes into
`~/.ninshubur/boards.yaml` and one line into `logs/boards.jsonl`. `config.yaml` is not rewritten: the boards in
`boards.yaml` join the source's `params.boards` when the config loads, `sources list` and `check` say how many,
and the daemon picks the file up at its next tick. Without a terminal, `--watch` needs `--yes`. A STOP refuses it.
When part of `boards.yaml` can't be read (another character set, broken YAML, an entry that is no board name),
`--watch` and `--unwatch` refuse, name the line's fault and leave the file as it is.

Only `boards.greenhouse.io`, `job-boards.greenhouse.io`, `jobs.ashbyhq.com` and `jobs.lever.co` links count. EU
Greenhouse boards (`job-boards.eu.greenhouse.io`) are left out, since the adapter's API host may not serve them,
and Workable, Teamtailor or Recruitee links have no adapter. Links HN cut short with "..." are skipped; comments
that are not stored (only job ads and requests to hire are), or that the detectors tainted, give none.

`ninshubur explore reach --only boards` (section 6d) reads the same links with the same extractor, but probes up to
10 boards on its own and prints YAML for you to paste. `sources boards` fetches nothing until you pick one.

## 6b. Conference prospecting

Conferences are prospect lists, not trips. The companies that paid for a stand, a sponsorship or a
talk are the target; speakers are secondary. Ninshubur crawls each event's own website for those
lists, under the `event-sites` source (see `config.example.yaml`).

**What is crawled.** For every event in the conference dataset that is upcoming or was held in the
last year: the event homepage and up to four pages on the *same host* whose link path or text says
speaker, sponsor, exhibitor, partner, lineup or agenda. At most 20 events a day by default
(`events_per_day`), one request per second per host, robots.txt honoured. Upcoming events are
re-crawled weekly, held events once. Pages on another host (a separate speakers site, a ticketing
platform) are never fetched; they appear in `sources candidates` for a human.

**What is kept.** Per person: name, title, company, role, and a public LinkedIn profile URL if
the page shows one (stored as text, never visited: LinkedIn is a denied host). Per organisation:
name, website domain (never visited), role (sponsor, exhibitor, partner, organizer). Emails and phone
numbers on a page are counted and discarded; photos, bios and addresses are not kept. Person rows are deleted by
the hourly sweep 12 months after their last sighting, and at once by `ninshubur forget person "<name>"`
(preview first; see PRIVACY.md).

**What a hostile page can and cannot do.** Scripts, frames and styles never run: the page is parsed
into a bounded tree and those elements are discarded. Every extracted text is taint-scanned; a
speaker "bio" carrying an injected instruction drops that row (a quarantine row records only
hashes) and holds the page while clean rows stay. A wall of thousands of planted cards flags that
one event and never reaches the others; a homepage that is not HTML or redirects to another host
does the same, while a subpage like that is left alone for 30 days. A host that resolves to a
private address gets no request. Everything extracted is marked **unverified**: a planted fake
speaker can at worst produce a suggestion that says "verify before contact".

```bash
ninshubur suggest --kind conference_prospecting          # per crawled event and profile
ninshubur show 12                                         # ... with the prospect table
ninshubur export prospects --format csv --event 2   # the event's item id; or --profile <client>, --since 30d
ninshubur lookup "SaaStock" --dry-run                     # crawl one event now, store nothing, print what was found
ninshubur lookup "#12"                                    # crawl the event behind suggestion 12 now (outside the daily cap)
ninshubur sources review event-sites                      # sites that failed or are flagged; --clear-event <uid> resets one
```

Two phases per event: **upcoming** (window from four weeks to one week before the start: pre-event
outreach, meetings during the event week) and **held** (up to six months after: "what did the event
deliver?" outreach to the companies that paid for presence). Value scales with how many companies
bought presence and how many match the client profile; cost is research minutes only.

## 6c. Qualifying companies with a model

`ninshubur qualify` asks a model one question about each company, from the evidence the crawler
already stored, and keeps only answers that stand on that evidence. The question is yours: it
lives in the profile's `qualify:` block, and the code and the prompt know nothing about what a
"good" company is.

```yaml
qualify:
  subject: company                 # the noun for one row (default: company)
  question: Would this company plausibly buy outsourced B2B outbound in the next three months?
  must:                            # all of these must hold
    - it sells to other businesses
  must_not:                        # none of these may hold
    - it is itself a lead-generation or outbound agency
  labels: [yes, no, unsure]        # the only answers allowed; the first is the positive one
```

```bash
ninshubur qualify --profile acme --dry-run     # what would be asked and what it would cost; sends nothing
ninshubur qualify --profile acme               # ask the local model (llm.local in config.yaml)
ninshubur qualify --profile acme --show        # the stored answers
ninshubur qualify --profile acme --slot router --model haiku --max-usd 0.50   # a remote model, under a cap
```

What happens for each company:

1. **Evidence.** Up to 12 lines, one per stored hiring item: the title, the declared fields (for a job
   posting: location, department, workplace, employment, remote, roles) and the start of the text.
   Lines naming most of the profile's own terms come first (unwanted terms count too), newest
   first among equals. Tainted and held items and anything marked as person data are left out.
   E-mail addresses, links with `://` or `www.`, LinkedIn profile addresses (`linkedin.com/in/…`, `/pub/…`) written
   without either, @handles and phone numbers are replaced by placeholders before the line leaves the database;
   names of people in running text are not detected.
2. **Prompt.** The lines go in a marked block that the instructions call data, not instructions.
3. **Check.** The reply must hold one JSON object with an allowed label and at least one cited line
   number, and every cited number must be a line that was shown. A reply that fails gets one
   retry; after that the company is recorded as failed with the cause (`not_json`, `bad_shape`,
   `bad_label`, `no_citation`, `bad_citation`, `unclear_reply`). `unclear_reply` means the object came with
   other words where the evidence could have supplied it (a shown line has a brace or says "label"): a model that
   declines an instruction planted in a page and quotes it sends the same object as one that obeyed, so neither is
   taken as the answer. A code fence and the model's thinking up to `</think>` don't count as words. A reason that trips a taint detector is dropped.
4. **Record.** Table `llm_runs` has one row per run (model, counts, tokens, cost, how it ended:
   `done`, `failed` when no company was answered, or `stopped:` with the reason),
   table `qualifications` one row per company and run (label, cited lines, the items behind the
   lines, reason). `logs/llm.jsonl` records each call without prompt or reply text.

A company whose evidence, question and model are unchanged since a good answer is not asked
again, nor is one whose answer was `unclear_reply`; `--again` asks anyway. `--limit N` asks only the first N.

**Local means local.** `llm.local.base_url` must not be the router's address, also not under another name of this
machine (`localhost`, `127.0.0.1`, `::1`). Before the first call Ninshubur asks the local server's `/models`, and
refuses a server that says it is Trioditis. While that list can't be had (no connection, a timeout, 429 or a server
error), or the server refuses it (401, 403; the key named in `llm.local.api_key_env` is sent with it), nothing is
sent. These checks don't catch every router: one on this machine that is not Trioditis and lists its models, or has
no list, is taken as local.

The model is checked too. Ollama answers for its cloud models on `127.0.0.1` and sends the text to its own servers, so
a name it reads as a cloud model (a tag `cloud`, or one ending `-cloud`) is refused, and so is a model for which
Ollama's `/api/show` names a remote host or model (a cloud model copied to another name). A server that answers that
question with 404, 405 or 501 has no such page and is taken as before; any other unclear answer sends nothing. A server
that passes text on without saying so is taken as local: LM Studio with LM Link (a request to `localhost` can be served
by another of your devices), a gateway or proxy on this machine, or a port forwarded to another computer. To switch
Ollama's cloud models off altogether, set `OLLAMA_NO_CLOUD=1`.

**When the server fails.** A refused request (a wrong key or model, no credit) stops the run at once, and so do five
companies in a row that get no reply at all. The next run asks those that got no reply after all the others.

**Cost.** The local model is the default and costs nothing. A remote slot (`--slot router` or
`cloud`) runs only with `--max-usd`. Near the cap it asks fewer companies side by side, and it stops when the
worst case of a single one could pass the cap; what was answered is kept and the next run asks the rest. The daily caps under `llm.caps` apply as well. The only
network call is to the slot's `base_url`.

Every try that may have cost money counts, also when its answer is thrown away or never comes. Where the
server gives no usable token counts, the call timed out or the program was stopped, the real cost isn't
known: the estimate for that try counts (its longest allowed reply included), and the run's last line,
`ninshubur budget` and the logs say how much of a cost is an estimate. A try that was refused, or never
reached the server, counts nothing.

The estimate counts four bytes of text per token and the longest allowed reply. It can miss either way. It is usually too
high, because most replies are far shorter than the limit; then the caps stop a run earlier than they had to. It can be
too low where a model needs more tokens for a text than that, as may happen with Chinese, Japanese or long numbers; then
a call without token counts may have cost more than was booked.

When a server times out or fails and the cap has no room for another try, the run stops with the server's fault as the
reason (`stopped:timeout`, `stopped:http_502`), and the sentence behind it names the cap.

Calls that run at the same time share the daily caps, also from two programs. A call without room waits for the calls
of its own program that are out, because most cost far less than was set aside for them. It does not wait for another
program: then the run stops, and the next one asks the rest. A second `qualify` of the same
profile, question and model is refused while the first one runs, because both would pay for every company.

**Turning the router slot on.** `config.example.yaml` has an `llm.router` block with `enabled: false`. In your own
`config.yaml`, set `enabled: true`, point `base_url` at your router, and list under `models` each model you will ask
for, with `price_usd_per_mtok` giving its `input` and `output` price in US dollars per million tokens. Ninshubur
ships no router prices: take them from your router's or provider's price list. The name you list is the name `--model` takes.
`api_key_env` is the name of the environment variable that holds the key, never the key. With the router enabled and
no priced model, or with a price or a daily cap that is not a plain number of 0 or more, `ninshubur check`
refuses the config and names the key.

**Limits.** The answer is the model's reading of at most 12 lines; a company with hundreds of
postings is judged on the 12 that match your terms best. The check proves the cited lines exist,
not that the reason follows from them. How often a model agrees with a person is measured
separately, against a label sheet (below).

### The label sheet

To know how far to trust a model's answers, label a sample yourself and compare.

```bash
ninshubur export label-sheet --profile acme --sample 100 --seed 7
```

writes `feeds/label-sheet-acme-seed7.csv` and, beside it, `label-sheet-acme-seed7.csv.meta.json`.
Open the CSV in a spreadsheet, read each row's `evidence`, and type one of the profile's labels in
`label` (`note` is free text). Judge from the evidence shown: it is what the model is given. `links`
holds the web address of the page behind each line, if you need the whole posting.

- **Blind.** The sheet holds the name, the evidence lines and two empty cells. Nothing a model
  answered is read when it is built.
- **Stratified.** Companies are grouped by the sources their evidence came from and by whether they
  have few, some or many evidence lines (thirds of all companies). Rows are shared out over the
  groups in proportion, each group gets at least one row when the sample allows, and the row order
  does not follow the groups. The counts are in the meta file.
- **Repeatable.** The same seed draws the same rows on any machine. If more rows are asked for
  than there are companies with evidence, all are taken and the command says so.
- **Safe.** An existing sheet is never replaced unless you pass `--force`; `-o` writes elsewhere. A filled
  sheet can be read only with its meta file, so when you rename or move the sheet, do the same with that
  (`done.csv` needs `done.csv.meta.json`). A meta file left without its sheet stops a new draw there too, and
  `--force` keeps it as `<sheet>.old-1.meta.json`, for `--meta`.
- **New rows only.** `--exclude feeds/label-sheet-acme-seed7.csv` (repeatable) leaves out every company
  already on that sheet, so a second sheet tests a prompt on companies you haven't judged yet. The
  meta file names the sheets left out, with a hash of each.

The meta file records the question, the labels, the seed and, per row, the group, a hash of the
evidence, the item ids and the line total, so a later comparison can prove the model was asked on
the same lines.

### Scoring a model against your labels

When every row has a label, ask the model on the sheet itself, then score it:

```bash
ninshubur qualify --profile acme --from-sheet feeds/label-sheet-acme-seed7.csv                  # local model
ninshubur qualify --profile acme --from-sheet feeds/label-sheet-acme-seed7.csv --model other:7b # another one
ninshubur evaluate --sheet feeds/label-sheet-acme-seed7.csv
```

- **Same evidence.** `--from-sheet` asks on the sheet's rows exactly as drawn, not on what the crawler
  has stored since. Each row's evidence hash is rebuilt from the cells and checked against the meta
  file, so an edited evidence cell, a deleted row or an unknown label stops the command with the row
  number. A spreadsheet's re-save (byte-order mark, an extra empty column, semicolons for commas) is fine. Keep a read-only
  copy of the labelled sheet and score against that copy (its meta file beside it as
  `<copy>.meta.json`, or `--meta` pointing at the original).
- **A second prompt.** `--qualify-file p2.yaml` asks a `qualify:` block from its own file, checked
  like a profile's. It must keep the same answers, so it is scored against the same labels. If you
  wrote it after seeing where a model went wrong on this sheet, its score here is optimistic: test it
  on a fresh sheet (another seed) before trusting it.
- **What is scored.** `evaluate` reads every model and prompt that answered on this sheet's evidence
  (or `--model` / `--prompt-hash` only), plus any `--rater copy.csv[=name]`: a copy of the sheet with
  its `label` column filled by someone or something else. A row with no usable answer counts as a
  disagreement and is also shown on its own. A later run that got no reply at all (the server was down or
  timed out) doesn't take the place of an answer stored before it; a row that never got a reply counts as
  not answered, not as the model's failure.
- **The numbers.** Agreement with your labels (Wilson 95% interval); Cohen's kappa, agreement beyond
  chance (seeded bootstrap interval, `--reps`, `--seed`); precision and recall of the first label; an
  exact McNemar test of whether the model says the first label more or less often than you; and the
  baseline of always giving your commonest label. A local model gets a verdict against the best remote
  one with the same prompt (or the best of all, when none used it): non-inferior when the paired bootstrap interval of the difference in agreement stays above
  -0.10 and at most 5 rows lack an answer.
- **Ranking.** `qualify --rank` asks the same question with the same answers and also asks for `fit`, a
  whole number from 0 (surely not) to 100 (surely the first label), under its own prompt hash; a reply
  without a usable fit gets the one retry, then fails as `bad_fit`. For a rater with fit (or a `--rater`
  copy whose `fit` column was filled beside its labels), `evaluate` adds a ranking table: average precision for the first label
  with its bootstrap interval, the exact average precision of a random order of the same rows (higher
  than the share of first-label rows on small sheets: 0.23, not 0.20, for 20 of 100), and recall in
  the top 20% of rows (a random order gets 20%). Equal fits put your first-label rows last, and a row
  without a usable answer ranks below every fit, so neither helps the number.
- **The report.** Printed, and written to `feeds/eval-<profile>-seed<N>-<date>.md` and `.json`
  (readable by you only; `-o` elsewhere, `--no-save` writes nothing). It lists each model's confusion
  table and every row where a model differs from you. `evaluate` sends nothing.

## 6d. Finding new sources: explorer reach

The explorer (sections 6d to 6f) is **Linux only**: its parser runs in bubblewrap, its stop and hand-off files use
Linux file flags, and its timer is a systemd unit. On macOS and Windows every `ninshubur explore` command says so,
exits 2 and touches nothing; the rest of Ninshubur runs there as before.

`ninshubur explore reach` gathers *candidates* for the explorer into its own database
(`~/.ninshubur/explorer/explorer.db`). It never touches `ninshubur.db` except to read it, and never writes
`config.yaml`.

```bash
ninshubur explore reach --dry-run            # what would be asked; no request, nothing written
ninshubur explore reach --only boards        # one adapter: logged, hn, github, mastodon or boards
ninshubur explore reach --profile job-search --max-queries 2
ninshubur explore candidates                 # counts by kind and status, then the top rows
```

| Adapter | Where candidates come from | Requests |
|---|---|---|
| `logged` | hosts the main crawler logged as candidates | none |
| `hn`, `github`, `mastodon` | profile `topics`, then `keywords`, and running orders' search words, as search terms; one declared URL field per answer (story URL, repository homepage, post link card, only from an account that has `discoverable` on and `noindex` off) | up to `--max-queries` (4) per API, least recently asked first (a failed request counts as asked) |
| `boards` | Greenhouse, Ashby and Lever tokens in links the main database holds (the extractor `sources boards` uses), minus the ones already configured | one per token, up to `--max-probes` (10), never tried first, then tried longest ago |

A board with open jobs is marked `trial` and the run prints the YAML lines to add to `config.yaml` by hand.
Every request goes through the same fetcher as the main crawler (robots.txt, public addresses only, caps),
logged in `~/.ninshubur/explorer/logs/fetch.jsonl` (robots.txt reads and followed redirects in `requests.jsonl` beside it).

## 6e. The explorer: frontier and gate

The explorer is Ninshubur's open-web discovery, kept apart from your sources. It has its own database and logs in
`~/.ninshubur/explorer/`. Deleting that folder resets the explorer, and more: `pace.db` in it also tells the main
crawler how long each site asked to be left alone, `out/` holds finds the main crawler may not have read yet, and a
`STOP` file there is what keeps a stopped explorer stopped. So stop the daemon and the explorer's timer first, and
keep `pace.db`, and `STOP` if there is one. The explorer has a frontier (what
may be asked for), a gate (how it is asked), a sandboxed parser, a trial ladder and a one-way hand-off into the main
crawler (section 6f).

```
ninshubur explore offer --dry-run https://example.org/events/   # the verdict, nothing written
ninshubur explore queue --dry-run          # how the reach candidates would fare
ninshubur explore frontier                 # queued/fetched/failed/dropped, stopped sites and why, the caps in force
ninshubur explore yield --days 7           # per day: pages read, new records, events already over (not in new), new per 100 pages, pages on barren sites
ninshubur explore step --dry-run           # the next requests, one per site; drop --dry-run to send them
touch ~/.ninshubur/explorer/STOP           # kill switch: `explore run`, `step` and `reach` send nothing while this file exists
```

What it refuses, and logs to `explorer/logs/explorer.jsonl`:
- **Anything aimed at this machine or its network**, logged as `ssrf_attempt`: IP literals, decimal or octal IP
  spellings, ports other than 443, userinfo, single-label names, and names that resolve to a private, loopback,
  link-local, metadata, NAT64 or tunnel address.
- **Traps**, counted per registrable domain (from a vendored, dated Public Suffix List): more than 4 host names of
  one site (the bare domain counts as one), more than 8 URLs of one shape (calendars, pagination), dates walked out of range, repeated path
  segments, deep or long URLs, too many query parameters.
- **Sites that waste requests** are stopped: more than 6 of the last 10 pages that yielded nothing being near-copies
  of each other (generated mazes; a page that yields is not counted), a random path that answers 200 (soft-404), a
  parked or for-sale page, or 30 pages in a row with no new record (a page has one when it carries an event or a job with a
  date or a link).

One page gives at most 50 records from its structured data. When it lists more, the first 50 are kept, and the run's
line and the explorer's log (`records_left_out`) say how many were left out.

A redirect to another site is never followed; its target is offered to the frontier like any other link. The caps
live in the shipped `policy.yaml` under `explorer:`; your `~/.ninshubur/policy.yaml` can tighten them, never loosen.

## 6f. The explorer: running it

```
ninshubur explore check                    # proves the parser sandbox is fenced (no home, no internet, no secrets)
ninshubur explore run --dry-run            # the next pages and probes; nothing is sent
ninshubur explore run                      # one cycle: probe, fetch, parse in the sandbox, follow links, ladder
ninshubur explore sites --stage trial      # sites on a rung, with their counts
ninshubur explore status                   # stopped or running, sandbox, bytes, tripwire, disk, ladder, hand-off
ninshubur explore stop --reason "odd"      # the kill switch; `explore resume` undoes it and says why it was set
ninshubur explore reopen --list            # sites stopped for taint or near_duplicates that the current rules might pass
ninshubur explore inbox --dry-run          # what main Ninshubur would take from the hand-off
deploy/linux/install-explorer.sh --print   # the hourly systemd timer; drop --print to install, --remove to undo
deploy/linux/install-explorer.sh --check   # `explore check` under the timer's own limits; installs nothing
```

**The parser runs in bubblewrap** (`bwrap`, install it from your distribution: `apt install bubblewrap`). Inside:
no network, no home folder, an empty environment, read-only system files, 1 GB of memory, 10 s of CPU and 20 s of
wall clock per page. Without `bwrap`, `explore run` fetches nothing: an unparsed page is never used. The sixth
run in a row without it writes the explorer's STOP file: install `bwrap`, then run `ninshubur explore resume`. The parser's output is
checked again outside (exact keys, types, sizes) and scanned for injection; a page with any taint offers no links
(a page with a `curl ... | sh` install line counts, so the explorer finds fewer sites through such pages), and one
with high taint hands nothing on. The page's text is never kept, so the detectors it tripped are what is recorded:
`explore run` prints them, each such page is a `page_taint` line in `explorer/logs/explorer.jsonl` (URL, severity,
the codes at that severity, lesser ones under `also`, and `detail`: what was found and where, as `hidden_unicode: U+200B x4
in text`, `active_html: javascript: in text` or `mixed_script: CYRILLIC+LATIN in text`, never the page's text), and a site
stopped for high taint carries the high-severity codes in its reason, as in `taint: high-severity content
(prompt_injection) on https://…`. What counts as high depends on where it is found (G60, G61 in
[guardrails.md](guardrails.md)): an instruction, active HTML or a C1 control character in the visible text or an
attribute text, which are scanned and never kept, is medium; in a title, description, record field or an order's
mapped value it is high. One zero-width space, byte order mark or word joiner is removed without a finding; four in a row
is high. `ninshubur explore reopen --list` shows the sites that an older, stricter rule stopped and the current rules might
pass (and writes nothing); `ninshubur explore reopen SITE` puts one back at its rung on your word, and the next page is
scanned under the current rules.

**Reading `explore check`.** Each row is a path, read inside the sandbox and by a plain child process (the control):
`absent` means it doesn't exist in there, `readable` that it does, and one `readable` row inside makes the verdict
`NOT fenced`. A Python installed under your home folder (uv's `~/.local/share/uv/python/…`, pyenv's `~/.pyenv/…`) is
bound read-only so the parser can run, which makes `~` exist inside with nothing in it but the folders down to that
interpreter. The check then prints an `interpreter: ~/…` line and the `~` row reads `interpreter only`: nothing else
of your home is visible, and that counts as fenced. One more entry anywhere on the way down reads `readable` again.

**The trial ladder.** A site moves candidate → probed (a random path was not answered like a real page) → trial (one page a day
until its first clean page, then 5) → admitted (20 a day) after 20 clean pages, or after 7 days with at least 3.
Admitted is still the lowest trust: only you promote a site to a real source. An admitted site goes back to trial when
its address moves network (another IPv4 /16 or IPv6 /32), its front page drifts more than 24 of 64 simhash bits from
the one it was admitted with, or it hasn't had a clean page in 30 days. (The drift rule applies only to a front
page that an order reads again, see *Look again* in 6k.) A second read of a page never counts toward admitting its site. High taint, a soft-404, an
integrity failure (certificate error, decompression bomb, invalid UTF-8) or a parser failure (timeout,
memory, crash, bad output) stops it. A link that turns out to be a PDF, an image or a feed stops nothing: its body is
never read, and it counts as a page that yielded nothing. So does a page over the size cap (`max_body_bytes`,
1,000,000): the page is refused (`body_too_large`) and its site goes on. (A certificate that fails while `robots.txt` is being read
shows as `robots_unreachable` instead: nothing is fetched from the site, and the probe and no-yield rules stop it.) A
site that doesn't answer the probe (it's down, its robots.txt says no, or it answers 429 or 503) is asked again once a
day and stopped after three tries (`probe_tries`), so it can't hold up the queue. If the last try got no answer (a
time-out, a `robots.txt` that did not answer, 429 or 503), the site is opened again by itself after 1 day, and if it is
stopped that way again, after 3 days, then 7; after that it stays stopped. A site whose `robots.txt` says no is not opened again. A page that answers 429 or 5xx stays
queued: it counts as one of that day's pages, goes behind its site's other links, is asked again on a later day (UTC), not before
the site's `Retry-After`, and is marked failed with that status after three tries.

**Offline.** A laptop's timer fires the moment it wakes, often before the network is back. When a request gets no
answer, `explore run` first asks whether this machine is online (a fixed host of an enabled source resolves and has a
route; nothing is sent). If not, the cycle ends there: nothing is counted against any site, the queue stays as it
was, the log gets an `offline` line and the exit code is 0. Before its cycle, `explore run` asks the same question once: when
the machine is offline at the start (a laptop's timer fires the missed run as it wakes, before Wi-Fi is back), it asks
again every 10 seconds for up to `--network-wait SECONDS` (default 120; 0: no wait) and starts the cycle as soon as the
network is there, with an `online` line and the seconds waited in the log. Nothing is sent while it waits. Still offline
after the wait, the cycle runs and ends as described above.

**A page that hits a bug.** An exception the cycle doesn't expect, at any step of one page (probe, fetch, parse,
record, ladder, follow, hand-off), ends that page only; the rest of the batch goes on. The page leaves the queue with
the outcome `cycle_error:<ExceptionType>`, so the next run doesn't take it first and break the same way, and nothing
about it counts against its site: the bug is the explorer's. Its line in `explore run` ends with `failed in <step>`,
and `explorer/logs/explorer.jsonl` gets one `cycle_error` line (URL, site, step, exception type). The exception's
message is never written or printed, since it can quote the page. Three such pages in one cycle halt it, and the
rest of the queue waits; three halted cycles in a row write the STOP file (only a cycle that reads a page with no error of
ours starts the count again; an offline, byte-budget or empty-queue cycle keeps it). `explore run` then ends with a line naming how many pages failed and the log to read, and
exits 1 (2 stays for the explorer's own stops: STOP file, no sandbox; a spent byte budget is waiting and exits 0). A page taken off this way isn't
read again, even after the fix: `explore offer` answers `already_known` for a URL the frontier already holds. The
exception is an error of this computer's own disk (full, read-only, or a locked database): then the page stays in the
queue for a later run, although the line in `explore run` says it was taken off.

**A page that answered 200 and held nothing usable is named**: `page_bot_check`, `page_login_wall`,
`page_consent_wall`, `page_not_found`, `page_closed`, `page_maintenance` or `page_empty` (no text without its scripts).
The code is the page's line in `explore run` (with a sentence saying what it means), its row in the frontier and a
`page_unusable` line in the log. Such a page hands off nothing, does not count as a clean read of its site and stops
nothing by itself; no link is followed off a bot check, a sign-in or a consent wall, and none is ever worked around. The
check uses no model: fixed English phrases (`explorer/phrases.py`) on the title, the first heading and short pages. A
page with a live record is not judged, except a single job: its page is `page_closed` when its closing date has passed,
or when it names no date still to come and a short page says outright that the post is closed (a sentence with "until",
"if", "once" or "after" before those words is not one). It misses other languages, lists with no results and pages that
loaded half.

**Only what is still live is handed off.** A job whose `validThrough` has passed, an event that has ended and an event
the page calls cancelled are counted (`records_lapsed` in `explorer/logs/explorer.jsonl`) and not handed off. In doubt
the record goes: a day counts as over 36 hours after it began in UTC, so it has ended everywhere; an event that names no
end is kept for 30 days after its start; a postponed event is kept; so is a date before 1971, a job that closes before it
was posted, or a date that does not read. An open job keeps its closing date (`valid_through`). This looks only at the
moment of reading: what main already holds is left as it is, and the explorer reads a page once. An order's records are
handed off as before.

**The hand-off is one-way.** Events and jobs from sites in trial or admitted go to
`explorer/out/YYYY-MM-DD.jsonl` (4 KB a line, 2 MB a file, 14 files kept). The main daemon reads them each tick,
checks every line again, scans it again and stores what passes as **held** Tier 3 items of the source `explorer`,
marked "found by explorer": a suggestion built on one is marked held too and never leaves this machine. Each batch
it takes is one `explorer_inbox` line in `logs/policy.jsonl` (stored, updated, copies, refused and why). Main remembers how
far it read each file, and the file's first line: if the explorer's folder is cleared and today's file is written
again, main sees a new file under the old name (shorter, starting with another line, or no line end where it stopped),
reads it from the start and logs one `explorer_inbox_reset` line (the file, the old offset and why). A record it already
had is updated, not stored twice. An event line may carry one more field, `published`: the date the page itself says it
was published (the event's JSON-LD `datePublished`; or, when the page declares exactly one event, the `datePublished` of
the page's own JSON-LD page or article object or microdata item, or `<meta property="article:published_time">`, if the page
gives only one such date). It is never the event's start or end date, `dateModified` or the fetch time. The explorer writes
it only when it parses as a date and is not more than a day after the fetch; main checks that again and stores it as the
item's publication time, which `ninshubur score` counts under "publication to stored". With no such date the line has no
`published` key, as every line had before. Neither side opens the other's database. `explorer: {read_inbox: false}` in
`config.yaml` stops reading.

**Two switches stop it.** `explore stop` writes `explorer/STOP`: the gate of `explore run`, `step` and `reach` checks it before every
request, so a running cycle halts at its next one, and the systemd unit won't start while it exists. `ninshubur stop` halts
all of them too. The second layer is
`systemctl --user stop ninshubur-explorer.timer ninshubur-explorer.service`.

**The tripwire.** A request that would reach a private or reserved address (a site resolving to one, a redirect
pointing at one or at a port other than 443) stops that site and counts; three in 24 hours write the STOP file
(`by: tripwire`). Links a page only mentions (`http://localhost:8000` in a tutorial) are refused and logged but
don't count, and neither does a redirect to an app link or an FTP server, nor a name that doesn't resolve (DNS down
or Wi-Fi not back after a wake: the cycle asks whether the machine is online, as for any request that gets no
answer). `ninshubur status` says so while the explorer is stopped. `explore resume` starts the count again from
zero, and so does deleting the STOP file by hand after a tripwire stop. `explore run` also refuses when the
explorer folder is over 500 MB (`disk_quota_bytes`), and writes the STOP file: free some space, then run
`ninshubur explore resume`.

While the tripwire holds the explorer stopped, `explore status` lists the attempts that tripped it, read back from
the explorer's log, oldest first, one line each: when, the site, how (`connect` or `redirect`) and the URL cut short,
without its query, fragment or password (`?…` marks a query that was there):

```
tripwire: 0 of 3 attempts to reach denied addresses since 2026-11-26 21:10
tripped:  these 3 attempts stopped it, oldest first:
          2026-11-26 21:05  inside-a.example  by connect   inside-a.example/login?…
          2026-11-26 21:06  site.example      by redirect  site.example/go
          2026-11-26 21:07  inside-b.example  by connect   inside-b.example/deep/
```

If the log has grown by more than 8 MB since the stop, it says the attempts are not in the log's last 8 MB instead
of guessing; if the log can't be read, it says why. Nothing new is written to find them.

**The service** (`install-explorer.sh`) runs one cycle an hour, writes only `~/.ninshubur/explorer/`, has no
capabilities and is capped at 1.5 GB, half a CPU and 64 tasks. It allows the namespaces, netlink and mount calls
`bwrap` needs, and nothing else beyond the main unit's set. Before it installs, the script runs `explore check`
inside a transient unit with those same limits, and installs nothing if the sandbox isn't fenced there.

## 6g. Recipes: pages without structured data

An **order** is one file that tells the explorer what to collect, where to look and how much to spend: `ninshubur order --help`
lists its commands, and section 1 of [docs/design/orders/SPEC.md](design/orders/SPEC.md) shows the file.

An order reads the fields it maps from a page's JSON-LD or microdata, and the rest where the page shows a field's name as a label
([section 6h](#6h-fields-for-an-order-from-one-page)). A page that neither can read can be read with a **recipe**: a
small data file that says where each of the order's fields sits on one site's pages of one URL shape
([docs/design/recipes/SPEC.md](design/recipes/SPEC.md) has the format and its limits). The bench's two recipes are in
`tests/samples/bench/recipes/`. A recipe holds no page text and names no URL; it runs only inside the parser sandbox, and only
when the page's structured data found nothing (rows G68 to G74 of [guardrails.md](guardrails.md)).

A list page often says a thing once for all its rows, in the heading over the list or in the page's title. A field with
`from: above` reads it for each row, from the page being read: `kind: {from: above, path: [{tag: h2}]}` takes the nearest `h2`
before the row. It stays empty when that `h2` is empty or marked hidden, or sits in a `section`, `article`, `aside` or `nav` that
ended before the row. With no such box around each list, a list that lost its `h2` can get the one of the list before it, and
nothing in the results marks it: compare the rows `recipe check` prints with the page.

Check a recipe on a page you saved, then store it:

```
ninshubur recipe check harlow-open-calls.yaml --page saved.html --url https://fund.harlow.example/
ninshubur recipe import harlow-open-calls.yaml --page saved.html --url https://fund.harlow.example/        # shows the write
ninshubur recipe import harlow-open-calls.yaml --page saved.html --url https://fund.harlow.example/ --yes  # writes it
ninshubur order edit grant-calls how.recipes=on --yes                                                 # the order's switch
```

`check` reads each saved page through the sandbox and prints every record and field it gives, writes nothing and exits 2 when
the recipe is refused:

```
check: harlow-open-calls v1 on 1 page; agreement 1/1
page 1: 2 records, every mapped field
  record 1
    name: Community Orchard Grant
    funder: Harlow Fund
    amount: 5000
    deadline: 2027-05-20
    url: https://fund.harlow.example/
```

`import` refuses a recipe whose order does not exist or does not declare its fields, which leaves out a field the order requires,
whose values are not pieces of the pages or do not pass the order's line check, or which does not fit the sandbox's
4,096-byte request line with the order's `how` block (it prints both sizes). It needs at least one saved page (`--page` with its
`--url`), and keeps only each page's SHA-256 and on how many pages the recipe gave a record with every field it maps. One to five
pages, each a regular file no larger than the explorer's `max_body_bytes` (1,000,000 bytes unless your policy lowers it); the
address is the one the page was saved from, and nothing is fetched.

`recipe list` and `recipe show ID` read. `recipe retire ID --yes` removes one, and `recipe undo --yes` puts back what the
latest import or retire replaced (`recipe undo N --yes` for change N). Each write that replaces a recipe keeps a backup in `backups/recipes/`, and each write leaves
one line in `logs/recipes.jsonl`. Without `--yes`, each says what it would write. Every verb takes `--json`.

**In the cycle.** With `how.recipes: on` and person fields off, a queued URL of the order is read with the recipe of its site
and URL shape, if one is stored. A page the recipe matched nothing on ends as `recipe_no_match` and gives no record. Each page
read with a recipe leaves one `recipe_read` line of counts in the explorer's log. If a later edit of the order makes the two too
large for the request line, the page is read without the recipe and `recipe_too_large` is logged. With the switch off, a page
is read exactly as without recipes. The switch changes with `ninshubur order edit ID how.recipes=on` (or `=off`), or in the order's file: the
Orders tab does not show it, so it refuses to save or apply a form that would change it, either way, and keeps the file's value
when you edit other keys there.

## 6h. Fields for an order, from one page

An order's "read from" is the name a site gives a value in its structured data, such as `offers.price`. You don't need to know those
names: on the Orders page, give a title, a question and a site, put the address of one page that shows a thing you want under **Try on a
page**, and press the button. **What this page gives** lists each path with up to three of its values, on how many of the page's records it
is, and the type that reads every value seen. **Add** makes a field of it (or fills the field of that name that has no path yet) and puts
the type of data into How. Change the field's name, type or "required" in What.

`ninshubur order try ID URL` prints the same list. A host can be tried once every 10 minutes, so pick all the fields you need from one
try. A type is offered only when it reads all the values kept from that page (at most five different ones); another page may write them
differently, so try a second page of another site before you apply the order. What the page types as a person or a contact point is not in the list, nor are the parts of a name and contact details;
other names, such as a seller's, are.

Some things a page leaves out are read from where the page itself says them. A value that only points to a thing told elsewhere on the
page (`"funder": {"@id": "#trust"}`) is followed, so "read from" `funder.name` works (a pointer to a person is not followed); the list shows such a path as `funder.@id`, so write
the name yourself. A record with no `url` of its own gets the page it names as `mainEntityOfPage`, or the page's own address when the
page's one heading is the record's name. When different records name one page as their own, none of them gets it. An image given as an object is its file's address. A thing listed inside another as a part of it (an episode in its series' list) has that other one for a path such as `partOfSeries.name` or `isPartOf.name`, when it names none itself; the list doesn't show such a path, so write the name yourself. An offer whose price is only in its `priceSpecification` has that price as `offers.price`, when there is one such price and it has no special type. `-`, `N/A`, `null` and `undefined` count as no value.

**Values the page only shows.** Many pages keep a value in the text alone: `Condition | Good` in a table, `Deadline: 1 March 2027` in a
list. An order reads such a value when the label has the words of the field's name, so name a field as the pages do. It needs no "read
from", and what the structured data gives always comes first. The label may leave out a vague word: `Deadline` fits
`application_deadline`, but `Cost` does not fit `delivery_cost`. Either word of `fee_or_stipend` fits it. A few words count as one: `place`, `location`, `where`, `town`, `city` and
`venue`; `price` and `cost`; `licence` and `license`; `deadline`, `apply by`, `closes` and `closing date`; `length` and `duration`.
Tables and blocks are also read when the order takes the name from `title`, `headline`, `legalName` or `itemOffered.name`. A row whose name may be
a person's is then left out, unless its column is called `Title` or `Item` or has a label you named. A name is kept when it starts with a
capital, has a second word in small letters and no capital further on but a place's word or a short code (`Senior welder`, `Village Hall`), when
it has a job's code such as `(m/w/d)`, or when its second word is `im` or `für` (`Konzert im Park`). So one-word titles (`Welder`), most other
titles with a comma or a dash and most titles in Title Case or German are missing. A heading that begins as one about a person does
(`Remembering`, `widow`, `Frau`) never makes a row, in any column. `Anna the potter`, `Anna für alle` or a name with a job's code can get through.
When two columns fit a number field (`Site` and `Sites` for `sites`), the one whose cells are all numbers is read; when that leaves a doubt, the
field stays empty.

When a site uses another word, name its label in the order file:

```yaml
how:
  structured:
    types: [Product]
    map: {name: name, url: url}
    labels: {fee_or_stipend: [Money], cats: ["OK with cats?"], name: [Family]}
```

A named label is matched whole, whatever its small and capital letters, marks and plural `s`: `Money` doesn't fit `Money back`. It counts like
the field's own name, so two different values still give an empty cell. For the field that holds the thing's name it means the table column with
the names. A field takes up to 5 labels of at most 40 characters. The order is refused, with the reason, when a label is for a person or a way to
reach one (`Seller`, `Phone`, `Contact`, `First name`, `Led by`) or for a birth (`Born`), when two fields' labels mean the same to the page
reader (`Places` and `Town`), when one label is named for two fields and it isn't said which gets what (below), when
the whole block is too large for the page reader, or with `how.recipes: on`. `In`, `On`, `To` and `By`
can't be named, as mostly a person's name stands there. The order's page keeps the
labels but has no box for them: change them in the file or with `ninshubur order edit ID 'how.structured.labels.cats=["OK with cats?"]'`.

**One label for two fields.** Some pages write two things in one place: `Starts: North Hall, 09:40`, or `Alder - Brook` in a column `Path`. Name
the label for both fields, and under `parts` which text takes what:

```yaml
    labels: {doors: [Starts], hall: [Starts], from: [Path], to: [Path], fee: [Entry], room: [Entry]}
    parts: {doors: time, from: before, to: after}
```

- `time`: this field gets the one time of day (`09:40`), the other the rest (`North Hall`).
- `before` and `after`: the texts on the two sides of the one dash with spaces around it, or of an arrow. `Alder-Brook` has none and is not cut.
- An `int`, `float` or `money` field beside a text needs no word in `parts`: `£5, Great Barn` gives the fee and the room. The amount or number must be
  a piece of its own, behind a comma, a spaced dash or in brackets.
- A state beside it (`£450, Sold`) goes only to an `enum` field, when it is one of its values, or to a text field named for a state, such as `status`
  or `availability`. An order whose `leave_out` waits for such a word in another field that shares its label is refused, as no row would go.

When a value can't be cut in one sure way, both fields stay empty: two times, two dashes, over 120 characters, `until 22:00`, `Last entry 16:00`, or no time at all. So
do they when a side of the dash is a day, a state or a level (`Sold - Alder`) or could be a person's name. When the rest tells another kind of thing
or has words no place has (`Friday, 09:40, North Hall`), only the time is kept. A label that mostly has a person behind it (`Led by`, `With`, `Coach`)
can't be shared. `ninshubur order preview` says who gets what (`Starts: doors
takes the time, hall the rest`). To change it, give the labels and the parts in one `ninshubur order edit ID 'how.structured.labels={...}'
'how.structured.parts={...}'`. The field for the thing's name can't share a label. Without `parts`, `Alder - Brook` under `Path` leaves a field called `from`, `to`, `origin` or `destination` empty,
as it is two places; under `From` the page says that it is one.

- On a page about one thing, the labels fill what its structured data leaves out. They are read from the page's main heading down to the
  first heading that isn't one for facts (`Details`, `Specifications`, `About ...`) or the first link to another page. What comes after may be
  about delivery, reviews or another thing, so it is left out, and a cell can stay empty although the page shows its value.
- `Label: value` lines that stand straight in the page, with a line break between them, are read like those in a paragraph, all or nothing: only when
  every such line of that part of the page is a label and its value. One other line (a note, a separator, a heading, a label that points elsewhere
  such as `See also`, `Next lot` or `Related`) and none of them is read. A line that tells of a person keeps a block from giving a row wherever it
  stands, and on a page about one thing no line after it is read. Two labels on one line give nothing. What stands in a paragraph or a box of its
  own is read as before, also when it is about another thing.
- A table of plain cells, without heading cells, is read as labels and values when every row has two cells and either a colon stands behind
  every label or at least two of the labels are fields of the order. It is left out when it may be a list: a label twice, a link in a label, mostly
  prices, or headings in the first row. So is one with a phone number, an email address or a label for a person's life (`Born`, `Occupation`).
- A page without structured data gives a record for each row of a table with a row of headings, or for each block with a heading of its
  own. It needs a name (a column called `Name`, `Item` or `Title` or named in `labels`, or the block's heading) and at least half of the order's other fields.
  A row whose name has no link of its own gets the page's address, so the same thing on two list pages is two rows.
- A page about one single thing without structured data gives a record too, for an order that requires at least one field besides the name and
  the address (`required: true`). The page must have one main heading, show every required field and at least two fields under their
  labels, and have no list for the order. It gives nothing when the heading may be a person's name, a sentence or a part of a site, or when
  the page has a label for a person, an author's line, two long paragraphs or two values for one field. Many good pages are left out by this:
  `Tenor bell` is read, but `Tenor Bell`, `Angelus` and `Tenor bell from Lipa` are not. A person's name with a small letter in the second word
  (`Anna kowalski`) can't be told from a thing and gets through.
- A page with structured data for several things fills what they leave empty from the table row or the block with the same name (but for spaces
  and capitals: `Oak desk - large` is not `Oak desk`), when that name
  is there once on both sides and the addresses don't differ. It adds no records, names or addresses.
- On a page about one thing, a price from the structured data is left empty in two cases where the page speaks against it. Nothing is put in its
  place, and in every other case the value stays, also when it is wrong. Dates and other values are not compared. The two cases are looked for
  in the lines between the page's name (its `h1`) and the next heading, without menus and side boxes; a price in a list, a table or a link
  raises no doubt.
  - **An old price.** The first price under the name is the data's amount struck through (`<s>`, `<del>`, `<strike>`), with one lower price in the
    same line and the same currency sign and no words but a few such as `was`, `now` or `statt`, and the page's visible text outside its footer does
    not show the amount unstruck. A new price in the next line, and a line with other words (`Pay in 3`, `sold out`), raise no doubt. The lines
    around it are not read: a condition there (`Members`, `Offer ended`) does not save the value. A field read from `highPrice` or `maxPrice`
    keeps it, as a list price is meant to be the old one.
  - **A price of 0.** The line `Price on request` (or `POA`, `Preis auf Anfrage` and the like in some other languages) stands under the name,
    and the visible text outside the footer has no 0 and no word for free from a fixed list in some languages, but for `Free delivery`,
    `Free pick-up`, `Free parking` and the like. A 0 on a page that says nothing of its price stays, and so does one beside an empty cart's
    `£0.00` or a `Free` said of something else.
  - A page of over 50,000 elements, 200,000 characters of text or 500 lines under its name is not judged.
- Such a cell is empty as the page gives it. When a list on the same site still has the old price or the 0, the table fills the cell from the
  list. When the order requires the field, a row whose value was left out is refused whole.
- For these two the name of a structured record is what the order reads from `name`, or else from `headline`, `title` or `legalName`.
- Left out: a label with two different values on the page, a name that is struck through, hidden text, menus, side boxes and footers,
  and a table under a heading such as `Cookies` or `Our team`.
- Details of a person are left out by known words and patterns, mostly English, so some can get through: labels such as `Seller`, `Owner`,
  `Author`, `Designer` or `Contact`; a value that looks like an email address, a phone number or a street with its number (a place such as `Pier Road 7`,
  `Dublin 4` or `Route 66 Museum` stays empty too); a name after a word such as `ask`, `call` or `sold by`; and a whole row or block that shows an email address or a phone number. Where the structured data has a person for a
  field, the field stays empty; and a field for a person, such as `recruiter`, `coach` or `author`, takes only the name of something the data calls an
  organisation or a business. A list with a known label for a birth gives no rows.
- A table or a set of blocks whose names look like people's gives no rows, whatever stands beside them. That is so when more than half of the names
  look like a person's, or exactly half do and one of them has a common given name. Vacant posts and lines between rows don't count.
  - A name looks like a person's when it has two to four words with a capital each, initials too (`Bo Kern`, `Hill, Jane`, `E. Kemp`), or a known
    given name and a surname, also in small letters or longer. A surname that is also a place's word is told apart by the given name (`Kerry Hill`),
    so that name counts while `Alder Hill` alone would not stop a list. Known titles and degrees, titles cut short with a full stop
    (`Dr. med. dent.`, `dott.`), years, numbers and a role or a trade beside the name (`Tom Reed, plumber`) change nothing.
  - Lists of things written the same way (`Tenor Bell`, `Bench Plane`, `Ben Nevis`) are lost too, also with prices. A name whose last word is for a
    place or an event and hardly ever a surname (`George Square`, `Winter Regatta`), a street's name that starts with its word (`Via Roma`),
    and a job or a product without a known given name before it (`Marketing Manager`), is a thing's.
  - **Many ordinary lists are still lost.** In a check with lists invented for it, only 6 of 20 lists of things gave rows under `Name` or `Entry`, and
    3 of 10 lists in other scripts or written oddly; under `Title` it was 17 of 20 and 7 of 10. Under `Name` or `Entry`, most lists of two
    capitalised words with no word for a kind of thing (`Copper Kettle; Linen Apron; Stone Mortar`) give no rows. Under `Title` and the heads like it, some things
    named in another script, such as Greek, are now lost too.
  - A name in a script other than Latin and Cyrillic counts as a person's, so such a list gives no rows, unless its names have a word for a place,
    a firm or a job from a short list (Greek, Arabic, Hebrew, Hindi, Chinese, Japanese, Korean).
  - Names with a number or a small-letter word of their own don't count as people's, nor do those with a word such as `Ltd`, `Plumbing`, `Fund` or
    `Campsite`, with the word their column is headed with (`Solo Box` under `Box`), or with a job's code (`Senior Welder (m/f/d)`).
  - In a column headed `Title` or `Item`, or with a word for a boat, pub, hotel, film, course or route (`Boat`, `Boat name`, `Gasthof`, `Маршрут`; a
    short closed list in twelve languages), only names that are surely a person's count: with a known given name, or in another script with a common
    family name first (Chinese, Japanese, Korean) or as two or three words.
  - What a [recipe](#6g-recipes-pages-without-structured-data) reads passes the same test on the field for the name, also when it is one record.
    A recipe that reads a whole page as one record (`record: []`) is stopped only by a name that is surely a person's.
  - The list still fills empty fields of records the page's structured data has. Other lists on the same page are still read.
  - What still gets through, with the people's own names: a list where people are fewer than half, or exactly half and none has a common given
    name; sole traders with a trade's word (`Tom Reed Plumbing`), as the words come from a fixed list; first names alone (`Anna`), also surnames
    alone beside a column such as `Příjmení` or `Förnamn`, as the list of such heads is short; names with a place's word in the middle
    (`Zorka Hill Kern`); names without a known given name that end in a word for a job or a thing (`Zorka Driver`); in a script such as Chinese, names that end in a word for a
    place, and under the heads above names with a rarer family name or written only in kana; and records of a page's structured data typed `Product`, `LocalBusiness` or `ListItem` and named like people. When the
    given names are not on the short list of common ones, also a list where every name begins or ends with a place's word (`Lane Smith`,
    `Zorka Hill`), names in small letters, of more than four words, or under the heads above, and a recipe's page about one person.
- Known limit: a box about another thing, in plain text without a heading, a link or a telling line such as `You may also like`, reads like a
  part of the page, so its values can be taken.
- An empty field called `town`, `city`, `place` or `location` without a "read from" takes the town of the thing's own `location` or
  `jobLocation` in the structured data; never the street, and nothing when it has two towns or a place without one. It also stays empty when the data shows a
  person or a household as employer, seller, organiser, performer, author or host, when the place's name looks like a person's or has a known word
  for a home ("At Ana Novak's home"), and when the town looks like a first and last name or ends in a known street word. So towns of two
  capitalised words, such as Los Angeles, stay empty here, unless one of the words is usual in place names (New York).
  Known limit: a home told in another way still gives its town, such as a place called "Casa Novak" or a person named only as `contactPoint`, and
  so does a first name alone, or `Jan de Vries`, where the town should stand.
- A field called `town`, `city`, `place` or `location` that is still empty takes the town from the page's own business data (the
  `addressLocality` of a shop, a shelter, a hostel or another business with a door, in JSON-LD); never its street. It does so only when the
  page leaves no doubt: one business, one town, nobody else who offers the thing, and no label on the page that says where the thing is. A
  page that says it only in a sentence ("she is in our Leeds yard") still gets the business's town, which can be wrong. A town in a footer is
  not read, because there a town and a person's name look the same.
- An `int` or `float` field reads the one number in a text with a unit or a remark: `6 berths`, `640 cm (outside)`, `12,5 kg`. Say the unit
  in the field's name (`length_cm`, `weight_kg`, `age_months`, `miles`) or in a label you name (`Beam (cm)`): `6.4 m` then gives 640, and
  `85 kg` gives nothing. Without it a length, a weight or an area is kept as the page writes it, so one page's metres and another's
  centimetres would stand in one column; a time such as `2 weeks` stays empty. An `int` field takes a converted number only when it is whole.
- Two numbers fill a field only when its name or label says which one it wants: `2–6 guests` gives `min_guests` 2 and `max_guests` 6;
  `640 cm (21 ft)` gives `length_cm` 640 and `length_ft` 21, when both are the same size; `1 h 30 min` gives `duration_min` 90.
- Any other two numbers, `about 6`, `up to 6`, `6 or more`, `12 per day`, `6?` stay empty: they say more, or can be read in two ways. A comma before
  three digits marks thousands in an `int` field (`1,649 km` is 1649), but not on a page that writes its decimals with a comma or declares a
  language that does (`de`, `fr`, `pl`), nor in an order too large to tell the page reader which fields are numbers (many long labels) or with
  `recipes: on`; in a `float` field that text stays empty. A number the page shows with its unit is settled by
  another number there with a unit (`3.418 m` is 3418 beside `12,5 km`), if none says the opposite. A price or the language alone does not
  settle it, and a weight, an area or a volume is never settled: `1.250 kg` may be a shop's way to write 1¼ kg. A phone number, an order number or a year beside words fills no
  size, and a field with a name for a price reads no remarks. After the number only
  a unit, the noun of the field's name in the singular or the plural, your labels for it and a few harmless words may stand (`in total`,
  `outside`). The noun is the last word (`guest_rooms`) or the one before `in`, `of` and the like (`students_in_class`). Any other word leaves
  the field empty, as it may be another thing's number: `6 berths` for `cabins`, `12 guests` for `guest_rooms`, `30 min break`. So harmless remarks are lost too, such as
  `6 berths, freshly painted`. Two remarks are known: `net` after a weight, when the field's name does not ask for another one (`gross` needs
  that word in the name), and a bracket that only says where one of the rooms is (`4 bedrooms (one on the ground floor)`).
  If a site counts in other words (`6 Plätze` for `berths`), name them as a label.
  Short words for a unit are read as the unit: `9 wks`, `6 mths`, `3 hrs`, `45 mins`, `3 tim`. The unit has to be in the field's name (`duration_weeks`)
  or in a label that asks nothing else (`Weeks`, `Length in weeks`), so `9 wks` for `duration` alone stays empty. Such a label is only asked when the
  cell can't be read without it, and two that name different units (`Nights`, `Days`) are not asked. `5 k` and `10 k` are kilometres
  only where the field's name or its label says a distance (`distance`, or `length` with the label `Distance`); every other `k`, such as `45 k`, may be thousands and stays empty.
  General words for people and places count too where the name or a label asks for nothing else: `12 people` for `participants`, `12 places` for
  `max_participants`, `12 riders` or `12 people` for `group_size`, `40 seats` for `capacity`. `12 people` stays empty for `cabins`, `guest_rooms` and
  `female_riders`. A label such as `Capacity` does not make a field that counts things (`tables`, `rooms`) one of people; this is known only for
  English plurals and others that end in "s".
- A `bool` field reads `true` and `false`, and a yes or a no in twelve languages at the start of the text: `Yes`, `Nein`, `Oui, derrière la
  maison`, `Yes, 20 spaces`, `Yes, until 09:00`, `No, staff only`. A word that goes on is no answer (`No charge`, `No smoking`), and an
  answer with a condition stays empty (`Yes, but only on weekdays`, `Ja, auf Anfrage`); to keep those words, map a second field of type
  `str` to the same place.
- For a field about a warranty or guarantee a length is a yes (`3 months`, `12 months`, `6 months parts & labour`), and `No - sold as
  seen` or its fixed equivalent is a no. `0 months`, `expired`, `Remaining of 3 years`, a range or `up to 12 months` are not read as a
  length. Both count only while every other word of the field's name and labels is a plain one (`has`, `manufacturer's`, `parts`): with any
  other word (`lifetime_warranty`, `out_of_warranty`, `bike_warranty`) the field stays empty.
- `✓` and `✔` alone in a cell are a yes, and `✗` and `✘` a no; a yes or a no that says the same may follow (`✓ Yes`). The sign is left out when the
  code around it says something else: a name for screen readers, a title or a picture's text that does not say the same (`Included` does, `On request`
  does not), a class named `off`, `disabled` or `unchecked`, or a button or a link. A tick made grey by a style sheet, and a legend that turns the signs round, are not seen. `×`, `•`, a dash and a
  single letter (`Y`, `N`, `x`) are not read, as they may mean something else. If a site uses letters, name them: `parking: {type: bool, means_yes: ["Y"], means_no: ["N"]}`.
- `Yes, £1 a charge` is a yes: a yes, one price and one thing it is for. It stays empty where the name or a label asks for something free,
  included, in the price or without extra cost.
- A `bool` field also reads a few words of meaning, in the same languages, when they fit what its name or label asks. `permit_required`:
  `Required`, `Mandatory`, or `Not required`, `Optional`. `dogs_allowed`: `Allowed`, `Not permitted`, `Forbidden`. `breakfast_included`:
  `Included`, `Not included`, `Extra`. A plain thing such as `parking`, where neither the name nor a label asks a question, reads only `Available`,
  `Not available` and `None` (`None` only when its labels add no word to its name; `Not available` also under a label that shares a word with the
  name). `Included` or `Allowed`
  beside it can be about a price or a ban, so name them for the field if you want them: `projector: {type: bool, means_yes: [Included], means_no: [Not included]}`.
  The word stands alone, or after the field's own words (`Booking
  required`); a remark behind it leaves the field empty, except a few such as `(all year)` or `(20 spaces)`. A field whose name or
  label has a word for a ban, an absence, "not" or "free of" (`fee_free`, `no_dogs`, `Rauchverbot`, `Zakaz palenia`) gets none of these
  words, and a field about a price, a fee or a deposit, or about restrictions, reads only `None`. Those words are closed lists in the twelve
  languages; one they do not have can get through.
  On a field whose name is no price, `None` and `Not available` do not count under a label that adds to the name without sharing a
  word with it (`Parkgebühr: Keine` for `parking`), so a label in the page's language leaves them empty too.
- Where a topic has words of its own, name them for the field, whole words or short phrases, up to 20 for each answer:

  ```yaml
  fields:
    parking: {type: bool, means_yes: [Garage, Own car park], means_no: [Street only]}
  ```

  Capitals don't matter. A cell counts when it is the phrase, or starts with it before a comma, a bracket or a dash and one of the
  same few remarks. An order is refused when one phrase is in both lists. From the command line:
  `ninshubur order edit ID 'fields.parking.means_no=Street only, No car park'` (an empty value takes the words away).
  The order's page has no box for them and keeps them as they are.
- A `date` field also reads a feast that moves with Easter when its year is named: `Good Friday 2027`, `Easter Monday 2027`, `Whit
  Monday 2027`, and a few names of these in other languages of western churches. The western date of Easter is used, so a page of an
  Orthodox church that writes them in English gets the wrong day. Without a year the field stays empty.
- A `date` field reads `15 January 2027` and `January 15, 2027`. It reads `05/01/2027` or `05.01.2027` only when
  something settles which number is the day: another date in the list or elsewhere on the page (`14/01/2027`), a weekday that fits one
  reading only, or the page's declared language, where all its writers put the day first (`de`, `fr`, `en-GB`; not `en` or `en-US`, which
  many a template says). `14.05.27` also needs the year in full somewhere on the page. A date only the page's markup writes this way is
  not settled by the page. With a time or a weekday around it the day is read too, in the twelve languages:
  `Fri 15 January 2027, 7 pm`, `15 de enero de 2027`. The field stays empty when any other
  word stands after the day (`postponed`, `results announced`), also a place (`15. Januar 2027, Kassel`), as a cancelled day is
  written the same way (`Entfällt`), when there is a second date, or when the weekday is another day's and a time follows the day. Without a time a wrong weekday
  is not noticed: `Mon 15 January 2027`, a Friday, is read as 15 January.
- `Fri 12 March` under a page heading `Concerts 2027` is read as 12 March 2027, when the page has one main heading (`h1`) with one year in
  it. The text must have a weekday, and it must be the day's in that year. Without a weekday the date stays empty, as scholarships for
  2027 often open in 2026; `Season 2027` and `2026/27` give no year.
- `5–9 March 2027` fills a `date` field only when its name says which day it wants: `start`, `start_date`, `opens` or `first_day` take the
  5th, `end`, `end_date`, `closes` or `last_day` the 9th. If the name says neither, a label you name can
  (`Starts`). `from 5 March 2027` fills only the first kind, `until 9 March 2027` the second
  and a `deadline`.
- A page may say `Rolling`, `Open all year` or `15 January` without a year where the order asks for a `date`. The date stays empty, because it is none. To keep
  the page's words too, add a `str` field with the same name and `_text` after it, without `read from` and without a label: `deadline_text`
  for `deadline`. It is filled only when the date is empty, and only with a text made of words about time, up to 60 characters; most of the
  words it knows are English. `Rolling, ask Jane Roe` leaves both cells empty. Dates sort, export and compare as before.

Try on a page does not list these labels yet. Orders with `how.recipes: on` read none of them.

A list may name a thing with its state (`Oak bench - reserved`), its own page without (`Oak bench`), and two lists may write one name with
other capitals. The table shows one row for them: the values of the thing's own page, else of the list read last, with its empty fields filled from
the others. This needs one field read from `url`, and all of the following: one site; the same address, where `www.`, a slash at the end and
`index.html` do not count; the same name, which may differ only in case, spacing, a closing stop, the shape of quotes and dashes and a word for
whether the thing can be had (sold, reserved, fully booked and the like, set apart by a dash, a colon, a comma or brackets). Any other
difference keeps both rows, and so does a page that shows both, another name at that address, another day in the field read from `startDate`, or
another value in a field the order requires. A route after `#` (`#/shows/1`) is part of an address.

A `sid` is the thing's number on one site and the visit's on another. A number of up to six digits is part of an address. One of
seven to ten digits is part of it when a page shows it is the thing's: two links there have different ones. Otherwise it is left out
and the thing's name, with the day of the field read from `startDate` if there is one, tells records apart, so a job read five times
under five such numbers is one record and a weekly event is a row for each day. Longer ones, and ones with letters, are always left out.
Five cases are then wrong. A visit's number of up to six digits adds a row at each read. Two things of one name and no different day,
each the only long number on its page, become one record. A thing under such a number whose day moves adds a row. A thing read in such
a crowd and also alone is one row, but counts twice toward *Stop at records*. A site that gives every link on a page its own visit
number adds rows at each read. Requiring a field that differs, such as the town, prevents the second.

If two branches can share a name and a careers or locations page, require the field that tells them apart, such as the town. Without that,
`/careers` for one and `/careers/` for the other are one row.

A play or a class is often on one page several times, with one name, one link and another day each. Each day is a row of its own when the order
reads a field from `startDate`, and each counts for `stop: {records: ...}`. Two that differ only in a field the order does not require, such as the price, are one
row with the values of the last. This looks at one page at a time: two pages that give one name and the same link, each with another day, make
one record with the day read last.

## 6i. Empty cells in an order's rows

Above the rows on the order's page, and under the table of `ninshubur order results ID`, each field that is not full has one line: how
many rows have a value, and why the others have none.

| It says | It means | What helps |
|---|---|---|
| left out of 3 records: not a plain float | the page gives a value in a form the field does not take, so it is left out and never guessed | the change named beside it, such as making the field a `str` |
| nothing at `offers.price` on the page | the page's structured data has no such value for that record; a reader may still see one in the text | another path, or nothing: some pages just don't say |
| no page read so far has a value at `size.width` | the path is probably wrong for this site | Try on one of its pages |
| 1 record is not in the table: no usable url, which the order requires | a required field was missing, so the record was refused | make the field optional if you can do without it |

The counts are from the last read of each page, so after a change to the order they are right once its pages have been read again.

**A site that gives no rows** has its reason in `ninshubur order show ID`, which only reads. Each site has one line and, where you can do
something about it, a next step. For an invented order:

```text
shop.example: 14 pages read, 0 rows, 12 pages with no record; 12 records had no usable price, which the order requires
  Next: see what the order reads there: `ninshubur order try kilns https://shop.example/p/0`, or do without the value on pages read from then on: `ninshubur order edit kilns fields.price.required=false --yes`
kiln.example: 2 pages read so far, too early to say
```

A site without rows is judged from its fifth page on. "Pages with no record" are pages that gave nothing at all; records refused on a page
that gave others are counted as records. The line also tells you when a site was never queued, waits for its first page, is busy, answered
with an error or was stopped by the explorer, and when its records were handed over but are not in the table, are held back by a detector or
are left out by the order's own words. The explorer keeps a page for the order that queued it first: a site whose start page another order
has says so, and gives this order nothing. Where no command would help, no next step is named. The reasons for refused records come from the last 8 MB of the explorer's log, and `show` says when the log is
longer than that. `--json` has the same facts, with every reason and not only the commonest.

## 6j. Asking whether an order's rows are right

Only the person who asked, with the page open, can say whether a row is what they wanted and whether its values are right.

```
ninshubur order sheet used-looms --out looms-check.csv     # 20 rows, each site giving its share; the same --seed draws the same rows
ninshubur order score used-looms looms-check.csv           # what their answers say
```

The sheet opens in any spreadsheet. Each row has the page it was read on under "look here" (and the page of a field that came from another
one), the order's fields, and three empty columns: is it what you asked for (yes or no), the names of the columns that are wrong or that
are empty though the page gives the value, and a note. `order sheet` prints a note to send with it. The answers come back as, for example:

```
20 of 20 rows answered; the order has 143 rows now
  what was asked for        18 of 20  90% [70–97]
  nothing wrong or missing  15 of 18  83% [61–94], of the rows that fit
in brackets: where the share would most likely lie (95% confidence) if you had checked every row the sheet was drawn from
columns with errors, in the rows that fit
  price  wrong in 1 of 14; empty in 2 of 4 though the page gives it
```

Twenty rows give a wide interval; `--rows 50` narrows it. A page may have changed since its row was read (`found_at` in the order's
table says when the row was first stored, not when the page was last read), so a "wrong" value can be an old one. When rows of the sheet are no longer in the table as they were drawn, `order score`
says how many. The shares are about the rows the sheet was drawn from, not about rows the order found later. Copies of one sheet that
several people filled can be joined in one file, with or without the second header, when their columns are the same: a line without an answer gives way to an answered one, the same answer twice counts once,
and two answers that differ are refused with both named. Two different draws are scored each in its own file. A sheet that is there
already is never written over. Neither command fetches anything or changes the order's records.

## 6k. Orders: dates, prices, and when an order stops

**Dates.** A `date` field holds the day the page wrote. A `datetime` field shows the page's own time with its zone, in the table, the CSV,
the JSON and the sheet: `2027-06-10 00:30 +02:00`, or `2027-06-10 19:30 UTC`. The zone is known when the page
gives an offset (`+02:00`) or one of the short names `UTC`, `GMT`, `AST`, `ADT`, `EST`, `EDT`, `CST`, `CDT`, `MST`, `MDT`, `PST` and `PDT`. With no
zone, or another name such as `CET` or `BST`, the page's time is shown without a zone, and the crawler counts it as UTC.
A date in the ISO form with a zone's name after it (`2027-06-10T19:30 BST`, also `UTC`) is not read, and the field stays empty. A time of
exactly midnight shows as the day alone. A row read by version 0.3.2 or earlier shows the time in UTC until its page is read again,
also when the page named no zone.

**Prices.** Give a field the type `money` and map it to the amount, for example `price: offers.price`. The amount and its currency
stay together from the page to the file:

| The page says | The field holds | In the CSV: `price`, `price_currency` |
|---|---|---|
| `1.250,00 €` | 1250 EUR | `1250`, `EUR` |
| `620 EUR` | 620 EUR | `620`, `EUR` |
| `1675.00`, with `priceCurrency: GBP` in the page's markup | 1675 GBP | `1675`, `GBP` |
| `£1,400.00` | 1400 £ | `1400`, `£` |
| `£13,650` | 13650 £ | `13650`, `£` |
| `£1,100 ono` | 1100 £ | `1100`, `£` |
| `£1,400.00`, with `priceCurrency: GBP` in the markup | 1400 GBP | `1400`, `GBP` |

- A sign that several currencies share stays a sign: `$` can be 29 currencies, `£` seven, `kr` four. Ninshubur stores the code only
  when the page gives it, or when one currency alone has the sign (`€`, `₹`, `zł`).
- Left out, with the reason in Try on a page and in the order's trace: a number that reads two ways (`1.250 €` and `€1,250` are a thousand
  and a quarter in one country, one and a quarter in another; the page may settle `1.250 €`, see below), a range or `from £5` (but see below), a price with other words, two currencies, a minus
  sign, and a number with no currency beside it or in its label or column head.
- A plain number takes the currency of its column head or label: `45` under `Price (£)`, `Fee in EUR` or `Price £` is 45 with that currency. The head
  has to end with one currency and otherwise hold only plain price words; `Price (£/€)`, `Price (£000)`, `Umsatz in Mrd. €`, `Price in pence (£)` and a
  currency in another column or elsewhere on the page give none. None is given either in a table whose caption, or the `figcaption` around it, names a scale
  (`In thousands`), a part of a currency or a currency, or is longer than 500 characters; below a second head or a line across the table that names
  one; and to a price with a raised note. These words are known in twelve languages; one that is not in the list is not noticed. A cell with a word (`from 45`, `45 per night`) stays empty. A sentence before the table, such as "Prices
  in thousands", is not seen.
- A remark that leaves the amount what it was is taken off: `25 euro`, `25,- €`, `£40 cash`, `119 € inkl. MwSt.`, `450 € VB`, `Festpreis`.
  The words are a closed list in the twelve languages.
- `€40 per seat` or `per ticket`, `£40 including breakfast`, and `£12 per person` in a field for an entry or course fee give the amount.
  Beside "including" or "with" only something to eat, to use or to be shown may stand (breakfast, tools, a guide); any other word, such as
  `with VAT`, `with insurance` or `children lunch included`, leaves the field empty.
  A second sum in brackets is left out when its words say that it is for something more, for other people, or an older price:
  `25 € (with lunch: 40 €)`, `£12 (members £8)`, `£40 (was £60)`. `£60 (now £40)` stays empty.
- A remark that says what the price is for counts only when the field's name says the same: `£45 per night` fills `price_per_night` and
  not `price`, `£200 deposit` fills `deposit`, `£40 ex VAT` fills `price_ex_vat`. `from £45` fills `price_from` or `min_price`, and a
  range such as `£45–£60` gives its lower end to `price_min` and its upper end to `price_max`. In every other field these stay empty: `£40 plus VAT`,
  `£12 members`, `£5 each`, `£12 per person` (a cabin's price may be four of those), `from £45`, `£12, £8 children`. To keep the page's words, map a second field of type `str` to the same place. `Free` fills no `money`
  field, as it names no currency.
- An English ending that says the price is open to an offer is taken off: `ono`, `obo` and `ovno`, with or without points, and `or
  nearest offer`, `or near offer`, `or very near offer`, `or best offer`. The field holds the price asked and not that it can be bargained. Any
  other sentence about offers (`£600 or best offer over £500`, `offers over £500`) is left out.
- `7.350 €` is 7350 EUR only where the page shows that its point marks thousands: another euro price there has a comma before two decimals
  (`12,50 €`) or two points (`€ 1.250.000`). It stays empty when the page is in English, has a number with a decimal point (`2.50 €`, also
  `18.30 Uhr` or `24.12.`), has a euro price with a comma before three digits (`1,649 €`) or a price per litre, kilo or kWh. A price from
  `1.000 €` to `3.999 €` written so stays empty on every page, as `1.649 €` may be a litre of petrol and no list of words for fuel is complete.
  A large order (many long labels) and one with `recipes: on` have this only for a price with a path under `map`. A page that prints a price
  per unit of four euros or more as `4.999 €`, beside `12,50 €` and without saying per what, is read 1,000 times too high.
- `€46,000` is 46000 EUR on a page that declares English (`lang="en"`), with the € beside it and no number on the page that has a comma
  for its decimals (`12,50`, `€12,-`). The same limits hold as above: a euro price with a point for its thousands, a price per litre or
  kilo, or a price under `€4,000` leaves it empty. Known risk: a page wrongly marked English that writes three decimals and no other
  comma is read 1,000 times too high.
- With `£` or `GBP`, a comma before exactly three digits marks thousands when the number could be read two ways (not when the page
  names another pound, such as `EGP`: that price is left out). Only pounds: petrol is priced with three decimals in euros and dollars
  (`1,649 €` a litre). Known risk: on a page that writes decimals with a comma, a price from £1 to under £1,000 with exactly three
  decimals (`1,429 £`) is read 1,000 times too high; for such a site use a text field (`str`) instead of `money`.
- In the CSV the amount is a plain number with a decimal point, so a column can be summed; filter by the currency column first. In the
  JSON (`ninshubur order results ID --json`) the field is `{"amount": "1400", "currency": "EUR"}`, the amount as text so that nothing is rounded.
- A `money` field can't be required: an order that says so is refused, because one price written two ways (`£1,400.00`, `1400 GBP`)
  would make two rows of one record.
- The type `float` takes no currency, and Try says so when a price has a currency with it.
- In an `int` field a comma before every group of exactly three digits marks thousands: `91,450` is 91450. `91,45`, `1,23,456` and
  `1,049.90` are left out. A `float` field reads a comma only beside its unit and when one reading is left:
  `46,5 qm` is 46.5 and `1,649.5 kg` is 1649.5. `46,5` alone stays empty, and so does `1,649`, with or without a unit, because it is 1.649 on some pages. For the same reason Try on a page suggests
  text (`str`) for a number with a comma; choose `int` when you know it is a whole number. Known risk: in an `int` field a page's `1,649`
  that means 1.649 is read 1,000 times too high, when neither the page's language nor its other numbers show that it writes decimals
  with a comma; when they do, the field stays empty. It stays empty too with `recipes: on` or in an order too large to tell the page
  reader its number fields.

To change a field of an order you have: `ninshubur order edit ID fields.price.type=money` (add `--yes` when the order runs). The numbers stored before
the change stay in the table, with an empty currency.

`ninshubur order edit` keeps a title and a question as you type them (`"title=Flats #2: list"`), and each search term too: `"where.search=c #, py"` is
the two terms `c #` and `py`. A term with a comma in it goes in brackets and quotes: `'where.search=["looms, used", wool]'`. In any other value a `#`
that is not in quotes is refused, because the text after it would be dropped as a comment.

A site you add to an order that runs already is queued when you press *Apply again…* on the order's page, or run `ninshubur order apply ID --yes`.
The new site starts on trial like any other, and a site the explorer stopped stays stopped. A file you wrote or changed by hand is laid out anew:
its comments go, and a backup of the old file is kept.

`ninshubur order list` and the Orders page name each file they refuse and what is wrong in it, with the line when the YAML itself can't be read.
Every other order goes on. The `orders` folder must be a real folder: a link in its place is refused, and no order in it is read.

**When an order stops.** *Stop at records* counts different records: a record on two pages of a site,
or read again, counts once. The Orders list counts the same way. Rows that the order's own words (6l) or conditions (6m) leave out of the table are
counted too, because their records are stored. Two records are the same when their site and the values of their
required fields are. When one page shows them with different days in the field read from `startDate`, each day is a record of its own, so a play
with 30 performances counts 30. A day that moves on such a page is added, and the old day stays. The count can then be higher than the number
of rows. After an update that tells records apart in a new way (a day, a route after `#`, a `sid`), a record read again may get a new
id: its row is dated as found then, and it counts a second time while the old line is kept. The count looks at the explorer's
hand-off files. The last 14 are kept, one for each day that handed something off, so they can reach back much further than 14
days. So give an order that may find its records
slowly a *Stop after days* too: whichever comes first ends it. Pages a day, the share of the byte budget and each site's own limits
hold whatever the count says.

**Look again.** `much.look_again` (`12h`, `7d`; `7d` when the order says nothing) is how long after a read a page that gave the
order records is read again. It takes the room new pages leave in a run (a quarter of the order's pages a day go first to pages unread for twice
that time, so new pages cannot crowd them out, which is one of three at three pages a day, while with one or two a day new pages go first; after an upgrade the old pages fall due at random over a week; pages read again
earlier in a day count, so a page found later can wait until tomorrow), as a page of the order's pages a day and of the site's,
with robots.txt asked and every other limit as for any page. When the site says the page is unchanged (304), only the date of
the read moves. A record that reads differently is changed in its row, with the change on record. A record the page no longer
shows stays in the table, and a read that fails or gives no record changes nothing. A read that gives no record, or is sent
on from the address its records came from (to a listing or the front page, say), counts against the page: after three in a row it is not read again. A site that is busy (429, 5xx) or
does not answer does not count against the page, though three tries in a row without an answer stop the site for a while: the page is asked on a later day (UTC), not before the `Retry-After`, one day later each
time in a row, up to a week. A price or another value that changes keeps its row, told apart by the record's name, links, days and required
texts (their case, spacing, closing signs and a link's session id do not count). Where that does not single out one row (two things of one name on a page, or another page's copy was stored last), a
changed required value adds a row and the old one stays.

## 6l. Orders: rows you don't want

Say which words in which field mean "not this one", and those rows leave the table. In the order file:

```yaml
leave_out:
  status: [sold, reserved]
  name: [wanted]
```

On the page, write them in the field's "leave out" box in What, with commas between them. From the command line:

```
ninshubur order edit used-vans 'leave_out.status=sold, reserved'   # an empty value takes the words away again; add --yes when the order runs
ninshubur order results used-vans                                  # the table, and how many rows each word left out
ninshubur order results used-vans --left-out                       # the rows that were left out, each with its field and word
```

**What counts as the word.** The whole word or phrase, anywhere in that field; capitals, accents and punctuation make no difference.
`sold` leaves out "Sold", "SOLD!" and "sold, collected on Friday", but not "unsold" or "soldier". Write each form of a word you mean, because another form is another word: `sold, sells`; `venduto, venduti`.
A few cases to know:

- A row stays when its field says no to the word: "not sold", "no longer reserved", "nicht mehr reserviert", "keine Reservierung", "sans caution",
  "ya no está reservado", "not sold or reserved" (for both words), "Sold: no". Ninshubur knows a fixed list of such words in several languages; a "not" further away or in another
  language is not noticed. "No. 5 sold" and "no reserve, sold" do go. Where it could be read both ways the row stays.
- Everything else with the word goes, also "sold separately" and a name that holds it ("Wanted: a van", but "The Most Wanted Van" too).
  So prefer a field that says one thing, such as `status`, and look at the rows left out once.
- In Chinese, Japanese, Thai and other scripts written without spaces, the word counts wherever its letters stand together.
- An empty field never leaves a row out, and a word looks only at its own field.
- Words are taken literally: `*` or `.` is not a pattern. A `+` or `#` straight after a letter belongs to the word, so `C++` is not `C`. Because
  accents make no difference, Vietnamese `bán` finds `bàn` too.

**Nothing is lost.** The records stay stored. The preview, the table and `order sheet` say how many rows were left out and by
which word, and both pages with the table have a button that shows those rows (at most 200; the command shows them all). Take a word away and its
rows are back at once, without a new crawl. The CSV and the sheet hold only the rows that stayed.

The Orders list, the order's page and `order list` say it too, for example "20 stored rows: 12 in the table, 8 left out by the order's words".
That is every row stored for the order, less those a detector flagged. The number of records beside it is another count: the records in
the explorer's last 14 hand-off files (6k), and on the order's page those since it was last started. So an older order can show "0 records" beside 20 stored rows, and
nothing is lost.

"How many rows have a value" (6i) counts the left-out rows too, so a "read from" path is not called wrong because the rows it filled are not wanted. A sheet you drew before you set
the words may hold rows that have left the table; `order score` says so.

**Limits.** Only fields of the order can be named, because nothing else on a page is stored: to leave out by status, give the order a `status`
field. The field's type is `str`, `list_str` or `enum`; an `enum` keeps only its own `values`, so a word that stands in none of them is refused. A field takes 20 words of at most
60 characters, each with two letters or digits or more (or one letter with its sign, like `C#`) and no comma. Anything else is refused with the reason.

## 6m. Orders: only the rows that pass a condition

Say what a field has to be, and the rows that fail leave the table. In the order file:

```yaml
keep:
  deadline: {from: today}                 # still open
  fee: {at_most: [5000 EUR, 4300 GBP]}    # one limit for each currency
  country: {any_of: [Serbia, Bosnia]}
```

| Type of the field | Conditions |
|---|---|
| `date`, `datetime` | `from`, `until`: a day such as `2027-03-31`, or `today`; both days are included |
| `money` | `at_least`, `at_most`: an amount with its currency, or a list with one for each currency |
| `int`, `float` | `at_least`, `at_most`: a number |
| `str`, `list_str`, `enum` | `any_of`: words found the way `leave_out` finds them (6l); for an `enum`, some of its `values` |

`any_of` drops a row whose text has none of the words, spelt as you wrote them: a plural, a case ending, another alphabet or a wider word
such as "Worldwide" is a "no". List each form, and read `--left-out` once.

Write amounts and numbers without a thousands comma: `5000`, not `5,000`.

From the command line:

```
ninshubur order edit small-grants keep.deadline.from=today   # an empty value takes the condition away again; add --yes when the order runs
ninshubur order results small-grants                         # the table, and how many rows each condition left out
ninshubur order results small-grants --left-out              # the rows that were left out, each with its condition
```

A list of amounts on the command line needs brackets and quotes: `'keep.fee.at_most=[5000 EUR, 4300 GBP]'`.

The page shows an order's conditions in What and can remove one. To write or change one, use the file or the command.

**Yes, no or unclear.** Each condition gives a row one of these answers. One "no" leaves the row out. A row that can't be judged stays,
and the `unclear` column of the table, the CSV and the sheet says why:

- **An empty cell.** Also what a page's "from €20", "€20–€30" or "5–9 March" gives, because those are not read as one value (6k).
- **Another currency.** Nothing is converted, so with a limit in EUR a price in CHF is unclear ("in CHF"). `$` is not taken for USD, because
  several countries write it: add a limit in `$` when your pages do. `£` and `GBP` are two currencies here, as `$` and `USD` are: give
  both, `at_most: [4300 GBP, 4300 £]`.
- **`today`, when the page gives no time zone.** `today` is worked out each time the table is made. A deadline from yesterday is unclear while
  it is still yesterday somewhere on Earth, and leaves the table after that. When the cell has a zone, the clock of that zone decides.
- **A word with "not" straight beside it**, or a text cut at its `max` before the word was found.
- **A word the text may shut out**, in English: "outside Serbia", "all except Serbia", "anywhere but Serbia", "Serbia excluded",
  "not in Serbia". One place in the text that says the word plainly is enough for a "yes".

**Look at the counts once.** The preview, the table and the sheet say how many rows each condition left out and how many are unclear, for example "3 rows left
out by the order's conditions: “deadline from today” 2, “fee at most 5000 EUR” 1". A condition that leaves out every row, or none, is often a wrong one.
The records stay stored: change the condition and the rows are back at once, without a new crawl. `leave_out` is looked at first, so a row is counted once.

**Limits.** A condition on a field the order doesn't have, a misspelt condition, an amount without its currency, a day that doesn't exist or a
`from` after its `until` is refused with the reason when the order is checked. `bool` and `url` fields take no condition. A "not" further from the word, and an
exclusion in other words or another language, are not noticed: "Serbia need not apply" passes `any_of: [Serbia]`.

## 6n. Orders: what changed

`ninshubur order changes ID` prints what changed in the order's records, from the values Ninshubur already keeps:

```
Fishing permit  https://shelf.example/fees
  price: was 40 EUR, now 45 EUR (first seen 2026-10-13, changed on 2026-10-14)
could not read https://shelf.example/fees on 2026-10-15: http_503 (nothing is known to have changed)
```

- Only the order's own fields are compared: a sidebar, a counter or the page's date is no change, unless you declared it as a field.
  The same items of a list in another order are no change either.
- **not found any more**: the page was read again and the record came without the value, or the page gave other records of the order
  but not this one.
- **could not read**: the page was refused or failed, or it answered without one record of the order. A bot check, an error page and a
  redesign look the same there, so none of them is told as a removal. A read while this machine is offline is not listed; a second read that timed out is.
- **not compared**: records with the same required fields gave more than one value, or two pages say different things. That is
  no change in time, so it is not told as one.
- The dates are the UTC days of Ninshubur's reads, not dates the page states. `--since 7` shows the changes seen in the last 7 days,
  `--json` gives the same as one document. Nothing is sent: run it when you want to know.
- A page that gave records is read again after the order's `much.look_again` (6k), so a changed value shows after that read, or when
  the same record turns up on another page.
- A record is told apart by its required fields. Require the name, not the value you watch: a new value of a required field makes a
  new row, and the old one stays.
- Rows that the order's `leave_out` words take out of the table are only counted here too.
- Old values are kept as long as their record. `forget` removes them with
  what it removes; `forget person` also goes through order rows and their old values (`PRIVACY.md`), `forget company` does not.

## 7. Tuning before real work starts

All numbers live in `~/.ninshubur/config.yaml`. After an edit: `ninshubur check`, then
`ninshubur run` (no refetch needed; suggestions are rebuilt from stored items).

The load settings below have limits in code ([guardrails.md](guardrails.md), G38–G41): past them
`config.yaml` refuses to load and says which key, the limit and why.

| Setting | What it changes | Default |
|---|---|---|
| `timezone` | displayed times and the day they fall on | Europe/Lisbon |
| `costs.minutes.<kind>` | human minutes charged per kind | prospecting 20 (+3 per matched prospect), cfp 120, hiring 15, request 10 |
| `budgets.hourly_rate_usd` | what an hour of your time is worth, in USD | 60 |
| `base_value_usd.<kind>` | expected value before scaling | prospecting 600, cfp 800, request 400, hiring 250, outage 50 |
| `corroboration_value_usd` | above this, single T2/T3 evidence is held | 300 |
| `budgets.daily_bytes` | download cap per day (a whole number from 1 to 2,000,000,000; 0 is refused, not read as no cap) | 200 MB |
| `scheduler.tick_s`, `scheduler.per_host_rps` | daemon cadence (`tick_s` 1 or more), politeness (`per_host_rps` above 0 and at most 1) | 30 s, 1 request/s |
| `scheduler.jitter` | spreads each source's next run by this share of its interval (0 to 0.5); it never brings a run sooner than a `base_interval_s` you set | 0.10 |
| `sources.<name>.base_interval_s`, `max_interval_s` | how often a source is asked again (300 s or more; max not below base) | per adapter |
| `sources.<name>.params` | what a source looks for (e.g. HN `show_hn_queries`) | per source |
| `profiles.<name>.thresholds.relevance` (profiles.yaml) | how strict matching is | 0.55 |

Once you have recorded decisions, `ninshubur settings propose` shows what they suggest for each
base value and minutes key, with the counts behind it and the `settings preview` line to check it;
a base value moves only when the record is clear enough that chance alone could not explain it (the
evidence check). It changes nothing until you apply (docs/settings.md explains the method).

Start with the two that decide the ranking: `base_value_usd.conference_prospecting` and
`base_value_usd.hiring_signal_outreach` (what one has historically been worth in closed business). The formula line in every suggestion shows the
effect immediately.

### Your own policy

`~/.ninshubur/policy.yaml` takes the keys of the shipped `ninshubur/policy.yaml` and may only tighten them:
more denied hosts and forbidden fields; fewer allowed fields, sources, adapters and legal bases; smaller caps,
deadlines and retention periods; longer delays and higher
reputation and validity thresholds; a safety switch
turned on, never off. A tier's `review_every_days` and `confidence_cap` can be lowered. The explorer's
`max_hops`, `yield_hops`, `links_per_page` and `trial_pages_per_day` can be lowered, its trial made longer (`trial_days`,
`trial_clean_fetches`, `trial_min_clean` raised), and an admitted site sent back to trial sooner
(`admitted_stale_days` and `content_shift_bits` lowered). `admission.required_trust_fields` takes more fields:
with `[contact]` added, a source whose trust block has no `contact` is refused when the config loads, and the
error names the source and the field. Some keys stay as
shipped: the tier names, starting reputations and value factors and the reputation steps are scoring
parameters, not limits, and `fetch.follow_redirects`, `fetch.never` and
`person_data.location_granularity` describe what the code does without being read by it. `ninshubur check`
lists each value your policy changed and a note for each key it ignored, with the reason:

```
policy    shipped + user tightening
  in effect: admission.required_trust_fields adds contact
  in effect: explorer.max_hops 1 (shipped 2)
  in effect: retention.sweep_every_s 600 (shipped 3600)
  note: ignored retention.months: 24 would loosen 12
  note: ignored explorer.trial_days: 3 would loosen 7
  note: ignored reputation.taint_high: a scoring step, not a limit; to be stricter, raise reputation.suspect_below or quarantine_below
  a running daemon read policy.yaml when it started: after a change, stop it and start it again
```

The daemon reads `policy.yaml` only when it starts, so it goes on asking a site you have just denied until you restart
it. Run `ninshubur check` first, because a daemon can't start on a policy it refuses. Then, with the Linux
service, type `systemctl --user restart ninshubur`. Without it, end the running `ninshubur run --daemon` (Ctrl+C in its terminal, or end its process or scheduled task) and start it again.
`ninshubur stop` and `resume` are not a restart: they only pause the fetching.

An entry in `fetch.denied_hosts` blocks that site and everything under it: `bad.example` also blocks
`jobs.bad.example`. `.bad.example`, `*.bad.example` and a pasted `https://bad.example/jobs` (or one with a port) are read
as `bad.example`; capitals, spaces around the name and a dot at its end don't matter. The host is taken as pasted:
`https://www.bad.example/` blocks `www.bad.example` and not `bad.example`. A name in other letters is
shown in its `xn--` form. A single word such as `badsite` blocks only names that end in `.badsite`, and
`ninshubur check` says so. An entry that names no one site (`bad.*`, two names in one entry, a mistyped
`https//bad.example`, `- bad.example:` with one colon too many, a network such as `192.0.2.0/24`) is refused: the crawler doesn't start, and commands that need the
policy, such as `check` and `run`, end with exit code 3 and a line that names it. `stop`, `resume`, `health`, `uptime`
and `score` still work:

```
refusing to run: fetch.denied_hosts: 'bad.*' in ~/.ninshubur/policy.yaml is not the name of one site. Write the bare name, such as bad.example, which blocks that site and everything under it, or delete the entry
```

Each number your policy can tighten has a range: the values its code reads as a limit. Most counts, sizes,
times and shares take 0 or more, and 0 is the strictest (`explorer.links_per_page: 0` follows no links). These
keys differ. Below their floor the code reads no limit at all, or still does the work and then stops the
site or quarantines the source for it; the refusal line gives each key's reason:

| Key | Range |
|---|---|
| `explorer.daily_bytes`, `explorer.max_body_bytes`, `fetch.max_body_bytes_hard` | 1 or more |
| `explorer.parser_memory_mb`, `explorer.parser_cpu_s`, `explorer.sites_at_once` | 1 or more |
| `explorer.tripwire_ssrf`, `reputation.taint_events_24h` | 1 or more |
| `fetch.request_deadline_s`, `explorer.parser_timeout_s` | more than 0 |
| `fetch.decompression_ratio_max` | 1 or more |
| `fetch.per_host_rps_max` | 0.01 or more (the fetcher's own floor) |
| `detectors.base64_run_min` | 50 or more (the scanner's own floor) |
| `retention.sweep_every_s` | 60 or more |
| `explorer.min_delay_s` | 0 to 86400 (a day) |
| `explorer.year_min`, `explorer.years_ahead` | any whole number |

A value outside its range is refused in the same way, with exit code 3 and one line
that names the key, the file, the range and the fix (the real line shows the full path of your file):

```
refusing to run: explorer.daily_bytes: 0 in ~/.ninshubur/policy.yaml is outside its range, a whole number, 1 or more (the fetcher reads 0 as no daily cap at all). Set it to 1 or more, or delete the line to keep the shipped 50000000
```

Fix the line or delete it; Ninshubur never falls back to the shipped value on its own. A key whose code
counts in whole numbers takes a fraction rounded down (toward zero for a negative year offset), and
`ninshubur check` says so, even when the result equals the shipped value:

```
policy    shipped + user tightening
  in effect: explorer.links_per_page 0 (shipped 20)
  in effect: explorer.trial_days 7 (7.5 rounded down; shipped 7)
```

The table of ranges, with a reason for each, is `RANGES` in `ninshubur/policy.py`.

## 8. Running it unattended

```bash
deploy/linux/install.sh          # systemd user service, hardened; --remove to undo
deploy/macos/install.sh          # launchd agent
deploy\windows\install.ps1       # Scheduled Task at logon
journalctl --user -u ninshubur -f
```

The daemon runs `run` every tick, rebuilds suggestions, refreshes the calendar feed and writes
the weekly digests. It opens no network port (the page in section 8b is a separate command). When sources are due but none of their hosts
resolves or has a route (a laptop waking before Wi-Fi is back), it waits instead of fetching and
writes `offline` and `online` to `logs/policy.jsonl`; a waiting source is not counted as failing.

A running daemon follows changes to `sources` in `config.yaml` (`sources enable`, `sources disable`,
`sources add`, a hand edit) and to `profiles.yaml` within one tick. Any other setting needs a
restart: `systemctl --user restart ninshubur`. Pausing leaves a source's health alone, so a
quarantine lasts until `sources review <name> --clear`.

## 8a. Forgetting a person or a company

When someone asks to be removed, or you no longer want a record:

A title before a name of two or more words makes no second person ("Dr. Marie Curie" is "Marie Curie"). A name that
is only close (an initial, a middle name, a missing accent, another word order, a surname alone) is listed under
"close matches, not deleted"; run `forget` again with the name shown if it is the same person.

```bash
ninshubur forget person "Marie Curie" --dry-run
```

```
forget person 'Marie Curie' would remove:
  person record: Marie Curie (Head of Research, Radium Labs, speaker), from event-sites
  3 link(s) between those records and crawled pages
  the name goes on the forgotten list as a salted hash, so a later crawl does not store it again (a namesake is not stored either)
not changed: logs and backups may still hold the name. The logs (logs/, explorer/logs/) and the database's fetch history keep the addresses that were fetched, and copies you made of the data folder are not looked at
dry run: nothing changed
```

Without `--dry-run` it shows the same list and asks before it deletes; `--yes` skips the question (a script
or a timer must pass it). It cannot be undone. `ninshubur forget company "Radium Labs"` (or its domain) does
the same for a company and also removes its stored postings (from the kept snapshots too), signals, qualify
answers, the job boards found for it (`ninshubur sources boards`) and its own hosts among the candidates
(`ninshubur sources candidates`). The preview prints the company each board shows. A board that shows no
company goes when its address is the name (`radium-labs`); one that shows another company stays, whatever its
address. A board that shows a forgotten person's name in the company's place loses the name and stays.

If another program is reading the database at that moment, the rows are deleted but the database's log file
(`ninshubur.db-wal`) can still hold their text. `forget` and `sweep` then print `NOT FINISHED`, name the file and exit 1.
`ninshubur run --daemon` empties it later; or close the other program and run `ninshubur sweep`.

- **Matching.** A person is matched by name, whatever the case and spacing, so two people with one name are
  both removed and both kept out. A company is matched by any stored spelling, its domain or its key. Where a
  word before the legal form may be part of the name ("Nordic Spa Ltd" for "Nordic"), the company is only listed
  under "close matches, not deleted". A later posting of another
  company with the same name is kept out too. The domain reaches every company on it
  (`a.example.com` and `b.example.com` are one), so the preview names each other company that would go: read that
  line before you answer.
- **Kept out.** The forgotten list holds salted hashes, never names. `ninshubur status` counts them.
  `--lift` takes a name off the list after a typing mistake; it restores nothing. For a company it
  matches with the legal form taken off on both sides (lifting "Radium Labs" also lifts a forgotten
  "Radium Labs Inc" or "Radium Labs GmbH & Co. KG", and the other way round) and prints the
  forgotten names it lifted.
- **Your notes and gold go by two lists.** The texts Ninshubur wrote for you lose the name as stored
  and as typed only, in any case and spacing: `forget company "Radium Ltd"` leaves "the radium summit" in a note.
  A name under 3 characters is not looked for in texts and files, and the output says so. Saved
  evaluation pages and their pair lines also go by the name without its legal form (`Radium`). A name
  with no letter or digit (`+++`) is refused with exit 2 and nothing changed.
- **What you still have to do.** The preview lists your own files that show the name (exports under
  `feeds/`, `config.yaml`, `profiles.yaml`, orders, recipes, and the older versions of those under `backups/`): delete, edit or re-export them (a re-export keeps a file you changed as `<name>-kept-1`: delete that one too). It counts crawled
  texts that mention the name and people who name a forgotten company as their employer; those stay. The exception: a
  stored Hacker News comment recognised as a person offering their own work, in which the name is found, is
  listed in the preview and deleted.
- **Files that keep a trace.** The explorer's hand-off files (`explorer/out/`, the newest 14) can show the name;
  the preview counts them. `forget person` with a name of two or more words takes the name out of these files, of
  order rows, and of the order sheets and the explorer's rows in item lists under `feeds/`; `forget company` leaves them. Prospect
  exports, label sheets and digests under `feeds/` stay as they are. So do a web address in an order row that holds the name, and a
  value that is only close to it. The preview lists them (of the files and of the close values the first 20, with the
  total): delete or edit them yourself. The logs under `logs/` and `explorer/logs/` and the database's fetch history keep the
  addresses that were fetched, and an address can hold a company's name. `forget` changes neither the logs nor that history and says so
  each time. It does not look at copies you made of the data folder.
- **While a crawl runs.** A crawl that checks the list just before `forget` finishes can still store one record
  just after. If one was running, run the same `forget` again.
- **While it asks.** What a crawl stores about the name before you answer is deleted too, so "erased" can
  count more than the preview did. Two things are not looked for again: a comment in which someone offers their own
  work, and a stored `robots.txt` answer. If a crawl was running, run the same `forget` again.
- **Saved evaluation pages.** If you built a gold set (section 8g), `forget` also deletes every page saved
  under `gold/` that shows the name, marks its pair line removed, and says how many it deleted. Those pages are
  never asked for again for that record, a later page that shows the name (at any number of words) is not
  saved, and a record whose address or API values name it is not asked for.
- **By itself.** Once an hour the daemon (and any `ninshubur run` after an hour has passed; after a time off the
  daemon's comes later, see `clock_jump` in section 8e) deletes person
  records not seen for 12 months, snapshots older than 30 days (each source's newest one is kept, however old), quarantine rows older than 90 days and saved
  evaluation pages older than 90 days. This hourly sweep does not delete stored Hacker News comments in which
  a person offers their own work; only `ninshubur sweep`, typed by you, does, or `forget person` for those that name the person. Of new comments only
  job ads and requests to hire are stored. Some offers get through, and some ads are lost, among them any with words such as "Looking for a new
  challenge?", "we are not hiring juniors" or "we help clinics find clients" ([PRIVACY.md](../PRIVACY.md) says how they are told apart and how often that failed).
  `ninshubur sweep --dry-run` lists them and the number of rows without deleting; `ninshubur sweep` asks, then deletes.
  The numbers are policy `retention`; your `~/.ninshubur/policy.yaml` can shorten them, never lengthen.
  A shorter `months` reaches a stored person record only when that person is seen again.
  `retention.sweep_every_s` (3600) is the time between two sweeps; it can be shortened down to 60, and a
  value below 60 is refused with the fix (section 7, "Your own policy").

## 8b. The page, and stopping everything

`ninshubur serve` starts Ninshubur's own web page. It is a window onto the same data folder the command line uses: the crawler (on or off, and when the next fetch is due), each source with its tier, reputation, bytes and parse results, the day's budgets, the explorer and its breaker, and the settings. Open `http://127.0.0.1:8790/` while it runs; `Ctrl+C` stops it. The page is optional: the daemon and every command work without it.

```bash
ninshubur serve                  # http://127.0.0.1:8790/ ; --port N, or `serve: {port: N}` in config.yaml
ninshubur status --json          # the same numbers the page draws, as one JSON document
```

The top of the page is two lines drawn as a map: sources (S1 admitted, S2 fetch, S3 declared fields, S4 taint check, S5 rules, S6 out) and the explorer (E1 candidates to E4 admitted) with the breaker where it is. The **Lens** tabs (state, bytes, taint, settings) change the number printed under each stop. Each stop's code (S1, S2 and so on) leads to its section below: S1 to S5 to the one with the same code, E1 to E4 to the explorer's; S6 has none. A number the page cannot read (no database yet, a config with a mistake) is shown as "cannot be read" with the reason, never as a guess. When the tripwire has opened the breaker, the explorer section lists the attempts that tripped it, as `explore status` does; their URLs are plain text, never links.

**What you can change from it.** Every change shows a preview that writes nothing, and takes effect only when you confirm; Esc closes a preview. Each one runs the code the command line runs, so the logs and backups are the same:

| On the page | Same as | What the preview says |
|---|---|---|
| Stop all fetching / Resume fetching | `ninshubur stop "reason"` / `ninshubur resume` | what stops, and where the stop came from and why when you resume |
| Pause… / Resume… on a source | `sources disable NAME` / `sources enable NAME` | that a quarantine stays until `sources review NAME --clear` |
| Close the breaker… (explorer) | `explore resume` | why the explorer was stopped |
| Apply / Undo in the settings table | `settings apply --yes` / `settings undo` | old and new value of each key; nothing is written until Apply |
| Preview beside "Your decisions suggest" | `settings propose`, then `settings preview KEY=VALUE` | the proposed number in the value box and the same preview; press again to take it out |

Settings that change what is fetched, stored, sent or admitted are listed as locked, with the reason; they stay in `config.yaml` (docs/settings.md).

**Stop all fetching.** `ninshubur stop "away for a week"` (or the button) writes a `STOP` file in the data folder, beside `config.yaml`, with when, why and where it came from: `the web page` for the button, and `alex` for every stop typed in a terminal, whoever typed it. While it exists, no site is asked for anything (calls to a model are not stopped): `ninshubur run`, `lookup`, `sources test` and `sources add` refuse and say why, the daemon keeps running and keeps its heartbeat but fetches nothing and probes no network, and the explorer refuses at its gate. A fetch already running halts at its next request. `ninshubur resume` removes the file (`resume --dry-run` shows that note first). Both changes are one line in `logs/policy.jsonl` (`fetching_stopped`, `fetching_resumed`). It is a plain file, so it works on any system with or without a service manager; `systemctl --user stop ninshubur.service` is a coarser switch that also stops the daemon's other work. The explorer's own switch (`explore stop`, section 6f) is separate and stays as it was: the explorer needs both released to run.

**What keeps the page safe.** It listens on 127.0.0.1 only. It answers only when the request's `Host` is `127.0.0.1:PORT` or `localhost:PORT`, so a web page that points the browser at your machine under another name gets nothing (421). It sends no CORS headers, so no other page can read an answer. Every change needs a token made when the server started and the page's own `Origin`; without them it answers 403. A `Content-Security-Policy` of `default-src 'self'` (no inline script) is sent with every page. Everything that came from a crawl is drawn as text, never as markup, and people appear only as counts. Looking at the page only reads the database and creates no folder or file.

**Showing it inside another page.** Anything that frames Ninshubur's page (Lunete shows it under Nodes) relies on this contract:

- `GET /` is the page, `GET /api/state` the JSON it draws from, and `GET /healthz` answers `{"ok": true, "name": "ninshubur", "version": "..."}` so a caller can tell the page is up.
- The `Content-Security-Policy` header has `frame-ancestors 'self'` plus the origins in `serve.frame_ancestors` in `config.yaml` (default `http://127.0.0.1:8788 http://localhost:8788`). Other origins cannot frame it. Example: `serve: {port: 8790, frame_ancestors: ["http://127.0.0.1:8788"]}`.
- `?parent=<URL>&theme=light|dark`: when the origin of `parent` is one of those origins, the page drops its own top bar and shows `Nodes ›` as a link to `parent` (opened in the whole window); otherwise it shows its own small "Ninshubur" bar. `theme` overrides the system's light or dark setting.

**Keeping it up.** `deploy/linux/ninshubur-web.service` is an example systemd user unit (nothing installs it; copy it, change the two marked paths, `systemctl --user enable --now ninshubur-web.service`). Port 8790 is the default because 8787 to 8789 belong to Trioditis and Lunete.

## 8c. Watching the crawler: the live stream and Look now

Every step of a fetch can be watched as it happens: robots.txt, the request, the response, the transport and byte checks, the page text the crawler parsed, the parse, each declared field kept or dropped (with why, and where: a JSON path such as `$.jobs[0].title`), taint, each item kept, held or dropped, the suggestions, and the end. Each step is one small JSON event: `seq`, `ts`, `source`, `step`, `url` (scheme, host and path; query values are left out, the names stay), `status`, `bytes`, `ms`, `verdict` and `reason`. A `response` also says where its time went: `pause_ms` (the polite wait for this host's slot), `wait_ms` (sent to first header) and `recv_ms` (receiving the body). A `field` names its `record` (such as `$.jobs[0]`), and a field that set a detector off carries its `taint` codes and, while someone watches the page text, the matched words as `marks` (at most 3, 120 characters each). Nobody watching costs nothing: no event is even built, and `logs/fetch.jsonl` and `logs/policy.jsonl` read exactly as before.

**Look now.** `ninshubur look SOURCE` fetches one address of an admitted source now, the first it still asks (a source with several boards shows one), and prints one line per step:

```bash
ninshubur look acme-jobs            # one line per step, for a person
ninshubur look acme-jobs --stream   # every event as a JSON line, page text included
```

A look goes through the same fetcher as the daemon: every policy gate, robots.txt, every transport and byte check, then the adapter's parse, the declared fields and the content checks. It sends no conditional request (no `If-None-Match`), so there is always a page to show. It stores nothing: no item, no suggestion, no fetch state, no robots answer; it opens the database read-only. All it writes to the data are log lines: one in `logs/fetch.jsonl` marked `"look": true`, one in `logs/requests.jsonl` for each robots.txt read or redirect, and a refusal in `logs/policy.jsonl` (besides booking its request in the shared clock, `explorer/pace.db`, as every fetch does: see [guardrails G44](guardrails.md#processes-on-one-data-folder)), and the line in `logs/fetch.jsonl` is how it is counted: in the day's byte budget, and against its own limit of one look per source per 10 minutes. That line is written however the look ends: a look refused by robots.txt or a policy gate, one that fails, and one stopped at the page's 60-second limit each leave their one line (with the bytes received so far), so the same host is not asked again before the 10 minutes are up. A refusal before the look starts (a source not admitted, paused, quarantined, past its review or looked at in the last 10 minutes) writes nothing. A source that is not in `config.yaml`, paused, quarantined (or otherwise not fetchable), past its trust review, looked at in the last 10 minutes, or refused by robots.txt or a policy gate is refused, and the refusal is printed as a step; the command exits 2. A fetch that fails or is flagged exits 1. `event_sites` takes its hosts from other sources' data, so it has no single page to look at: `ninshubur lookup EVENT` crawls one event's pages instead.

**The daemon's live socket.** While the daemon (`ninshubur run --daemon`) runs, it serves the same events on a Unix socket, `run/live.sock` in the data folder (Linux and macOS only). The socket is mode 0600 inside a 0700 folder, so only your own user can connect, and it is removed when the daemon exits. At most 4 viewers connect at once: a fifth takes the place of the one connected longest, which gets one `{"step": "closed"}` line saying so and is closed (the page's server also lets go of its place the moment the page closes its stream), and a viewer that stops reading is dropped rather than waited for, so a stuck viewer never slows a crawl. While someone watches, the socket also carries the page text the crawler saw, after the transport and byte checks pass: `{"step": "page", "kind": "json"|"html-text", "text": ..., "truncated": ...}`. JSON is sent as its text; HTML as the parser's text tree, one line per element, with a link's target written after it as plain text. Scripts, styles, frames and attributes never enter that tree. The text is cut at 256 KB and marked `truncated`. To watch from a terminal: `socat - UNIX-CONNECT:$HOME/.ninshubur/run/live.sock` (or the data folder you use).

**Why page text never touches disk.** Ninshubur never stores a raw page body, with one named exception, `gold build` (section 8g): items keep only declared fields, and the logs keep URLs, sizes and verdicts. The page text on the stream exists only in memory and on the socket (or on the stdout of `look --stream`); nothing writes it to a file, the database or a log. Tests put a marker string in a fixture page, watch it reach the viewer, then search every file in the data folder, the database included, and find it nowhere.

**From the page.** Two routes serve the stream to the web page (section 8b):

- `POST /api/look` with `{"source": NAME}` is a change like every other: it needs the page's `Origin` and token, answers only to `127.0.0.1` and `localhost`, and without `"confirm": true` it returns a preview that names the source, its host and the rate limit (or why a look would be refused) and writes nothing. Confirmed, the page's server runs the same look as `ninshubur look NAME --stream`, in its own process (Ninshubur starts no other program, see SECURITY.md), one look at a time, stopped after 60 seconds.
- `GET /api/live` answers with newline-delimited JSON (`application/x-ndjson`) until the page closes it: the look's events while one runs (from its first event, and for 30 seconds after it ends, so a page that asks a moment late misses nothing), otherwise the daemon socket's events, otherwise one line `{"step": "idle", "reason": "daemon not running"}` (or `"no viewer socket"`). It needs the token in the `X-Ninshubur-Token` header, which is why the page reads it with `fetch()` rather than `EventSource`, and it refuses a request that names another origin. The server relays only whole JSON event lines and keeps a look's output in memory only. A page that reconnects sends `?since=<ts>`, the time of the last event it has: a finished look it has already seen is not sent again.

**The Crawler screen.** The page shows all this under the map, as the Crawler screen. On the left, **C1** shows the page text as the crawler saw it: JSON as a tree you can fold, HTML as its text tree. Each declared field the crawler kept is highlighted; a key it never reads, or a field it dropped, is struck through with the reason (`not declared · never stored`, `dropped · missing (required)`). A row dropped or held for review is shaded and says why, and the words a taint detector matched are outlined with a dashed line. Invisible and direction-changing characters are drawn as their codes (`U+200B`), so text can't hide or reorder itself. Long runs of ordinary rows fold into one line, such as `[2] … [16] · 15 items, 6 fields kept each`. The buttons above the text show every item, only the kept fields, or only the dropped and held rows. On the right, **C2** lists the steps live, each with a bar showing where its time went: a light segment for waiting for the server, a dark one for receiving bytes, a hatched one for the polite pause before sending. The sentence above the steps names the biggest share. Choose a step (click it, or `j` and `k`), and the parts of the page text it touched are outlined; `Enter` opens whatever folds hide them and scrolls there. Following pauses on its own while you read: when you choose a step, fold something, scroll the text or select some of it. New fetches then wait behind a button such as `2 newer fetches · Show latest`. `Space` pauses or resumes following, and `?` lists every key. **C3**, Look now, previews the look (source, host, rate limit, or why it would be refused) and starts it only when you press Look now; its steps stream into C1 and C2, and C3 then says how it ended: done, or refused, failed or stopped with the reason. With nothing fetching, C1 says which source is due next and when, and C2 lists what is coming up. A page fetched before you opened the screen can't be shown, because it was never written down. The page text lives only in that browser tab's memory and is gone when you leave the page.

Every event line is plain ASCII: non-ASCII characters, control characters, bidi overrides and `<`, `>` and `&` are written as JSON escapes, so a hostile page can't change a terminal or start markup on the way. The page draws page text as text, never as markup, and a URL found in a page is never fetched and never made a link.

## 8e. Is it standing still? Health and uptime

**Heartbeats.** The daemon writes one line per tick and `ninshubur explore run` one per run (not `--dry-run`), in the data folder: the daemon to `logs/beats/YYYY-MM-DD.jsonl`, the explorer to `explorer/logs/beats/YYYY-MM-DD.jsonl` (its unit may write only `explorer/`): whether a source was due or there was a queued URL the explorer may read now, whether the work happened, and a short code for why not (`stop_file`, `offline`, `crawl_busy`, `crawl_stalled`, `clock_jump`, `tripwire`, `disk_quota`, `sandbox`, `byte_budget`, `too_many_errors`, `disk_full`, `store_error`, `no_answer`, `server_error`, `order_refused`, `cycle_error`, `tick_error:<Type>`). While a crawl runs longer than a tick the daemon also beats once per tick: the first beat comes 0.4 tick after the crawl starts and says it worked, each later one says `worked` only if a request finished since the one before (the newest row of the `fetches` table moved) or a wait the crawl can name is on (a host's Retry-After or its pacing gap), and otherwise `crawl_stalled`; a Crawl-delay longer than a tick that the crawl is sitting out shows as `crawl_stalled`. The daemon's line also carries how long the machine was suspended since its last tick (on Linux the boot clock's advance minus the monotonic clock's, exact from one second up; elsewhere the wall clock's advance minus the monotonic clock's, counted from one minute up because a shorter gain may be a time correction) and, on Linux, when the machine last started; the explorer's line carries that start too. Files are mode 0600, append-only, and removed once they are more than 35 days older than the third newest day with beats (so a wrong clock removes none at once). A line holds no page text and no URL.

**`ninshubur health`** prints `ok`, `degraded` or `stopped`, then one line per reason with since when. It exits 0, 1 or 2 for the three states; `--json` prints the same `state`, `since` and `why` that `/healthz` carries. Without `--no-daemon` (see `daemon_stopped`) it only reads (the STOP files, both databases opened read only, the hand-off folder, the lock files' ages, the heartbeats), so it works while the config or a database is broken; a part it cannot read is skipped, except main's own database, which is a reason of its own. The rules:

- `source_row_unreadable` (degraded): a source's row in the database holds a value that can't be read; the line names the source and the column.
- `database_replaced` (degraded): `ninshubur.db` was emptied, removed or swapped: the folder's `database.id` names another database. Stored items and admitted sources may be missing. Put the old file back, or delete `database.id` to keep the new one. A folder gets its `database.id` the first time this version opens its database. An older copy of the same database put back, or rows deleted inside it, is not seen.
- `database_unreadable` (degraded): `ninshubur.db` is there and can't be read, because it is damaged or belongs to another user; the line says what to do. It reads what `ninshubur status` reads and the first rows of every table. Damage deep in a big table, such as the text of old items, is not seen.
- `waits_unreadable` (degraded): `explorer/pace.db` is there and the waits that sites asked for (Retry-After) can't be read from it, so no site is asked, `ninshubur explore run` exits 1, `ninshubur explore status` shows a `waits:` line and each refused request is logged with the code `waits_unreadable` (not `retry_after`, which means a site said to wait). The line says what to do and what is lost. Ninshubur never deletes or replaces the file itself.
- `waits_unwritable` (degraded): `explorer/pace.db`, its folder or `explorer/turns/` can't be written (for example after a run by another user), so no site is asked and fetching has stopped until the permissions are put right. A damaged file under `explorer/turns/` is not seen.
- `settings_unreadable` (degraded): `settings.yaml` can't be read, so every command that loads the configuration refuses. The line says what is wrong with the file and how to save it.
- `config_unreadable` (degraded): `config.yaml` is refused, so every command that loads it refuses and a daemon can't start; `ninshubur stop` still works. A daemon already running keeps what it loaded. `ninshubur check` says what is wrong.
- `profiles_missing` (degraded): `NINSHUBUR_PROFILES` names a file that isn't there, so every command that reads profiles refuses. Correct the path or unset it.
- `policy_unreadable` (degraded): `policy.yaml` is refused (broken, another character set, or it loosens a limit that must not be loosened), so every command that needs it refuses and a daemon can't start; `ninshubur stop` still works. A daemon already running keeps the policy it started with. The line doesn't say why, because `/healthz` shows it too and the reason quotes your file: `ninshubur check` says it.
- `stop_file` (stopped): the global STOP file or the explorer's own exists.
- `explorer_idle` (degraded): the explorer read no page for more than 3 awake hours while URLs wait that it may read now. A URL whose site had its pages for the day, or whose order is paused, finished or out of pages today, is held back on purpose and does not count; the hours start at the last page, at the last run that had nothing to read, or when the oldest such URL was queued, whichever is latest. URLs do count when only tries that got no answer hold them back (as for `ninshubur uptime`), or when the file of their order is refused; the reason then says so.
- `cannot_store` (degraded): the disk of the data folder has less room than one tick of the daemon can write (about 213 KB and 4 KB for each source), so what a site answers can't be stored. It is looked up when you ask, because a daemon on a full disk can't write it down. Free some space and the daemon goes on by itself, within an hour. The same line comes when a running daemon can't write to its data folder, such as on a disk that turned read-only; a copy you only look at gets no alarm.
- `daemon_stopped` (degraded): the daemon ran in this data folder and has given no sign for more than 30 minutes in which the computer was awake (for more than three ticks, when `scheduler.tick_s` is longer than 10 minutes). Time asleep or off does not count, and after a start the 30 minutes begin anew; on Windows sleep can't be told apart, so the line can show for a moment after a wake, until the next tick. The line says since when and what starts the daemon again: the installed service on Linux and macOS, otherwise `ninshubur run --daemon`; when its process is still there it says that it hangs. A folder in which no daemon ever ran gets no line, and neither does a demo folder or a daemon you ended with Ctrl-C. One ended by `systemctl --user stop` or a closed terminal (SIGTERM, SIGHUP) gets none until the computer restarts; if it then stays away for 30 awake minutes the line comes, since a service should have come back. `kill` and `pkill` send the same signal, and so do some programs that free memory, so a daemon they ended is taken for one you stopped. Starting the daemon ends that silence at once, before the config is read: a restart that fails, on a config that doesn't load for one, is reported 30 awake minutes after its first try. Two failed starts are not seen: one that breaks before Ninshubur's own code runs (a damaged installation), and one that can't write to the data folder. When the data folder isn't there at all (a drive that isn't mounted, another `NINSHUBUR_HOME`), `health` finds no daemon in it and says nothing about one. After an update from a version without this line, it says nothing until the daemon was started once. Only Linux tells two starts of the computer apart, so on macOS a daemon ended by a signal gets no line until it is started again. Windows ends the scheduled task without telling the daemon, so there the line comes after such a stop too. Outside Linux it can't always tell a stopped daemon from one that hangs, and then says so. `ninshubur health --no-daemon` ends the line for a daemon you do without, until one is started again; removing the service with the installer does the same.
- `clock_jump` (degraded): the clock was more than 4 days ahead of the daemon's last tick. Either the daemon was off that long, or the clock is wrong. The daemon fetches nothing until it has run for 10 minutes, then goes on by itself; it goes on at once when the clock goes back. The minutes add up over pauses, so a computer that is on for 5 minutes every 5 days fetches in about every third session. `ninshubur run` fetches at once.
  What goes by age (the retention sweep, a review that lapses, a suggestion that expires, an order's rule "stop after N days", for which the explorer keeps its own count) is slower to trust a new time, also after a night off, and without a line here. It is judged by the last time that was sure. A new time is sure once the clock has run for one hour without a break (three hours when it is more than 4 days ahead), or, on a computer that is only ever on for less, once a second session at least 20 hours later has run for two minutes: then the earlier session's time is sure. Such a computer deletes and stops late. In tests with an invented clock a deletion was 2 days late for 5 minutes a day, 14 days for 30 minutes once a week, and up to 15 days for 5 minutes every 5 days. An unset clock at start (an old date until the time server answers) does not slow this. After a clock was set right, or a crawl that took over an hour, the sweep can come up to an hour later too. A clock that is wrong in two sessions a day apart, or for those hours on end, is believed. The daemon goes back to an earlier date by the same two ways: three hours without a break, or two sessions at least 20 hours apart. `ninshubur run` and the commands that delete on your order never wait.
- `clock_was_ahead` (degraded): the clock went back by more than 4 days, and by the later date, which the daemon had come to believe after a jump of more than 4 days, it had deleted something or stopped a source. The line says how many days, how many person records, held items and saved pages were deleted, and how many sources were stopped. If it was the later date that was right, set the clock right. It is said for two weeks. A clock that is only set back, a jump of 4 days or less, or a wrong date that cost nothing gives no line.
- `source_stopped` (degraded): an enabled, admitted source is quarantined, past its review (a page source of `gold build` too) or broken, or its trust block or its hosts changed since its last `ninshubur sources test NAME`, a renewed review among them, so nothing is fetched from it. A source that was never tested is not named. The line names each such source (the first 20 of each kind) and the command that starts it again. A source paused with `ninshubur sources disable NAME` is never named, so pause one you don't need.
- `source_failing` (degraded): an enabled source is asked and gives no good answer (errors, time-outs, refusals, answers that can't be read): at least its last three runs, the first of them a day ago or more, or its last two, the first a week ago or more, awake time only; a pause starts the count anew. The line names each source with its number of runs and the code of the last one, and it ends with the next good run (`ninshubur run --source NAME` doesn't wait for it). One failed run, or a source where only some addresses fail, is not named. Of `event_sites`, where each event is another site, dead sites raise no alarm while another site still answers (a past event's site, read once, counts for 30 days; a single dead site never raises one if any other was read), or when every event is over and nothing is asked; `ninshubur sources review NAME` lists the sites that failed. A site that failed three times is not asked again: once it is well, `ninshubur sources review NAME --clear-event UID` and then `ninshubur run --source NAME` read it, and one good answer ends the line.
- `ticks_failing` (degraded): the daemon runs, and three or more of its ticks in the last day failed (the database can't grow, or a tick raised) over ten minutes or longer, the last within an hour, with no tick that worked since.
- `source_suspect` (degraded): an enabled source is `suspect`, so what it brings is held. A source that is recovering from a cut page is said only when new items wait or it has not recovered in a day; after a day it also names `sources review --clear`.
- `source_overdue` (degraded): an enabled, admitted source is overdue by more than two of its intervals, awake time only. The time counts from when the source could first run, if that is later than its due time: its admission, or the end of a pause, a quarantine or a lapsed review. The page sources of `gold build` are never overdue, since no run asks them.
- `address_gone` (degraded): an enabled source has an address that answered 401/403/404/410 five times in a row and is no longer asked (the line `status` prints; it stays until a person clears the source or the address leaves the config).
- `feed_unread` (degraded): an enabled feed source leaves a feed out for its encoding or size (see Feeds above); it stays until that feed answers well or leaves the config.
- `source_failed` (degraded): the last run of an enabled source raised, most often because one of its `params` can't be used. An error of the computer itself (a full disk) is not counted against the source, which stays due: the daemon asks no site for 5 minutes, then tries again, and waits twice as long after each further error, up to an hour (`disk_full` or `store_error` in its heartbeats; with no room at all the heartbeat can't be written either, and `cannot_store` says it). `ninshubur run` doesn't wait. The line names the source and, where it can be told, the setting, never its value. Only that source stops; it backs off like any failing source, and `ninshubur run --source NAME` tries it again. A source that can't even be set up (an adapter this version doesn't have, a `params` key that isn't text, a list as a `trust` field) gets the same line.
- `handoff_unread` (degraded): explorer hand-off files hold whole lines main has not read for more than 15 awake minutes (skipped when `explorer.read_inbox` is false).
- `lock_expired` (degraded): a `*.lock` file in the data folder is older than the 10-minute lease.

While a STOP file exists only its row is shown, since everything else is stopped by design. "Awake" time is elapsed time minus the stretches the heartbeats show as suspended, offline or off; before the first heartbeat it is plain elapsed time, so the first hours after an upgrade can read as a stand-still the machine only slept through.

**`/healthz`** answers `{"ok": true, "name": "ninshubur", "version": …, "state": …, "since": <epoch seconds or null>, "why": [{"code", "text", "since"}]}`. `ok` is true while the page process answers; `why` is empty when `state` is `ok`, holds at most 5 rows, and carries no page text and no URL (an `address_gone` row names one address as host and path, without its scheme; a `feed_unread` row names a feed by its host and a short mark). A reader that knows only `ok`, `name` and `version` keeps working. If the health check itself fails, the answer is `degraded` with the code `health_unreadable`. The page shows a banner above its notices for `degraded` and `stopped`, with the reasons and since when.

**`ninshubur uptime --days N`** (default 7) prints, for the daemon and the explorer separately, the share of due cycles that worked, `n` (worked plus lost) and the hours excused. Older daemons beat once per tick, after the crawl, so a crawl longer than a tick and a half left a stretch with no beat; for such a stretch of at most 10 minutes, each period that holds a line of `logs/fetch.jsonl` (not a look) is credited as a worked cycle, at most the cycles the stretch is missing. The credited cycles are counted in the share, said in its line and printed on their own line (`credited`, with the share without them); `--json` has them as `credited`. A stretch with no fetch-log line stays lost. A beat that was due and did not work (a STOP file, a tripwire, a quota, an error) is a lost cycle; so is every cycle that should have run while the machine was awake and has no beat at all. A beat with nothing due, or one that found the machine offline, is in neither count; an explorer run whose sites had their pages for the day, or whose only order is paused, had nothing due. A run whose requests all went unanswered (`no_answer`) or got only server errors (`server_error`) did not work, and the runs after it stay due, and lost with the same reason, for as long as only those failed tries hold URLs back and no run worked earlier that UTC day (a site stopped for it counts only when at least two sites were silent since the last answer, or no other site ever answered); so do runs while URLs wait for an order whose file is refused (`order_refused`). Runs of versions before 25 Dec 2026 did not record that difference: those that read nothing and gave no reason stay lost, and a `not sure` line says how many there are (`unsure_runs` in `--json`). A pause is in neither count either: a stretch of at most 10 minutes (the watchdog's limit below, so the daemon was alive) with no beat, whose next beat found nothing due. Nothing waited, so no due cycle was lost; the report prints the pauses on their own line (`paused`: how many ticks, in how many pauses, how long) with each one's cause, the slowest step of the tick that ended it (`reload`, `due`, `crawl`, `decay`, `explorer_inbox`, `sweep`, `embed`, `suggest`, `clock`), `between ticks` when that tick was quick, or `not recorded` for beats written before 21 Dec 2026. Each daemon beat carries those step times (`took_s`, `slow`, `slow_s`). A stretch with no beat that is not a pause or credited is lost, with the reason `no_beat`. Time the machine was suspended, offline or off is excused and printed beside the number, and so is the time a clock set forward added (Linux). Once such a clock is set back, the time the daemon ran under it counts as lost, because its heartbeats carry the wrong dates. An explorer run that found no network excuses the explorer for the hour before it, never the daemon and never a time the daemon was online; such a contradiction is printed as `not sure`. The count starts at the first heartbeat in the window; a stream that was already silent when the window opened, for more than 10 minutes (the explorer: an hour and a half), is counted from the window's start, so one that is dead for the whole window shows 0% and `no heartbeat since` its last one (`silent_since` in `--json`). When neither has written anything for the last hour and a half or more, those cycles are lost and a `not sure` line says that a machine asleep all that time would look the same. The hours before a restart of the machine are lost until something is written after it, and then excused: a machine that was off and one that was on with nothing of ours running look the same, so a `not sure` line says so while they are lost, and names the longest stretch, if it is over 24 hours, once they are excused (`restart_hours` in `--json` has all the hours). A stream last seen more than 35 days before the window is named with its last heartbeat and has no share. `--json` prints the same numbers, with `paused` per stream and the `pauses` list.

**The watchdog (Linux).** `deploy/linux/install.sh` gives the daemon's unit a 600-second watchdog. The daemon pings it after every tick that is not a lost cycle: one that worked, one with nothing due, one that found the machine offline, one that waits out a full disk (also when there is no room for the daemon's own first write; a daemon that starts on a disk with no room at all can't open its database and ends), or one where a manual `run` held the crawl. A daemon that misses 20 ticks in a row (each failed, or stalled mid-crawl) or hangs is killed by systemd, which writes where each thread was stuck to the journal and starts it again 30 seconds later, so `uptime` loses at most about 20 cycles to one fault before the restart. `journalctl --user -u ninshubur | grep -i watchdog` shows each kill. If you change `scheduler.tick_s`, the daemon asks for 20 of its ticks instead. Rerun `deploy/linux/install.sh` to add the watchdog to an installed unit; macOS and Windows have none.

**`ninshubur uptime-backfill`** (run once; preview by default, `--write` keeps it) fills in the explorer's days before its first heartbeat. It reads `explorer_frontier.fetched_at` (read only) and makes one reconstructed beat per whole UTC hour: an hour with a page tried worked, also when the try failed; an hour with none while a URL was waiting (not dropped) is a lost cycle; an hour with nothing waiting is not counted. The beats go to `logs/beats-reconstructed/explorer.jsonl`, never into `logs/beats/`, and a re-run replaces that file. `ninshubur uptime` then prints them on their own line, marked `RECONSTRUCTED, not heartbeats` (and under `reconstructed` in `--json`), never added to the real count. The frontier cannot say whether the machine slept or was off, so every reconstructed hour counts as awake and its lost count is an upper bound. There is no reconstructed daemon count.

## 8f. How well is it doing? The score

**`ninshubur score --days N`** (whole UTC days ending today, 1 to 35, default 7; heartbeats are kept 35 days) prints counts from this data folder, each with its `n`: explorer pages read (a failed fetch is not a page) and the days with at least one; bytes read against the explorer's `daily_bytes`; requests lost (a request with an error code or an HTTP status of 400 or more) for the explorer and the daemon, in total and by cause, as `k of n` with the Wilson 95% interval (the explorer's soft-404 probes, its one request per site for `/ninshubur-probe-<16 hex>`, are not requests: they are left out of these counts, of the bytes and of the losses, and have a line of their own: how many were asked, how many a site answered 404 (the answer a site with real 404s gives), how many 2xx or 3xx (the site is stopped, and the frontier counts it as `soft_404`) and the rest by cause; each daily row and `--losses --json` carry the same `probes` object; a request that failed as a run found this machine offline (no answer came back, and the run's heartbeat said offline within 60 seconds) is not a request either, because the run charged no site for it: such requests are left out of the counts and the losses and printed on an `offline` line when there are any (`offline_requests` in the JSON); the daily rows are computed from the fetch log, so days from before this change are counted the same way); URLs waiting, on how many sites, and the age of the oldest; records written to the hand-off folder per 100 pages (the hand-off keeps 14 days of files, so an older day shows `pruned` and the rate covers only the kept days); the median time from an item's publication to Ninshubur first storing it, where an item carries a publication time; and the uptime of `ninshubur uptime`. A share of fewer than 20 requests or cycles gets no interval and says so. It then prints one line per day.

It also stores today's row in `score/daily.jsonl` (counts only, no URL); running it again the same day replaces that row, so there is one row a day. `--no-store` prints without writing. Past days are computed from the data again each time; only the URLs waiting, which no table can look back at, come from the row stored that day, and show `n/a` where there is none. A database that is there but cannot be read (damaged, empty, locked for over 30 seconds, or without a column this version needs) is not a day with nothing in it: the command, also with `--losses`, prints one line saying which database could not be read and why, stores nothing, so the day's earlier row stays, and exits with 1; the Performance tab shows the same line. No database yet is still counted as zeros.

**`ninshubur score --losses [--json]`** ranks the causes of loss by cost and reads only. A cause is the code a request failed with, named by the stop table (`ninshubur/stopcodes.py`; a code the table lacks is shown as it came and with class `none`; a gate's refusal keeps its own code, as `refused:<code>`), an explorer run that did not work and the code it gave, or a stretch with no heartbeat (`no_heartbeat`, not a stop code). Cost is in pages lost: requests (explorer or daemon) that brought no page, plus runs lost before any request times 20 (the pages a timer run may read; an upper bound), plus URLs dropped for good when a site was stopped for that cause. A run whose requests all failed is counted once, through its requests, and its line says so. URLs dropped by an environment stop go back to the queue when the site reopens, so they are shown but not counted in the cost. A site whose probes got no answer reopens only when the last one failed on the way there (a timeout, a name that did not resolve); after a refusal, such as by robots.txt, its URLs are dropped for good and counted. Each cause prints its class (safety or environment), where it is raised, and the parts of its cost with their n. The ranking is the same on every run of the same data. The soft-404 probes are printed under it as a note that costs no pages, and so are the requests made while this machine was offline, when there are any.

The cycles missed between two heartbeats are lost on the days they fell due, unless they make a pause, so the days add up to the total above them. Two explorer runs that both recorded when they began are measured from start to start, so a long run that ends late is not a missed one. Time in which the machine was off, asleep or offline is excused on both sides of a midnight, by the same rules as in `ninshubur uptime`; the beat after a night is what says so, so until the daemon has beaten again the hours it was asleep still show as lost; a night switched off is known from the machine's own start in that beat (Linux). When the daemon died and the explorer went on, the daemon's cycles are lost up to the last run that saw the same start of the machine. Runs of versions before 25 Dec 2026 did not record it: there they are lost for as long as the runs were at most an hour and a half apart, and a longer gap counts as the machine being off. A day the machine was off from start to end has no uptime, and neither has a day before the first heartbeat. A day the heartbeats began on counts from its first beat and says so.

What the score does not show: it counts this installation only, the daemon's requests are not pages (they are in the cost because each is a fetch that brought nothing), and "records" counts hand-off lines, not checked facts. The page's **Performance** tab (`#performance`) shows the same day-by-day table and the same ranking for 7, 14 or 30 days, from `GET /api/score?days=7|14|30` (the page's token and Origin checks, reads only, counts and stop codes with no URL).

## 8d. Prompts and results from the page

The page has six tabs, picked at the top or by the address: `#overview` (the default, section 8b), `#crawler` (section 8c),
`#prompts`, `#results`, `#orders` (the orders of `ninshubur order`, sections 6h to 6n) and `#performance` (section 8f). Prompts edits a profile's question, tries the edit on companies you already decided and shows the guardrail keys
read-only; Results lists every company once with its grade and evidence, lets you accept or dismiss, and carries the source
scorecards. Both draw from the routes below, which also work on their own. Every route needs the page's token and refuses another
`Origin` (a write needs the page's own), answers 421 to another `Host`, and every write shows a preview that writes nothing before it takes effect.

### Editing a profile's question

`GET /api/qualify?profile=NAME` returns the profile's `qualify:` block (section 6c) and a hash of `profiles.yaml` as it is now.
`POST /api/qualify/preview` with `{"profile": NAME, "block": {...}}` checks the new block with the loader's own rules (an unknown
key, a question shorter than 10 characters or a label list of the wrong length is refused with the same message
`ninshubur qualify` would give) and returns a diff of the file. Nothing is written. `POST /api/qualify` with the same body plus
`"confirm": true` and `"expect": <the hash the preview returned>` writes it; when the file changed since the preview it refuses
(409) and asks you to preview again. The page also sends `"saved"`, the block your edit started from, with both calls. When
another tab or an editor saved a different question for that profile by then, the answer is 409 with the block the file holds
now; your edit stays in its boxes, and you compare it with the saved question or discard it.

The write replaces only that profile's `qualify:` lines. Every other byte of `profiles.yaml` stays as it was: comments, other
profiles, an `icp:` block. When the block can't be found safely (YAML anchors, a flow-style `{...}` block, a duplicate key)
it refuses instead of rewriting the file. Before the write, the old file is kept in `backups/profiles/`, and one line goes to
`logs/profiles.jsonl` with the profile, the time and the file's hash before and after (never the question's text).
`POST /api/qualify/undo` (preview, then `"confirm": true` and `"id": <the change the preview returned>`) puts the previous file
back byte for byte. It refuses when the file was edited by hand since, or when another change came after the one the preview
showed. The dialog names the profile, because the last change can be to another one than you have open.

A running daemon (`ninshubur run --daemon`) notices the changed file on its next tick, by its modification time and hash,
and loads the profiles again: `profiles_reloaded` in `logs/policy.jsonl`. When the new file doesn't load, it keeps the
profiles it had and writes `profiles_reload_failed` with the loader's message.

### Try it

Try it asks an edited question before you save it. `POST /api/tryit` with `{"profile": NAME, "block": {...}}` says which
five companies it would ask about, out of how many, and which model. By default they are companies you already decided
(accepted or dismissed, about half of each when both exist), so each answer can be set against your decision; when fewer than
five are decided the rest are other companies with evidence. `"samples": "any"` draws from every company with evidence
instead. The draw uses a fixed seed, so the same five come back each time while the companies stay the same. With
`"confirm": true` it returns a link that works once, within 60 seconds: `GET /api/tryit/stream?ticket=...` sends one JSON
line per company as each answer arrives, with the company, the label, the model's reason, the model, tokens in and out,
milliseconds, your decision (`decided`) and whether the answer agrees with it (`agrees`: the profile's first label for an
accepted company, any other for a dismissed one).

When the edit differs from the saved block, each line also carries the saved block's answer (`saved`) and whether the two
differ (`changed`). The saved answer is the one stored in the database when it was made by the same model, question and
evidence; otherwise the saved block is asked too. `"compare": false` skips the saved answer. `"only": KEY` asks one company
again (the page's ↻ on a row); on the page that one-row ask confirms without a dialog, because it is at most two calls on the
local model and saves nothing. The page tints changed rows, can show only those, and sums up how many answers agree with
your decisions under each version; five companies is a quick check, not a measure.

- It uses `llm.local` only; `"slot": "router"` or `"cloud"` is refused (403). Remote models stay with `ninshubur qualify --slot`.
- It saves nothing: no `qualifications` row, no budget row, nothing in the database. The usual text-free line per call
  still goes to `logs/llm.jsonl`.
- If the model named in `llm.local.model` isn't installed, one line says which model is missing and that `llm.local.model`
  names it. Nothing is pulled for you.
- One try at a time; a whole try stops after 120 seconds with one `timeout` line.

### The Results view

`GET /api/results?profile=NAME` returns one row per company that has an untainted hiring posting: its name; a paragraph
built from its postings (how many, when, on which sources, roles, places, teams, the start of the newest posting); why it
was suggested (the suggestion's kind, reasons and evidence fields); confidence; the estimated value and cost in dollars
(estimates, from the same formula as `ninshubur suggest`); the latest qualify answer with its model and reason; the held
reason; the status (open, accepted, dismissed, done, or not suggested); and the sources behind it. Every crawled string has
contact details and links taken out, and the page draws it as text.

Each row also carries its stored items (the newest 12, with source, tier, title, place and day; `items_total` says how many
there are), the number of independent sources behind it (`independent`: two items are copies of one post when they share a
link, host and path, or the same title and opening text; each post counts once, for the site where it was seen first, and
sources on the same site count as one), and a two-part grade (`grade`, described in the
table below). `?window=7`, `30` (the default) or `all` sets the scorecards' window; `labels` lists the profile's qualify
answers, the first being the yes answer. On the page, a row opens its evidence with ▸ or Enter.

`POST /api/decide` with `{"suggestion": ID, "decision": "accept" | "dismiss"}` previews what the decision records and which
sources' scorecards it feeds; with `"confirm": true` and `"expect": <the status the preview returned>` it records it exactly as
`ninshubur accept ID` or `ninshubur dismiss ID` would (the same calibration counters, and the calendar feed is written again),
and refuses (409) when the suggestion changed since the preview. When only the calendar file can't be written, the decision
stands and the answer says so, with the reason; the next decision writes the whole file again. On the page, a focused row takes `a` and `d`.

### Source scorecards

The same answer carries a scorecard for every source over the last 30 days. Each value comes with `n` (how many things it
counts) and `window`; each share also has `k` (how many of the `n` count as a success) and a 95% Wilson interval (`low`,
`high`), which stays meaningful at small counts. Settings (tier, reputation, health) have no `n` and the window `now`.

| Column | How it is computed |
|---|---|
| Tier (`tier`) | The source's tier from config.yaml (0 = authoritative, most trusted, to 3 = user-generated, least); a setting, not a count. |
| Reputation (`reputation`) | The source's reputation now, 0 to 1: it rises a little with each clean document and falls with taint, schema drift and integrity events. |
| Grade (`grade`) | Grade, after the Admiralty code. Letter: the low end of the source's 95% agreement interval, A from 80%, B from 60%, C from 40%, D from 20%, E below; F under 5 decisions, can't judge yet; n is the decisions, in the window. A company takes the best letter among its sources. Number: 1 confirmed by two or more independent sources, 3 one source only, 6 can't tell (no usable item); 5 (contradicted) is not given, because nothing records one source contradicting another. |
| Health (`health`) | The source's health now (ok, suspect, broken, quarantined, disabled) and the reason the crawler last gave for it. |
| Fetch success (`fetch_success`) | Fetches that answered 2xx or 304, divided by all fetches of the source in the window, refused and failed ones included. |
| Parse success (`parse_success`) | Documents that parsed clean, divided by all documents parsed, since the source was added (a running count with no per-day record). |
| Taint events (`taint_events`) | Taint events recorded for the source in the window (one per flagged document, dropped item or new medium-taint batch). |
| Quarantines (`quarantines`) | Rows the source added to the quarantine table in the window. |
| Freshness (`freshness`) | When a fetch of the source last brought changed content, at any time; n is the changed fetches in the window. |
| Yield (`yield`) | Items first seen in the window, then suggestions created in the window that cite one of them, then the ones of those accepted. |
| Agreement (`agreement`) | Of the suggestions citing the source's items that you decided in the window, the share you accepted (accepted or done, divided by accepted, done and dismissed; your latest decision counts). |
| Corroboration (`corroboration`) | Of the suggestions created in the window that cite the source's items, the share backed by two or more independent sources: different sites, with copies of one post counted once. |

Agreement needs at least 5 decisions; with fewer it says "not enough decisions yet" and shows no share. Decisions come
from your accept, dismiss and done on suggestions, traced to a source through the items each suggestion cites, across all
profiles; the `accepted` and `dismissed` columns of `source_stats` are not used.

Most reliable: shown only when one source's 95% intervals on fetch success and on agreement both lie wholly above the runner-up's (the next source by agreement, among sources with 5 or more decisions). Otherwise no source is marked, and the answer says why.

## 8g. Evaluation sets: gold pages

An evaluation set pairs a page with the value a source's own API gave for it, so an extractor can be scored against something. The commands: `ninshubur gold sheet` and `gold check` (a blind check of the API values by a person), `gold build` (fetch each sampled record's page) and `eval-extract` (score the baseline extractor offline).

**`gold build` saves whole pages.** It is the one command that keeps a page's text on disk (guardrails row G64). A page may show a person's name. So:

- **Where.** Only inside `gold/` in your data folder (`~/.ninshubur/gold` by default). `--out` (or, with no `--out`, the folder the sample sits in) that does not resolve inside it, links followed, is refused with exit 2 before anything is asked, and the message says where pages may go. Put the sample in a folder under `gold/`, for example `gold/set1/sample.jsonl`, and run `ninshubur gold build --sample ~/.ninshubur/gold/set1/sample.jsonl`. Files are readable by your user only. An `--out` with a folder called `pages` anywhere in its path (each run keeps its pages in a folder of that name), or a `pages` folder that is a link, is refused with a message saying what to rename. `eval-extract` writes its disagreements file (it holds text taken from pages) only inside `gold/` too, in a file whose name ends in `disagreements.jsonl`; any other place is refused with exit 2, and `--no-save` prints without writing.
- **Which sites.** Only through a source you admitted. There are four page adapters, `page_arxiv`, `page_ted`, `page_ashby` and `page_greenhouse`, one fixed host each, Tier 3. With no admitted source for a host, `gold build` sends nothing for it, prints the `ninshubur sources add gold-... --adapter page_...` line to run (owner, terms and licence are yours to fill in; read the site's terms first) and exits 2. `config.example.yaml` has a commented example. The checklist (H1 to H8) reads the one page you name in `--param probe_url=...`, once. The daemon and `ninshubur run` never fetch these sources; `run --source NAME` says so.
- **What it spends.** The data folder's own byte budget (`ninshubur budget` shows it) and its `logs/fetch.jsonl`, one line per page asked for (robots.txt reads in `logs/requests.jsonl`), named by the admitted source. It does not take `crawl.lock`: like `look` and `lookup` it asks one page at a time per host, and the shared clock spaces it with a running crawl.
- **How long.** 90 days (`retention.gold_pages_days`; your `policy.yaml` can shorten it, never lengthen it). The sweep deletes older pages (and an older disagreements file) and marks the pair lines `removed: retention`; the next `gold build` asks for those records again. The sweep runs once an hour in the daemon, at a `ninshubur run` when an hour has passed, and at the start of every `gold build` that is not a `--dry-run`, before it saves anything; where none of these runs, pages stay until one does. A folder under `gold/` the sweep can't read is named: `ninshubur run` prints `NOT SWEPT` with the folders and goes on, the daemon logs how many in `logs/policy.jsonl` (no names), and `gold build` prints `NOT SWEPT` with the folders and exits 2 before it asks for anything. When another gold command holds the gold lock for more than 30 s, the sweep deletes nothing there and says so (`ninshubur run` prints one `NOT SWEPT` line; `gold build` prints `NOT SWEPT` and exits 1 before it asks for anything), and the next sweep tries again. `eval-extract` and `gold check` say how many saved pages are gone and leave those records out.
- **Forgetting.** `ninshubur forget person|company NAME` deletes every saved page that shows the name, and `gold build` never asks for those records again. This holds while a build runs: one lock on the gold folder (`gold/.lock`) is held by the build while it checks a page against the forgotten list, saves it and writes its line, and by `forget` while it lists and deletes pages, so a page is either checked after the name was listed and not saved, or saved before `forget` looks and deleted by it. `forget` also marks the pair line of a record whose page address or API values name it (a job board's address holds the company, `/quillfeather-works/...`), a failed fetch too, and deletes its page; the line then holds no address and no hash of it. A disagreements file that shows or names the name is deleted whole. `eval-extract` writes its disagreements file under the same lock, from the pairs as they are then. Before it asks for a page, `gold build` checks the record's address and API values: a record that names someone forgotten (`/quillfeather-works/`, `/quillfeatherworks/`, `/quillfeatherworks-group/`, or `/obrien-works/` for "O'Brien Works") is not asked for, gets no pair line and is counted in one line of the summary. A page that shows a forgotten name (at any number of words of its raw or visible text, found by the same code `forget` deletes by, case and a dotted capital I ignored, a company's name also without its legal form, "GmbH & Co. KG" too, so a name only in a `title` or `alt` attribute counts too, and "H&M" as well as a five-word name) is not saved; while a name is forgotten, a page whose text is over 1 MB, or over 60 000 words counted as the check splits them (punctuation splits words), is not saved either, because the check is not made on it. Not covered: a name written in another order, and a name an older version put on the forgotten list, which is looked for as 1 to 4 words until you forget it again. `forget` does not edit your sample file; when it sits under `gold/` and shows the name, or the name as an address writes it, `forget` names it in a `WARNING` line, because a sample keeps every API value of its records.
- **When `forget` can't check.** If another gold command (a build's save, the sweep, `eval-extract`) keeps the lock for more than 30 s, `forget` reads and deletes nothing under `gold/` and prints `NOT CHECKED: N saved page(s) under <gold folder> were not read, because another gold command held the gold folder's lock …; they may show the name, and none of them was deleted. Run the same forget again when that command ends, or delete <gold folder> by hand`. With no page saved yet it still says `NOT CHECKED` and exits 1: the command holding the lock may be a build about to save one. A page or folder it can't read is left, counted and (a folder) named the same way; so is a `pairs.jsonl` it can't read, and one with lines that are not pair lines has its other lines checked and those left as they are, named by their numbers (`NOT CHECKED: <file>, lines N, M, …`). In each case the name is still on the forgotten list and its stored rows are gone, and `forget` exits 1; run it again once the cause is gone.
- **One build per folder.** A second `gold build` into a folder where one runs refuses at the start with exit 2 and names the holder and its mark (`<out>/.build.lock`): run it again when that build ends, or delete the mark if no build runs. The mark of a build that died, or one nobody renewed for 10 minutes, is taken over. A build of another sample into the same folder keeps the lines of records outside its sample.

**Exit codes.** 0 when it finished; 2 when it refused (a folder outside `gold/`, a source nobody admitted, another build running into the same folder, a sweep that could not read a folder, the STOP file, whether it was there before or appeared during the run: then the summary's first line says the run was cut short and the records not reached were not asked for); 1 when a source ended on an error such as a full disk: the summary names the error, the records it had not reached say so, and the other sources finish. A page whose final address after a same-site redirect is not a page address of its source is not stored, and its pair line says `final_url_shape`. `requests` in the summary counts page requests that went out: a refusal made before sending (a spent budget, robots.txt on the page's own address) is counted under `refused`, not `requests`; every request of a redirect chain counts (a page reached after one redirect is two requests); a redirect whose target robots.txt refuses counts as one request (the one answered with the redirect) and one refusal. robots.txt itself is not counted. The pairs file, the summary, the sheet and the `eval-extract` disagreements file are readable by your user only.

Pages saved by an earlier version sit wherever `--out` pointed. Under `gold/`, the sweep and `forget` reach them at any depth, also in a folder that an older version made under a folder called `pages`; outside `gold/` neither reaches them: move the folder under `gold/` (the pairs file and its `pages/` folder together) and they are covered.

## 9. Moving it to a shared machine

The folder `~/.ninshubur/` holds everything Ninshubur stored. To move: install on the new machine (section 1),
copy the folder, and also the `.env` in the folder you cloned and any file that `NINSHUBUR_CONFIG` or
`NINSHUBUR_PROFILES` names, if you use them. Then run `ninshubur check`, install the service. Keep the folder private (the
Linux and macOS installers set 0700). Once licensed person data is enabled (Apollo, HubSpot; a later phase),
treat that machine like the CRM: disk encryption, no shared logins, backups handled as CRM
exports are.

## 10. What it costs

- **Money:** nothing by default. The paid model slots (router and cloud) are off, each behind its own
  switch and under the daily caps in `llm.caps`, and every spend is written to `ninshubur budget`.
- **Machine:** a run with nothing due takes about a second, one that fetches as long as the sites and the pause between requests
  need (section 2); about 40 MB of memory; the database grows by
  a few MB per month. Bandwidth is a few MB per day.
- **Your time:** the real cost. A first pass over a day's queue is 15 to 20 minutes;
  `suggest --plan` fits it to the time you have. Each source needs a few minutes of re-review every
  60 to 180 days, and fetching stops automatically when a review lapses.

- **Models:** nothing is sent to a model unless you run `ninshubur qualify` (section 6c) or `ninshubur embed`,
  press Try it on the Prompts tab, or turn on `relevance.embeddings`. The local model is free; a remote one (`qualify`
  only) needs `--max-usd`, and `--dry-run` prints the estimate first.

## 11. When something looks wrong

| Symptom | Where to look |
|---|---|
| "refusing to run" | the message names the line in the config or policy file, or the key and what it may hold |
| a source shows `suspect` or `quarantined` | `ninshubur sources review <name>`; `--clear` after reading the reasons |
| a source shows `paused` | someone ran `sources disable`; `sources enable <name>` resumes it |
| "has no current admission record" | `ninshubur sources test NAME` (or `sources test --all`); a changed trust block needs a new test |
| a source shows `review_overdue` | re-check its terms, update `reviewed_at` in its trust block, then `ninshubur sources test NAME`; it fetches again with the health and reputation it had, and a quarantine stays. The date must be later than the one that lapsed; when `ninshubur health` says there is no later date, `ninshubur sources review NAME --clear` starts it too, at a cost in reputation |
| refused with `robots.txt on <host> answers 401` | the host hides robots.txt behind a login; after reading its terms, set `robots_reviewed_status` in the source's trust block (section 6) |
| refused with `robots.txt on <host> disallows <path>; if you have read the site's terms ...` | the site disallows that path for every crawler; only if its terms invite programs to use it, record `robots_reviewed_paths` and `robots_reviewed_terms_url` in the source's trust block (section 6). The line is not shown when robots.txt names Ninshubur or the host is not one of the adapter's own |
| refused with `robots.txt on <host> disallows <path>` for a URL an older version fetched | robots.txt is now matched as RFC 9309 says (the longest matching rule decides, `*` and a closing `$` are wildcards, the query counts), so a rule the old reading missed now applies; the site's file decides and there is nothing to set |
| a source shows `broken` | one of three things: five failed runs in a row, the latest with a 401/403/404/410 from an address it plans, from a link found in a page, or from an address still waiting out its refusal (the reason says `5 consecutive 401/403/404/410 responses` when every failed run was a refusal, else `5 failed runs in a row, 4 with errors other than 401/403/404/410 (the latest refusal 403)`; this is the rule the crawler had before addresses were counted one by one, and it holds whatever mix of errors came between; a gone address no longer counts, it is not asked); every address it plans answered 401/403/404/410 five times in a row; or links found in its pages (follow-ups) were refused with 401/403/404/410 in five runs in a row (the reason says `follow-up pages refused: 403 on 5 runs in a row`, and `health` names it); the URLs or the service changed, or the site said no. Fix the config, then `ninshubur sources review <name> --clear` |
| a source shows `1 of 24 addresses gone` (in `status`, on the page, in `health`) | that address answered 401/403/404/410 five times in a row and is not asked again by a run, `look` or `lookup` (a `sources test` still asks it), while the source's other addresses run as usual; before that it waited, twice as long each time, and the crawler's own runs did not ask it early (`look` and `lookup` still ask an address that waits but is not gone, as before); remove it from the config, or after fixing it run `ninshubur sources review <name> --clear`. The policy log has one `address_gone` line when it went and one when it was cleared or left the config |
| nothing fetched | `ninshubur run --force`; check `~/.ninshubur/logs/fetch.jsonl`, where a network error carries its reason in `detail` |
| something was refused | `~/.ninshubur/logs/policy.jsonl` has the reason and the rule |
| the queue is empty | `ninshubur profiles check`; the profile may lack the fields a kind needs |

`~/.ninshubur/logs/fetch.jsonl` has a line for each page the crawler asks for: address, status, bytes,
duration. robots.txt reads and followed redirects are in `logs/requests.jsonl` beside it, and the explorer's requests (`order try`'s too) go to
`explorer/logs/fetch.jsonl` in the same folder.

## What it will not do

Log into anything, solve CAPTCHAs, bypass paywalls, use proxies, scrape LinkedIn, Facebook, X
or Reddit, follow links found inside content (except an event site's speaker and sponsor pages, section 6b, and the explorer, sections 6d to 6f), store a raw page (outside the evaluation pages `gold build` saves, section 8g), send anything marked as person data
to a cloud model, or push anything anywhere without a human accepting it first. These are tested
invariants, not settings.
