# Settings you can change by command

`ninshubur settings` is for the few numbers you tune as you learn what is worth your time: what a kind of suggestion is
worth, what your hour is worth, what a trip or a task costs. The page (`ninshubur serve`, section S5) shows the same
settings and runs the same code.

```
ninshubur settings list                 # each setting, its effective value and where the value came from
ninshubur settings list --all           # also the guardrail keys, read-only
ninshubur settings propose [--json]     # what your recorded decisions suggest, with the counts; writes nothing
ninshubur settings preview KEY=VALUE…   # old -> new, checked; writes nothing
ninshubur settings apply KEY=VALUE… --yes [--note TEXT]
ninshubur settings undo [ID]
ninshubur settings log [--last N]
```

## Two classes of key

A **learnable** key changes how suggestions are valued, costed, held and listed and nothing else. The list below is the whole list: a
key is learnable only if it is in it.

<!-- gen:settings-keys -->
| key | type | bounds | default | meaning |
|---|---|---|---:|---|
| `base_value_usd.cfp_submit` | number | 0 to 100000 | 800 | the starting value in USD of a suggestion of kind `cfp_submit`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.conference_prospecting` | number | 0 to 100000 | 600 | the starting value in USD of a suggestion of kind `conference_prospecting`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.hiring_signal_outreach` | number | 0 to 100000 | 250 | the starting value in USD of a suggestion of kind `hiring_signal_outreach`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.local_meeting_suggestion` | number | 0 to 100000 | 150 | the starting value in USD of a suggestion of kind `local_meeting_suggestion`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.outreach_window` | number | 0 to 100000 | 200 | the starting value in USD of a suggestion of kind `outreach_window`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.pain_content_idea` | number | 0 to 100000 | 60 | the starting value in USD of a suggestion of kind `pain_content_idea`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.service_request_lead` | number | 0 to 100000 | 400 | the starting value in USD of a suggestion of kind `service_request_lead`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.tool_deprecation` | number | 0 to 100000 | 300 | the starting value in USD of a suggestion of kind `tool_deprecation`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.tool_outage` | number | 0 to 100000 | 50 | the starting value in USD of a suggestion of kind `tool_outage`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.tool_price_change` | number | 0 to 100000 | 100 | the starting value in USD of a suggestion of kind `tool_price_change`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `base_value_usd.tooling_adopt` | number | 0 to 100000 | 100 | the starting value in USD of a suggestion of kind `tooling_adopt`, before the weight, relevance, confidence, timing, tier and calibration factors |
| `budgets.daily_human_minutes` | whole number | 0 to 1440 | 45 | your daily budget of human minutes, shown by `ninshubur budget` against the minutes logged today |
| `budgets.hourly_rate_usd` | number | 0 to 10000 | 60 | what an hour of your time is worth in USD; it turns a suggestion's minutes into its human cost |
| `corroboration_value_usd` | number | 0 to 100000 | 300 | the value in USD above which a suggestion resting on a single Tier 2 or 3 source is held as needing corroboration (the policy's own limit still applies) |
| `costs.minutes.cfp_submit` | whole number | 0 to 1440 | 120 | the minutes of your time a suggestion of kind `cfp_submit` is costed at |
| `costs.minutes.conference_prospecting` | whole number | 0 to 1440 | 20 | the minutes of your time a suggestion of kind `conference_prospecting` is costed at |
| `costs.minutes.hiring_signal_outreach` | whole number | 0 to 1440 | 15 | the minutes of your time a suggestion of kind `hiring_signal_outreach` is costed at |
| `costs.minutes.local_meeting_suggestion` | whole number | 0 to 1440 | 20 | the minutes of your time a suggestion of kind `local_meeting_suggestion` is costed at |
| `costs.minutes.outreach_window` | whole number | 0 to 1440 | 15 | the minutes of your time a suggestion of kind `outreach_window` is costed at |
| `costs.minutes.service_request_lead` | whole number | 0 to 1440 | 10 | the minutes of your time a suggestion of kind `service_request_lead` is costed at |
| `costs.minutes.tool_outage` | whole number | 0 to 1440 | 0 | the minutes of your time a suggestion of kind `tool_outage` is costed at |
| `costs.travel_abroad_usd` | number | 0 to 100000 | 600 | the cost in USD of an event abroad, or where the place is unknown |
| `costs.travel_same_city_usd` | number | 0 to 100000 | 0 | the cost in USD of an event in your own city |
| `costs.travel_same_country_usd` | number | 0 to 100000 | 150 | the cost in USD of an event elsewhere in your country |
| `exploration_share` | number | 0 to 0.5 | 0.1 | the share of `ninshubur suggest`'s list (rounded down) given to suggestions from below the cut, marked exploring, the same ones all day; 0 turns it off. Never proposed by `settings propose` |
<!-- /gen -->

Every other key of the configuration is a **guardrail** key. It changes what is fetched, stored, sent or admitted, so
`settings` shows it (with `list --all`) and never sets it: the `llm` block (endpoints, models, caps, the person-data
rule), `sinks`, `relevance`, `explorer`, `serve`, `sources` (with each source's trust block), `scheduler`, `budgets.daily_bytes`,
`user_agent`, `timezone`, `api`, and any key you added that is not in the table above. The policy (`policy.yaml` and the
shipped floor) is a separate file that `settings` never reads or writes; `ninshubur check` refuses a number in it that is
outside its key's range, and says when a fraction was rounded down (USAGE.md, "Your own policy"). To change a guardrail
key, edit `config.yaml` by hand; its comments are yours.

How long a person record stays is the policy key `retention.months` (shipped 12, counted from the last time the person
was seen), not the `retention_months` of an older `config.yaml`, which nothing reads. Your own `policy.yaml` can set it
lower, never higher; a lower number reaches a stored record when that person is next seen.

One more policy key is worth naming here because it decides how long a kind of file stays: `retention.gold_pages_days`
(shipped 90) is the number of days a page saved by `ninshubur gold build` stays under `gold/` in the data folder. It
lives in `policy.yaml`, not in `config.yaml`, so `settings` never touches it; your own `policy.yaml` can set it lower
(0 or more whole days), and a higher number is ignored with a note (guardrails row G64).

`user_agent` must start with `Ninshubur/`: write `Ninshubur/<anything>` on one line, at most 300 characters, for example
`Ninshubur/<version> (+https://example.org/contact)` with your own contact URL. Any other value stops every command at load
with exit code 3 and a line that says so, and `settings` refuses it the same way. A site must be able to identify the
crawler by name and block it in robots.txt, so robots.txt is always read for the product token `Ninshubur`, whatever
follows the slash.

Some of the learnable keys do less than their group suggests, as of this build:

- `budgets.daily_human_minutes` is shown by `ninshubur budget` against the minutes you logged today. It does not change
  a suggestion's value or its rank.
- `corroboration_value_usd` changes whether a suggestion resting on one Tier 2 or 3 source is held as needing
  corroboration, not what it is worth; the policy's own `corroboration.value_usd` is a ceiling it cannot raise.
- `costs.travel_*` change nothing yet: no suggestion counts a trip in its cost.
- A `base_value_usd` or `costs.minutes` key of a kind that nothing builds yet changes nothing. The kinds built today are
  `conference_prospecting`, `cfp_submit`, `hiring_signal_outreach`, `service_request_lead` and `tool_outage`.

## What your decisions suggest: `propose`

`propose` reads the decisions you recorded with `accept`, `dismiss` and `done --outcome --minutes` (the `feedback`
table, nothing else) and prints, for each `base_value_usd.<kind>` and `costs.minutes.<kind>` key, a number with the
counts behind it and the exact `ninshubur settings preview KEY=VALUE` line that checks it. It writes nothing and applies
nothing: a proposal becomes a setting only through `settings apply --yes` or the page's Apply. No other key is ever
proposed, `exploration_share` and the guardrails included.

The method is kept simple enough to check by hand:

- **Base values** count votes on the suggestions of that kind decided since the key's last `apply` or `undo`, so the
  same decisions never move a value twice. Only each suggestion's latest decision counts. Accepted or done is a yes and
  dismissed is a no; a `done` casts a second vote, yes when the outcome is `won`, `meeting` or `reply` and no otherwise.
  The target is the current value × 2 × the share of yes votes: half yes keeps it, more moves it up, fewer moves it down.
- **The evidence check** comes before any base value moves: the yes share's 95% Wilson interval (the same interval
  `evaluate` uses) must leave out 50%, so a lean that chance alone could explain proposes nothing. With 5 votes that
  takes 5 to 0 (or 0 to 5), with 10 it takes 9 to 1, with 20 it takes 15 to 5. A key that fails it gets status
  `unclear` and a line such as "4 of 5 votes yes (80%), 95% interval 38%–96%: not enough evidence to move it"; one that
  passes shows its interval too. Minutes have no such check: a median is a measurement, not a vote.
