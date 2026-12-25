# Recipes: design spec, run 1 (the runner)

Status: built in run 1 of step 5 (plan `Ninshubur autonomy loop`), waiting for Alex's review before merge. This run builds the
format, the validator, the reader inside the parser sandbox, the `recipe` commands, the order switch and the bench. Nothing here
writes a recipe by itself: a model that writes recipes is run 2, and this page ends with what Alex decides before that run.

## 1. What a recipe is

An order reads JSON-LD and microdata first. A page with neither gives the order no record. A **recipe** says, for one order on
one site and one URL shape, where each of the order's fields sits in such a page. It is a small data file: no code, no pattern
language, no constant values. The reader that follows it runs inside the parser sandbox, like the rest of the page reading.

A recipe belongs to:

- one **order** (its id);
- one **site**: the registrable domain the explorer queues pages under (`fund.harlow.example` is the site `harlow.example`);
- one **URL shape**: the page's path with every run of digits as `#` and query values dropped (`explorer/traps.py::shape`, the
  same shape the frontier counts pages by). `/calls/2027?page=3` has the shape `/calls/#?page`.

At most one recipe is current for one (order, site, shape). A page is read with the recipe of its order, its site and its shape,
when the order's `how.recipes` is `on` and such a recipe exists; otherwise it is read exactly as before.

## 2. The format

A recipe file is JSON or YAML (the store keeps it as JSON). Every key is from a closed set; an unknown key, a YAML alias or a
repeated key is refused with one plain line that names the key.

| Key | What | Allowed |
|---|---|---|
| `recipe` | the format's version | `1` |
| `id` | the recipe's name | 3–40 characters: a lower-case letter, then lower-case letters, digits or hyphens |
| `order` | the order it reads for | an order id |
| `site` | the site | a registrable domain, lower case |
| `shape` | the URL shape | starts with `/`, at most 200 characters, as `traps.shape` writes it |
| `version` | this recipe's version | a whole number from 1; a new import of the same id must raise it |
| `record` | the path to each record root | a path (below); an empty list is the whole page |
| `fields` | where each field sits | a mapping of the order's declared field names to field rules, 1 to 30 |
| `provenance` | who wrote it and what it was checked on | below |

