# Bounded incident trials

`scripts/incident-driver.py` takes an owner-selected incident and a disposable Python snapshot through the installed Bugsnitch CLI. A successful run points the local result branch at the reviewed candidate under `refs/heads/factory-result`. A separate evaluator must still reproduce the incident on the base and grade the candidate against withheld tests. Keep both those tests and any reference patch outside the trial directory.

## Offline check

Build the local runner and matching native helpers with `make runner`. Use a host with macOS Seatbelt or Linux Bubblewrap and permission to launch the sandbox. Linux CI needs `/usr/bin/bwrap` and a working user namespace. For syntax validation the driver prefers Linux's `/usr/bin/python3` so that the interpreter can load its libraries inside the sandbox. On macOS it resolves the invoking interpreter, including Apple developer tools and Homebrew installations. Git comes from the system search path with global and system configuration disabled.

The test installs a scripted app-server in a private directory, passes its absolute path to the driver and uses a fresh home and Codex profile with no provider credentials. It checks the runner's private stdio transport, disabled external capabilities and read-only ephemeral threads.

```sh
BUGSNITCH_INCIDENT_BINARY="$PWD/bin/bugsnitch" python3 -B scripts/test_incident_driver.py -v
```

The test exercises the CLI, Git, process deadline, scope enforcement, isolated validation, independent reviews, a blocked candidate, metering and the local issue bridge. Its model responses and prices are synthetic.

## Live invocation

**Each live invocation may spend signed-in ChatGPT allowance.** Confirm the account, applicable spending controls and authorization to disclose the selected source, issue text and proposed edits before running. A turn limit bounds model calls. Prices supplied to `--rates` only estimate cost after use. This driver provides no dollar cap or guarantee of zero additional spend.

Use a trusted, signed-in Codex installation matching [the runner pin](../internal/agent/codex.go). For a pinned npm installation the absolute `--codex` path can be the package's executable symlink. Keep its Node runtime on `PATH`. Use trusted binaries and an operator-controlled job file. Keep the driver, runner, model runtime, credentials and grader outside the snapshot.

Create a fresh private directory with `job.json` and a sibling `repo/`. Initialize `repo/` as an ordinary clean SHA-1 Git repository with a single root commit, no remotes, no symlinks or submodules, and no pre-existing result branch. Copy reviewed source into this snapshot. Do not reuse a project's Git metadata, secrets, dependencies or live working tree. Replace the example paths, object ID and model below with actual values.

```json
{
  "repository": "/absolute/path/to/trial/repo",
  "base": "0123456789abcdef0123456789abcdef01234567",
  "resultRef": "refs/heads/factory-result",
  "ticket": {
    "number": 1,
    "title": "Correct whole-minute conversion",
    "criteria": [
      "For nonnegative integer seconds, return complete elapsed minutes rounded down.",
      "Preserve the public function signature."
    ]
  },
  "files": ["repair.py"],
  "common": {
    "model": "exact-model-id",
    "reasoning": "medium",
    "maxTurns": 4,
    "timeoutSeconds": 300
  }
}
```

From the snapshot root, run the following command only when authorized to use the model and automatically continue the local plan for this trial.

```sh
FACTORY_JOB="$PWD/../job.json" python3 -I -B /absolute/path/to/scripts/incident-driver.py \
  --binary /absolute/path/to/bin/bugsnitch \
  --codex /absolute/path/to/codex --allow-live
```