- **Minutes** follow the median of the minutes logged with `done --minutes` for that kind (all of them: the median is
  where the number should be, not a nudge). Each suggestion counts once. To correct its minutes, `accept` it again and
  give `done` the right total; `done` without `--minutes` keeps the minutes given before.
- Every proposal is a whole number (halves round up), inside the key's bounds and at most 25% from the current value in
  one round; the output says when a limit held it back. A key with fewer than 5 decisions (for minutes, 5 `done` with
  minutes logged) gets "not enough decisions yet (n of 5)" and no number. A value of 0 cannot take a 25% step: the output
  names the target and leaves it to you.
- Decisions on a kind that has no key of its own (an older kind) are listed as not counted.

`--json` prints the same report as one document (`method`, `decisions`, `uncovered`, `problem`, and `keys`, each with status
`proposal`, `steady`, `held`, `unclear`, `too_few` or `unreadable`). Exit status 1 means the decisions could not be read; no
database yet is not an error. `ninshubur status --json` and the page carry the same proposals under
`settings.proposals`; on the page each one has a **Preview** button that puts the number in the value box and asks the
same preview (press it again to take it out).

## Preview

`preview` checks every `KEY=VALUE` and prints what would change, with the value now and where it came from (`default`,
`config` for `config.yaml`, or `overlay` for `settings.yaml`). It writes nothing. It refuses, with the reason and exit
status 2, a guardrail key, a key that is not in the configuration (naming the nearest one when it looks like a typo), a
group such as `base_value_usd` (naming its settings), a value of the wrong type, and a value outside the bounds. If any
assignment is refused, nothing is applied.

