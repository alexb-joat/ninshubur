# Privacy and lawful use

Ninshubur gathers business information to time outreach. It is designed so that the narrowest
lawful reading is the only reading the code can take.

## What goes over the network

Ninshubur runs on your computer. It has no server of its own and reports nothing to its author. It contacts
the addresses below, and only for the sources, commands and settings you turn on. Each of those hosts sees your
IP address, and your DNS resolver sees the host names.

Every web request carries a `User-Agent` that names Ninshubur, by default with its version and this project's issue
page as the contact address, not you; change `user_agent` in `config.yaml` to be reached yourself. No login is sent.
A cookie that a site sets is not kept and not sent back, to that site or any other. A page that keeps redirecting
until its cookie comes back is not read.

### The crawler (`ninshubur run`, `look`, `lookup`, `sources add`, `sources test`, `gold build`)

| Source | Address | What is sent |
|---|---|---|
| Hacker News | `hn.algolia.com` | the source's search words (`queries`, `show_hn_queries`), thread numbers |
| confs.tech | `raw.githubusercontent.com` | the years and topics set for the source, as file names |
| Greenhouse, Lever, Ashby | `boards-api.greenhouse.io`, `api.lever.co`, `api.ashbyhq.com` | the names of the company boards you listed |
| Workday, Eightfold, Phenom | each listed company's own careers host | the company, and the search words and location you set (Workday takes them in a `POST`) |
| Google and Atlassian careers | `www.google.com`, `www.atlassian.com` | for Google, the search words and location you set |
| openFDA | `api.fda.gov` | the ingredient names you set |
| Status pages | the status host you set for each provider | nothing beyond the request |
| Provider documents | `platform.claude.com`, `developers.openai.com`, `learn.chatgpt.com` | nothing beyond the page address |
| Feeds | the hosts of the feed addresses you listed | nothing beyond the request |
| Event websites | each event's own site, taken from the event list | nothing beyond the page address |
| `gold build` | the page of each record in your sample | nothing beyond the page address |

It also reads each host's `robots.txt`.

### The explorer (`ninshubur explore`, `order try`)

The explorer is a second program inside Ninshubur. It does nothing until you run `explore run`, `step` or `reach`,
try a page for an order, or install its hourly timer. It runs on Linux only. When it runs:

- **`explore reach` sends words from your profiles to three search services.** Topics **and keywords** of
  your profiles, and the search words of your running orders, go to `hn.algolia.com` (as a search),
  `api.github.com` (as a repository topic) and `mastodon.social` (as a hashtag), a few at each run. Don't put
  anything private there, such as a client's name. `explore reach --dry-run` shows what would be sent. The
  hourly timer runs `explore run`, which does not search.
- `explore reach` also asks `boards-api.greenhouse.io`, `api.lever.co` and `api.ashbyhq.com` about company names it found in
  job-board links the crawler had seen.
- It visits sites nobody has reviewed: those your orders or `explore queue` name, those the searches return,
  those the crawler saw linked, and links it finds on their pages. It first reads `robots.txt` and asks for a
  made-up address, to learn how the site answers a missing page. Denied hosts (LinkedIn among them) are never
  visited.

From Mastodon it reads a post's number, date and linked address, and whether its account allows being indexed and
found (`noindex`, `discoverable`), never its text or its author's name. From GitHub it
reads a repository's full name (owner/name, where the owner is often a person), which the explorer keeps, its home
page, star count and whether it is a fork or archived.

### Models

The model server you set in `llm.local` runs on this computer. `ninshubur embed` and the daemon (with
`relevance.embeddings` on) give it posting and comment titles and texts; `qualify` and the Prompts tab's try-out
give it questions about companies. `embed` and the daemon also give it the words of your profiles. Nothing else leaves the computer for a model unless you turn on the `router`
or `cloud` slot and run `qualify --slot` (see Qualifying).

**One trap:** Ollama serves its cloud models from the same local address and sends their text to its own servers.
Ninshubur refuses such a model as `llm.local.model`, before any text is sent: one with the tag `cloud` or a tag that
ends in `-cloud`, and one that Ollama itself says runs on another computer. `OLLAMA_NO_CLOUD=1` turns them off in
Ollama too.

Ninshubur's own web page (`ninshubur serve`) answers on `127.0.0.1` only.

## Person data

