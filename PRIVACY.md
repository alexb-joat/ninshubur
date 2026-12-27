# Privacy and lawful use

Ninshubur gathers business information to time outreach. It is designed so that the narrowest
lawful reading is the only reading the code can take.

## Person data

- **Scope.** B2B professional fields only: `name, handle, title, company, company_domain,
  office_city, country, tz, seniority, department`. Everything else (home address, street,
  postcode, personal email or phone, date of birth, photo) is dropped at the storage gate
  (`policy.allow_store`) and never written.
- **Sources.** One source stores person records today: the public speaker and sponsor pages of
  event websites (next section). Hacker News items keep the comment author's public username. No
  licensed contact provider and no social API is connected; none is built. No LinkedIn, no Reddit
  HTML, no Facebook, no X, nothing behind a login.
- **Granularity.** City level only: no street, postcode or coordinates.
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
  30 days (the newest of each source stays) and quarantine rows older than 90 days. `ninshubur status` shows when it last ran and what it removed.
- **Erasure.** `ninshubur forget person "<name>"` and `ninshubur forget company "<name or domain>"`
  show what they would remove, ask, and then delete it: the record and its page links; for a
  company also its stored postings, signals, aliases and qualify answers, and its own suggestions
  are emptied and marked `redacted`. The name is replaced with `[removed]` in the texts Ninshubur
  wrote, by the names as stored and as typed only: forgetting "Quillfeather Ltd" leaves "the
  quillfeather summit" in a note (saved evaluation pages, below, also go by the name without its
  legal form). A stored copy of a site's robots.txt that names it, or belongs to the company's own host, is deleted
  too and read again when needed. A name with no letter or digit is refused. A salted hash of the name goes on a forgotten list, so a later crawl does not store it
  again (for a person that includes namesakes); `--lift` takes it off (for a company also the name
  with or without a legal form, and it says which forgotten names it lifted). Deleted rows are overwritten
  in the database file. `logs/policy.jsonl` records the erasure with a hash and counts, no name.
  **Limits, each shown in the preview:** your own files (exported digests, CSVs, label sheets,
  config and profiles) are listed, not changed; crawled text that mentions a person's name (a
  posting title, a comment) is counted, not edited; people who name a forgotten company as their
  employer keep their records until you forget them by name.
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
- **Models.** Anything containing person data goes to a local model only; the cloud endpoint is
  refused before any request is built. An Ollama cloud model is not a local model, though Ollama answers for it on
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
  lines per company, built from items without person data; e-mail addresses, links, @handles and
  phone numbers are replaced first (names of people in running text are not detected). The default
  is the local model; a remote model needs `--slot` and a `--max-usd` cap. Prompts and replies are
  not logged; the label, the cited line numbers and a one-sentence reason are stored.

## Event websites (speakers, sponsors, exhibitors)

- **What:** the public speaker and sponsor listings that event organisers publish on their own sites,
  for events in an admitted curated dataset. Per person: name, title, company, talk, role and the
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
- **Volume:** at most 20 events a day; per event the homepage and at most four pages it links to; one request per second per host.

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

No adapter exists for arXiv, Stack Exchange, Nominatim, Mastodon, Google News or a licensed contact
provider, so nothing is fetched from them. Each gets a row here when its adapter is admitted.

## Crawling floor

robots.txt and Crawl-Delay honoured, at most 1 request per second per host, identifying
User-Agent with a contact address, GET only except licensed APIs, no login, CAPTCHA or paywall
bypass, no proxies or fingerprint evasion. A source that answers with a CAPTCHA is marked
`broken` and replaced by an official API or a licensed feed.

Questions: open an issue at https://github.com/alexb-joat/ninshubur/issues.
