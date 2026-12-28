# Quality and hosting marts

Run `python -m analytics` after collection, or pass `--root PATH` for an isolated
replay. This writes four derived Parquet files and `summary.json` under
`data/analytics/`. Inputs are read-only daily manifests, immutable provider and
cohort payloads and the exact cohort registry selected by each manifest. The
cutoff is the latest archived manifest date; no wall-clock date is used.

- `source_coverage`: source × calendar day, including missing days and legs.
  Before a source's first retained leg its status is `not_started`; subsequently
  missing is `missing`. Source `status=ok` describes collection success, not
  market completeness. Scope, top-list target and source hashes are retained.
- `cohort_coverage`: registered cohort × selection group × collected day,
  with the fixed denominator and missing reasons. No membership replacement or
  inference from a redirected ID occurs. Missing collection days after initial
  panel collection retain the last known registry and have `source_available=false`;
  zero coverage means no measurements collected, not zero model activity.
- `identity_review_queue`: requested and returned IDs for each recorded
  mismatch, awaiting review. Repeated daily failures are retained as evidence.
- `hosting_day`: exact HF repo × observed provider-catalogue day, with distinct
  explicitly `live` providers, all declared providers and original status
  counts. Empty mappings are `unknown`. A count of zero live declarations does
  not prove that inference is unavailable. An unreturned repo has no invented
  row; a failed or partial source retains its status.

Payload SHA-256 values are checked before replay. Every fact points to its
manifest and hashes; hosting facts also have one-based envelope/model locators.
Outputs are deterministic projections and can be replaced by another replay.
The source archive, Silver and Gold are never changed by this command.

Tests: `pytest -q tests/test_analytics.py` verifies missing days, fixed membership,
identity mismatches, distinct providers, unknown state and tampering rejection.

## Metric break journal

`python -m analytics.breaks` reads Silver and writes
`data/analytics/metric_breaks.parquet`: the days on which a popularity metric
itself moved, one row per day, metric, group and direction. Check it before
reading any Hugging Face trend. It says *that* a metric broke, not why.

| Metric | Group | A day is a break when |
|---|---|---|
| `downloads_30d` | GGUF or other × size class | the share of repositories that moved 10% (and at least 20 downloads) in one day is 10 points above its median over the previous 14 observed days |
| `top5000_entry_bar` | all | the downloads of the last repository in the top-5000 change by 10% in one day |
| `provider_catalogue_repos` | all | the number of repositories with a declared provider changes by 50%, or the list is empty |

- Only repositories at least 30 days old count, in groups of 30 or more. Each is
  compared with itself on the previous day, so a changed sample is not a break.
- `scope = single_author` means one author owns at least half of the moved
  repositories. That is news about the author, not about the metric.
- `echo_of_date` links a fall to the rise about 30 days earlier: a burst leaves
  the rolling window and looks like lost demand.
- `cause_status` is `unexplained` unless `data/metric_break_notes.json` holds a
  reviewed note: `source_side` for a change at the source, `reported` for a cause
  known from a secondary source. A note without a measured break gets its own row
  with `detection = documented`.
- Slow drift does not trip the detector. Small repositories are followed daily
  only since the fixed cohort started on 2026-10-16, so earlier breaks among them
  are not visible.

**`hosting_day` changes meaning on 2026-12-01.** Hugging Face moved language-model
routing to OpenRouter, and the API lists chat models served through it instead of
each provider's own catalogue. The two sources are not independent after that day.

Tests: `pytest -q tests/test_breaks.py`.
