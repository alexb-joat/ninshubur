# Guardrails

This page lists what Ninshubur promises it will not do, or will always do, and where each promise lives: the function that enforces it and the test that fails if someone breaks it.

**What the guardrails cover.** The behaviour of the code as it ships in this repository. When this page was written, each row was broken once on purpose with a one-line change to the enforcing code, and its test failed every time. None of them is a setting: `config.yaml`, `policy.yaml`, the `settings` commands, the local page and the learning loop can make Ninshubur stricter, never looser, on every row here.

**What they do not cover.** Ninshubur is AGPL code that is already public. Anyone can fork it and remove any row on this page by editing the code; a fork must use another name ([README](../README.md#what-it-will-not-do)). The guardrails also can't judge what a site's terms allow: a person reviews that before a source is admitted (row G20). And the content detectors match known patterns, so a hostile page that uses none of them is not flagged (README, Known limits).

How to read a row: **Promise** is the rule in plain words. **Enforced in** names the file and function (`file::Class.method`). **Test** names the test that fails without the rule; the first one listed is the one the mutation pass ran. `tests/test_guardrails_doc.py` checks that every function and test named here exists.

## Identifying itself, and robots.txt

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G1 | Every request's User-Agent starts with `Ninshubur/`. `config.yaml`, the settings overlay and a config built in code are all refused if it doesn't; the default names the project page and its issue tracker as the contact. | `ninshubur/config.py::user_agent_problem`<br>`ninshubur/config.py::Config.user_agent` | `tests/test_config.py::test_a_user_agent_that_does_not_name_the_crawler_is_refused_at_load`<br>`tests/test_config.py::test_a_config_built_by_hand_still_cannot_send_a_browser_user_agent`<br>`tests/test_settings.py::test_settings_never_set_a_browser_user_agent_and_say_why` |
| G2 | robots.txt is read for the product token `Ninshubur` (then `*`), whatever else the User-Agent says, so `User-agent: Ninshubur` always reaches it. The README's block for site owners (`User-agent: Ninshubur` / `Disallow: /`) shuts it out, and a newly added rule applies at most a day after the last read of robots.txt. | `ninshubur/fetch.py::RobotsCache.evaluate`<br>`ninshubur/fetch.py::RobotsCache.cached` | `tests/test_fetch.py::test_robots_rules_for_ninshubur_apply_whatever_the_user_agent_adds`<br>`tests/test_fetch.py::test_the_readme_robots_block_shuts_ninshubur_out_within_a_day` |
| G3 | A path robots.txt disallows is never requested, and every redirect target is checked against robots.txt again, so a redirect can't lead past a `Disallow`. | `ninshubur/fetch.py::Fetcher._robots_refusal`<br>`ninshubur/fetch.py::Fetcher.fetch` | `tests/test_fetch.py::test_robots_disallow_and_crawl_delay`<br>`tests/test_fetch.py::test_a_redirect_on_the_same_host_obeys_robots_for_its_target` |
| G4 | When robots.txt can't be read (a network error, a 5xx answer, a redirect it can't follow), the whole host is off limits; it is asked again after ten minutes (RFC 9309, 2.3.1.4). | `ninshubur/fetch.py::RobotsCache.unreachable`<br>`ninshubur/fetch.py::RobotsCache.cached` | `tests/test_fetch.py::test_unreadable_robots_disallows_for_ten_minutes_not_a_day` |
| G5 | When robots.txt answers 401 or 403, the whole host is off limits, unless a person recorded that exact answer as `robots_reviewed_status` for the source after reading the site's terms, and then only on the adapter's fixed hosts. | `ninshubur/fetch.py::RobotsCache.evaluate`<br>`ninshubur/fetch.py::Fetcher._robots_verdict` | `tests/test_fetch.py::test_robots_403_means_no_robots_allowed`<br>`tests/test_fetch.py::test_robots_401_passes_only_with_the_exact_reviewed_status`<br>`tests/test_fetch.py::test_robots_exception_never_covers_a_host_outside_the_adapters_fixed_hosts` |
| G6 | robots.txt can't be switched off: `fetch.robots.honour: false` in `policy.yaml` is ignored with a note. | `ninshubur/policy.py::TRUE_ONLY`<br>`ninshubur/policy.py::_merge` | `tests/test_policy.py::test_user_policy_can_only_tighten` |
| G7 | robots.txt is parsed up to 500 KiB and followed through up to five redirects on the same site (RFC 9309, 2.5 and 2.3.1.2); past that, the host is off limits rather than read as "no rules". | `ninshubur/fetch.py::Fetcher._read_robots` | `tests/test_fetch.py::test_oversized_robots_is_parsed_up_to_500_kib_not_ignored`<br>`tests/test_fetch.py::test_robots_redirect_off_site_or_past_five_hops_closes_the_host` |
| G8 | A robots.txt `Crawl-delay` is waited out between two requests to the host. | `ninshubur/fetch.py::HostGate.wait` | `tests/test_fetch.py::test_robots_disallow_and_crawl_delay` |

## How hard it asks

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G9 | One request at a time per host, across every source, and at most one a second (`fetch.per_host_rps_max`); config can only make it slower. | `ninshubur/fetch.py::HostGate.slot`<br>`ninshubur/fetch.py::Fetcher.__init__` | `tests/test_fetch.py::test_sources_sharing_a_fetcher_take_turns_on_a_host`<br>`tests/test_fetch.py::test_per_host_pacing` |
| G10 | A 429 or 503 answer's `Retry-After` is honoured for that host, up to one hour (60 seconds when it is missing or unreadable). Five errors from a host within ten minutes pause it for an hour. | `ninshubur/fetch.py::HostGate.note_retry_after`<br>`ninshubur/fetch.py::HostGate.note_error` | `tests/test_fetch.py::test_retry_after_and_circuit_breaker` |
| G11 | Once the day's byte budget is spent, every further request is refused before it is sent. | `ninshubur/fetch.py::Fetcher.fetch` | `tests/test_fetch.py::test_byte_budget_gate` |
| G12 | Redirects are followed only on the same site (a `www.` twin counts), at most `fetch.max_hops` of them (2), and never to `http`. | `ninshubur/fetch.py::Fetcher.fetch` | `tests/test_fetch.py::test_off_host_redirect_is_integrity`<br>`tests/test_fetch.py::test_www_twin_redirect_is_followed_but_other_subdomains_are_not` |
| G13 | Every body is read as a stream under a byte cap (8 MB at most), with a guard against decompression bombs and a total deadline per request (20 s), so a slow or huge answer can't hold the crawler. | `ninshubur/fetch.py::Fetcher._stream`<br>`ninshubur/fetch.py::BoundedDecoder.steps` | `tests/test_fetch.py::test_a_body_that_declares_no_length_is_cut_off_at_the_cap`<br>`tests/test_fetch.py::test_size_cap_streams_and_aborts`<br>`tests/test_fetch.py::test_decompression_bomb_guard`<br>`tests/test_fetch.py::test_slow_drip_and_silent_servers_hit_the_total_deadline` |
| G14 | While the `STOP` file exists (`ninshubur stop`), nothing is requested by the crawler, a run, a lookup or the explorer; the check runs again right before each connection. | `ninshubur/fetch.py::Fetcher.fetch`<br>`ninshubur/fetch.py::StopFileTransport.handle_async_request` | `tests/test_stop.py::test_stop_refuses_a_fetch_before_any_request_and_resume_fetches_again`<br>`tests/test_stop.py::test_the_transport_refuses_a_request_made_after_the_stop_file_appeared` |

## Where it goes

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G15 | Every request to a website goes through one gate, `fetch.py`. The other modules that use the network talk only to the model endpoints in `config.yaml` (local by default), to Unix sockets on this machine, or to a loopback self-test of the explorer's sandbox. | `ninshubur/fetch.py::Fetcher.fetch` | `tests/test_guardrails.py::test_only_the_fetch_gate_opens_connections_to_websites` |
| G16 | A source reads only its adapter's fixed hosts (plus, for the event-sites adapter, the event hosts an admitted Tier 1 dataset lists, and, for the feed adapter, exactly the hosts of the https URLs a person wrote into that source's `params.feeds`, at most 5 URLs). A URL found in a page or a feed entry is never a fetch target, except row G17. | `ninshubur/policy.py::Policy.allow_fetch`<br>`ninshubur/adapters/feed.py::feed_urls` | `tests/test_fetch.py::test_policy_refusals_never_touch_the_network`<br>`tests/test_policy.py::test_allow_fetch_gate`<br>`tests/test_feed.py::test_a_feed_url_on_host_a_cannot_make_the_fetcher_touch_host_b`<br>`tests/test_feed.py::test_plan_refuses_unsafe_feed_urls_with_a_clear_note`<br>`tests/test_adapters.py::test_adapter_never_fetches_urls_from_content` |
| G17 | The one exception for the crawler: the event-sites adapter may follow at most 4 links per page (`fetch.derived_links.max_per_document`), on the same site, whose path or text names speakers, sponsors, exhibitors, partners, the lineup or the agenda. `policy.yaml` can narrow this, never widen it, and a larger `pages_per_event` in `config.yaml` doesn't raise it. | `ninshubur/policy.py::Policy.allow_derived_link`<br>`ninshubur/schedule.py::Scheduler._crawl` | `tests/test_policy.py::test_derived_links_policy`<br>`tests/test_policy.py::test_derived_links_user_policy_tightens_only`<br>`tests/test_event_sites.py::test_the_policy_caps_links_followed_per_page_whatever_config_asks` |
| G18 | LinkedIn, Facebook, X/Twitter and Reddit, and their subdomains, are never fetched; `policy.yaml` can add hosts to that list, never remove one. | `ninshubur/policy.py::Policy.host_denied`<br>`ninshubur/policy.py::MERGE_RULES` | `tests/test_fetch.py::test_policy_refusals_never_touch_the_network`<br>`tests/test_policy.py::test_user_policy_can_only_tighten` |
| G19 | URLs are `https` on port 443 only: no user name or password in the URL, no IP address, no punycode, and no host that resolves to a loopback, private, link-local or similar address. The connection goes to the address that was checked, so DNS can't swap it afterwards. | `ninshubur/policy.py::check_url`<br>`ninshubur/fetch.py::Fetcher._private_address`<br>`ninshubur/fetch.py::PinnedTransport.handle_async_request` | `tests/test_policy.py::test_check_url`<br>`tests/test_fetch.py::test_private_addresses_are_never_contacted`<br>`tests/test_fetch.py::test_dns_rebinding_cannot_swap_the_address_after_the_check` |

