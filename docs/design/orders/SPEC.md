# Orders: design spec, round 1

Status: decided (Alex, 2 Dec 2026: D1–D4 as recommended, §9). The order file and its commands are built (`ninshubur order --help`). The mockup board next to this file (`board.png`, made
from `board.html`) uses invented sites and numbers, all on `.example` hosts.

## 1. What an order is

An order tells Ninshubur what information to collect, where to look, how to read it, and how much to spend. It is
the one thing Alex types. Everything the crawler does for a topic comes from an order, including the hiring and events
code, which is shown as two bundled orders made in code.

```yaml
# ~/.ninshubur/orders/courses-ml.yaml  (written by `order apply`, never by hand-off or a run)
id: courses-ml                # lower-case, 3–40 chars, unique; the id records and frontier rows carry
title: Free machine-learning courses
question: Which free online machine-learning courses start in the next three months?
fields:                       # each field has one of the types of schemas.py (`money` was added on 23 Dec)
  name:     {type: str, required: true}
  provider: {type: str}
  starts:   {type: date}
  price:    {type: float}
  language: {type: str}
  url:      {type: url, required: true}
where:
  sites: [learn.alder.example, courses.birchwood.example]   # hosts or URLs Alex names
  search: ["free machine learning course"]                  # terms for the reach readers (HN, GitHub, Mastodon)
  sources: []                                               # ids of sources already admitted in config.yaml
how:
  structured:                 # read first: JSON-LD of the listed types, then microdata
    types: [Course]
    map: {name: name, provider: provider.name, starts: hasCourseInstance.startDate,
          price: offers.price, language: inLanguage, url: url}
    labels: {price: [Tuition]}   # optional: a site's own label for a field, where the page only shows the value (docs/USAGE.md, 6h)
  recipes: off                # on: read pages without structured data with a stored recipe (docs/design/recipes/SPEC.md)
  person_fields: off          # on only when every source is allowed person data (policy person_data)
much:
  pages_per_day: 40           # inside the explorer's caps, never above them
  budget_share: 0.20          # of budgets.daily_bytes (50 MB today)
  stop: {records: 200, days: 30}   # different records, or days: whichever comes first; both optional
  look_again: 7d              # how often a page that gave records is read again
leave_out: {name: [waitlist, "sold out"]}   # optional: words that keep a stored row out of the table (docs/USAGE.md, 6l)
keep: {starts: {from: today}, price: {at_most: 50}}   # optional: conditions a stored row has to pass to be in the table (docs/USAGE.md, 6m)
```

A map path is dotted property names; a list takes its first item that has the property. No expressions, no code.

A field of type `money` holds an amount with its currency (`{"amount": "1400", "currency": "EUR"}`); its map path leads to the amount
(`offers.price`), and the currency is the one written with it or named in the markup around it (`offers.priceCurrency`). Which texts
are read is in guardrail G57 and `ninshubur/money.py`.

## 2. Before drawing (craft-interfaces §1)

1. **Who and how.** Alex, at a desk, mouse and keyboard, inside Lunete's frame (about 1000 px wide) or the page on
   its own. Writing an order is deep work, a few minutes. Checking orders is a glance: a few seconds, maybe on the phone.
2. **One world.** A messenger takes orders. The tab is called Orders; an order is drafted, previewed, applied, then
   it runs, pauses or is done. The rest of the page already speaks in these words (preview → confirm → write, undo).
3. **First ten minutes.** The empty tab shows one sentence and two buttons: "Start from an example" (the courses
   order above, filled in) and "New order". Within a minute of typing a site and a type, "Try on a page" shows which
   fields that page would fill. The first records arrive on the next explorer run after apply (today: at most one hour,
   20 pages a run), and the order's row says when that run is due.
4. **Density.** The list is a dense table like Results. The editor is sparse: four blocks, each folded to one line once
   filled.
5. **Standing calls.** Lunete's tokens, light and dark, state by shape + colour + word. No new colours, no new fonts.

## 3. Lifecycle

Same pattern as settings and prompts (`profilewrites.py`): every write keeps a backup, adds one audit line, and can be
undone.

| State | Meaning | What moves it on |
| --- | --- | --- |
| draft | saved, not running; nothing queued | preview, then apply |
| running | its URLs are in the frontier; the timer reads them inside the caps | pause, its stop rule, a stop code |
| paused | its URLs stay queued and are skipped | resume |
| done | its stop rule was met (different records, or days), and main has read every record it handed off | resume with a new stop rule |
| stopped | a safety stop code on the order's sites or schema; waits for Alex | the code's own review |

