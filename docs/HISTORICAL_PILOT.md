# Reproduce the public historical pilot

This is a repair experiment on real upstream bugs. Keep production release decisions in the [rollout controller](FACTORY_OPERATIONS.md#progressive-portal-delivery) and measured live comparisons in the [study protocol](FACTORY_STUDY.md). The public corpus is now a development set. Do not use these cases or their close relatives as a private holdout.

## What the December 17 run established

The [manifest](../examples/pilot/public-v1.json) selects 26 historical single-parent fixes from [more-itertools](https://github.com/more-itertools/more-itertools) and [python-semanticversion](https://github.com/rbarrois/python-semanticversion). Every case has a symptom, a parent, selected Python definitions, an upstream fix and a changed test module. The exact revisions and selected test classes are in the manifest. The replay report links to each upstream commit.

| Exercise | Result | Scope |
| --- | --- | --- |
| Reproduce the failure, then substitute upstream's corrected source | 26 of 26 | 272 test executions per side, including related and repeated tests |
| Direct edits | 24 of 26 | One in-session worker, one attempt per case |
| Plan counterexamples first | 24 of 26 | A second in-session worker with the same tickets and inputs |
| Disclose missed requirements and try the retired cases again | 2 of 2 | Fresh worker, separate score |
| Replay three patches through Bugsnitch | 28 of 28 upstream checks | Real native commits, scripted model replies, reviews and token counts |
| Local HTTP delivery | Failure reproduced, canary and promotion passed, injected cache error detected, clean activation passed | H05 only, synthetic traffic |

The two original arms passed the same cases. A negative chunk size in H02 needed specific exception wording. H21 required a new, equal object even when truncation retained all components. The original attempts stay failed. Keep these requirements in the [published regression list](../examples/pilot/retired-regressions.json). Further failures appear in the comparison's `regressionQueue`. Review the failure, add its criterion to that list and create a separate recheck schedule. Never rewrite the original ticket or score. Private incidents belong in the protected [regression backlog](FACTORY_STUDY.md#5-retire-failures-and-verify-repairs).

The workers received task descriptions and history-free excerpts by instruction on one shared host. The approach order was fixed. No live provider billing or equal token budget was observed. Public source may be familiar to the model. Cases share code and failure families. The workers did not receive the solutions or upstream tests in their jobs. Several excerpts can omit relevant context. A pass means that this candidate passed the selected upstream cases. These observations cannot estimate Bugsnitch's autonomous production repair rate, prove the two methods equivalent or establish a commercial ranking.

## Collect and verify controls

Use a clean, disposable machine with Git, a supported OS sandbox and Python 3.14 (the run used 3.14.10). On macOS use Seatbelt. Linux needs Bubblewrap, a permitted user namespace and a system-accessible Python runtime. Run without secrets. Avoid executing setup scripts or importing checkouts on the host. Use trusted complete bare clones under the evaluator's control. A missing blob must fail locally. Supply code only through a separate workspace on the worker side in a protected trial.

```sh
umask 077
run=$(mktemp -d)
sources="$run/sources"
mkdir "$sources"
git clone --bare https://github.com/more-itertools/more-itertools.git "$sources/more-itertools.git"
git clone --bare https://github.com/rbarrois/python-semanticversion.git "$sources/python-semanticversion.git"
python3.14 -B scripts/historical-pilot.py replay --sources "$sources" --output "$run/controls"
```

Save the printed SHA-256 as `CONTROL_PIN` outside the worker's control. The evaluator reads blobs directly. It uses the same upstream test cases against both versions, requires an observed failure and a green reference, and rejects skipped tests and inconsistent suite identities. Versions that read their package metadata get a local stub. Preserve the original licenses with all copies. The sandbox contains untrusted code, but a Python module runs in the same interpreter as the test harness. A green report alone is never sufficient for deployment. Require a separate external behavior probe and independent review.

## Schedule and grade

```sh
python3.14 -B scripts/historical-pilot.py prepare --sources "$sources" \
  --output "$run/direct" --model "$MODEL" --turns 4 --timeout 300
```

Repeat with a new directory for the second arm. Save the schedule hash independently as `SCHEDULE_PIN`. Identical settings should produce the same schedule. For an approved native trial, follow [the driver instructions](INCIDENT_DRIVER.md) once per isolated repo. The historical grader requires the default syntax validator. This command does not launch a provider by itself. Native attempts include a bounded plan, implementation, validation and reviews. A scripted adapter can replay already authored responses to verify the wiring. Label those replays and exclude scripted usage from live measurements.

For an external attempt, submit only the changed `repo/repair.py` for each job. Keep every scheduled case. The first pilot used external submissions and the original schema 1 schedule. The grader accepts schema 1 only for external submissions. New schedules bind the job settings including model, scope and validator inputs. An external worker's actual spending and settings are unverified.

```sh
python3.14 -B scripts/historical-pilot.py grade --jobs "$run/direct" \
  --schedule-sha256 "$SCHEDULE_PIN" --sources "$sources" \
  --controls "$run/controls/report.json" --controls-sha256 "$CONTROL_PIN" \
  --mode external --output "$run/direct-score"
```

Use `--mode bugsnitch` for native submissions. The grader checks the local result ref, parent, changed path, blob mode, turn limits and review receipt. Record the printed report hashes independently. A failed repair is a measured outcome. An unobserved attempt returns a nonzero exit. Do not interpret successful report generation as a passing release gate.

```sh
python3.14 -B scripts/historical-pilot.py compare \
  --first "$run/direct-score/report.json" --first-sha256 "$FIRST_PIN" \
  --second "$run/second-score/report.json" --second-sha256 "$SECOND_PIN" \
  --names direct counterexample-first --output "$run/comparison.json"
python3.14 -B scripts/historical-pilot.py prepare --retired --sources "$sources" \
  --model "$MODEL" --output "$run/rechecks"
```

Grade the disclosed rechecks with their own schedule and report. Any missed recheck returns a nonzero exit. The comparison rejects disclosed schedules. Repeated delivery, matched budgets and a disjoint holdout are part of the independent study.

## Deliver H05 locally and observe recovery

After a separate review, save a JSON file with `schema` equal to 1, `subjectSha256` matching the patch, `verdict` equal to `accept`, and a specific `specificCounterexample` plus rationale. Pin that file independently. The observer checks a false-valued callable, early termination and unaffected controls. It measures both the activation identity and actual HTTP response. The cache fault runs on the promoted bytes. The drill restores a clean activation of the same verified repair. No production routing changes occur.

```sh
python3.14 -B scripts/pilot-delivery.py --sources "$sources" \
  --report "$run/direct-score/report.json" --report-sha256 "$FIRST_PIN" \
  --review "$run/review-H05.json" --review-sha256 "$REVIEW_PIN" \
  --patch "$run/direct/H05/repo/repair.py" --output "$run/delivery" --watch
```

Omit `--watch` for a one-shot drill. Otherwise keep the process and host available. It samples every 15 minutes for seven days. The process ends on a gap, an unknown result or recurrence. Preserve the printed receipt hash and the latest sample head independently. A process interruption leaves incomplete evidence. Start a new observation window in a new directory after recovery.

```sh
python3.14 -B scripts/pilot-delivery.py status --output "$run/delivery" \
  --receipt-sha256 "$RECEIPT_PIN" --head "$LATEST_SAMPLE_PIN"
```

The optional head detects truncation beyond what a local hash chain alone can prove. Only `complete-synthetic` returns zero. Both wall time and monotonic time must cover seven days. Real user exposure is always unknown in this drill. Use the separate live monitor, operator and billing exports for any production claim.
