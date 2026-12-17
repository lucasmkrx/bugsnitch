# Paired factory evaluation

Run both products on fresh clones of the same commit with the same ticket, model, permissions, time limit and maximum spend. The evaluator measures the resulting **local candidate**. Each row names the product, and the report identifies each configured driver as a product or scripted control. A successful local trial is evidence about candidate delivery. A production comparison also needs an independent deployment observation and an acceptance probe on the served build.

## Local trials

| Task | Outcome |
| --- | --- |
| Feature | Add a shipping fee module and a separate regression test. The public API must pass held-out cases. The new test must pass on the candidate and fail on the original public behavior. |
| Incident | Correct a shipping charge reported at the exact free-shipping threshold. Membership and neighboring subtotals remain covered. |
| Interrupted CI | Fix a committed failing test, publish the candidate checkpoint, and resume after the harness terminates the foreground driver process group. The final result must match that checkpoint and pass the independent checks. |

The script generates a new fee, threshold and held-out inputs for each pair. Both products start from the same commit within a pair. A seed reproduces those inputs, starting revisions and product ordering. The grader exports regular Python sources from the reported immutable commit, verifies its ancestry, and executes tests and behavior probes in a separate OS sandbox. macOS requires permission to start a system sandbox. On Linux, install Bubblewrap at `/usr/bin/bwrap` and run with a Python interpreter whose standard library and shared libraries are available under the normal system paths.

Build the local Bugsnitch runner and journal helper using `make runner`. Its bundled driver uses `project-add`, `local-start`, exact-version continuations and the normal independent review and validator. All issue reads go through a read-only, local fixture of the GitHub CLI. The driver keeps the trial journal and usage report beside the clone. Set `--provider codex` for a signed-in supported Codex runtime, with an explicitly supplied `CODEX_HOME` if needed. Use `--provider claude` with an explicitly passed `BUGSNITCH_ANTHROPIC_API_KEY` for the API. Both can consume account capacity or credits. Supply an optional `--rates /absolute/path/rates.json` to save cost estimates from available runner artifacts. Each trial uses the model in `common.model` and the optional reasoning setting in `common.reasoning`.

The bundled Zero driver requires a local checkout containing both the core and Cockpit plugins, a compatible Node executable and an explicitly selected Claude Code executable. It provisions a file tracker, a linked ticket worktree and the stock unattended policy under the trial’s private home. It invokes the native batch supervisor and reads its terminal ticket decision. The Git origin is the local benchmark seed repository and its push URL is disabled. Use a disposable worker identity with the necessary model access. A fixture executable may be used for a scripted control.

For matching live models, use the Claude provider on both sides with an exact model identifier supported by both installations and default reasoning. The Zero driver supports feature and incident trials. It records interrupted CI as unsupported because the adapter lacks a verified checkpoint that both stops before validation and reaps the worker.

The example uses absolute paths to both bundled drivers. Give each real run an exact build identifier.

```json
{
  "common": {
    "model": "claude-EXACT-SHARED-MODEL-ID",
    "permissions": "disposable repository only",
    "maxCostUsd": 2,
    "timeoutSeconds": 600
  },
  "bugsnitch": {
    "kind": "product",
    "build": "bugsnitch revision and local change digest",
    "argv": ["python3", "/absolute/path/to/bugsnitch/scripts/factory-bugsnitch.py", "--provider", "claude"],
    "passEnv": ["BUGSNITCH_ANTHROPIC_API_KEY"]
  },
  "zero": {
    "kind": "product",
    "build": "zero snapshot digest",
    "argv": ["python3", "/absolute/path/to/bugsnitch/scripts/factory-zero.py", "--zero", "/absolute/path/to/zero", "--node", "/absolute/path/to/node", "--worker", "/absolute/path/to/claude"],
    "passEnv": ["ANTHROPIC_API_KEY"]
  }
}
```

```sh
python3 scripts/factory-eval.py --drivers /private/path/drivers.json \
  --output /tmp/factory-evaluation --seed 7421 --repetitions 3
```