CLI, one verb per step, each with `--json`:

```
ninshubur order new ID [--from EXAMPLE]      # writes a draft
ninshubur order edit ID KEY=VALUE…           # changes a draft or a running order (a running one goes through preview)
ninshubur order try ID URL                   # one page, in memory: what each field would get (see decision D2)
ninshubur order preview ID                   # schema check, forecast, the exact writes; writes nothing
ninshubur order apply ID --yes [--note TEXT] # registers the schema, queues the URLs, logs
ninshubur order pause|resume ID
ninshubur order results ID [--csv|--json]    # with the formula guard of `export`
ninshubur order show ID                      # what each site gave, and why one gave no rows; reads only
ninshubur order list | log [--last N] | undo [AUDIT_ID]
```

## 4. The Orders tab

Four screens, A to D on the board.

**A. List.** One row per order: state (shape + word), title and question, records (total, today), pages today against
its quota, yield (records per 100 pages, with n and the Wilson 95% interval, "no history" under 20 pages), last record,
next look. Bundled orders (Hiring, Events) sit below a rule, marked "made in code", read-only. Keys: `n` new order,
`Enter` opens, `p` pause or resume (asks first).

**B. Editor and preview.** Left: four blocks, What, Where, How, How much. Right: the preview, live as Alex types.
- *What*: the question (free text, kept for people and for recipe writing later) and the fields table: name, type
  (a menu of the types), required, and the map path once How is filled.
- *Where*: sites and URLs, one per line; search terms; admitted sources as chips. A site not yet known to the explorer
  is shown "new: starts in trial" (the existing ladder, `explorer/ladder.py`).
- *How*: structured data types (Course, Product, …, typed or picked from what "Try on a page" found), the map, the
  recipe switch (off, labelled "recipes: not built yet"), person fields (off; on only where policy allows).