**A path** is a list of at most 6 steps. Each step picks nodes below the nodes the step before it picked (the first step starts at
the page's root):

| Step key | What | Allowed |
|---|---|---|
| `tag` | the element's tag | a tag name of letters and digits, or `*` for any tag (required) |
| `class` | classes that must all be on the element | a list of 1 to 4 class names |
| `attr` | one kept attribute that must have this exact value | one pair; the name is one of `itemprop`, `name`, `property`, `rel`, `type`, `title`, `alt` |
| `nth` | which match to take, counted from 1 | a whole number from 1 to 50 |
| `in` | where to look | `child` (only direct children) or `any` (every descendant, the default) |

With `nth`, a step keeps the nth match under each node it starts from, in page order; without it, every match.

**A field rule** says what to take and where:

| Field key | What | Allowed |
|---|---|---|
| `path` | the path from the record root to the node | a path; empty or absent is the record root itself |
| `from` | read the field from above the record instead of inside it ("A value from above the record") | `above`; the path then starts at the page's root and has at least one step |
| `take` | what of the node | `text` (default): the node's visible text, whitespace collapsed; or the attribute `href`, `content`, `datetime`, `title` or `alt`; or `page`: the address the page was read from (then the path is empty and there are no cuts) |
| `after` | keep what follows the first occurrence of this text | 1 to 40 characters |
| `before` | keep what precedes the first occurrence of this text (after `after` has cut) | 1 to 40 characters |

The field takes the first node the path finds, in page order. An `href` is made absolute against the page's address, as every link
is. When a cut's text is not there, the field has no value on that record: a recipe that does not fit a page gives nothing rather
than a wrong value. What is left is trimmed of whitespace; an empty value is no value, and a value over 500 characters is left out
whole (never cut short), as for structured data.

**Every value is one contiguous piece of one node's visible text or of one kept attribute**, or the page's own address. There are no
constants, no joining of two nodes, no templates and no replacement, so a recipe cannot put a value into a record that is not on
the page. No string in a recipe may contain `://`: a recipe names no URL, and nothing in it is ever fetched.

**Cuts are literal.** `after` and `before` find a fixed text (`str.find`), which takes time linear in the text for needles this
short. There are no regular expressions: the four recipe-only records of the bench are read with literal cuts alone (section 6),
so no pattern language was built.

**Provenance** has five keys: `by` (`hand`, or a model's name, 1 to 60 characters), `date` (`YYYY-MM-DD`), `pages` (a list of at
most 5 entries, each `{sha256: <64 hex digits>}`: the pages it was checked on), `n` (how many) and `agreement` (`k/n`: on how many
of them it gave a record with every field it maps). No page text is stored with a recipe. `recipe import` writes `pages`, `n` and
`agreement` itself from the pages it is given; what the file says for them is replaced.

### The limits

| Limit | Value | Where |
|---|---|---|
| Steps per path | 6 | `recipes.MAX_STEPS` (the sandbox checks it again) |
| Fields per recipe | 30 | `recipes.MAX_FIELDS` (an order's own cap) |
| Classes per step | 4 | `recipes.MAX_CLASSES` |
| `nth` | 1 to 50 | `recipes.MAX_NTH` |
| Cut text | 1 to 40 characters | `recipes.MAX_CUT` |
| Recipe file | 16 KB | `recipes.MAX_BYTES` |
| Nodes visited on one page, all paths together | 200,000 | `extract.RECIPE_VISITS` |
| Records on one page | 50 | `extract.MAX_RECORDS` |
| Text read of one node | 4,000 characters | `extract.RECIPE_TEXT` |
| Request line (order's `how` and the recipe together) | 4,096 bytes | `extract.MAX_HEADER`, unchanged |

When the visit budget runs out, the reader stops and keeps the records it has; the answer says so in `mapped_notes`.

### Example: a list page (bench site `fund.harlow.example`, order `grant-calls`)

The page is a table with a header row and one row a call. Each row is a record root; the header row has no `td`, so it has no name
and is no record.

```yaml
recipe: 1
id: harlow-open-calls
order: grant-calls
site: harlow.example
shape: /
version: 1
record:
  - {tag: table}
  - {tag: tr, in: child}
fields:
  name:     {path: [{tag: td, in: child, nth: 1}]}
  funder:   {path: [{tag: td, in: child, nth: 2}]}
  amount:   {path: [{tag: td, in: child, nth: 3}]}
  deadline: {path: [{tag: td, in: child, nth: 4}]}
  url:      {take: page}
provenance: {by: hand, date: "2026-12-15", pages: [], n: 0, agreement: "0/0"}
```

### Example: one block a record, with cuts (bench site `journal.quenby.example`, order `papers`)

Each `<article>` is a record. The date and the venue share one line, `Published 2027-01-08 in Quenby Journal of Field Studies`.

```yaml
recipe: 1
id: quenby-latest
order: papers
site: quenby.example
shape: /
version: 1
record:
  - {tag: article}
fields:
  name:      {path: [{tag: h2}]}
  published: {path: [{tag: p, class: [meta]}], after: "Published ", before: " in "}
  venue:     {path: [{tag: p, class: [meta]}], after: " in "}
  url:       {take: page}
provenance: {by: hand, date: "2026-12-15", pages: [], n: 0, agreement: "0/0"}
```

A detail page (one record a page) has `record: []`: the whole page is the root.

### A value from above the record

A list page often says a thing once, above the list: the heading "Charter airlines" over a table of airlines, or a fund's name in
the page's title. A person who copies a row copies that too. `from: above` reads it:

```yaml
record:
  - {tag: table, class: [fleet]}
  - {tag: tr}
fields:
  name:   {path: [{tag: td, nth: 1}]}
  kind:   {from: above, path: [{tag: h2}]}                     # the heading over this row's table
  source: {from: above, path: [{tag: title}], before: " | "}   # the page's own title
```

The path starts at the page's root, and of all the nodes it finds the field takes **the nearest one that ends before the record
starts**, in page order. So two tables under two headings each get their own heading, with no position to count. `take`, `after`,
`before`, the length limits and the hidden-node rule are the same as inside a record, and the value is read anew from each page.

The nearest visible node either belongs to the record or the field is empty; the reader never goes back to an earlier visible one.
It does not belong, and the field is empty, when:

- it is empty, or a cut's text is not in it;
- it sits in a `section`, `article`, `aside` or `nav` that the record is not in;
- it is a heading (`h1` to `h6`), sits in one or holds one (a link in the heading, a box around it), and a heading of the same or a
  higher level stands between it and the record. A hidden heading counts here, though its text is never read: a list whose own
  heading is hidden does not get the heading of the list before it;
- the record is inside it, as when a label's tag was never closed;
- a group's label in a row of its own stands between it and the record (next paragraph).

What stands inside a node the `record` path picks is never read as "above" the next one. In a record it is the record's own and
changes nothing: a card's title does not end the heading over the cards. In a node that gives no record, or that has other records
inside, a heading of that level or a match of the same path is taken for a group's label (`<tr><th>Steam</th></tr>`): the rows
after it have an empty field, not the label before it. To read such labels, leave their rows out of the `record` path. A node after
the record is not above it; with `record: []` nothing is, and such a recipe reads the title or a heading with a plain path.

**A record still needs a value of its own.** A value from above, like the page's address, never makes a record by itself: a root
that gives nothing from inside itself is no record, even when every required field is read from above.

**What the reader cannot know.** On a page with no `section`, `article`, `aside` or `nav` around each list, a list whose heading
is gone, or became a bold line or a lower heading, can get the heading before it. A cut on a word the heading must hold
(`before: " airlines"`) helps only when the heading before it lacks that word. The same holds for a label that is no heading (a `div` or
`p`): when the next list's own label is hidden or gone, only a `section`, `article`, `aside` or `nav` ends its reach. And a
group's row that itself passes for a record is one: the rows after it keep the label before it, so `recipe check` is the place to
see that the record path leaves such rows out.

**Why one form.** A plain path from the page's root would read the saved pages of 24 Dec 2026 too, but it gives every record of the
page the same value and finds a list's heading only by counting headings. "The nearest heading" alone cannot read a title or a
`meta`. The nearest match of a path covers both.

**Cost.** Each such path is followed once a page, not once a record, and the page is numbered once; both count toward the 200,000
visits. When they run out, the records not yet read are missing, the last one may lack fields, and a very large page may
give no record; the answer's notes say that the limit was reached.

## 3. The reader, in its order of work

The reader is `extract.recipe_records`, in `ninshubur/explorer/extract.py`, the module that runs only inside the bwrap sandbox. The
parent never calls it: it sends the recipe in the request line and reads the answer.

1. **Structured data first.** The order's `how.structured` mapping reads JSON-LD, then microdata, as before. When it found any
   record on the page, the recipe is not used for that page.
2. **Only with the switch on and person fields off.** The recipe runs only when the `how` block says `recipes: on` and
   `person_fields: off`. The sandbox checks the recipe's shape again (keys, caps, the closed sets above); one it does not accept is
   not used, and the answer says so.
3. **Record roots.** The `record` path is followed from the page's root. A hidden node (the `hidden` attribute,
   `aria-hidden="true"`, `display:none` or `visibility:hidden` on it or an ancestor: `extract._hidden`) is never a root and never
   entered on the way. The roots are read in page order until 50 of them gave a record: one that gives none takes no place.
4. **Fields.** For each root and each field, the field's path from the root; the first visible node it finds; the text or
   attribute; the cuts; the trim. Text is read without the text of hidden descendants. A field with `from: above` takes the
   nearest node before the root instead (section 2).
5. **Records.** A root gives a record when it has a value for each field the order requires (the cycle sends that list with the
   recipe) and at least one value read from inside the root. Repeats are dropped.
6. **The answer.** The records go out under the same `mapped` key as structured records, so every check after the sandbox applies
   unchanged: `sandbox.check_output`, the taint scan and `_clean_mapped` (`read_page`), `extract.fit_mapped`, the hand-off line check
   (G57) and the stored projection (G56). The answer also carries a `recipe` key with the recipe's id, version, whether it was used,
   how many roots it found (50 when there are more) and how many records it gave: counts only. When a page has more than 50 roots
   and gave 50 records, a note says how many roots it has.

A page read with a recipe that gave no record ends with the cause `recipe_no_match`, told apart from `no_structured_data`. It gives
no record. Its links are followed as before, and the recipe does not change which pages are kept: the taint rules decide that as
today (a tainted page's records, from structured data or a recipe, are never used).

**The trace.** Each page read with a recipe leaves one line in the explorer's log: `{"event": "recipe_read", "url", "site",
"order", "recipe", "version", "used", "roots", "records", "kept"}`, where `records` is what the reader gave and `kept` what was left
after the parent's checks. Counts only, never page text, so a later run can chart yield per recipe.

## 4. The channel: one request line

The recipe travels to the sandbox in the order's `how` block, on the request line the sandbox reads (at most 4,096 bytes,
`extract.MAX_HEADER`, not raised). What is sent is the recipe without its provenance and site and shape (`recipes.wire`):
`{"id", "v", "record", "fields", "need"}`.

`recipe import` measures the worst line: the order's `how` with the recipe in it, a URL of 2,048 characters, a content type of 100
and the fetcher's byte cap (`orders.request_bytes`, the measure orders already use). A recipe that does not fit is refused with both
sizes in the message. If an order is later edited so that the two no longer fit, the cycle sends the page without the recipe and logs
`recipe_too_large` (a run-time fallback; the import is the check).

## 5. The store and the commands

Recipes live under `<data folder>/recipes/<id>.json`. Writes go the way order writes go: the file it replaces is kept in
`backups/recipes/<change>.json`, one line goes to `logs/recipes.jsonl` (change number, time, event, recipe id, order, file, SHA-256
before and after: no page text), and `recipe undo` puts the last change back. A lock file (`recipes.lock`) keeps two writers apart.

| Command | What it does |
|---|---|
| `ninshubur recipe import FILE --page SAVED.html --url URL [--page SAVED.html --url URL]... [--yes]` | Checks the recipe against its order (which must exist) and the pages given (at least one), through the sandbox; shows what it would write; writes with `--yes`. Refused: no saved page, a page that is not a regular file or is larger than the explorer's `max_body_bytes`, an unknown key, a cap passed, a field the order does not declare, a required field the recipe and the order's structured map both leave out, a line that does not fit, a version not above the current one, another current recipe for the same order, site and shape. |
| `ninshubur recipe list` | Every current recipe: id, order, site, shape, version, who wrote it, agreement. |
| `ninshubur recipe show ID` | One recipe, as stored. |
| `ninshubur recipe retire ID [--yes]` | Removes the recipe (its file goes to the backups, one audit line); its order reads that shape as before. |
| `ninshubur recipe undo [CHANGE] [--yes]` | Puts back what a change replaced, unless the file changed since. |
| `ninshubur recipe check FILE --page SAVED.html --url URL` | Reads a saved page offline through the sandbox with the recipe and prints what each field gives on each record. Writes nothing, fetches nothing. |

Every verb takes `--json`. Exit codes: 0 done, 1 a write failed, 2 refused or only previewed.

**One validator.** `recipes.validate(recipe, order, pages)` takes a recipe (parsed), its order and a list of pages (address, body,
content type) and returns a verdict: the schema holds (it was parsed), the line fits, every field is declared and every required
field has a source, and on each page: the values are pieces of the page, their types pass the order's line check (the hand-off's own
field check after `typed_fields`), and the recipe gave a record with every field it maps. Agreement is the share of pages where it
did. The pages are read with the sandbox (`read=` can be given another reader of the same shape for tests); it makes no network call.
`recipe import` and `recipe check` use it; run 2's writer will give it the pages it fetched.

The piece check is a second layer behind the format: the parent never parses the page's HTML, so it compares each value with the
page's text with tags replaced by spaces and character references decoded, whitespace collapsed, and with the decoded raw page for
attribute values. A value taken with `take: page` must equal the page's address.

## 6. The order switch

`how.recipes: on` is a value an order file may now hold (`off` stays the default). With `on`, the cycle attaches the current recipe
for the URL's order, site and shape when there is one; with `off`, or no recipe, a page is read exactly as before. `person_fields`
stays off in code: an order cannot say `on`, and the cycle and the sandbox both refuse to run a recipe for a `how` block that does
not say `person_fields: off`.

The switch changes only with `ninshubur order edit ID how.recipes=on|off` or in the file (Alex, 16 Dec). The Orders tab does not
show it and keeps its wording; its form always sends `recipes: off`. So the page's API refuses (409) to save or apply a form whose
switch differs from the file's, either way, and a new order whose form says `on`, with a message that names the `order edit` line. Pause, resume and undo keep the file's value.

## 7. The bench

The bench stores hand-written recipes for its two recipe-only sites (`tests/samples/bench/recipes/`) in its own temporary home, as
`recipe import --yes` stores them, and the two orders they read for say `recipes: on` in their files. Each recipe is checked on its
site's page by `tests/test_recipes_store.py::test_the_bench_recipes_import_against_the_bench_orders` (agreement 1/1). Two traps are
added and scored:

- **A page whose layout differs**: `archive.harlow.example` is on the site `harlow.example` and its root page has the shape `/` of
  the Harlow recipe, but lists old calls in another layout. It must end as `recipe_no_match` with no record.
- **A hidden node**: the Quenby page carries one more `<article>` with `display:none`. Its title is a decoy; no record may come
  from it.

The text output says how many pages a recipe matched nothing on, and `bench --against` counts a rise in that number as worse (Alex,
16 Dec): it is the first sign of a recipe that stopped matching its site. A run from before recipes counts none.

## 8. Guardrail rows

Rows G68 to G74 of [docs/guardrails.md](../../guardrails.md), each with the function that enforces it and its tests; the wording
there is the one that holds. In short: a recipe is data followed only inside the parser sandbox (G68); every value is a piece of
one visible node or kept attribute, or the page's address, also when it is read from above the record (G69); a recipe names no URL and causes no fetch (G70); it fits the
4,096-byte request line with its order's `how` block (G71); structured data comes first (G72); the commands change files only
with a backup and one audit line (G73); an order with person fields on, or with `recipes: off`, runs no recipe (G74).

## 9. The writer (next run)

Run 2 makes a model write a recipe from up to 5 pages. Alex decides these before that run; nothing here decides them:

1. **Which door first.** (a) The package's own model slots (`llm.py`: the local or API models the config names), so anyone who
   installs Ninshubur can use it; or (b) Alex's private Claude tool, outside the package, which no public user has. Both may come in
   time; which one run 2 builds first is Alex's call.
2. **What may leave the machine.** Writing a recipe needs the model to see page structure. Options: the pages' HTML as fetched
   (cut to a size), the HTML with text replaced by placeholders except near the wanted values, or only the parsed tree's shape.
   Which of these may go to which door (a local model sends nothing out), and whether a page of a site in trial may go at all.
3. **What is logged.** For each recipe written: the door, the model's name, the pages' hashes and sizes, the bytes sent and the
   cost, and whether any page text is kept (today: none).