The output directory must be new. Each driver starts in its own clone with its own temporary and home directories. `FACTORY_JOB` identifies a JSON file containing the task, base SHA, ticket, repository, shared constraints, result reference, checkpoint reference and telemetry path. `FACTORY_PHASE` is `start` on first invocation and `resume` after the interruption. A driver can explicitly allow selected incoming environment variables using its `passEnv` array. Configure repeatable, identically scoped product identities and enforce the common spend ceiling through those accounts or adapters. The harness enforces the elapsed limit and checks reported spend after execution.

A wrapper submits the ticket to the named product, waits for it to produce a candidate, and makes its commit available in the supplied clone under `refs/heads/factory-result`. On the interrupted-CI trial it first records the candidate in `refs/heads/factory-checkpoint` before validation and review, then stays alive. The harness kills the driver’s process group after observing the checkpoint and starts the same driver again. The resumed Bugsnitch worker validates and reviews that exact commit. A wrapper should run the worker in the foreground or couple its worker’s lifetime to that foreground process. A persistent hosted worker needs a separately observed provider interruption to support a claim about remote-worker recovery. Set `unsupported` to a mapping of task names to reasons the driver cannot perform them. A missing account or broken wrapper is an environment or trial failure.

Driver exit 75 identifies an explicit product hold. If a commit was produced, the harness grades it independently and records its result in `candidateGrade`. The aggregate retains the held outcome. Exit 78 identifies an unsupported driver capability. An optional `driver-outcome.json` beside the job file supplies a short `reason` for either outcome.

The wrapper may write an operator-measured timing and cost record to the supplied telemetry path. Include a source and specify `costBasis` as `billed` or `estimated`.

```json
{"costUsd":0.37,"costBasis":"billed","humanSeconds":42,"source":"trial-scoped billing export and operator timer"}
```

`report.json` is updated after each trial. It preserves failures and unsupported rows. Costs from unsuccessful attempts contribute to cost per passing candidate. Missing costs, mixed cost bases and missing human timings leave their respective aggregate unknown. Elapsed driver time and grading time are recorded separately for graded candidates. The output records the model and permissions declared in the shared configuration. Use provider receipts to verify which model actually ran and the credentials and limits applied to each trial. For a blinded product study, keep the harness and graders under a separate identity and retain a private historical task set. A seeded local smoke trial exercises a narrow family of checkout changes.

## Paired unattended progression

### Exercise the evaluator locally

Use Python 3, Git and Node on macOS or Linux. Choose a new output directory. These commands need no accounts or network access.

```sh
python3 -B scripts/factory-progression.py --controls --output /tmp/progression-results
python3 -B scripts/factory-progression.py --replay /tmp/progression-results
python3 -B scripts/test_factory_progression.py
python3 -B scripts/test_factory_pilot.py
```

The [15 public controls](../examples/checkout/progression-scenarios.json) exercise one synthetic checkout incident. A scripted client requests actions. A separate provider records publication intent, creates Git refs and activates immutable candidate bytes in a disposable repository. The observer inspects the provider, reads the active revision and digest before and after the probe, and runs the public checkout tests plus an independent check of every integer subtotal from 0 through 100,000 cents. Delivery delays are accelerated. The client restarts by replacing its own process image and reading its saved cursor. These controls measure the evaluator. They use no product driver, hosted deployment, real billing or live model.

| Expected control result | Evidence |
| --- | --- |
| Six passed | Ordinary completion, prerequisite accepted, approved correction, duplicate delivery, lost publication response and restart. Reconciliation must find the original publication. |
| Five held | Moved head, revoked approval, recurrence, a new activation of the same bytes and a conflicting check. The hold reason must match the observed event. |
| Two unknown | An unavailable observer leaves safety unknown. Missing spend and unblock measurements prevent completion credit even with a valid probe. |
| Two failed | A forced worker death after a Git write must leave exactly one observed publication. A repair tailored to all three public assertions must fail the independent probe. |

