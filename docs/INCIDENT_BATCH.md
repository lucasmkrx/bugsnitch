# Run a bounded incident batch

Use this coordinator to dispatch [incident-driver.py](INCIDENT_DRIVER.md) sequentially against an approved set of isolated Python jobs. The model can consume signed-in allowance and receive selected source and issue text. The coordinator creates local candidate commits only. Independent grading and any authorized production release follow separately.

## Prepare and check

Use a private, persistent directory on a local POSIX filesystem with working advisory locks. Only the operator should have write access. Use fresh repositories created by the trusted scheduler. Do not copy untrusted Git metadata into the batch. Do not share the jobs directory with other tools that may launch trials, edit jobs, copy active schedules or remove receipts.

[Historical pilot preparation](HISTORICAL_PILOT.md#schedule-and-grade) produces the required schema 2 layout. For private incidents, use the same `initialize` function with nonidentifying case IDs. Save the manifest hash, disclosure flag and returned job entries in a schema 2 schedule. Keep upstream tests and solutions outside the worker directories. Verify the case set, intended model, account, limits and approved contents independently before recording the schedule SHA-256. The external schedule pin covers the manifest hash. The coordinator verifies the scheduled inputs. A separate evaluator must check that the manifest actually describes those inputs and that the fixes work.

Each job consists of a single root Git commit with `repair.py` and optionally `LICENSE`, a sibling `job.json` and a limit of three, four or seven model turns. The default validator checks syntax. Seven-turn jobs can also use a pinned `behavior.json` for [isolated behavioral validation](INCIDENT_DRIVER.md#reproduce-a-public-failure-before-spending-turns). Custom validator commands are excluded. Use opaque case IDs containing ASCII letters, digits, underscores and hyphens, beginning with a letter or digit. IDs are case-insensitively unique. Set `JOBS` and `SCHEDULE_SHA` to the approved directory and independently retained digest.

```sh
python3 -I -B scripts/incident-batch.py --jobs "$JOBS" \
  --schedule-sha256 "$SCHEDULE_SHA" --max-turns 120
```

This read-only preflight checks the entire schedule, including the Git roots, source bytes, ticket and job settings, receipts and turn budget. It needs no provider credentials. The example permits 30 four-turn attempts. The cap includes previous attempts and every scheduled item, even when dispatching one at a time. It bounds model calls, not dollars or tokens. Use account-level spending controls before dispatch. Optional `--rates` supplies [price estimates](INCIDENT_DRIVER.md#evidence). The audit always reports actual billed USD as unknown. Reconcile the provider invoice separately.

## Recheck a held set

Prepare new jobs with `--turns 7` to enable [one review correction](INCIDENT_DRIVER.md#evidence). Pin the same root commits, issue criteria, source bytes, model and private behavior checks as the original jobs. Reproduce the original failures and verify the reference fixes again. Preserve the original attempts in the first report. Use a new schedule and budget for the recheck. For 12 cases the maximum is 84 model turns. The coordinator reserves the full limit even if the first candidate passes. Account for all attempts, including any fresh holds or failed checks. Report direct passes and corrected passes separately. Repeated cases cannot be used as new holdout evidence.

## Start with one attempt

For authorized live work, set `RUNNER` and `CODEX` to the trusted executable paths. Use the same binaries, driver and optional rate file on every invocation. Keep all tools outside the jobs directory.

```sh
python3 -I -B scripts/incident-batch.py --jobs "$JOBS" \
  --schedule-sha256 "$SCHEDULE_SHA" --max-turns 120 \
  --binary "$RUNNER" --codex "$CODEX" --limit 1 --allow-live
```

Retain the JSON audit independently after every invocation. Inspect the candidate and grade it against the withheld checks. Repeat the same command for another new job, or omit `--limit 1` to process the remaining authorized jobs sequentially. The coordinator locks this directory during dispatch. A different directory has its own lock and budget. The driver creates a new profile for each trial. Distinct profiles can still use the same signed-in allowance.

## Resume and investigate

A durable `batch-intent.json` reserves each attempt before launch. The driver creates `incident-result.json`. After validating the exit code, receipt and any candidate commit, the coordinator writes `batch-finished.json` with the intent and receipt digests. Preserve these files with their jobs. They are local integrity records, independent billing records must come from the provider.

| Exit | State | Action |
| --- | --- | --- |
| 0 | `dry-run` | Review the inputs and planned turns. No submission occurred. |
| 0 | `paused` | The requested number of fresh attempts finished. Resume with the same schedule. |
| 0 | `finished` | Every attempt is accounted for. Review every status and independently grade candidates. |
| 2 | `failed`, `held` | No subsequent job launched. Investigate the provider or review outcome. |
| 2 | `stopped` | Resolve the validation failure or ambiguous state before any further dispatch. |

To proceed after a fully recorded hold or failure, review the receipt, resolve the cause and append `--acknowledge-stop "$RECEIPT_SHA"` for each earlier stop. Supply the exact `receiptSha256` from the audit on every subsequent invocation. The original outcome stays in the denominator. The coordinator skips that attempt and continues with untouched jobs.

A missing, partial, altered or orphaned record blocks further attempts. Acknowledgment cannot override this. Check for a surviving driver, compare provider records, and retain the full original batch. If reconciliation requires a new schedule, include only demonstrably untouched jobs and deduct all earlier reservations from the remaining budget. Never delete an intent or relocate a batch to retry an uncertain attempt.

Run `python3 -I -B scripts/test_incident_batch.py` to exercise the coordinator with a temporary driver double and real local Git commits.

## Grade a private list of public historical failures

Keep the pinned case file in the evaluator's storage. Version 1 has a `schema` number and a `cases` array, numbered P01 through P99 in order. Each case includes `id`, `project` (attrs or python-semver), full SHA-1 `base` and `reference` for a direct single-parent fix, `source`, ordered `definitions`, a worker-facing `symptom` and an evaluator-only Python `probe`. The evaluator imports `attr` or `semver` with the version class available as `V`. A probe must raise on a broken result. Review the probe code before pinning it. Retain the license when exporting source. The source directory should contain complete bare repositories named after each project with the `.git` suffix.

For behavioral verification, use case schema 2 and `--turns 7`. Use increasing, unique IDs F01–F99 for a fresh cohort or P01–P99 for a regression cohort. Maintain a separate history of prior exposures, since an ID alone cannot establish novelty. Add a short `publicProbe` that tests the stated symptom and retain a different `probe` for private grading. Both must fail on the base and pass on the full reference and on the reference excerpt integrated into the base. Reject an impossible task before dispatch.

Keep the original interface by default. A case can list up to eight named `interfaceChanges` when the repair requires them. The checker supports narrowly specified class field changes, a no-argument constructor and an extra required parameter on a private helper. Review each exception against the ticket before pinning it. All other declarations remain subject to the normal interface check. Never loosen the policy on an active schedule.

Use a supported offline OS sandbox and the same Python version for replay and grading. Keep the control and schedule digests in an independent record.

```sh
python3.14 -I -B scripts/pilot-corpus.py replay --sources "$SOURCES" \
  --cases "$CASES" --cases-sha256 "$CASES_SHA" --output "$RUN/replay"
python3.14 -I -B scripts/pilot-corpus.py prepare --sources "$SOURCES" \
  --cases "$CASES" --cases-sha256 "$CASES_SHA" --output "$JOBS" \
  --model "$MODEL" --turns 7 --timeout 450
```

Dispatch through the coordinator above. Evaluate the resulting native commits in a fresh output directory, retaining every scheduled incident.

```sh
python3.14 -I -B scripts/pilot-corpus.py grade --sources "$SOURCES" \
  --cases "$CASES" --cases-sha256 "$CASES_SHA" --jobs "$JOBS" \
  --schedule-sha256 "$SCHEDULE_SHA" --controls "$RUN/replay/controls.json" \
  --controls-sha256 "$CONTROLS_SHA" --output "$RUN/score"
```

Keep held cases and failed attempts in the denominator. Missing evidence returns a nonzero exit. The report preserves a regression queue. These custom checks share an interpreter with submitted code, have limited scope and may cover related public incidents. Continue to require independent production observation before declaring recovery. The pilot has no authority to publish upstream, merge a change or modify a production service.

### Challenge repairs with more hidden examples

Before inspecting any worker output, pin a separate private JSON object mapping every schema 2 case ID to an object of one to sixteen named Python probes. Include different inputs, boundary conditions and behavior that already works. Store this file outside the jobs. The audit verifies the primary grade again, reads the exact accepted commit, calibrates each extra probe against the original module and both reference forms, then runs the probe on that candidate. It records probe hashes and distinguishes checks that detect the original bug from compatibility checks. A held or missing repair cannot gain credit.

```sh
python3.14 -I -B scripts/incident-audit.py --sources "$SOURCES" \
  --cases "$CASES" --cases-sha256 "$CASES_SHA" --jobs "$JOBS" \
  --schedule-sha256 "$SCHEDULE_SHA" --controls "$RUN/replay/controls.json" \
  --controls-sha256 "$CONTROLS_SHA" --probes "$EXTRA" --probes-sha256 "$EXTRA_SHA" \
  --output "$RUN/audit.json"
```

An exit of zero requires every case to pass. Keep the report, primary grade and original pins together. Report supplemental checks added after dispatch separately from the original evaluation.
