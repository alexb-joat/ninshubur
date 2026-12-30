# Security

Ninshubur treats every byte from the network as hostile data.

Each promise below, and the others Ninshubur makes, is listed in [docs/guardrails.md](docs/guardrails.md) with the
function that enforces it and the test that fails without it. They describe the code as shipped: a fork can remove any of them.

Run a website and want to recognise, block or report Ninshubur? See
[For site owners](README.md#for-site-owners) in the README.

- **Single network gate.** Every request to a website goes through `ninshubur/fetch.py`. The only
  other connections are to the model endpoints in `config.yaml` (local by default), to Unix sockets on
  this machine (the live page and systemd's notices), to a loopback self-test of the explorer's sandbox,
  and, in `ninshubur demo`, to itself on loopback (`tests/test_guardrails.py` holds the package to that list). The gate refuses anything the policy does not allow (https only, host must be in the adapter's
  fixed set, no userinfo, no IP literals, no punycode, denied hosts, robots.txt, source health,
  review expiry), never follows a redirect off-host or to http, streams under a byte cap with a
  decompression guard, and logs each page fetch to `logs/fetch.jsonl` (the explorer's under `explorer/`), and each robots.txt read and followed
  redirect to `logs/requests.jsonl`.
- **Declared extraction only.** Responses are parsed in memory and projected through a schema;
  undeclared fields are never stored, and raw page bodies are stored in one place only: the evaluation
  pages a person saves by running `ninshubur gold build` by hand, under `gold/` in the data folder
  (files 0600, folders 0700), removed after `retention.gold_pages_days` (90 days; a policy file can
  shorten it, never lengthen it) and deleted by `forget` when they show the name (found by the same
  code `gold build` uses to hold such a page back), also while a `gold
  build` runs; `forget` exits 1 and says `NOT CHECKED` for any page, folder or `pairs.jsonl` line it
  could not read (row G64 of [docs/guardrails.md](docs/guardrails.md)). Text fields are
  NFC-normalised, HTML- and
  hidden-Unicode-stripped, length-capped and taint-scanned.
- **Quarantine stores hashes, not content.** `quarantine` rows carry a URL hash and an excerpt
  hash; `logs/policy.jsonl` records the codes. `tests/test_malicious.py` greps the whole data
  directory to check that the prompt injections and hidden characters in its test cases never
  land on disk.
- **No code paths for evasion.** No `subprocess`, `eval`, `pickle`, browser automation, CAPTCHA
  or paywall bypass anywhere in the package (asserted by tests). One exception, also asserted:
  `ninshubur/explorer/sandbox.py` starts `bwrap` to run the explorer's parser with no network, no
  home directory and an empty environment, and nothing else.
- **Local files 0600, SQL parameterised, WAL.** Secrets only via environment variable names in
  config; `.env` loading warns when the file is group/world readable.
- **LLM isolation (Phase 3).** Text a detector flags is never sent to a model; in a prompt, crawled
  text sits in a block marked as data, not instructions; model output is never a fetch target,
  command or evidence.

Report issues privately through GitHub private vulnerability reporting: https://github.com/alexb-joat/ninshubur/security/advisories/new.