- *How much*: pages a day, budget share, stop rule, look again. Each shows the cap it lives under ("of 480 a day").
- *Preview*: the schema the order will register (YAML), the forecast (§6), the exact writes ("1 file, 1 schema,
  12 URLs queued on 2 sites"), and what the order cannot do (§7) in one line each.
- *Try on a page*: one URL; shows each field with the value that page gives, or "not on this page"; and the other
  structured types the page carries, each with "use as field". Values are held in memory and shown, never stored.

**C. Apply.** A confirm sheet: the exact writes, the forecast again, "the first run is due 22:46", and Apply / Back.
After apply, a toast with Undo for 30 s, then Undo stays in the audit log.

**D. Running order.** Header: state, the stop rule and how far along it is, Pause. Three panels:
- *Trace*: the order's last 50 steps (queued → fetched → read → handed off → stored held), each with time, host, and
  the loss cause when it failed (the causes of `score --losses`).
- *Losses*: causes for this order, each with n and its interval.
- *Records*: the generic table: one column per field, then source, stage and grade, found when; CSV and JSON export.
  The same table appears in the Results tab under an order picker, as the plan's step 4 says.

## 5. Engine changes, by file

| Piece | Where | Change |
| --- | --- | --- |
| Order file + loader | new `ninshubur/orders.py` | load, validate (types from `schemas._TYPES`), write through the profilewrites pattern |
| Schema per order | `schemas.py` | an applied order registers `order.<id>.v1` from its fields; G29 then holds unchanged |
| Frontier | `explorer/frontier.py`, `explorer/store.py` | a nullable `order_id` column; reach and queue take running orders' sites and terms |
| Extract | `explorer/extract.py:129` (`_record`) | besides events and jobs: any JSON-LD type an order lists, read through its map; plus microdata, reusing `parse/htmltree.py` (`json_ld`, `microdata`, `walk_ld`) |
| Hand-off | `explorer/handoff.py` (`Writer`, `check_line`:150, `Inbox`, `_item`:178) | line version 2: `{v: 2, order, fields: {...}, site, page, stage, taint, found_at}`, checked against the order's schema; version 1 lines keep working |
| Store | `explorer/handoff.py` `_item` → items | order records stored held, Tier 3, as today's explorer records |
| Results | `results.py`, page | a generic table per order; export through the existing formula guard |
| Score | `score.py` | every row also per order (already planned in 2a) |
| Bench | `bench` (2b) | two orders on topics the code never named pass with zero code change |

## 6. The forecast

Shown in the preview and on apply. Every number comes from stored data or says it has none.

- **Pages a day** = the smallest of: the order's quota; its budget share ÷ the median page size measured on its sites
  (all explorer pages where a site has no history); the explorer's run capacity
  (20 pages a run, runs per calendar day measured from the heartbeat, the hours the machine slept included, refused runs
  left out); the pages its sites give in that many runs, as the explorer's own planner hands them out, with the pages of the
  other running orders in the queue: a run reads at most one page of a site, and a site's rung on the trial ladder caps its
  day (a new site 1, on trial 5, admitted 20, stopped 0; `explorer` in the policy file can change the last two caps).
  Running orders take turns for the places of a run, and a place one can't use goes to the next that can. Each order's
  own pages keep their ranking, so on a site that orders share either one's page may be read first. The
  number is the first day's, in which a new site's first clean page puts it on trial; a second number says what the order
  gets once its sites are admitted. Both count on pages always waiting on the order's sites; pages no order asked for share
  the same runs and bytes, and the forecast says so.
- **Runs per day** are counted over the last 7 days, or over all the days kept (35) when those 7 hold under 20 runs. The
  forecast says how many runs and days that is. While a STOP file is there it says that fetching is stopped.
- **A guess** is what the forecast calls itself, with the reason, when those runs cover less than one day, when no runs a
  day are measured yet, when most runs were refused or failed, when the order has only search words (its sites are not known
  yet), and when another running order names one of its sites (who goes first there depends on the links each finds).
- **Records a day** = pages a day × records per page measured on those sites for this map, with its Wilson interval;
  "no history" for new sites, with the line "the first 20 pages measure it".
- **Structured data found** (only after "Try on a page"): which tried pages carry the listed types. If none do, the
  preview says so in plain words: "none of the pages tried carries Course data; until recipes exist this order will
  likely find nothing there."

## 7. Guardrails (new rows; safety code, Alex reads them)

Draft wording, to land with tests in `docs/guardrails.md`:

- An order never writes `sources`, `config.yaml` or `policy.yaml`, and never lifts a cap or a floor: its pages and
  bytes are a share inside the explorer's existing caps (G42, G44, `budgets.daily_bytes`).
- A site an order names enters the explorer's frontier as a candidate at trial, through `explorer/gate.py` and the
  ladder, as reach candidates do today. Naming a site does not admit it.
- Fetching still happens only by the timer or a person (G42). G42's wording changes to count an order a person applied
  on the page or by `order apply` as that person's instruction.
- An order's records keep only its declared fields (G29), are stored held at Tier 3, and carry no person field unless
  `person_fields` is on and every source is allowed person data by policy.
- `order try` (if kept, decision D2) fetches one page per host per 10 minutes, counted in the byte budget, through the
  explorer's fetcher with robots.txt and every detector; nothing from it is stored.

## 8. Build split (five runs, queued 2 Dec)

| Run | Files it owns | Starts |
| --- | --- | --- |
| A. Order file + schema + hand-off v2 | new `orders.py` (load, validate, write), `schemas.py`, `explorer/handoff.py` | at once |
| B. Extract + frontier order id | `explorer/extract.py`, `explorer/frontier.py`, `explorer/store.py` | at once, beside A; takes an order's `how` block as a plain dict, imports nothing from A |
| C. Lifecycle CLI + forecast + reach wiring | `orders.py` lifecycle functions, new `forecast.py`, `__main__.py` (`order` verbs), `explorer/reach/` | after A and B merge |
| D. `order try` + generic Results | new `ordertry.py`, `results.py`, `export.py` | after A merges, beside C; safety code (a new fetch door) |
| E. Orders tab | `static/`, `web.py`, `webwrites.py`, `webstate.py` | after C and D merge; Firefox + WebKit + phone renders before merge |

Every new guardrail row and its test is drafted by the run that needs it and waits for Alex before merge.

## 9. Decisions (Alex, 2 Dec 2026: all four as recommended)

- **D1. One form** with a live preview beside it, same as Prompts. No wizard.
- **D2. "Try on a page" stays**, with the limits in §7: one page per host per 10 minutes, counted in the byte budget,
  robots.txt and every detector, nothing stored. It is a new fetch door, so its code and guardrail row wait for Alex.
- **D3. Records show in both places**: the order's own page and Results under an order picker.
- **D4. Hiring and Events are shown** as read-only orders made in code, below a rule in the list.

## 10. Not in this round

Recipe writing through Claude (recipes themselves, written by hand, are in docs/design/recipes/SPEC.md), a server, paid search, rewriting the hiring and events code.