- **Person records** hold B2B professional fields only: `name, handle, title, company, company_domain,
  office_city, country, tz, seniority, department`. Other fields are dropped at the storage gate
  (`policy.allow_store`). Each record also has its role at the event, its source, its legal basis and its dates.
  One source makes such records today: the public speaker and sponsor pages of
  event websites (below). City level only: no street, postcode or coordinates.
- **Text is kept as it was written, except phone numbers in Hacker News comments (below), and it can hold
  anything.** The field list above does not filter the text
  of a posting or a comment. A Hacker News comment that is stored is stored up to its first 4,000 characters,
  with its author's username: a company's post with its application address, or a request for a freelancer
  with the address to reply to. If somebody wrote an e-mail address, a home address or a date of birth in it,
  that is stored too. A job posting can name a recruiter. These texts have no 12-month limit.
- **Of the comments in the Hacker News hiring threads, only those that read as a company's job ad or as a
  request to hire are stored. Some comments of private people still get through.** Everything else is dropped
  before anything is written, small talk and questions too: no text, no username, no board link. Only counts go
  to `logs/policy.jsonl` (`self_offer_skipped` for a recognised personal offer, `unclear_comment_skipped` for
  the rest); one with a suspicious code snippet also leaves hashes of its address and text, so that it counts
  against its source once. It goes by lists of words in about a dozen languages; a comment in another
  language is mostly dropped, and so is one that leaves a doubt. **This also drops real ads and requests**,
  above all short ones, those written by one person ("my shop needs ...") and many ads with words that a
  person who seeks work also uses, among them "Looking for a new challenge?", "If you want a role ...", "our users are nurses who
  need work", "we are not hiring juniors", "we help clinics find clients". The two can't be told apart by such
  words, and then the ad is given up rather than a private person's comment stored. On
  three sets of invented comments (December 2026) it stored 0 of 150 personal offers, and dropped 9 of 35 job
  ads, 4 of 11 requests and 102 of 104 other comments.
  The rule was shaped after an earlier version had been counted on the same sets, and comments written to
  get past it did: 11 of 36 in the last such try, 17 of 110 in all three. A person who writes like a
  company ("Name | Role | City | Hybrid"), or who gives an address such as `jobs@` or `hr@`, can be stored as
  one, with name and address: an offer worded exactly like a company's ad cannot be told from it. None of these is a rate for real threads. **Do not count on this to keep people's contacts
  out.**
- **Phone numbers in a stored Hacker News comment are replaced by `[phone]`.** A number of seven digits, one
  written in words and one inside most links are not seen, and now and then another number is taken for a
  phone number. E-mail addresses stay, because applicants need them. A comment
  stored by an earlier version keeps its number until it is read again as an ad or a request. Then its text and
  title are rewritten, but an old title that held the number stays in the change history (`item_changes`).
- **An upgrade removes no comment.** Offers that an earlier version missed, and the small talk it stored, stay
  with no time limit. `ninshubur sweep` finds only the offers it recognises, and no command lists the rest.
- **`keep_talk: true` in the source's `params` also stores small talk** in which no contact and no word of
  offering work is found. It is off by default. On the same sets it let 4 of 150 personal offers through.
- **Recognised comments that are already stored are kept until you delete them.** The hourly sweep never
  does. A later fetch does not update them, so an edit their author makes does not reach your copy.
  `ninshubur status` and `ninshubur run` count them. `ninshubur sweep --dry-run` lists them, the words that
  matched, the company records that would go and the number of database rows, and changes nothing.
  `ninshubur sweep` shows the same and asks (`--yes` skips the question), then deletes them with their dates,
  signals and snapshot entries and a company record read from such comments alone, and empties any suggestion
  made from them. It cannot be undone, so read the list first.
  `ninshubur forget person` deletes the recognised ones in which the name you give is found, in the text or as
  the username.
- **Sources not used.** No licensed contact provider is connected and none is built. No social network's posts
  are stored. No LinkedIn, no Reddit HTML, no Facebook, no X, nothing behind a login.
- **The explorer** drops the parts of a page that the page marks as a person, and gives no rows from a list
  that looks like a list of people. Both rules miss things: a name inside a title or a description is kept.
- **Legal basis.** Each record carries `legal_basis` (`legitimate_interest`, `contract`,
  `public_business_info` or `licensed`). The legitimate-interest assessment is reviewed and
  signed off by the operator (Alex, 2026-10-14).