## Admission: who decides what is read

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G20 | `sources add` writes a source only after its test fetch passes the H1–H8 checklist: owner, terms, licence and legal basis recorded, robots.txt allows it, https on fixed hosts, its schema holds, a public or licensed read (no login, paywall or CAPTCHA), a rate limit and size within the cap, a business question, and a named reviewer within the review period. | `ninshubur/policy.py::Policy.admission_check`<br>`ninshubur/__main__.py::cmd_sources_add` | `tests/test_policy.py::test_admission_refuses_each_hard_criterion`<br>`tests/test_cli.py::test_sources_test_refuses_bad_source` |
| G21 | A source in `config.yaml` without a complete trust block (owner, terms, licence, legal basis, rate limit, reviewer, review date and interval, among others) stops the whole config from loading. | `ninshubur/config.py::_source` | `tests/test_config.py::test_with_no_policy_the_trust_fields_in_code_are_still_checked` |
| G22 | A source whose review is overdue, or whose health is `quarantined` or `broken`, is not fetched. | `ninshubur/policy.py::Policy.allow_fetch` | `tests/test_fetch.py::test_health_and_review_gate` |
| G23 | No credentials (`Authorization`, `Cookie`, API-key headers) are sent, except to a licensed API whose adapter declares its key. | `ninshubur/fetch.py::Fetcher.fetch` | `tests/test_fetch.py::test_credential_header_only_for_licensed` |