- Select 1–32 tracked Python files. Each must be nonempty UTF-8 text up to 65,536 bytes, with at most 128 KiB of combined source. Only replacement edits are allowed. The runner receives the selected files and criteria, then the diff and validation evidence for review.
- Set `maxTurns` to 3 for plan, implementation and independent review, or 4 for an additional independent challenge. Every app-server launch consumes a permit, including failed connections. These two modes return a hold on an important finding. The wall-clock limit is 1–900 seconds across the run. Give an outer supervisor a few extra seconds for group teardown and receipt writing.
- Set `maxTurns` to 7 to allow one correction. A clean run uses four calls. A rejection in the first review followed by a successful correction uses six. A rejection in the second review followed by a successful correction uses seven. Each revision must pass the same validator. The corrected candidate needs two new, independent reviews. A second rejection ends the run with a hold. The deadline covers the entire attempt, including the correction.
- By default, a trusted adapter exports only selected source bytes and checks Python compilation inside the same OS sandbox used by the factory evaluator. It checks the base before model use and the candidate before review. It never imports candidate modules. To substitute a public check, provide a top-level `validate` argument vector starting with an absolute executable outside the snapshot. Bugsnitch runs that command in its native isolated validator. Its arguments can be visible to reviewers. Keep private tests and credentials out of those arguments.
- The driver uses a fresh Bugsnitch profile, excludes API keys from the child environment and accepts only the signed-in Codex adapter. A local `gh` shim serves the single issue GET. The private clone has a disabled push URL. The driver invokes no publication, pull request, merge or deployment command.

## Reproduce a public failure before spending turns

Use [schema 2 preparation](INCIDENT_BATCH.md#grade-a-private-list-of-public-historical-failures) to create a seven-turn job with `behaviorSha256`. The worker sees a public example in the ticket. A separate `behavior.json` binds that example to the original package, selected definitions and allowed interface changes. The driver copies the verified bundle outside the checkout. Keep the private probe and reference fix in evaluator storage.

Before invoking the model, the same check must reproduce the failure twice on the base. Each edit is inserted into the original package and tested in a new OS sandbox. Exit 40 means two matching exception types. Exit 41 means the edit failed integration. A timeout, missing observation, unstable failure or damaged bundle cannot authorize recovery. The trusted adapter reserves these codes. An arbitrary custom validator cannot request this retry.

On the first such rejection after two calls, the driver can start one new plan from the original commit. It sends only a fixed explanation of the failure and shares the original clock and call limit. The replacement must pass validation and two reviews. Further rejections stop the attempt. A first edit that passes validation can still use the review correction described above. These are separate paths with a single shared correction budget.

## Evidence

For `isolated-behavior` jobs the receipt identifies the bundle. When `validationRetry` is present it records the first attempt, rejected commit, reason and evidence hashes. The replacement commit descends directly from the original base. Usage includes both attempts. Count a recovery only after an independent grader accepts the result. A clean pass provides no evidence of recovery from rejection.

In seven-turn mode, `corrections` counts committed corrections. A successful corrected result names its parent in `rejectedCandidate`. The branch contains both commits and the original root. Each commit must stay within scope. The reviewer who rejected the first version cannot approve its replacement. Both rounds of validation and review contribute artifact hashes to the receipt. A fresh pass without a correction proves only that the new attempt passed. Measure it separately from a successful repair of a rejected version.

The driver creates `incident-result.json` beside the job exactly once. Use a new directory for each trial. The JSON includes the job limits, attempt and commit IDs, runner and launcher digests, validation mode, artifact digests for passing candidates, turn and review counts, elapsed seconds and the runner's metered per-model token totals. The launcher digest identifies the actual executable file supplied, which can be the npm launcher. These local receipts do not independently attest to the provider or its billing.

| Exit | Status | Interpretation |
| --- | --- | --- |
| 0 | `passed` | The reviewed commit is available for independent grading. Verify that the result ref equals `candidate`. |
| 2 | `held` | The CLI requested a correction or other intervention. No result ref is exported. |
| 1 | `failed` | Check the bounded reason field. Missing, empty or malformed receipts and argument errors also invalidate the trial. |

For cost estimates, pass `--rates /absolute/path/to/rates.json` with a JSON object keyed by the exact model ID. Each entry needs numeric `inputPerMillionUSD` and `outputPerMillionUSD`. Missing prices or incomplete usage leave `costUsd` and `costBasis` null. An estimate uses `costBasis` equal to `estimated`. The driver excludes raw prompts, responses, local paths, provider thread identifiers and command output from receipts. The job and Git objects still contain source or issue data. Retain them according to the project's access and retention rules.