- **Retention.** Every person record carries `retention_until = fetched_at + 12 months`; a new
  sighting moves the date. A sweep runs once an hour under `ninshubur run --daemon`, and at any
  `ninshubur run` when an hour has passed since the last one. The daemon judges the dates by the last time
  it is sure of, so that one wrong reading of the clock deletes nothing. After more than an hour off, it is
  sure of the new time once it has run for one hour without a break (three hours after more than 4 days off).
  A computer that is only ever on for less than that goes by two sessions: once it has run for two minutes
  at least 20 hours after an earlier session, it is sure of that earlier session's time. So it deletes late. In
  tests with an invented clock that was 2 days late for 5 minutes a day, 14 days for 30 minutes once a
  week, and up to 15 days for 5 minutes every 5 days. A session under two minutes counts for nothing.
  `ninshubur run` by hand does not wait for that. A clock that is wrong in two sessions a day apart, or for
  three hours without a break, is believed, and then the sweep deletes too early.
  The sweep deletes person records past their date with their page links, replaces their names in
  suggestion, feedback and qualify texts with `[removed]`, and deletes snapshots older than
  30 days (the newest of each source stays) and quarantine rows older than 90 days. `ninshubur status` shows
  when it last ran and what it removed. `ninshubur sweep` runs it by hand: it first shows what would go from
  the database (saved evaluation pages, below, are not counted) and asks. Run by hand, `ninshubur sweep` also
  deletes stored self-offer comments (above), whatever their age; the hourly sweep never does.
- **Erasure.** `ninshubur forget person "<name>"` and `ninshubur forget company "<name or domain>"`
  show what they would remove, ask, and then delete it: the record and its page links; for a
  company also its stored postings, signals, aliases and qualify answers, and its own suggestions
  are emptied and marked `redacted`. The name is replaced with `[removed]` in the texts Ninshubur
  wrote, by the names as stored and as typed only: forgetting "Quillfeather Ltd" leaves "the
  quillfeather summit" in a note (saved evaluation pages, below, also go by the name without its
  legal form). A stored copy of a site's robots.txt that names it, or belongs to the company's own host, is deleted
  too and read again when needed. A name with no letter or digit is refused. A salted hash of the name goes on a forgotten list, so a later crawl does not store it
  again as a person record, or for a company as that company (for a person that includes namesakes); `--lift` takes it off (for a company also the name
  with or without a legal form, and it says which forgotten names it lifted). Deleted rows are overwritten
  in the database file. While another program is reading the database, its log file (`ninshubur.db-wal`) can keep the
  deleted text: `forget` and `sweep` then say `NOT FINISHED` and exit 1, and `ninshubur run --daemon` empties the file
  later, or you close the other program and run `ninshubur sweep`. `logs/policy.jsonl` records the erasure with a hash and counts, no name. If `forget` is stopped before it is done with the files, or could not read or rewrite one, `ninshubur status` says that it did not finish until you run the same `forget` again or take the name off with `--lift` (the name itself is not kept, so it cannot finish by itself).
  **Which names count as the same person:** capitals and punctuation don't matter, nor whether an accented letter is stored as one character or as a letter and its accent mark, and neither does a title or
  form of address (the usual ones) before a name of two or more words ("Dr. Max Weber", "Herr Max Weber" and "Max
  Weber" are one), nor a bracket of pronouns. A title written as two or three capitals may be initials, so it is not
  taken off ("MS Subba Rao" is not "Subba Rao"). A name that is only close (an initial, a middle name, a missing accent, a hyphenated
  name written as one word, another word order, a surname alone, a job written beside it) is listed and **not deleted**, because it may be
  someone else: forget it by the name shown. The list does not catch nicknames, another Latin spelling of the same
  name (Sergey, Sergei) or the same name in another alphabet, and the command shows at most 20 of its names.
  Forgetting a company also deletes and keeps out any other company on the same domain; the preview names each.
  **Limits:** your own files (exported digests, CSVs, label sheets,
  config and profiles, and the older versions under `backups/`) are listed, not changed; crawled text that mentions a person's name (a
  posting title, a comment) is counted, not edited, except a comment recognised as a self-offer (above), which `forget person`
  deletes. The count finds the name as written; other capitals of letters
  outside A to Z, other spacing and other order are not counted. The rows of your orders are the exception, below. People who name a forgotten company as their
  employer keep their records until you forget them by name. The explorer's hand-off files are otherwise counted, not
  changed; the logs and the database's fetch history keep the addresses that were fetched, which can hold a company's name.