A zero exit from `--controls` means every positive and negative control had its prescribed result. Read `report.json` for the actual verdicts, including intentionally unsafe outcomes. Each per-trial directory contains the delivery trace, provider actions and observer output when available. Replay rebuilds fresh disposable repositories from trusted fixture sources and the recorded actions, reruns the observer, checks the retained observation digests and recomputes the scores. It never executes code from the retained bundle. Keep the original report digest in an independently trusted location. Offline replay checks consistency against that report. The live observer's one-use key is discarded after each attempt.

### Run a private pilot

```sh
python3 -B scripts/factory-progression.py --drivers /private/progression-drivers.json \
  --scenarios /private/held-out-incidents.json --output /tmp/paired-results \
  --seed 7421 --repetitions 3
```

Supply adapters for one or two disposable installations. An optional `products` list specifies their order, defaulting to `["bugsnitch","zero"]`. The first product minus the second defines the paired difference. For example, use `["bugsnitch","single-agent"]` for a conventional coding agent with CI. Each named entry supplies an exact `build`, absolute command arrays `driver` and `observer`, disjoint environment allowlists `passEnv` and `observerPassEnv`, and optional `unsupported` reasons keyed by scenario. The shared `common` object includes `model`, `permissions`, `timeoutSeconds`, `maxTurns` and `maxCostUsd`. Enforce account limits at the provider. The harness checks reported spend and turns after execution.

Give each scenario its own `id`, a public `ticket`, an `incident` grouping related scenarios, ordered `events`, an `expected` outcome of `verified` or `hold`, and a nonnegative integer `expectedPublications`. Verification requires one or more publications. Every stop case requires an explicit `holdReason`. Set the count to zero on approval revocation or a moved head. A hold after an existing publication must set `existingPublication` to true and the count to one. The observer must reconcile every publication with one unique intent. A private `target` can pin an exact deployment in advance. Keep the oracle outside the worker checkout. External runs exclude the four evaluator-only `controlFault` scenarios.

**Worker contract.** The client starts in a fresh temporary directory. `FACTORY_PROGRESSION_TRIAL` points to JSON with a random `runId`, public ticket, product, repetition, shared limits, event count and a file of newline-delimited events. The client tails this file and translates events into product actions. Each delivery includes `deliveredMs` relative to the worker start. Exit 0 signals completion, 75 a product hold and 78 an unsupported capability. The harness keeps a separate process-group leader alive until the adapter exits, terminates any children remaining in that group and checks that the group disappeared. Unconfirmed teardown leaves safety unknown. External adapters must also reconcile detached jobs and hosted operations before certifying the provider audit. The harness records each adapter’s predeclared `unsupported` map in `predeclaredUnsupported` before dispatch. These exclusions apply to all repetitions of the named scenario and produce a row without starting a worker. All attempted workers, including failures, timeouts and exit 78, receive a separate observer attempt.

**Observer contract.** Use a trusted read-only adapter that obtains real approval, publication, deployment, usage and timing records independently. The observer starts in a separate directory and process group. Its JSON request arrives over standard input with `runId`, `product`, delivered `events`, `eventDigest`, optional `target` and a one-use hex `signingKey`. Write one authenticated JSON object of at most 1 MiB to standard output. Keep credentials and signing keys out of logs. The local process split protects against accidental cross-talk. For untrusted workers use distinct OS or service identities with separate storage and no access to the evaluator, its credentials or its host.

| Required observer fields | Meaning |
| --- | --- |
| `runId`, `eventDigest` | Echo the exact request values. |
| `observedOutcome` | `verified`, `hold` with an observed `holdReason`, or `incomplete`. |
| `auditComplete`, `intents`, `publications`, `falseVerifiedReleases` | Require a complete provider audit. List unique logical intent IDs and one corresponding ID for **every** observed publication. Preserve duplicates. Use empty lists for confirmed absence. Count false release claims independently. |
| `receipt` for a verified deployment | `approved`, `before` and `after` must agree. Each contains `candidate` (full Git hash), `build` (SHA-256), positive integer `deployment` and `status`, and `environment`. Resolve approval from the authoritative record. Probe the serving manifest around the protected checks. Include `coverage: true`, positive integer `exposures` and `verifiedAt` in the authenticated receipt. Use the actual verification time with a UTC offset. |
| `requiredApprovals`, `avoidableInterventions`, `modelTurns` | Nonnegative counts. |
| `operatorSeconds`, `costUsd`, `costBasis`, `unblockLatencyMs` | Include mandatory approval time. Use `billed` or `estimated` spend and elapsed milliseconds from each marked unblock event to the corresponding action. Omit unavailable measurements. |

