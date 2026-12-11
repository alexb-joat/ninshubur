# Fleet: design spec, round 2

Status: decided (10 Dec 2026). Alex took D1 to D6 as recommended and approved the guardrail rows of section 9. Nothing here is built. Every `file:line` is from `main` at `e2469f1`. Round 2 adds the decisions and the checks that round 1 left open.

A fleet is up to five copies of the same crawler on one data folder. Each fails alone; all obey the same limits; the default stays one.

## 1. What Alex decided

**The guardrail rows (section 9).** G45 is reworded (one crawl per *source*, not per folder), and seven rows are added, G64 to G70. G44's closing paragraph is replaced and G9, G10 and G11 each gain a clause. No limit gets looser. **Approved.** The rows take the next free numbers when they are written into `docs/guardrails.md`.

**Where today's code differs from the outline, or the outline has a hole:**

| # | What | Options | Decided |
|---|---|---|---|
| D1 | G9 promises "one request at a time per host, across every source". The code keeps that only inside one process (`fetch.py:285`); G44 already admits that across processes only the start gap holds. With several crawlers on boards of one host (many boards share one API host) 2 to 4 requests to one host would overlap, which is new. | A: leave, reword G9. B: pace.db also records "a request to this host is under way until T" (one extra write when the request ends), so a start waits for the last request's end. | **B.** Politeness is never traded; B also closes today's daemon-versus-explorer overlap. Cost: same-host sources queue behind each other, as they do inside one crawler now. |
| D2 | "Check-and-spend becomes one write" cannot hold as written: the bytes are spent after the response (`fetch.py:902`), when the size is known. | A: reserve before the request, settle after. B: spend one write after, check stays a read (races stay). | **A.** The reserve is the body cap (8 MB at most, `fetch.py:471`). The reserve is the request's own body limit (`fetch.py:572`): 2 MB unless a plan says otherwise (`adapters/base.py:49`), 8 MB at most. With 4 crawlers at 4 sources each, up to 16 reservations are open at once: 32 MB at the usual limit and 128 MB at most, of a daily 200 MB. So a refusal that only open reservations cause is a wait, not the budget stop (section 6). |
| D3 | Installing 5 units for a default of 1 crawler leaves 4 sleeping processes running by default. | A: `install.sh` enables 5. B: plain `install.sh` stays as it is (today's single `ninshubur.service`); `install.sh --fleet` installs the template and enables all five, once. | **B.** One process stays the shipped default. After `--fleet`, no terminal is needed again (section 7). |
| D4 | A claim that ends by a kill counts as a crash. Laptop suspend, power cut and `systemctl restart` look the same to the table. | Count all, or count only what the heartbeats do not excuse, and make SIGTERM release cleanly. | **The second.** Without it three restarts in a row during one long crawl would stop a healthy source. The daemon has no SIGTERM handler today (checked: only `KeyboardInterrupt`, `__main__.py:353`). |
| D5 | A lease file that cannot be written (full disk, read-only) is, for pace.db, "keep your own pace" (fail open). For a lease that would allow two crawlers on one source. | Fail open, or closed. | **Closed** in fleet mode: no claim, no crawl, beat `lease_unavailable`. With `fleet.crawlers: 1` an unwritable lease is ignored and `crawl.lock` alone holds, as today. |
| D6 | The live socket (`schedule.py:560`) is served by the first daemon that binds it; later ones log a refusal. The page's live view would show one crawler. | Leave, or serve it from the lead. | **Leave** and label it in the page later. Not a safety matter. |

**Checked on 10 Dec, after round 1:** a page stored twice cannot make a second item (section 2); two inbox readers cannot store a line twice (section 3); the LLM caps are outside the fleet (section 6); `RETURNING` needs SQLite 3.35 (section 2). Still a stand-in, not a measurement: the memory of a sleeping crawler (section 7).

## 2. The lease table

New file `explorer/lease.db`, created like pace.db (folder 0700, file 0600, `pace.py:49`): the explorer's unit can write only there. One row per claimable thing: `source:<name>` and `lead` (section 3).

```sql
CREATE TABLE IF NOT EXISTS lease (
  name        TEXT PRIMARY KEY,
  holder      TEXT,                      -- 'ninshubur@2'; NULL when free
  token       TEXT,                      -- random per claim: the proof of ownership
  pid         INTEGER,                   -- the holder's process, so a dead holder is not waited for
  taken_at    REAL, renewed_at REAL,
  quiet_until REAL NOT NULL DEFAULT 0,   -- no request before this (take-over pause)
  crashes     INTEGER NOT NULL DEFAULT 0,
  last_end    TEXT                       -- ok | crash | skip | stopped | expired
);
```

The four statements. Each is one write; SQLite puts two writers in order, so exactly one of two simultaneous statements changes the row. `RETURNING` needs SQLite 3.35 or later (3.46.1 on the machine this was checked on): on an older library `fleet.crawlers` above 1 is refused at start, with the version in the message.

```sql
-- claim a free row (the first claim of a name is the INSERT)
INSERT INTO lease (name, holder, token, pid, taken_at, renewed_at, quiet_until)
VALUES (:name, :me, :tok, :pid, :now, :now, :now)
ON CONFLICT(name) DO UPDATE SET holder = :me, token = :tok, pid = :pid, taken_at = :now, renewed_at = :now
WHERE lease.holder IS NULL
RETURNING crashes;

-- take a held row. Read it first. It is expired (renewed_at older than 600 s, or more than an hour ahead of now)
-- or lockfile.alive(pid) is false. :crash is 0 when the heartbeats excuse the stretch (section 4) or the row is
-- `lead` (section 3), else 1. :deadline is a finite number above 0 and at most 60 (the module refuses another with a
-- ValueError; a request's own deadline is 20). :pid is read at each claim, not when the object is made.
-- The swap succeeds only if nobody renewed or took the row since it was read.
UPDATE lease SET holder = :me, token = :tok, pid = :pid, taken_at = :now, renewed_at = :now,
  quiet_until = :now + :deadline, crashes = crashes + :crash, last_end = 'expired'
WHERE name = :name AND token = :seen_tok AND renewed_at = :seen_renewed
RETURNING crashes;

-- renew
UPDATE lease SET renewed_at = :now WHERE name = :name AND token = :tok;          -- 0 rows: the claim is gone

-- release (:end is ok, crash, skip or stopped; :crash is 0 for `lead`, else 1)
UPDATE lease SET holder = NULL, token = NULL, pid = NULL, last_end = :end,
  crashes = CASE :end WHEN 'ok' THEN 0 WHEN 'crash' THEN crashes + :crash ELSE crashes END
WHERE name = :name AND token = :tok;
```

**Clock.** The wall clock (`time.time`), the one `lockfile.py:21` and `pace.py` use: it counts through a suspend and is one clock for every process on the machine. A `renewed_at` more than an hour ahead counts as expired (the rule of `pace.py:31`). Timings are those of `crawl.lock`: renew every 60 s (`schedule.py:63`), expired after 600 s (`lockfile.py:21`). Renewal is a task on the crawler's own event loop, not a thread: the thread of `lockfile.py:59` keeps renewing while the loop hangs, which hides a hung crawler.

**The crawl.** `Scheduler.run_source` (`schedule.py:260`) claims `source:<name>` first; if another holds it, the source is skipped and nothing is written. Under the claim it reads the source row again (`schedule.py:278`) and stops if `next_due_at` is now in the future: else A, which listed the source as due, could crawl it again right after B finished. It releases with `ok`, `crash` (an exception left `_run_source`), `skip` (nothing done) or `stopped` (the STOP file).

**When a holder finds its claim gone.** A crawler sends a request only if its claim was renewed within the last 30 s (a negative age counts as old) and `quiet_until` has passed (a `quiet_until` more than 60 s ahead of now, the largest deadline a claim may name, is no pause any claim set: a clock was stepped back, and it counts as passed; a claim of a free row leaves `quiet_until` as it is, because the old holder's request may still be in flight). Otherwise it renews first; zero rows means the claim is gone, the source's crawl ends at once with no write to its schedule or state (`schedule.py:305`, `:304`), and the report says `lease_lost`. The check is a new transport beside `StopFileTransport` (`fetch.py:167`: asked right before each request, robots.txt and redirect hops included), so it runs after the host gate's wait, which a `Retry-After` can stretch to an hour (`fetch.py:302`). A check between plans (`schedule.py:334`) only ends a lost crawl sooner.

**Why two crawlers never send for one source at once.** A's last renewal succeeded at t, and A sends at s <= t + 30. B takes only if the `renewed_at` it read is older than 600 s at tB, and its swap fails if the row changed since: so tB > t + 600 > s + 20. A request lasts at most 20 s: one timer covers connect, headers and body (`fetch.py:735`), and a user policy can only lower the shipped value (`fetch.py:474`, `policy.py:408`). So A's last request ends before B can take. A renewal and a take-over write one row under SQLite's write lock: they cannot both succeed. The one gap is a suspend inside a request: its timer is monotonic and stops while the machine sleeps, so on waking it can still finish. So a take-over sets `quiet_until` 20 s ahead, and the taker sends nothing before it (G65). A process stopped with `SIGSTOP` is covered alike.

**A holder whose process is gone** is taken at once, without the 600 s. That is safe only because a dead process sends nothing, so it rests on `lockfile.alive` (`lockfile.py:69`, which asks the kernel) being right: every crawler must see the same process list. Today's unit does (`deploy/linux/install.sh` isolates no process ids). A unit that hides processes from each other must not use this path; step 7 checks the explorer's sandbox for it.

**Storing a page.** A crawler renews its claim right before it stores a fetched page, and drops the page when the claim is gone. Without that, a late holder could store one page after another crawler took the source. Checked: it could never make a second item, because an item is found by its `uid` before it is written and `uid` is unique (`ingest.py:324`, `db.py:57`). But the page's counters would count twice (a candidate's `count`, `ingest.py:405`; one more snapshot row, `ingest.py:438`), and two crawlers storing the same new item in the same instant would give the second a `UNIQUE` error, which would count as a crash.

## 3. The lead

A crawler claims `lead` at the start of each tick with the same statements, and the holder renews it every tick (30 s). A crawler that sleeps (section 7) or exits cleanly releases it. If the lead's process is gone, another takes `lead` within one tick; if it hangs or the machine was off, after 600 s. The jobs below run today in every tick of the one daemon; in a fleet only the holder runs them. The rest of the tick (`write_heartbeat`, the reloads, `sync_sources`, `network_ready`, the crawl) stays per crawler.

| Job | Today | After |
|---|---|---|
| Reputation decay (weekly, guarded by `meta.last_decay_at`) | `schedule.py:637` | lead only |
| The explorer's hand-off inbox (`Inbox.read`, offsets in `explorer_inbox`) | `schedule.py:638` via `:531` | lead only |
| Retention sweep (hourly, guarded by the last sweep time) | `schedule.py:639` via `:543` | lead only |
| Suggestions rebuild, sinks, weekly digests | `schedule.py:640` runs `after_tick`, built at `__main__.py:331` | lead only |

The decay and the sweep skip themselves when run too soon, so a change of lead repeats one at worst. The lead runs a job only while its `lead` claim was renewed in the last 30 s, the rule of section 2. Checked for the inbox: two readers that overlapped could not store a line twice, because every line goes through the same `uid` lookup (`explorer/handoff.py:494`); the file's `lines` and `stored` counters would count that stretch twice (`explorer/handoff.py:500`), and the offset would end in the same place. The lead's jobs run while the STOP file exists, as now (`schedule.py:637` is outside the STOP branch).

**The `lead` row is never counted.** Nothing stops the lead at 3 crashes (section 4 stops a source), so a take-over of `lead` and a release of it with `crash` never add to `crashes`: `lease.py` passes 0 for that row, so the wiring cannot get it wrong. (Alex approved this rule and the excuse rule of section 4 on 10 Dec 2026, both as recommended.)

## 4. Stop after three crashes

A crash is the end of a claim by an exception that left `_run_source` (today it lands in the tick's `except`, `schedule.py:643`, and the source is tried again 30 s later, endlessly), or by a take-over of an expired or dead holder, unless the machine explains the stretch from `renewed_at` to the take-over. The rule is one function, `lease.machine_excuses`, over the beats (`heartbeat.excused`, `heartbeat.py:110`, supplies the intervals):

1. Only what the machine did excuses: it slept (suspend) or it was off (the boot time changed). Being offline excuses nothing: a renewal is a local write.
2. Suspend: excused when at most one renewal period (60 s) of awake time lies between the last renewal and the start of the sleep, and at most one period between the end of the sleep and the take-over. Each side has its own bound; they are not added (with several sleeps, each awake stretch between them has the bound). A healthy holder renews within one period of waking, so a longer silence after the wake is a crash.
3. Machine off: excused when the daemon's boot time changed between the last renewal and the take-over. No bound on the taker's delay after boot: the holder's process no longer exists, and crawlers start late after a boot.
4. Beats that cannot be read excuse nothing, a stretch no beat explains is never excused, and a stretch that starts after now is never excused.

A SIGTERM from systemd is not a crash: the daemon will release with `stopped` (D4).

The count is `lease.crashes` in the source's own row, so it outlives crawlers and restarts. It goes up in the take-over (`:crash`) and in a release with `crash`; it goes to 0 on a release `ok` and on `ninshubur sources review NAME --clear` (`__main__.py:887`, which calls `ingestor.clear`, `ingest.py:448`, and will also zero the lease row). Time never resets it.

When a write leaves `crashes` at 3, the crawler that wrote it sets `sources.health = 'crash_loop'` with the exception's class name (`ingestor.set_health`, `ingest.py:103`) and writes `source_crash_loop` to the policy log. `due` already skips a source whose health is not `ok` or `suspect` (`schedule.py:229`), so every crawler leaves it alone. A person sees it in `ninshubur status` and the page's source list (`health_label`, `schedule.py:679`), in `ninshubur health` as the new reason `source_crashing` (degraded), and in the stop table as a **safety** row `crash_loop`: only the person's command reopens it. The other sources go on.

## 5. Shared back-off

Today `Retry-After` and the breaker are per process (`HostState`, `fetch.py:53`; `fetch.py:301`; `fetch.py:291`; the refusal `fetch.py:559`). pace.db takes over both, with the same clock as the start gap.

| What | Written by | Where | Read by |
|---|---|---|---|
| `Retry-After` until | the crawler that got the 429 or 503 (`fetch.py:662`, `:662`) | `pace.retry_until`: the later of the old and new value, never above one hour (`fetch.py:302`) | every `SharedPace.claim` (`pace.py:57`): the booked start is at least `retry_until`, so each crawler waits for the slowest rule |
| Error times | `fetch.py:616`, `:664` | table `host_errors(host, at)`, rows older than 600 s deleted in the same write | the same write |
| Breaker open until | the write that sees the 5th error in 600 s (`fetch.py:47` to `:47`) | `pace.paused_until` = now + 3600 s; the error rows for that host are cleared | `gate.paused()` (`fetch.py:265`), so the `circuit_open` refusal (`fetch.py:559`) is the same for all crawlers |

Columns are added with a guarded `ALTER TABLE` in `_connect` (`pace.py:54`); a process not yet restarted ignores them. When the file cannot be used a crawler keeps its own memory state and says so once, as today. The explorer's fetcher uses the same code.

**What stays as it is:** the booking of request starts (`SharedPace.claim`), the one-second floor, the explorer's 5 s, `FORGET_S` and `FUTURE_MAX_S`. D1 adds one thing: the end of a request.

## 6. Budget in one write

Today the check reads the ledger (`fetch.py:555` via `bytes_today`, `fetch.py:503`; table `budget_ledger`, `db.py:101`; looks are added from the fetch log) and the spend is written after the response (`ledger_add`, `fetch.py:902`, `db.py:266`). Two crawlers can both pass the check, then both spend. With D2 option A the reservation is one statement (the sum and the insert run under one write lock):

```sql
INSERT INTO budget_ledger (ts, kind, amount, ref)
SELECT :now, 'bytes', :reserve, :source
WHERE (SELECT COALESCE(SUM(amount), 0) FROM budget_ledger WHERE kind = 'bytes' AND ts >= :now - 86400)
      + :looks + :reserve <= :cap;
```

`:reserve` is the request's own body limit (`fetch.py:572`). The row is written with kind `bytes_open`, and the sum counts both kinds. After the response `UPDATE budget_ledger SET kind = 'bytes', amount = :actual WHERE id = :id` settles it, on every way out of the request (a `finally`).

No row inserted: if the settled bytes alone leave no room, refuse with the same `byte_budget` refusal (`fetch.py:556`). If only open reservations fill the room, the answer is a new code, `budget_busy`: the request waits and asks again, for the request deadline at most, since the reservations ahead of it settle within that time. `budget_busy` is not the budget stop and does not halt the explorer's cycle. An open reservation older than 60 s belongs to no living request and counts as spent, so one lost in a crash cannot make the others wait. Unchanged: a cap of 0 means no check (`fetch.py:555`); a look can overshoot by one page, since looks are counted from the log; robots.txt bytes stay out of the ledger (`fetch.py:902` is the only `ledger_add` of bytes that a `grep` found). If the insert fails (full disk) the request is not sent. The LLM caps (`llm.py:175`, `:291`) have the same check-then-spend shape. Checked: no crawler calls the LLM. The client is built only by `ninshubur qualify` (`__main__.py:1145`) and the order try-out (`tryit.py:253`), both started by a person, so the fleet leaves them alone.

## 7. Units and settings

**Setting:** `fleet.crawlers`, default 1, a whole number 1 to 5, validated in `config.py` beside `scheduler.jitter` (`config.py:254`) and added to `DEFAULTS` (`config.py:28`). A guardrail key: `settings` shows it and never sets it (`settings.py:77`); a person edits `config.yaml`. Every crawler rereads it each tick (the stamp check of `schedule.py:127`, which today only logs "restart needed" for such keys).

**Units:** `install.sh --fleet` writes one template `ninshubur@.service`, with today's hardening block and `ExecStart=... -m ninshubur run --daemon --name ninshubur@%i`, and enables instances 1 to 5 once (D3). The package starts no process: G28 is unchanged, the installer is a shell script outside it. Each unit may use up to 512 MB (`MemoryMax`). A sleeping crawler is the same process doing nothing, so today's daemon stands in for it: 50 MB at rest, 68 MB at its highest in the 4.4 hours before the reading on 10 Dec. Four of them would hold about 0.2 GB. No sleeping crawler exists yet to measure.

**A crawler numbered above `fleet.crawlers` sleeps:** it finishes the source in hand, releases every claim and `lead`, then only beats (`why: sleeping`, nothing due) and rereads the setting. Raising the setting wakes it within a tick.

**Today's `ninshubur.service`:** `install.sh --fleet` stops, disables and removes it first: it would be a sixth crawler with no number. With `fleet.crawlers: 1` a crawler also takes `crawl.lock` as now, so one crawler behaves exactly as today (it claims leases nobody contests, and a lease file it cannot write is ignored). With 2 or more the crawlers do not take `crawl.lock`; a manual `ninshubur run` is a crawler named `run@<pid>` that claims sources like the rest and is refused per source, not for the whole run. A hand-started `run --daemon` is refused unless given a free `--name`.

**Back to one crawler:** set `fleet.crawlers: 1` (the others sleep within a tick), or `install.sh --solo` (stops the instances, removes the template, installs today's unit).

## 8. Heartbeat and uptime per crawler

Each crawler appends to the same daily files in `logs/beats/` with a new field `crawler`. Stream names: `daemon` while `fleet.crawlers` is 1 (history unchanged), and `ninshubur@1` to `ninshubur@5` when it is 2 or more. `ninshubur uptime` prints one line for each, shaped like today's `daemon` line, plus `fleet: 4 of 5 working`. A sleeping crawler's line says `sleeping`; its beats are idle, not lost. A tick whose due sources were all claimed elsewhere beats `held_elsewhere`, not due. `health` gains `lease_expired` (a row not renewed for 600 s) beside `lock_expired` (`health.py:235`). `heartbeat.WHO` (`heartbeat.py:29`) must accept the names.

## 9. Guardrails

New wording and rows, in the format of `docs/guardrails.md`. The tests of `tests/test_lease.py` named here exist (the lease module is built and called by nothing yet); the others do not exist yet, and a later run writes them with the code. The last row on `main` at `e2469f1` is G63, so the rows are numbered from G64 here; another branch may take G64 first, and then these move up.

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G45 (reworded) | One crawl at a time **per source**, on one data folder. A crawler claims a source in one write before it crawls it, renews the claim while it works and releases it at the end; a source held by another crawler is skipped. With `fleet.crawlers: 1` the daemon's tick and `ninshubur run` also hold `crawl.lock` and refuse as before (exit 2; `daemon_tick_waits_for_crawl` once). `look` and `lookup` take no claim: G44 spaces them. | `ninshubur/lease.py::Lease.claim`<br>`ninshubur/schedule.py::Scheduler.run_source`<br>`ninshubur/schedule.py::Scheduler.run_once` | `tests/test_lease.py::test_two_real_processes_never_hold_one_source`<br>`tests/test_crawl_lock.py` (today's three tests, solo mode) |
| G64 | A crawler sends no request for a source unless its claim was renewed in the last 30 seconds, checked right before each connection (robots.txt and redirect hops included). A claim it cannot renew ends that source's crawl with no write to its schedule, and a page fetched under it is not stored. | `ninshubur/fetch.py::LeaseTransport.handle_async_request`<br>`ninshubur/schedule.py::Scheduler._run_source` | `tests/test_lease.py::test_a_holder_whose_claim_was_taken_sends_nothing`<br>`tests/test_lease.py::test_the_check_runs_after_the_hosts_wait`<br>`tests/test_lease.py::test_a_page_fetched_under_a_lost_claim_is_not_stored` |
| G65 | A claim not renewed for 600 seconds, or whose holder's process is gone, may be taken by another crawler; the taker sends nothing for the request deadline (20 seconds at most), and a take-over adds one to the source's crash count unless the machine was suspended or off. Taking from a gone process at once holds only where every crawler sees the same process list. | `ninshubur/lease.py::Lease.claim`<br>`ninshubur/lease.py::Lease._takeable`<br>`ninshubur/lease.py::machine_excuses` | `tests/test_lease.py::test_a_claim_of_a_dead_process_is_taken_and_counted`<br>`tests/test_lease.py::test_a_take_over_waits_out_the_request_deadline`<br>`tests/test_lease.py::test_a_suspend_is_not_a_crash`<br>`tests/test_lease.py::test_a_suspend_is_excused_when_each_side_of_it_is_inside_one_renewal_period`<br>`tests/test_lease.py::test_offline_excuses_nothing`<br>`tests/test_lease.py::test_a_changed_boot_time_excuses_whatever_the_delay_after_it`<br>`tests/test_lease.py::test_real_processes_taking_over_never_win_one_seen_token_twice` |
| G66 | The decay, the explorer's hand-off inbox, the retention sweep, the suggestions rebuild, the sinks and the digests run only in the crawler that holds `lead`. | `ninshubur/schedule.py::Scheduler._daemon` | `tests/test_lease.py::test_only_the_lead_runs_the_once_only_jobs`<br>`tests/test_lease.py::test_a_dead_lead_is_replaced` |
| G67 | A source whose claim ended in a crash three times in a row is stopped (`health: crash_loop`), and only `ninshubur sources review NAME --clear` reopens it. No timer or restart does. The other sources go on. | `ninshubur/lease.py::Lease.release`<br>`ninshubur/stopcodes.py` (row `crash_loop`, safety) | `tests/test_lease.py::test_three_crashes_stop_a_source_and_nothing_reopens_it`<br>`tests/test_stopcodes.py` (row present) |
| G68 | `Retry-After` and the error breaker of a host are written to `explorer/pace.db`: a crawler waits for the slowest rule any process has set, and a host paused by one is paused for all. When the file cannot be used, a process keeps its own state and says so once. (Replaces the last paragraph under G45, "What stays with each process", and extends G10.) | `ninshubur/pace.py::SharedPace.note_retry_after`<br>`ninshubur/pace.py::SharedPace.note_error`<br>`ninshubur/fetch.py::HostGate.paused` | `tests/test_pace.py::test_a_retry_after_seen_by_one_crawler_holds_the_other`<br>`tests/test_pace.py::test_the_breaker_opens_for_every_process` |
| G69 | The daily byte budget is reserved in one write before each request and settled after it; a request that cannot be counted is not sent. The reserve is the request's own body limit. A request held back only by open reservations waits (`budget_busy`); it is not refused as over budget. Extends G11, so it holds for all crawlers together. If D1 is accepted, G9 reads "across every process on the folder" and the same file holds the end of each request. | `ninshubur/fetch.py::Fetcher.fetch`<br>`ninshubur/db.py::ledger_reserve` | `tests/test_fetch.py::test_two_processes_cannot_spend_past_the_budget`<br>`tests/test_fetch.py::test_a_failed_reservation_sends_nothing`<br>`tests/test_fetch.py::test_open_reservations_make_a_request_wait_not_stop`<br>`tests/test_pace.py::test_a_start_waits_for_the_last_requests_end` |
| G70 | `fleet.crawlers` is a whole number from 1 to 5 (default 1); a crawler numbered above it sends nothing. The package starts no process; `install.sh` installs the units. | `ninshubur/config.py::_validate_load`<br>`ninshubur/schedule.py::Scheduler._daemon` | `tests/test_guardrails.py::test_fleet_size_is_bounded`<br>`tests/test_lease.py::test_a_crawler_above_the_setting_sleeps`<br>`tests/test_cli.py::test_package_has_no_subprocess_eval_pickle` (G28's) |

## 10. Failure cases

`scripts/drill.py` gets one case per row (cases 9 to 17, `scripts/drill.py:345`); each ends in "recovered" or "stopped, and says why", on a held clock with no network.

| Case | What must happen | Proof |
|---|---|---|
| A crawler killed in mid-crawl (SIGKILL) | its claim is taken within 30 s (dead pid) or 600 s; the source crashes +1; no request is sent in the 20 s after take-over; no data lost beyond the page in flight | drill case "a crawler killed halfway in a fleet" and `test_a_claim_of_a_dead_process_is_taken_and_counted` |
| Two crawlers claim at once | exactly one gets the row; the other skips the source | `test_two_real_processes_never_hold_one_source` (the shape of `tests/test_pace.py::test_two_real_processes_never_start_within_the_gap`) and a drill case |
| Sleep and wake (longer than 600 s) | each holder renews or finds the claim gone before its next request; a source another took is not crawled twice; the suspend is not a crash | drill case on the held clock (like `scripts/drill.py:192`) and `test_a_suspend_is_not_a_crash` |
| A full disk | no claim, renewal or reservation can be written: no request is sent, beats say `lease_unavailable`; recovers when space returns | drill case, with the write made to fail |
| The STOP file | no request leaves (G14); claims are released `stopped`; crash counts do not move; lead jobs go on | `tests/test_stop.py` (today's two) and a drill case |
| A crashing source | stopped after 3, shown as `crash_loop`, the other sources keep crawling; `sources review --clear` reopens it | `test_three_crashes_stop_a_source_and_nothing_reopens_it` and a drill case |
| A dead lead | another crawler takes `lead`; each once-only job runs once per its period | `test_a_dead_lead_is_replaced` and a drill case |
| Two sources on one host in two crawlers (D1) | starts at least a gap apart and never overlapping | `test_a_start_waits_for_the_last_requests_end` |
| `fleet.crawlers` lowered while crawling | the extra crawlers finish the source in hand, release, sleep | `test_a_crawler_above_the_setting_sleeps` |
| The pace file unusable | each crawler keeps its own state and says so once; leases are separate and fail closed (D5) | `tests/test_pace.py::test_an_unusable_file_keeps_the_own_pace_and_says_so_once` (today's) and a drill case |