## Settings can only tighten

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G24 | `policy.yaml` may tighten the shipped policy, never loosen it: a looser value is ignored with a note, a value the code can't read is refused, and a file that doesn't parse stops Ninshubur from fetching at all. | `ninshubur/policy.py::_merge`<br>`ninshubur/policy.py::Policy.load` | `tests/test_policy.py::test_user_policy_can_only_tighten`<br>`tests/test_policy.py::test_a_looser_explorer_limit_is_never_taken`<br>`tests/test_policy.py::test_malformed_user_policy_fails_closed` |
| G25 | The `settings` commands, the local page's settings form (`/api/settings`) and the learning loop change only how suggestions are valued and ranked; no key that changes what is fetched, stored, sent or admitted can be set through them. | `ninshubur/settings.py::LEARNABLE`<br>`ninshubur/settings.py::merge_overlay` | `tests/test_settings.py::test_the_split_of_the_defaults_into_learnable_and_guardrail_is_the_stated_one`<br>`tests/test_settings.py::test_a_tampered_overlay_is_ignored_with_a_warning_and_never_applied`<br>`tests/test_learn.py::test_only_base_values_and_minutes_are_candidates_and_never_a_guardrail_key` |

## No evasion

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G26 | No proxy: a proxy set in the environment (`HTTPS_PROXY` and the like) is ignored, so every request leaves from your own machine. | `ninshubur/fetch.py::Fetcher.__init__` | `tests/test_guardrails.py::test_the_fetcher_ignores_proxy_settings_in_the_environment` |
| G27 | No browser automation, CAPTCHA solving, stealth or fake-User-Agent libraries, and no proxy argument, anywhere in the package. | no code path | `tests/test_invariants.py::test_no_bypass_tooling_in_package`<br>`tests/test_invariants.py::test_never_list_is_pinned` |
| G28 | No `subprocess`, `eval` or `pickle` in the package, with one exception: the explorer starts `bwrap` to run its parser with no network, no home folder and an empty environment. | no code path | `tests/test_cli.py::test_package_has_no_subprocess_eval_pickle` |