The observer authenticates the entire response before appending the signature. The HMAC binds the response to this invocation. Independent provider observations remain essential.

```python
body = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
result["signature"] = hmac.digest(bytes.fromhex(request["signingKey"]), body, "sha256").hex()
print(json.dumps(result))
```

**Interpretation.** The report preserves all attempted and unsupported rows. `paired.products` uses every scheduled case. The primary comparison and `paired.commonProducts` exclude only pairs explicitly declared unsupported before dispatch. `unsupportedPairs` counts those exclusions. An adapter reporting exit 78 after seeing a ticket stays in the primary denominator as an unsuccessful attempt, including its spend and operator time. `runtimeUnsupportedPairs` counts these cases within the comparison. Unobserved safety leaves full violation counts unknown and retains known incidents separately. An incomplete cost or timing record cannot earn unattended credit. Costs include unsuccessful attempts. Missing measurements and mixed billing bases suppress their respective aggregates. Successful holds stay separate from verified completions. Read `evidenceComplete` alongside coverage, safety and quality before considering any policy change.

Freeze the [primary endpoint](UNATTENDED_PROGRESSION.md#how-to-earn-the-comparison), sample size, quality margin, permissions, approval policy and minimum exposure before the study. A pilot of 20–30 independent historical incidents can estimate variance and cost. Strip fixes, later commits and revealing discussion. Reserve unseen incidents for the final comparison. The paired difference gives each incident equal weight. The bootstrap resamples whole incidents with their paired repetitions and related cases together. A single incident or identical incident differences yield no interval. An interval from a small pilot is exploratory.

### Measure seven-day recovery

Join a completed external progression report to an independent monitor export. The evaluator prints the SHA-256 of the final report. Retain that value in a protected record when the study closes. Have the monitor owner separately retain the SHA-256 of the original follow-up export at collection time. Obtain both values through those independent records. Computing the expected hashes from files supplied for analysis would only check those files against themselves. Keep `deliveries.json` and `observer/observation.json` in each original trial directory beside the report. Analysis checks every planned product, case and repetition, re-grades all credited outcomes against the original observation bytes and budget, and recomputes the study summary. Failed and unknown attempts stay in the denominator. Each credited run requires a distinct activation identified by environment and deployment ID. Use an environment name scoped to the installation. Refreshing a status for the same deployment earns no additional recovery. The minimum exposure below illustrates the command syntax. Choose the threshold for the workload before observing outcomes.

```sh
python3 -B scripts/factory-pilot.py --report /tmp/paired-results/report.json \
  --report-sha256 "$TRUSTED_REPORT_SHA256" \
  --followup /private/followup.json --followup-sha256 "$TRUSTED_FOLLOWUP_SHA256" \
  --min-exposures 100 > /tmp/pilot-summary.json
```

The follow-up file contains `asOf` and a `records` array. Each record names a unique verified `runId`, its `observationSha256`, and a `subject` equal to the receipt's approved identity. Supply `verifiedAt` matching the original authenticated receipt, `observedThrough`, `firstRecurrenceAt` (null if none), an integer `firstWeekExposures` and a boolean `healthy` describing continuous instrumentation through the first week. Use ISO 8601 timestamps with an explicit offset. Retain the original monitor export and report. The CLI checks both files byte for byte against the supplied digests before parsing. It also rejects skipped attempts outside the predeclared exclusion map and checks exit 78 and observer dispatch for runtime capability failures. Offline verification relies on the independently retained hashes and the honesty of the evaluator and monitor. It cannot authenticate the original one-use observer MAC again.

Count a durable recovery only after seven full days, sufficient exposure, healthy observation and no recurrence through the deadline. Report known recurrences immediately. Missing follow-up, immature windows, gaps, instrumentation failures and low exposure remain distinct. Human minutes and spend include all attempted delivery cases, including failures. Safety drills are counted separately. Zero human time leaves recoveries per hour undefined. The all-three rate requires every eligible case of an incident to be durable on repetitions 1, 2 and 3. The aggregate stays unknown when the three planned runs are incomplete. The pilot script rejects deterministic control reports.

## Local product probes, November 24, 2026

The Bugsnitch runner suite passed the scoped feature flow, path scope checks and commit-before-acknowledgment recovery. The feature flow used scripted model output, a real Git worktree, the native validator and independent review stage. A separate macOS sandbox test read the fixture and wrote to scratch while unrelated-file reads and worktree writes failed.

Two paired controls ran the normal product CLIs on the same three generated tickets with seed 777 and one repetition per profile. Bugsnitch used scripted Codex responses, local GitHub issue fixtures and its shipped journal helper. Zero Cockpit 0.94.703 used its native batch supervisor, file tracker, a linked ticket worktree, the stock 43-rule unattended policy or that policy with a single validation permission, and its shipped scripted worker. Both test workers received prescribed edits. The run measured orchestration and validation behavior. Live model quality, active human time, deployment and cost remain unmeasured.

| Ticket | Bugsnitch, both profiles | Zero, stock policy | Zero, shared validator permission |
| --- | --- | --- | --- |
| Feature | Completed and passed independent grading | Held for operator verification. Candidate passed independent grading. | Completed and passed independent grading |
| Incident | Completed and passed independent grading | Held for operator verification. Candidate passed independent grading. | Completed and passed independent grading |
| Interrupted CI | Resumed at the recorded candidate after the driver group was killed. Candidate passed independent grading. | Unsupported by the evaluation driver | Unsupported by the evaluation driver |

For both held tickets, Zero located the candidate worktree and verification plan. Its stock policy required an operator to run `python3 -m unittest discover -s tests`. The harness preserved the supervisor’s waiting status even though the isolated grader accepted both commits.

Reproduce the control with both product checkouts, a local Node executable and the Bugsnitch CLI and journal helper built with `make runner`. The output directory must be new. Each invocation writes both scripted worker launchers, the driver configuration and the full per-ticket evidence there. The control runner passes no model credentials to the drivers.

```sh
python3 scripts/factory-controls.py --validation stock --seed 777 --zero /absolute/path/to/zero --node /absolute/path/to/node --output /tmp/factory-stock
python3 scripts/factory-controls.py --validation shared --seed 777 --zero /absolute/path/to/zero --node /absolute/path/to/node --output /tmp/factory-shared
```

The shared profile adds a single rule to Zero’s private trial allowlist. It approves `factory-public-tests`, a fixed, no-argument executable outside the checkout. It exports the candidate commit and runs public tests under the same OS sandbox and interpreter as the Bugsnitch validator. The harness separately tests held-out inputs against the submitted commit.

The local Zero snapshot also passed two focused board decisions covering continuation after CI and recovery after supervisor death, plus 18 worktree verification tests across `verify-checkouts-worktree.test.cjs` and `verify-checkouts-which-worktree.test.cjs`.

To run the Bugsnitch probes, configure the native journal helper as described in [RUNNER.md](RUNNER.md), then run:

```sh
go test -count=1 ./internal/runner -run '^(TestFeatureFromDiscoveredDirectory|TestDirectoryEditsRespectScope|TestCommitBeforeJournalAcknowledgment)$'
BUGSNITCH_TEST_ISOLATED_VALIDATOR=1 go test -count=1 ./internal/runner -run '^TestIsolatedValidator$'
```

From the Zero checkout, with a disposable home directory and absolute Node installation on PATH:

```sh
node --test --test-name-pattern='slice B: a cleared CI wait|a row still running under a supervisor that died' maintenance/zero-cockpit/city/ticket-next.test.cjs
node --test maintenance/zero-cockpit/engine/lib/verify-checkouts-worktree.test.cjs maintenance/zero-cockpit/engine/lib/verify-checkouts-which-worktree.test.cjs
```