- **Erasure in orders.** `forget person` also goes through the rows your orders collected, and says before it
  asks every row it deletes or edits, with what matched in it, and how many of each order. **A name of one word**
  ("Paris") is a place or a month as often as a person, so for it no order row, hand-off line or order file is deleted or
  changed, and no row is kept from being stored again (the result feeds are stricter, below):
  the rows where a field or the title is that word are listed for you to check, and the hand-off files, order
  sheets and item lists are not touched. A name written without spaces counts as one word. For a name of two words
  or more, a row is deleted, with its older values, when a field is the
  person by the rule above (a list field: every entry of it), or its title is. Where the name, of two words or
  more, only stands inside a longer text, or is one entry of a list with others, it is replaced with `[removed]`
  and the row stays. The older value of a kept row is removed when it names the person. A short value that reads
  like a name and is only close to it (a surname joined on, a middle name) is listed and left. The same is done
  to the explorer's hand-off files (`explorer/out/`, otherwise kept for 14 days of writing) and to the order
  sheets and item lists under `feeds/` in the data folder. A later reading does not store a row again when a
  field of it is the forgotten person, and in a row that only mentions them inside a longer text it replaces the
  name again (names of 2 to 20 words; "Anne-Marie" counts as two). It ignores
  punctuation between the words, so "Jane, Roe" in a list of names is replaced too. The explorer does not know the list: a page it
  reads later, for the first time or again, puts its records, names included, into a hand-off file, so run `forget`
  again to clean that. **Not reached:** files you exported elsewhere (with `--out`, a download from the web page,
  a copy), other kinds of file, a name inside a web address or written with other spacing, and the explorer's
  other files and logs. `forget company` does not go through order rows.
- **Erasure in result feeds.** The Atom and JSON-lines feeds (suggestions and order rows) are filtered by a wider
  rule than the rows are. An entry is left out when the words of a forgotten person's or company's name stand
  anywhere in its title, source name, link or text, in that order or written together. So a one-word name ("Paris",
  or a company "Nordic") takes out every entry with that word, also where it is a place or part of another company's
  name, and a full name takes out entries with a longer name that holds it ("Jr" after it), although the order rows
  are kept. Entries stored later are left out the same way, until `forget --lift`. The preview of `forget` lists each
  entry that will leave. A reader that already took an entry keeps its copy.
- **Saved evaluation pages.** One command keeps whole pages on disk: `ninshubur gold build` fetches the page of
  each record in a sample you froze and saves it, so an extractor can be scored against it. A page may show
  anything a page shows, including a person's name (a tender notice's contact person). They are a new kind of
  stored data next to the database: only under `gold/` in the data folder, readable by your user only, for at
  most 90 days (`retention.gold_pages_days` in `policy.yaml`, which can only be shortened; on a computer that is seldom on,
  later: up to 15 days in tests, see Retention above), after which the
  sweep deletes them. The sweep runs once an hour in the daemon, at a `ninshubur run` when an hour has passed,
  and at the start of every `gold build` (not on its `--dry-run`); on a data folder where none of these runs,
  a page stays until one does. `ninshubur forget` deletes every saved page that shows the name, also one a
  running `gold build` is saving (one lock on the gold folder), and marks the pair line of every record whose
  page address or API values name it, a failed fetch too, keeping no hash of the address. When it can't read a
  page, a folder or a line of a `pairs.jsonl`, or another gold command holds the lock for more than 30 s, it
  says `NOT CHECKED`, that those pages may show the name and what to do, and exits 1. A page that shows a
  forgotten name (at any number of words, found by the same code that `forget` deletes by: a company's
  name also without its legal form, "GmbH & Co. KG" too, and an address with the name's words written
  together, `obrien-works`) is not saved again, and a record
  whose address or API values name it is not asked for at all; while a name is forgotten, a page whose text is
  over 1 MB or 60 000 words is not saved either, because the check is not made on it. The check reads the
  page's raw text too, so a name only inside a tag (a `title` or `alt` attribute, a `meta` content) holds the
  page back. Not covered: a name written in another order, a name an older version put on the forgotten list
  (looked for as 1 to 4 words until it is forgotten again), and a name nobody has forgotten. The sample file
  is your own input: when it sits under `gold/` and shows the name, or the name as an address writes it,
  `forget` names it in a `WARNING` line, because it keeps every API value of its records, and does not edit
  it. The pair lines (`pairs.jsonl`) keep the sample's API values for the declared fields, which have no
  person fields. Row G64 of [docs/guardrails.md](docs/guardrails.md) lists exactly what holds and what does
  not.