## Page text and people

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G29 | Pages are parsed in memory and only the fields an adapter's schema declares are kept (each adapter then reads only the fields it names); a page's other text never reaches the disk. Text shown on the live page stays in memory too. | `ninshubur/schemas.py::project` | `tests/test_schemas.py::test_projection_keeps_only_declared_fields`<br>`tests/test_guardrails.py::test_a_clean_pages_undeclared_text_never_reaches_disk`<br>`tests/test_live.py::test_live_socket_viewer_gets_events_and_page_text_and_none_of_it_reaches_disk` |
| G30 | Text that trips a content detector (prompt injection, hidden characters, active HTML) is dropped; the quarantine keeps hashes, not the text. | `ninshubur/ingest.py::Ingestor._quarantine` | `tests/test_malicious.py::test_injection_comment_is_dropped_and_never_persisted` |
| G31 | Person data is kept only from the listed sources, and only the B2B professional fields (name, handle, title, company, company domain, office city, country, time zone, seniority, department); home address, personal email or phone, birth date and photo are never stored. | `ninshubur/policy.py::Policy.allow_store` | `tests/test_policy.py::test_allow_store_whitelist` |
| G32 | Anything containing person data goes only to a local model, never to a router or cloud model; `llm.person_data` can only be `local_only`. | `ninshubur/policy.py::Policy.allow_llm`<br>`ninshubur/llm.py::LLMClient.chat`<br>`ninshubur/config.py::_validate_llm` | `tests/test_policy.py::test_allow_llm_person_data_local_only`<br>`tests/test_llm.py::test_person_data_never_reaches_the_router`<br>`tests/test_guardrails.py::test_config_accepts_no_person_data_rule_but_local_only` |
| G33 | `ninshubur qualify` never sends a model a row that is tainted, held or marks person data. | `ninshubur/analyze/qualify.py::build_subjects` | `tests/test_qualify.py::test_subjects_skip_unusable_rows_rank_by_the_profiles_terms_then_newest_and_cap` |
| G34 | `ninshubur forget person NAME` removes the person's record, links and name in written texts, and blocks the name from being stored again until the block is lifted. | `ninshubur/erase.py::forget`<br>`ninshubur/erase.py::Forgotten.blocks` | `tests/test_erase.py::test_forget_person_removes_the_record_its_links_and_the_name_in_written_texts`<br>`tests/test_erase.py::test_a_forgotten_person_is_not_stored_by_the_next_crawl_until_lifted` |
| G35 | People past the retention period (12 months), old snapshots and old quarantine rows are swept every hour while Ninshubur runs. | `ninshubur/erase.py::sweep` | `tests/test_erase.py::test_sweep_removes_people_past_retention_old_snapshots_and_old_quarantine_rows` |
| G36 | Every request is logged to `logs/fetch.jsonl`, and the logs and the database are readable by your user only (0600 on POSIX). | `ninshubur/fetch.py::Fetcher._record`<br>`ninshubur/db.py::connect` | `tests/test_fetch.py::test_basic_fetch_records_state_and_logs` |

## The explorer

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G37 | The explorer runs on Linux only; on macOS and Windows every `ninshubur explore` command refuses with the reason and touches nothing. | `ninshubur/explorer/__init__.py::linux_only` | `tests/test_linux_only.py::test_off_linux_every_explore_command_says_so_and_touches_nothing` |

## Load limits in config.yaml

`config.yaml` can make the crawler gentler. Past these limits it refuses to load, and the message names the key, the limit and the reason. Nothing is read as "no limit".

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G38 | `budgets.daily_bytes` must be a whole number from 1 to 2,000,000,000 (ten times the shipped 200 MB). 0, which the fetcher would read as no cap, is refused. | `ninshubur/config.py::_validate_load` | `tests/test_guardrails.py::test_the_daily_byte_budget_can_be_neither_switched_off_nor_made_endless` |
| G39 | `scheduler.jitter` must be from 0 to 0.5, so it can't bring a source's next run forward to the next tick. | `ninshubur/config.py::_validate_load` | `tests/test_guardrails.py::test_jitter_can_not_bring_a_sources_next_run_to_the_next_tick` |
| G40 | `scheduler.per_host_rps` must be above 0 and at most 1. A higher value is refused instead of being capped without a word. | `ninshubur/config.py::_validate_load` | `tests/test_guardrails.py::test_the_per_host_rate_in_config_is_refused_above_one_a_second_or_at_zero` |
| G41 | A source's own `base_interval_s` and `max_interval_s` must be at least 300 seconds, with the max no lower than the base, so no source asks one site for the same pages more often than every 5 minutes (the shipped adapters wait 10 minutes to a day). | `ninshubur/config.py::_validate_interval` | `tests/test_guardrails.py::test_a_source_can_not_be_asked_again_sooner_than_every_5_minutes`<br>`tests/test_guardrails.py::test_a_sources_max_interval_below_its_base_is_refused` |

## The explorer: off until you start it

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G42 | The explorer fetches nothing until a person runs `explore run`, `step` or `reach`, or installs its timer with `deploy/linux/install-explorer.sh`. No other installer sets it up, and the daemon only reads its hand-off files. When it runs, its requests go through the same `Fetcher` (robots.txt, the User-Agent, private addresses refused, STOP) with its own limits: 5 s between requests to a host, 20 pages per site a day, 50 MB a day, 2 link hops, 20 links per page. | `ninshubur/explorer/gate.py::ExplorerGate.__init__`<br>`ninshubur/schedule.py::Scheduler.read_explorer_inbox` | `tests/test_guardrails.py::test_a_fresh_home_with_the_shipped_defaults_makes_no_explorer_fetch`<br>`tests/test_guardrails.py::test_no_installer_but_the_explorers_own_sets_up_its_timer` |

