# Qualifier study, round 2: pre-registration

**State: draft, not frozen.** Freezing means committing this file unchanged and recording its sha256 before
anyone labels the round 2 sheet. Until then it can change; after that it can't, and anything it doesn't name is
reported as exploratory.

## Why a second round

Round 1 ([case-study.md](case-study.md)) asked whether the qualifier's yes, no or unsure matches one person's
labels. With the pre-registered prompt P0, no Claude model was shown to agree more often than a rater that always
says "no". But "yes" is rare: 15 of the 119 companies labelled in round 1 (11 of 100 on seed 7, 4 of 19 on
seed 8). The qualifier's job is to put those few at the top of a list, so a person reads the likely ones
first. Agreement on all three labels says little about that. Round 2 measures it directly.

## What is new since round 1

- **A score to rank by.** `ninshubur qualify --rank` asks P0's question with P0's rules and answers and also asks
  for `fit`: a whole number from 0 (surely not "yes") to 100 (surely "yes"). One call gives a label and a
  score. This prompt is called **P0R** (hash `1040a6e4d9638585` for the profile used here; P0 keeps its hash
  `4a298b3670a320f3`).
- **Ranking numbers in `ninshubur evaluate`:** average precision (AP) for "yes" with a bootstrap 95% interval,
  the exact AP of a random order, and recall in the top 20% of rows.

## The sheet

- **Pool.** Companies from the December 2026 Hacker News "Who is hiring?" thread (posted 1 Dec) come first. If
  fewer than 60 such companies have evidence, the pool is topped up with companies first collected after the
  seed 8 freeze (23 Nov 2026, 14:57:21 UTC). No company on the seed 7 or seed 8 sheets is eligible. Each row
  records which of the two it came from.
- **Draw.** Up to 100 rows, seed 9, drawn with `ninshubur export label-sheet` as in round 1. The meta file
  records each row's evidence hash, so every rater is checked against exactly the evidence that was labelled.
- **Labels.** The same person as in round 1 labels every row yes, no or unsure with P0's question, from the
  same evidence lines a model is shown. They see no model output for any seed 9 row until the labels are frozen.
- **Freeze.** A read-only copy of the labelled sheet, with its sha256 recorded in the study log, before any
  rater is run on seed 9.

## Raters

Run once each, after the labels are frozen, on the frozen copy:

1. **Opus 5.5 with P0R** (the primary rater).
2. **Opus 5.5 with P5** (hash `55d0d53c303c277a`): the last round 1 prompt. It was written after seeing the
   seed 8 results and has never been tested on fresh labels.
3. **One local model with P0**, for the adoption rule fixed on 23 Nov 2026 (non-inferior to the best Claude
   rater when the paired bootstrap interval of the difference in agreement has a lower bound of at least -0.10,
   with at most 5 failed rows).

The Claude raters run through the same private rater script as in round 1 (one call per company, the
qualifier's own prompt builder and grounding check, one retry).

## Primary question (confirmatory)

**Does P0R's fit put the "yes" companies above a random order?**

- Measure: P0R's average precision for "yes" on seed 9. Rows are sorted by fit, highest first.
- Comparison: the exact AP of a uniformly random order of the same n rows with the same r "yes" rows,
  (1/n) · (H_n + (r − 1)/(n − 1) · (n − H_n)), where H_n is the n-th harmonic number. This is a little above
  r/n on a sheet this size: 0.23, not 0.20, for 20 of 100.
- Interval: percentile bootstrap over rows, 10,000 resamples, seed 7 (as in round 1).
- **Claim only if the interval's lower bound is above the random-order AP.** Otherwise the result is "not shown
  better than a random order", whatever the point value.
- Reported beside it, with no test: recall in the top 20% of rows, against the 20% a random order gets.

## Secondary question (confirmatory)

**Is P5 better than P0R on fresh labels?**

- Measures: three-label agreement, and F1 for "yes".
- Comparison: paired bootstrap differences, P5 minus P0R (the same resampled rows for both, as in round 1).
- **P5 is called better only if both intervals have lower bounds above 0, and worse only if both have upper
  bounds below 0.** Anything else is "not shown different".
- The always-"no" rater is reported beside them, as in round 1, without a test.

## Rules fixed in advance

- **Positive label:** "yes". "Unsure" and "no" both count as not yes.
- **Ties:** rows with equal fits are ordered with the "yes" rows last, so a tie never raises AP or recall.
- **Missing answers:** a row with no usable answer after the one retry gets the label "failed" (it counts as a
  disagreement) and ranks below every fit. The count is reported for each rater.
- **Fewest positives:** if seed 9 has fewer than 8 "yes" rows, the primary question is reported as
  underpowered and makes no claim either way. *To confirm before the freeze.*
- **No changes after the freeze:** prompts, models, rater settings and these rules stay as written. Anything
  else run on seed 9 is labelled exploratory.

## Reported whatever the result

- For every rater: n, how many answered, failed rows, the confusion table, agreement with its Wilson interval,
  Cohen's kappa, precision, recall and F1 for "yes" with their intervals, tokens and list-price cost.
- For P0R: AP with its interval, the random-order AP, recall in the top 20% against random, and the rows without
  a fit.
- The local model's verdict under the adoption rule.
- A null or negative result is reported the same way as a positive one, in a round 2 section of
  [case-study.md](case-study.md).

## Disclosed before the freeze

- **Development run.** P0R was run on the round 1 sheets (seeds 7 and 8, 119 rows), whose labels had already
  been seen, to check that the score works end to end. Those numbers are exploratory, kept in a private note
  and not published as results. If P0R's text changes after that run, this section will say what changed and
  why before the freeze.
- **Who wrote what.** The prompts and these rules were written by the author with an AI assistant. Prompt texts
  hold personal criteria and stay private; they are named here by hash.