- **Models.** Person records and embeddings go to the local model only; the `router` and `cloud` slots are
  refused for them before any request is built (see the trap under What goes over the network). An Ollama cloud model is not a local model, though Ollama answers for it on
  this machine: it is refused too. A local server that passes text to another computer without saying so (LM Studio
  with LM Link, a proxy, a forwarded port) can't be recognised ([docs/USAGE.md](docs/USAGE.md), 6c).
- **Pages and accounts that ask not to be indexed.** No person is stored from an event web page whose
  `X-Robots-Tag` header says `noindex` or `none` (to every robot, or to `ninshubur`), or whose `robots` or
  `ninshubur` meta tag does; its organisations still are. The explorer does not take the link of a Mastodon
  post whose account says `noindex` or has not turned `discoverable` on; it reads those two answers and stores
  neither. Hacker News gives no such mark, so its usernames are kept as said above. No source reads Bluesky, so
  its `!no-unauthenticated` label is never met. A person stored before this check stays until the retention
  date or `ninshubur forget`.
- **Qualifying.** `ninshubur qualify` runs only when you start it. It sends a model up to 12 evidence
  lines per company, built from items that are not marked as person records, which includes Hacker News
  hiring comments; e-mail addresses, links, @handles and
  phone numbers are replaced first (names of people in running text are not detected). The default
  is the local model; a remote model needs `--slot` and a `--max-usd` cap. Prompts and replies are
  not logged; the label, the cited line numbers and a one-sentence reason are stored.

## Where things about a person can be stored

All of it is in your data folder (`~/.ninshubur` unless you set another).

| Where | What | How long |
|---|---|---|
| `ninshubur.db`, person records | the fields under Person data | 12 months after the last sighting |
| `ninshubur.db`, items | posting and comment titles and texts, Hacker News usernames | **no limit** (of the comments in the hiring threads only job ads and requests to hire are stored, as far as the filter tells them apart; a recognised self-offer stored earlier is kept until you run `ninshubur sweep` and agree, or `forget` its writer) |
| `ninshubur.db`, order records and their older values | the fields your order asked for, which can hold a name | **no limit**; `ninshubur forget person` deletes or edits the rows that name the person (see Erasure in orders) |
| `ninshubur.db`, snapshots | earlier copies of what a source listed | 30 days; the newest of each source stays |
| `ninshubur.db`, quarantine entries | codes and hashes, no text | 90 days |
| `ninshubur.db`, suggestions, feedback, qualify answers | your notes and Ninshubur's texts; a suggestion can give a Hacker News username | no limit (the name of a swept or forgotten person record is replaced) |
| `ninshubur.db`, other tables | link addresses, `robots.txt` texts, the hashed forgotten list | no age limit |
| `backups/` | older versions of your profiles, orders and recipes | until you delete them |
| `explorer/` | its database, records waiting for the crawler, logs | the last 14 daily record files; the rest no limit |
| `logs/` | addresses fetched (with search words in them), policy and model-call records without prompt text | **no limit**; delete them yourself |
| `feeds/` | digests, exports, label sheets you made | until you delete them |
| `gold/` | whole saved pages | 90 days |
| `config.yaml`, `profiles.yaml` | what you wrote there | yours |

To remove everything, stop Ninshubur and delete the data folder.

## Event websites (speakers, sponsors, exhibitors)

- **What:** the public speaker and sponsor listings that event organisers publish on their own sites,
  for events in an admitted curated dataset. Per person: name, title, company, role and the
  public LinkedIn profile URL the organiser printed next to the name (stored as text; LinkedIn is a
  denied host and is never visited). Per organisation: name, domain, role.
- **Not:** bios, photos, emails, phone numbers, addresses, anything behind a login, attendee lists
  (which are not public), pages on other hosts than the event's own.
- **Legal basis:** `public_business_info`. A speaker or sponsor has chosen to be listed in a
  professional capacity at a business event; the use is B2B outreach about a service relevant to
  that capacity. Legitimate-interest assessment (signed off by Alex, 2026-10-14): purpose
  (B2B prospecting), necessity (the listing is the only source of who paid for presence), balance
  (professional context only, no sensitive data, 12-month retention, erasure on request via `forget`,
  no automated decisions, no profiling beyond title/company matching), transparency (identifying
  User-Agent with a contact address on every request; robots.txt honoured).
- **Retention and erasure:** `retention_until = fetched_at + 12 months`, enforced by the sweep, which can come
  late on a computer that is seldom on (see Retention above);
  `ninshubur forget person "<name>"` removes the person and every link and keeps the name from being
  stored again; the erasure is logged with a hash and counts (see Person data above).