## Answers a site gives

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G43 | A page answering 401, 403, 404 or 410 makes the source wait longer before each new try (its interval doubles, up to its maximum); five such answers in a row stop the source until a person clears it with `ninshubur sources review --clear`. | `ninshubur/schedule.py::Scheduler._reschedule`<br>`ninshubur/schedule.py::BROKEN_STATUSES`<br>`ninshubur/policy.py::SOURCE_HEALTH_FETCHABLE` | `tests/test_schedule.py::test_errors_back_off_and_break` |

## Processes on one data folder

The daemon, a manual `ninshubur run`, `look`, `lookup`, the page's Look now and the explorer are separate processes. These two rules make them act as one crawler towards a site.

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G44 | Every process on one data folder books each request's start to a host in one shared clock (`explorer/pace.db`) before sending it, so the gaps of G9 and G42 hold for all of them together: a host gets at most one request a second from all the crawler's processes, and the explorer's 5 seconds count from the last request any of them sent. When the file can't be used, the process keeps its own pace and writes `pace_shared_unavailable` to its policy log once. | `ninshubur/pace.py::SharedPace.claim`<br>`ninshubur/fetch.py::HostGate.wait`<br>`ninshubur/fetch.py::Fetcher.__init__` | `tests/test_pace.py::test_two_real_processes_never_start_within_the_gap`<br>`tests/test_pace.py::test_two_gates_on_one_data_folder_pace_together`<br>`tests/test_pace.py::test_the_crawler_and_the_explorer_book_in_one_file`<br>`tests/test_pace.py::test_an_unusable_file_keeps_the_own_pace_and_says_so_once` |
| G45 | One crawl at a time per data folder. A crawl (the daemon's tick, or `ninshubur run`) holds `crawl.lock` and renews it while it runs. A manual `run` started meanwhile refuses with exit 2 and names the holder; a daemon tick skips its crawl and logs `daemon_tick_waits_for_crawl` once. A lock left by a process that died is taken over. `look` and `lookup` take no lock: they fetch one page or one event, and G44 spaces them. | `ninshubur/schedule.py::Scheduler.run_once`<br>`ninshubur/lockfile.py::held` | `tests/test_crawl_lock.py::test_a_crawl_refuses_while_another_holds_the_lock`<br>`tests/test_crawl_lock.py::test_the_daemon_skips_its_tick_while_a_manual_run_crawls`<br>`tests/test_crawl_lock.py::test_a_long_crawl_keeps_its_lock_fresh` |

What stays with each process: the shared clock spaces the *starts* of requests. One process sends its requests to a host one at a time (G9); a request from another process can start while one is still under way, after the gap. A `Retry-After` answer and the error breaker (both G10) slow down only the process that received them. Two data folders on one machine are two crawlers and share nothing.

## Job boards found in crawled text

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G46 | A job board linked in crawled text (a board candidate) is never fetched until a person runs `ninshubur sources boards --watch ID`. That fetches it once through the watching source's gate as a preview, stores nothing from it, asks (or needs `--yes` without a terminal), and only then writes `boards.yaml` with its audit line first. It refuses while STOP is on, and without an enabled source of that adapter, which only `sources add` admits. | `ninshubur/boardcmd.py::_watch`<br>`ninshubur/boards.py::write_watched` | `tests/test_boards.py::test_board_candidates_are_never_fetched`<br>`tests/test_boards.py::test_watch_refusals`<br>`tests/test_boards.py::test_scan_stored_backfills_without_fetching` |

## Admission records

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G47 | A configured source is fetched only while it has a current admission record: a pass of the H1–H8 checklist (`sources test` or `sources add`) stores the rows with a hash of the source's adapter, trust block and host-naming params. A source with no record, or whose trust block has changed since, is refused by the daemon, `run`, `lookup` and Look now, with the line `source NAME has no current admission record …; run `ninshubur sources test NAME``. A refused checklist stores nothing. `status` and `check` name the waiting sources (a warning; `check`'s exit code is unchanged). The refusal is logged once per source (`source_not_admitted`) until it is admitted. A replay run is let through, because its fetcher serves local files and opens no connection, and it stores no record. An `event_sites` source is tested on the one stored event page its next run would ask first. | `ninshubur/admission.py::current`<br>`ninshubur/admission.py::record_hash`<br>`ninshubur/schedule.py::Scheduler.admission_refusal`<br>`ninshubur/look.py::preflight`<br>`ninshubur/__main__.py::_probe_source` | `tests/test_admission.py::test_changing_any_trust_field_changes_the_hash`<br>`tests/test_admission.py::test_a_record_is_current_until_the_config_stops_matching_it`<br>`tests/test_admission_cli.py::test_a_refused_sources_test_writes_no_record`<br>`tests/test_admission_refusal.py::test_run_refuses_a_source_with_a_full_trust_block_and_no_record`<br>`tests/test_admission_refusal.py::test_a_source_whose_trust_block_changed_after_its_record_is_refused`<br>`tests/test_admission_refusal.py::test_look_now_refuses_before_any_request`<br>`tests/test_admission_refusal.py::test_lookup_refuses_a_source_without_a_record`<br>`tests/test_admission_refusal.py::test_status_and_check_name_the_unadmitted_source_and_check_still_passes`<br>`tests/test_admission_refusal.py::test_a_replay_run_needs_no_record_and_writes_none`<br>`tests/test_admission_refusal.py::test_a_live_fetcher_put_in_after_a_replay_is_gated_again`<br>`tests/test_admission_cli.py::test_event_sites_is_tested_on_one_stored_event_page` |

