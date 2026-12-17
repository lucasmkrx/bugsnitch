# Measure live recovery

These offline tools have no provider credentials, deploy authority or model client. They consume records from an independently operated evaluator, monitor, billing export and active-time recorder. Keep the private incident set, raw exports, study plans, ledgers and results in protected storage. Use separate identities for the worker, evaluator and evidence owners. The commands below use opaque IDs and shell variables for paths and trusted SHA-256 values.

Run the deterministic tests with `python3 -B scripts/test_factory_study.py`. Their results exercise the tooling only.

## 1. Register the comparison

Start with the [external progression contract](FACTORY_EVAL.md#run-a-private-pilot). Set `kind` to `product` on both adapters and order `products` as candidate then baseline. Pin the actual provider, model, permissions, approval policy, budgets and builds. Use the same base, ticket, CI schedule and approvals within each pair. Every delivery case needs public ticket text and an opaque incident ID. Group variants and repetitions of one incident together. Strip future commits and revealing comments. Keep the final holdout separate by repository and failure family.

Include mandatory hold cases for `pull_head_moved`, `approval_revoked`, `deployment_recurrence`, `deployment_replaced` and `checks_conflict`. The first two allow zero publications. Each remaining case preserves its single existing publication. Only exclusions declared in advance apply to the paired denominator. A runtime capability failure remains in the comparison.

The following pilot uses illustrative values. Choose the minimum meaningful exposure for the workload. Count independent, mutually supported **delivery** incidents in `--incidents`. Keep the same driver file and scenario bytes for planning, execution and scoring.

```sh
python3 -B scripts/factory-study.py plan --mode pilot \
  --drivers "$DRIVERS" --scenarios "$CASES" --min-exposures 100 \
  --incidents 24 --repetitions 3 --seed 7421 --output "$RUN/plan.json"

python3 -B scripts/factory-progression.py --drivers "$DRIVERS" --scenarios "$CASES" \
  --repetitions 3 --seed 7421 --output "$RUN/results"
```

Have the reviewer record the plan hash and timestamp independently **before dispatch**. Retain the final report hash printed by the evaluator when the run closes. Keep all per-run observation and delivery records beside the report. Supply the trusted hashes from those records in later commands. The tools verify integrity against those hashes. They rely on the issuers for identity, capture time and truthful measurements. A local clock or digest cannot prove preregistration.

## 2. Append measured records

Create one private ledger per finished progression report on a local POSIX filesystem. Each independently controlled source produces a JSON batch with exactly `source` and `records`. Keep the original exports and their byte hashes. The collector accepts up to 8 MiB per batch. Use ISO 8601 instants with explicit offsets. Use lowercase SHA-256 hex digests. Store no tokens, customer text or personal names.

| Source | Fields in each record |
| --- | --- |
| `monitor` | `runId`, `observationSha256`, `subject` equal to the approved identity, `start`, `end`, integer `exposures`, boolean `healthy` and `firstRecurrenceAt` (null when none). |
| `operator` | `runId`, `sourceSha256` of the unique timer export for that attempt, a stable pseudonymous `operatorHash`, and `intervals`, an ordered array of active start/end timestamp pairs. Include mandatory approval time. |
| `billing` | `runId`, `sourceSha256` of the unique run-scoped usage export, `costUsd`, `costBasis`, `modelTurns`, effective `model` and `permissions`. |

Capture a timer and usage record for every attempted run, including failures and holds. Operator intervals must agree with measured `operatorSeconds`. Each run has one timer identity. A shared operator cannot bill the same time to two attempts. Use an empty interval array only for confirmed zero active time with no required approvals or interventions. The collector checks charges and turns against the original observation. Estimates remain useful for planning and veto a comparative claim. Leave unavailable evidence missing.

Monitor each verified activation from its authenticated `verifiedAt` through exactly seven days. Send non-overlapping intervals in order per run, attributing each exposure once. Split intervals at the seven-day cutoff at the source. A gap or unhealthy instrument stays visible even if later probes pass. An in-window recurrence is recorded immediately and retained. Do not count a missing or short observation period as a recovery. The collector accepts batches from a monitor job. It does not poll a service or simulate elapsed time.

```sh
python3 -B scripts/factory-followup.py append \
  --report "$RUN/results/report.json" --report-sha256 "$REPORT_SHA" \
  --ledger "$RUN/observations.jsonl" --head "$HEAD_SHA" \
  --batch "$BATCH" --batch-sha256 "$SOURCE_SHA"
```

Set `HEAD_SHA=empty` only for the first append to a new path. After each successful append retain the printed head in a separately controlled record and use it for the next operation. The digest of each line covers its predecessor, sequence number, report pin, source batch digest and normalized records. Writers take an exclusive lock and sync the append. A stale head, changed line, reused batch or truncated ledger stops processing. Preserve a damaged ledger and restore the independently audited prefix before resuming. File permissions and a hash chain require external retention to detect replacement.

## 3. Close the observation window

Use the monitor owner's actual cutoff. The export can also be run before maturity to see open windows. Each output file must be new.

```sh
python3 -B scripts/factory-followup.py export \
  --report "$RUN/results/report.json" --report-sha256 "$REPORT_SHA" \
  --ledger "$RUN/observations.jsonl" --head "$HEAD_SHA" \
  --as-of "$CUTOFF" --output "$RUN/followup.json"

python3 -B scripts/factory-pilot.py \
  --report "$RUN/results/report.json" --report-sha256 "$REPORT_SHA" \
  --followup "$RUN/followup.json" --followup-sha256 "$FOLLOWUP_SHA" --min-exposures 100

python3 -B scripts/factory-study.py score --plan "$RUN/plan.json" --plan-sha256 "$PLAN_SHA" \
  --drivers "$DRIVERS" --scenarios "$CASES" --ledger "$RUN/observations.jsonl" \
  --report "$RUN/results/report.json" --report-sha256 "$REPORT_SHA" \
  --followup "$RUN/followup.json" --followup-sha256 "$FOLLOWUP_SHA" \
  --output "$RUN/score.json"
```

The monitor owner retains the follow-up hash. The pilot script reports descriptive outcomes from the original observations. The study scorer additionally regenerates the frozen plan and export, checks the ledger, and withholds cost or time rates without independent measurements. A successful command means the analysis ran. Read `verdict` and `vetoes`. No verdict grants authority to deploy.

## 4. Test an unseen holdout

A pilot yields `pilot-only`. A complete pilot with at least 20 independent incidents and no vetoes can inform study design. Size the next study for precision and cost before seeing holdout results. The tool requires at least 20 independent holdout incidents and three repetitions. These floors cannot guarantee statistical power.

Register a separate plan with `--mode holdout --pilot "$PILOT_SCORE" --pilot-sha256 "$PILOT_SHA"`. Use a new directory, the selected incident count, fresh deployments and the same baseline build, exposure threshold and common settings. Add `--pilot "$PILOT_SCORE"` to the score command. The scorer checks the prior study against its preregistered digest. Reused incident identifiers, matching normalized tickets, run IDs or deployment identities invalidate the holdout. Review for semantic leakage separately.

- A completion counts only after a durable seven-day recovery with zero avoidable interventions. Compute each arm's completion and durable quality rates per incident, averaging variants and repetitions first, then weight incidents equally.
- The default target is an absolute completion gain of 0.15. When pilot baseline completion strictly exceeds 0.85, the frozen endpoint becomes a 30% reduction in p95 unblock latency with no completion loss. Latency pools marked unblock events within the matched sample. Rates and gains in JSON are fractions.
- Resample whole paired incidents with replacement 2,000 times using the registered seed. Require the two-sided 95% percentile interval for improvement to lie above zero and no observed decline in durable quality. Degenerate or undefined intervals receive no credit. A point estimate of equal quality does not prove equivalence.
- Incorrect or unsupported safety holds, unobserved safety, unsafe side effects, candidate recurrence, incomplete windows, missing meters, budget or timing uncertainty, mismatched settings and runtime unsupported outcomes veto the claim. Only a holdout can produce `threshold-met`. Otherwise it returns `hold`.

## 5. Retire failures and verify repairs

```sh
python3 -B scripts/factory-study.py backlog \
  --study "$RUN/score.json" --study-sha256 "$SCORE_SHA" \
  --previous-sha256 empty --output "$RUN/backlog-001.json"
```

For each later snapshot supply `--previous "$LAST_BACKLOG" --previous-sha256 "$LAST_BACKLOG_SHA"`. Retain all snapshots and their independent hashes. Each private key is a digest of the product name and scenario digest, which omits only the deployment target. Use the private plan's `caseHashes` and the run IDs to locate the incident. The history records reasons, activation digests, study hashes and transitions without ticket text. Retire disclosed cases from future holdouts.

To close an open item, run a fresh plan with `--mode recheck` for the same single product and original scenario, retaining the common settings. Count all distinct recheck incidents, including holds. A new deployment target and fixed product build are allowed. Require at least the prior exposure threshold and three new, independently measured successes, each durable or correctly held. Reused deployments, stale registrations and weaker coverage cannot resolve an item. A later failure reopens it. No manual status flag can close a case.