## What `apply` does

`apply KEY=VALUE… --yes` makes the same checks as `preview`, and then:

- writes the changes to `settings.yaml` in the data home, a second file that is merged over `config.yaml` whenever a
  process starts. `config.yaml` is never written. The file is written whole to a temporary file and renamed into place,
  mode 0600 on Linux and macOS. It is rewritten each time, so keep your own comments in `config.yaml`;
- appends one line to `logs/settings.jsonl`: an id, the time, each key with its old and new value (and where the old one
  came from), and your `--note` (one line, up to 200 characters). The line holds no environment values and no secrets.
  The line goes down after the new file is written and before the rename, so a change never happens without its line; if
  the line cannot be written, nothing changes (exit 1);
- skips a key whose value is already the one asked for, and writes and logs nothing if that is every key;
- changes nothing in any process that is already running. **A new value takes effect at the next process start** (the
  next `ninshubur` command, or when the daemon is restarted); nothing is reloaded live, and the daemon's reload of
  `config.yaml` does not carry a new value into the running process either.

Without `--yes` it prints the preview and exits with status 2, saying so.

## Undo and log

`undo` restores what the last apply replaced (a value from `config.yaml` or the default comes back when the apply had put
the key in `settings.yaml` for the first time), logs that as its own line, and removes `settings.yaml` when nothing is
left in it. `undo ID` does the same for the apply with that id (see `log`). It is refused, with the reason, when:

- a key of that apply has changed again since (a later apply, or a hand edit): undo the later one first;
- that apply was already undone, or no such apply is logged;
- the audit line is not usable (a hand-edited line naming a guardrail key, or a value out of bounds).

`undo` with no id means the last apply; if that one is already undone it says so and you name an earlier one.

`log [--last N]` prints the last N audit lines (default 10), oldest first, with what each did and which were undone. A
line that cannot be parsed is skipped.

`apply --yes` and `undo` take turns: each one holds the file `settings.lock` in the data home while it reads
`settings.yaml` and the log, numbers its line and writes, and removes it when it ends. So two of them started at the same
moment never get the same id, and neither overwrites the other's change. A second one that finds the file refuses with
exit status 2 and writes nothing; run it again when the first has finished. A file left behind by a killed
command is taken over once its process is gone or it is 10 minutes old. If the refusal stays and no other `settings apply`
or `undo` is running, delete the file it names and run the command again.
`list`, `preview`, `log` and `apply` without `--yes` only read, and don't need the file.

## A hand-edited `settings.yaml`

The file is read with the same checks as `apply`: an entry for a guardrail key, an unknown key or a value out of bounds is
ignored with a warning and never applied (each command that loads the configuration prints it on standard error;
`settings list` prints it once, under the list, on standard output instead); the entries that pass are used.
`apply` and `undo` refuse to rewrite a `settings.yaml` that holds such an entry until you have removed it, so they never
drop something you wrote by accident.

A file that can't be read at all (saved in another character set than UTF-8, broken YAML, a list, no right to read it) is
refused by every command that loads the configuration, with exit status 3 and one line that names the file and the way
out. Left out, a value you set to 0 would be the default again. `ninshubur health` still answers and names the file, and a
daemon that is running keeps the settings it started with.