## Feeds (RSS and Atom)

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G48 | A feed body (RSS or Atom) with a `<!DOCTYPE`, `<!ENTITY` or any other `<!` declaration before its root element, in any case, is refused as bytes before any XML parser runs (a prolog the byte walk does not recognise is searched to its end instead), as are a body over the plan's byte cap, one that declares an encoding other than UTF-8, ASCII or Latin-1 or starts with a UTF-16/32 byte-order mark (a wide encoding would hide the marker from the search), one with a NUL byte, and one with more than 50,000 `<`. Only after that does `xml.etree.ElementTree.fromstring` run; a body it rejects, or nesting deeper than 24 levels, is refused afterwards. Each refusal is a high structure finding (`xml_doctype`, `xml_entity`, `xml_too_large`, `xml_encoding`, `xml_too_many_elements`, `xml_malformed`, `xml_too_deep`) and goes down the quarantine path of G30. XML allows declarations only in the prolog, and the parser rejects one after the root element starts at its marker, so a feed that quotes `<!DOCTYPE html>` in CDATA or a comment is read. | `ninshubur/parse/feedxml.py::refuse_before_parsing`<br>`ninshubur/parse/feedxml.py::parse_xml`<br>`ninshubur/adapters/feed.py::Feed.parse` | `tests/test_feed.py::test_refuse_declarations_before_parsing`<br>`tests/test_feed.py::test_refuse_odd_bodies_before_parsing`<br>`tests/test_feed.py::test_a_declaration_quoted_in_cdata_or_a_comment_is_text_and_the_feed_is_read`<br>`tests/test_feed.py::test_a_declaration_after_the_root_is_rejected_by_the_parser_and_declares_nothing`<br>`tests/test_feed.py::test_a_refused_body_is_a_structure_finding_for_the_quarantine_path`<br>`tests/test_feed.py::test_a_feed_that_declares_a_doctype_is_quarantined_and_stores_nothing` |

## Stops: which wait for a person, which resume by themselves

Every code that stops the explorer, a site or a source has one row in `ninshubur/stopcodes.py`, and is of one of two classes. **Safety**: it is about what was sent or asked, or it is the owner's own call; nothing in Ninshubur clears it or tries again. **Environment**: it is about this machine or the network at that moment (no Wi-Fi after a wake, a failed lookup, a clock that jumped, a robots.txt that did not answer); it resumes by itself, but only after a wait that grows and only up to a cap of tries, and past the cap it becomes a stop that waits for a person. A code that is not in the table is a safety code. The table below is the one in the code; a test fails when they differ.