- **Volume:** by default at most 20 events a day, and per event the homepage and at most four pages it links to
  (`events_per_day` and `pages_per_event` change both); one request per second per host.

## Per-source terms (to re-verify at each trust review)

| Source | Notes |
|---|---|
| confs.tech | MIT-licensed JSON on GitHub; attribution kept in the trust block. |
| Hacker News (Algolia API) | Public API without a key; we self-cap at 1 req/s and a few dozen requests a day. Comment text is user content: taint-scanned, Tier 3. The API documentation page, https://hn.algolia.com/api, builds its text in the browser; rendered, its "Rate limits" section says "We are limiting the number of API requests from a single IP to 10,000 per hour", and the page states no other terms (read 2026-11-25). One request a second is at most 3,600 an hour. |
| Greenhouse | Public job-board API, `content=false`; only id, title, dates, location, URL. |
| Lever | Public postings API, no key. The answer always carries each posting's description, lists, salary and apply link; none is a declared field, so all are dropped and never stored. Kept: id, title, creation date, location, department, team, commitment, workplace type, country, URL. Read 2026-11-25: the API's documentation (https://github.com/lever/postings-api) says "all job postings in the published state are publicly viewable" and "These jobs may be scraped by third parties"; its only rate limit is for application POST requests ("more than 2 application POST requests per second"), and we send GET only. https://api.lever.co/robots.txt answers 200 with `User-agent: *`, `Allow: /` and `Crawl-delay: 1`, which our one request per second per host meets. The terms at https://www.lever.co/legal/terms-of-service (last updated August 25, 2023) set their own scope: "By mutually executing an Order Form with Lever that references these Terms of Service or by using the Lever website, a customer agrees to these Terms of Service and the applicable Order Form". They say nothing about scraping, crawling, robots, bots or automated reading of public postings, and mention the API only in 9.5 (customers pulling their own data). They also say "Lever's direct competitors are prohibited from accessing the software and/or services provided by Lever, except with Lever's prior express written consent." The page links a legal index (https://www.lever.co/legal) that was not opened. (read 2026-11-25) |
| Ashby | Public job posting API, no key. The answer always carries each posting's description; it is not a declared field, so it is dropped and never stored. Kept: id, title, date, location, department, workplace and employment type, URL. Ashby's host answers 401 on robots.txt, so each source records `robots_reviewed_status: 401` after a person's review. Read 2026-11-25: https://api.ashbyhq.com/robots.txt answers 401 with the body "Unauthorized". The API page (https://developers.ashbyhq.com/docs/public-job-posting-api) says "This API allows you to get data for all currently published Job Postings for your organization. If you host your own careers page, you can use this data to populate it." and states no rate limit and no terms. The terms at https://www.ashbyhq.com/resources/terms are the "Ashby Customer Terms of Service" (last updated September 29, 2025); their scope sentence is "This Agreement is effective as of the date Customer first completes a purchase with Ashby (via an Order or otherwise) or logs into the Service", and the acceptable-use clause (5.1) binds "Customer". They say nothing about scraping, crawling, robots, bots or reading published postings through the API. The page links an index of further terms and policies (https://www.ashbyhq.com/resources/terms-and-policies) that was not opened. (read 2026-11-25) |
| Statuspage | Public JSON summaries of providers we depend on. |
| Event websites | Each organiser's own terms; robots.txt honoured; same-host public listings only; see above. |

The other adapters (Workday, Eightfold, Phenom, Google and Atlassian careers, openFDA, provider documents,
feeds, and the arXiv, TED, Ashby and Greenhouse page sources) have no terms note here yet; read the source's terms
before you admit it. The page sources are asked only by `ninshubur gold build`, and once for the page you name when
you add or test one. No adapter exists for Stack Exchange, Nominatim, Google News or a licensed contact provider.
Mastodon has no crawler adapter either, but the explorer searches it (above).

## Crawling floor

robots.txt and Crawl-Delay honoured (with two reviewed exceptions, described in the README under For site
owners), at most 1 request per second per host, identifying
User-Agent with a contact address, GET only except the Workday job search, no login, CAPTCHA or paywall
bypass, no proxies or fingerprint evasion. Ninshubur does not recognise a CAPTCHA page. A source whose
addresses keep refusing it (401, 403, 404, 410) is marked `broken` for a person to look at.

Questions: open an issue at https://github.com/alexb-joat/ninshubur/issues.