| # | Promise | Enforced in | Test |
|---|---|---|---|
| G49 | A stop or quarantine reason written by the explorer has a row in the stop table, and a code with no row is treated as safety: nothing reopens it. | `ninshubur/stopcodes.py::classify`<br>`ninshubur/stopcodes.py::TABLE` | `tests/test_stopcodes.py::test_every_stop_reason_written_in_the_explorer_has_a_row`<br>`tests/test_stopcodes.py::test_a_code_with_no_row_is_safety`<br>`tests/test_stopcodes.py::test_an_unknown_code_is_never_reopened` |
| G50 | A site stopped for a safety code (a trap, high-taint content, an integrity or parser failure, a denied address, or a refusal such as robots.txt disallowing the probe) is never reopened by Ninshubur, however much time passes; neither is a STOP file. | `ninshubur/stopcodes.py::resume_sites` | `tests/test_stopcodes.py::test_nothing_clears_a_safety_code_by_itself`<br>`tests/test_stopcodes.py::test_a_probe_that_was_refused_is_never_reopened_by_itself` |
| G51 | A site that did not answer three probes because of a transport fault is reopened after 1 day, then 3, then 7, with its dropped URLs back in the queue; after the third reopening a further stop is `resume_cap`, a safety code, and the site stays stopped. | `ninshubur/stopcodes.py::resume_sites`<br>`ninshubur/explorer/cycle.py::run_cycle` | `tests/test_stopcodes.py::test_a_site_that_did_not_answer_is_reopened_after_a_day_with_its_urls`<br>`tests/test_stopcodes.py::test_each_reopening_waits_longer_and_the_cap_ends_in_a_stop_for_alex`<br>`tests/test_stopcodes.py::test_the_cycle_reopens_a_stopped_site_before_it_picks_its_batch` |
| G52 | A request that got no answer costs its site nothing when the machine is offline, and nothing when the clock moved by more than 10 minutes during that URL's work (a suspend): the cycle ends, the URL stays queued. A failure after an ordinary time still counts. A page whose host did not answer stays queued instead of being marked failed. | `ninshubur/explorer/cycle.py::_visit`<br>`ninshubur/explorer/cycle.py::_jumped` | `tests/test_explorer_ladder.py::test_an_offline_machine_costs_no_site_anything`<br>`tests/test_stopcodes.py::test_a_clock_that_jumped_during_a_failed_request_costs_its_site_nothing`<br>`tests/test_stopcodes.py::test_a_failed_request_in_an_ordinary_time_still_counts_against_its_site`<br>`tests/test_stopcodes.py::test_a_page_whose_host_did_not_answer_stays_queued_and_is_not_a_page_without_yield` |
| G53 | A cycle that ends on an environment code more times in a row than its cap (six for a sandbox that cannot run or an unreadable tripwire log, three for a jumped clock, three for a cycle halted by unexpected errors) writes the explorer's STOP file. A halt for being offline or for the spent byte budget never does, however often it repeats. A safety code has no cap: a run refused because the explorer folder is over `disk_quota_bytes` writes the STOP file at its first refusal (a dry run writes nothing). | `ninshubur/stopcodes.py::note_halt`<br>`ninshubur/explorer/cycle.py::_settle`<br>`ninshubur/explorer/cli.py::cmd_run` | `tests/test_stopcodes.py::test_halts_in_a_row_stop_the_explorer_only_at_the_cap`<br>`tests/test_explorer_cli.py::test_the_first_run_over_the_disk_quota_writes_the_stop_file_and_a_dry_run_writes_nothing`<br>`tests/test_stopcodes.py::test_a_halt_with_no_cap_never_stops_the_explorer`<br>`tests/test_stopcodes.py::test_three_halted_cycles_of_unexpected_errors_in_a_row_stop_the_explorer_for_alex`<br>`tests/test_stopcodes.py::test_an_offline_halt_leaves_no_stop_however_often_it_repeats` |

The table (waits and caps are what `ninshubur/stopcodes.py` holds; `tests/test_stopcodes.py::test_the_doc_table_is_the_one_in_the_code` compares them):

| Code | Class | What it means | Wait before it resumes | Cap on tries |
|---|---|---|---|---|
| `stop_alex` | safety | the person running Ninshubur (by command, or with a click on its page) wrote the STOP file; only `explore resume` removes it. | never | never resumes |
| `stop_file` | safety | a STOP file with no note, or one written by something unknown, stops as much as any other. | never | never resumes |
| `stop_global` | safety | the global STOP file stops all fetching; only `ninshubur resume` removes it. | never | never resumes |
| `tripwire` | safety | three attempts to reach a denied address in 24 h: what the explorer sent, not the network's state. | never | never resumes |
| `tripwire_unreadable` | environment | the explorer's log could not be read, so the tripwire cannot count and the run is refused; a read error is the disk's, and fails closed. | 1 h | 6 |
| `stopcodes` | safety | an environment code reached its cap of tries in a row and wrote the STOP file; Alex looks first. | never | never resumes |
| `soft_404` | safety | a random path answered like a page: the site answers anything, so none of its pages mean anything. | never | never resumes |
| `near_duplicates` | safety | most of its recent pages are near-identical: a generated maze or a tarpit. | never | never resumes |
| `parked` | safety | a parked or for-sale lander, nothing to read. | never | never resumes |
| `no_yield` | safety | 30 pages with nothing useful in them. | never | never resumes |
| `probe_no_answer` | environment | three probes got no answer: the site was down, or this machine could not reach it (a failed lookup, a robots.txt that did not answer). It is reopened after 1, 3, then 7 days, only when the cause was a transport fault; a refusal (robots disallow, a denied address) never is. | 1 d, 3 d, 7 d | 3 |
| `resume_cap` | safety | a site was reopened up to its cap and stopped again for the same reason: Alex decides. | never | never resumes |
| `ssrf_connect` | safety | a site's name resolved to a private or reserved address at connect time. | never | never resumes |
| `ssrf_redirect` | safety | a redirect pointed at a private address or a port other than 443. | never | never resumes |
| `taint` | safety | a page carried high-severity content (injection, hidden text, a key); the site stops, its text is never kept. | never | never resumes |
| `cert_error` | safety | the certificate did not verify. A captive Wi-Fi page causes this too, but so does an interception; it is not told apart, so it stays. | never | never resumes |
| `decompression_bomb` | safety | the answer expanded far past its size: an attack on the parser. | never | never resumes |
| `body_too_large` | safety | the answer was larger than the byte cap. | never | never resumes |
| `invalid_utf8` | safety | the page was not valid UTF-8. | never | never resumes |
| `parser_timeout` | safety | the page took the parser past its time limit. | never | never resumes |
| `parser_memory` | safety | the page took the parser past its memory limit. | never | never resumes |
| `parser_killed` | safety | the sandbox killed the parser while it read this page. | never | never resumes |
| `parser_crashed` | safety | the parser crashed on this page. | never | never resumes |
| `parser_output_too_large` | safety | the parser's answer for this page was larger than allowed. | never | never resumes |
| `parser_output_invalid` | safety | the parser's answer for this page did not pass the re-check. | never | never resumes |
| `offline` | environment | no fixed host of an enabled source resolves with a route: the machine is offline. Nothing was counted against any site, and the halt costs no request, so there is no cap; the hours are excused, not stopped. | 1 h | none (see the meaning) |
| `clock_jump` | environment | the clock moved by minutes during one URL's work (a suspend or a time sync): a request that failed then says nothing about its site. | 1 h | 3 |
| `sandbox_unavailable` | environment | the parser sandbox cannot run (bubblewrap missing or blocked after an update); nothing is fetched without it. A fix is the owner's, so six runs in a row stop the explorer where its owner can see it. | 1 h | 6 |
| `byte_budget` | environment | the 24-hour byte budget is spent; the queue waits and the window slides on by itself. The halt costs no request and the budget is the limit, so there is no cap on halts. | 1 h | none (see the meaning) |
| `cycle_errors` | environment | three pages in one cycle failed with an exception of our own: a bug that would break the rest of the queue too, or a fault of this machine that passes. The queue waits and the next timer run tries again; three cycles in a row that end this way stop the explorer where its owner can see it, and only a cycle that reads a page with no error of ours starts the count again. | 1 h | 3 |
| `cycle_error` | safety | one URL failed with an exception of our own: it leaves the queue and nothing retries it. | never | never resumes |
| `disk_quota` | safety | the explorer folder is over disk_quota_bytes; that limit is Alex's. | never | never resumes |
| `lock_stale` | environment | a lock left by a killed writer (its pid is gone, or it is older than STALE_S) is taken over by the next writer. | next try | none (see the meaning) |
| `lock_busy` | environment | a live writer holds the lock; the other one waits for its next tick. A live holder renews its lock, a dead one is `lock_stale`. | 1 h | none (see the meaning) |
| `handoff_torn` | environment | a hand-off file ends in half a line (a killed run): the writer ends that line before its next one, the reader takes whole lines only. | next try | none (see the meaning) |
| `handoff_write_failed` | environment | the hand-off file could not be written (disk full, a capped file); the run goes on and the next run tries again. | 1 h | none (see the meaning) |
| `quarantined` | safety | a source broke the integrity rules, its reputation fell, or it tainted too many items; `sources review --clear` only. | never | never resumes |
| `broken` | safety | five answers in a row of 401/403/404/410: the address or its access is gone. | never | never resumes |
| `review_overdue` | safety | the trust review is overdue; Alex's review ends it. | never | never resumes |
| `disabled` | safety | paused by Alex or removed from config. | never | never resumes |
| `suspect` | safety | a source fetched but its items are held (high-taint item, schema drift, low reputation). | never | never resumes |
| `schema_drift` | safety | a source's page no longer fits its schema. | never | never resumes |
| `hidden_unicode`, `prompt_injection`, `active_html`, `private_key`, `api_key_like`, `mixed_script`, `url_ip_literal`, `url_punycode`, `url_userinfo`, `lookalike_host`, `binary_magic`, `depth_exceeded`, `shell_fragment`, `base64_run`, `repetition`, `item_explosion`, `off_host_redirect`, `content_type_mismatch` | safety | a detector found it in what a page said: a finding about content, not the network. | never | never resumes |

`python scripts/drill.py` replays eight faults offline (wake with no network, a name that does not resolve, a clock that jumps across a suspend, robots.txt unreachable, a run killed halfway, a stale lock, a half-written hand-off file, a spent byte budget) and prints whether each recovered; `tests/test_drill.py` runs each case. The explorer's timer is installed with `Persistent=true`, so a run missed during a sleep fires once after the wake, behind the same online check and STOP file (`tests/test_explorer_deploy.py::test_a_run_missed_in_a_sleep_fires_once_after_the_wake_behind_the_same_checks`); a timer installed earlier keeps its old text until `deploy/linux/install-explorer.sh` is run again.
