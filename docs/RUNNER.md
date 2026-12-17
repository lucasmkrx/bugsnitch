# Working locally

Build the runner and its companion with `make runner`, or extract the macOS package for your architecture. Keep `bugsnitch` and `bugsnitch-runner-journal` in the same directory. Put Git and the supported Codex binary on PATH. Run `bin/bugsnitch doctor` from the build tree, or `./bugsnitch doctor` from the extracted package, to check the journal, execution and control protocol versions, bundled SQLite, Git and Codex. This release reports `capacity=1 execution=1 controls=1 attempts=1` on a compatible native helper. The runner uses the current OS account. Its local records live in `os.UserConfigDir()/bugsnitch` (on macOS, `~/Library/Application Support/bugsnitch`). A private absolute `BUGSNITCH_HOME` selects a separate runner identity and journal.

## Download a tested macOS runner

Sign in to GitHub and open the [CI runs](https://github.com/lucasmkrx/bugsnitch/actions/workflows/ci.yml). Choose a successful **push** to `main` at the exact commit you intend to run. Under **Artifacts**, download `bugsnitch-runner-darwin-ARCH-COMMIT-ATTEMPT` for Apple Silicon (`arm64`) or Intel (`amd64`). The name includes the full commit SHA and the run attempt. CI retains the packages for 14 days.

Unzip the download into a new private directory. Compare the SHA-256 in the `.sha256` file with the checksum for that architecture in the run summary. Stop if they differ. In that directory, set `arch` to match your Mac and verify the archive before extracting it.

```sh
arch=arm64
archive="bugsnitch-runner-darwin-$arch.tar.gz"
shasum -a 256 -c "$archive.sha256" &&
  mkdir -m 700 runner &&
  tar -xzf "$archive" -C runner &&
  (cd runner && ./bugsnitch doctor)
```

Keep the CLI and journal helper together. Follow the [service installation and rollback instructions](OPERATIONS.md#install-the-macos-runner) to update an existing installation. If the artifact has expired, check out the intended commit and [build the package locally](../README.md#verification-and-operations).

The archive also includes the [incident driver](INCIDENT_DRIVER.md) and [batch tools](INCIDENT_BATCH.md). Keep the extracted `scripts/` directory intact. Use the absolute path to the extracted `bugsnitch` for `--binary`. These optional commands require Python and a supported OS sandbox. Installing or pairing the runner never starts a trial.

## Select a project

Select a trusted repository and check out the intended base revision. The runner records the current committed HEAD. Each attempt gets its own branch and linked checkout inside the runner's data directory. Existing uncommitted changes in the owner's checkout stay there. Check the checkout's `origin` matches the selected repository on github.com.

Sign in to the workspace at `/app/` as the owner, register the project in Settings, then issue a project-scoped pairing code from Devices. Use the code and assigned project ID below. A second local registration records the editing scope and validation command. This configuration lives outside the repository. Registering a checkout alone never enables model execution. Set `BUGSNITCH_ORIGIN` to the origin reachable from that runner. Use `http://localhost:8787` for `make dev` on the same machine, or the HTTPS origin of your self-hosted service or invited pilot.

```sh
bin/bugsnitch pair --server "$BUGSNITCH_ORIGIN" --code PAIRING_CODE
bin/bugsnitch register --project PROJECT_ID --path /absolute/path/to/checkout
bin/bugsnitch project-add --workspace personal --repository owner/repo \
  --path /absolute/path/to/checkout --config /private/path/worker.json
```

For a local-only run, use `project-add` without pairing. A paired device requires project assignment and execution admission from its registered service. Run `bin/bugsnitch sync --watch` in a separate terminal to refresh heartbeats, deliver bounded attempt metadata and receive controls. Device status is available with `bin/bugsnitch status`.

A reviewed worker configuration can look like this. Use an actual installed validation executable and acceptance check from the project. The command runs inside the new worktree.

```json
{
  "files": ["src/format.ts", "test/format.test.ts"],
  "validate": ["/absolute/path/to/node", "--test", "test/format.test.ts"]
}
```

Override the default four-minute turn timeout and ten-minute validation timeout in the reviewed JSON when the project needs longer runs. For example, `"stages":{"review":{"model":"MODEL_FROM_LOCAL_CATALOG","reasoning":"EFFORT_FROM_CATALOG","timeoutSeconds":480}}` changes independent review. `"validationTimeoutSeconds":1200` allows a twenty-minute validation. Model stage limits range up to one hour and the validation limit is four hours.

The default file-edit profile accepts existing tracked, non-hidden, regular UTF-8 files. Supply up to 32 files, 64 KiB per file and 128 KiB in total. The worker receives their contents, the issue selection and local feedback. Keep credentials, private reports and unrelated files out of the file list. The default Codex worker uses its local model credentials. Host validation uses a temporary home directory and a small environment. It runs as the OS user and project code can access resources that user can access. Choose a repository and validation configuration you trust. Use a separate OS user or disposable machine for additional isolation.

### Build a feature across source and test directories

Use `editDirectories` in the registration to discover tracked source and create new files. A project can register up to 16 repository-relative directories, including directories the first change will create. For example, this registers checkout code, its tests and a shell validator already committed to the repository.

```json
{
  "editDirectories": ["src/checkout", "tests/checkout"],
  "validate": ["/bin/sh", "checks/checkout.sh"],
  "validationSandbox": "isolated"
}
```

The planner and implementation role see the discovered files and approved directory names. Within those directories the worker may create, replace, rename or delete files. New files have regular non-executable mode. A rename preserves executable mode. An explicit entry in `files` remains replace-only. Hidden paths, symlink traversal and ignored create destinations are refused. Choose directories of UTF-8 source files within the per-file 64 KiB limit, 128 files and 128 KiB total. Keep independent acceptance checks in a separate directory. A correction discovers the previous candidate’s files. Use `local-continue --id ID --version VERSION --until-candidate` at a waiting implementation stage to commit the candidate and pause before validation. A later exact-version continuation validates and reviews that same commit. Interrupted commits can be reconciled from their recorded additions, removals, content digests and executable modes using `local-recover`.

With `validationSandbox` set to `isolated`, candidate and combined-commit validators read the worktree and write temporary files under `$TMPDIR`. Put build outputs and caches there. They run under the macOS system sandbox or Linux Bubblewrap at `/usr/bin/bwrap`, with a system-only command search path. The sandbox restricts filesystem access and denies external network access. The platform needs to allow sandbox creation. The Linux host also needs user namespaces available to Bubblewrap. Missing tools, denied sandbox creation and unavailable runtime libraries fail validation. An absolute interpreter under the standard system paths or a self-contained executable works with this profile. To exercise the installed native sandbox, run `BUGSNITCH_TEST_ISOLATED_VALIDATOR=1 go test ./internal/runner -run '^TestIsolatedValidator$'` with the journal helper configured.

## Select and run a ticket

On an enrolled computer with a registered worker configuration, request the next verified issue from the latest approved plan. The command prints a selection only after the runner has checked the current GitHub issue. Use a private output path.

```sh
bin/bugsnitch next --project PROJECT_ID > /private/path/issue.json
```

The service considers priority 0 first. Within the same priority it prefers eligible delegated Linear issues, then uses canonical issue number. It checks prerequisite integration evidence, resource locks, workspace and device capacity, repository authorization, the current plan binding and previous attempts. The runner then checks its own slots, approved checkout, issue ID, title, open state, timestamp and a digest of the canonical title and body. A successful recommendation reserves no capacity. Inspect the JSON before starting. The separately invoked `local-start` repeats GitHub verification and acquires admission at execution time.

Automatic recommendation currently covers tracked canonical issues from approved plans with a verified GitHub revision. A newly migrated record awaits its next provider read. A stale binding, unavailable private repository read, redacted canonical title or full allocation leaves stdout empty and returns a reason on stderr. Use the existing explicit retry workflow for an issue with a prior attempt.

Prepare a versioned issue selection from the GitHub issue and the owner's approved acceptance criteria. Copy the exact issue title, number, URL and API `updated_at` timestamp. The example values below are illustrative.

```json
{
  "schema": 1,
  "repository": "owner/repo",
  "number": 17,
  "url": "https://github.com/owner/repo/issues/17",
  "title": "Preserve leading zeros in the account display",
  "state": "open",
  "updatedAt": "2026-11-21T12:00:00Z",
  "criteria": ["The display preserves leading zeros", "The formatting regression test passes"]
}
```

At start, resume and wrap-up, the runner reads GitHub's Issues REST endpoint and checks the selection against its current revision. Pull requests, closed issues, moved issues and changed revisions fail verification. Public issues permit unauthenticated reads subject to GitHub rate limits. Private issues require a short-lived installation access token with Issues read access to the selected repository, supplied to the local process in `BUGSNITCH_GITHUB_READ_TOKEN`. Alternatively, set `BUGSNITCH_GITHUB_AUTH=gh` to use the existing signed-in GitHub CLI for these reads. The runner invokes a named GET on github.com and verifies the returned issue identity and revision. An explicit read token takes precedence. The runner excludes it from model and validation subprocess environments. The selection contains owner-reviewed criteria. The current profile does not ingest arbitrary comments or attachments.

```sh
bin/bugsnitch local-start --workspace personal --repository owner/repo --issue /private/path/issue.json
bin/bugsnitch local-show --id ATTEMPT_ID
bin/bugsnitch local-continue --id ATTEMPT_ID --version VERSION --feedback "Keep the existing international display format."
bin/bugsnitch local-list
bin/bugsnitch sync
```

Inspect the plan with `local-show` and use its current version for `local-continue`. The implementation role proposes changes within the registered file or directory scope. The runner verifies the worktree, writes only allowed paths, commits the candidate, and executes the registered validation argument vector. It records the actual exit code and checks the candidate for unintended changes. Runner-created candidate and integration commits suppress local Git hooks so hooks cannot introduce additional actions outside the registered validator. A project that relies on hook checks should include their reviewed validation commands in its configured validator. Required GitHub checks and protections still apply to publication and integration. The independent reviewer receives the actual diff, the issue and the recorded validation result in a fresh read-only thread. Important findings lead to a waiting state. Up to two owner-initiated corrections may follow. A successful wrap-up produces an inspectable candidate branch, exact commit and PR description in `PRBody` from `local-show`. On an enrolled device, `local-ship` can publish that revision to an owner-approved draft PR. GitHub merge and deployment checks have their own subjects and approvals. [Draft delivery and PR stewardship](INTEGRATION_QUEUE.md#draft-creation)

## Execute a bounded local batch

For a project with an approved plan and verified GitHub issues, the following example lets one enrolled Mac work on four independent tickets with up to two simultaneous model turns. In **Settings → Workspace capacity**, allow at least four active tickets, two workspace model turns and two turns on that device. Run these commands on the Mac with the matching CLI and journal helper installed.

```sh
bin/bugsnitch local-limits --tickets 4 --turns 2
bin/bugsnitch local-run --project PROJECT_ID --limit 4 --parallel 4
```

Run `bin/bugsnitch local-limits` to inspect the current settings. Both limits default to two, accept values from 1 to 32, and persist across processes sharing the same runner profile (`BUGSNITCH_HOME`). You can update either limit on its own. To run four model turns simultaneously, set `--turns 4` locally and allow at least four turns for both the workspace and the device. Other active work counts toward the same limits. Lowering a limit lets existing work finish and gates new reservations.

For a single invocation, `--limit` controls the total number of new tickets to select (1–32). `--parallel` controls how many attempts can run concurrently (1 through the configured local ticket limit). Both default to the local ticket limit. The runner checks the approved plan's dependencies and shared resources through the service, verifies each selected issue against GitHub, and waits for its admission before requesting another. Each attempt gets its own ID, branch, worktree and independent reviewer. A worker waiting for a model slot retains its ticket. It retries confirmed capacity conflicts for up to the configured stage timeout. Its model execution timeout starts when its turn begins. Use `sync --watch` or the sync service for dashboard updates.

A worker that requests an owner choice saves the question in `local-show --id ATTEMPT_ID` and waits. Answer with `local-continue --id ATTEMPT_ID --version VERSION --feedback "Your decision"`. A proposed edit to an identified sensitive path, including auth, permissions, migration, infrastructure, GitHub workflow and environment configuration paths, also needs feedback. These path checks cover named conventions. The registered file list and validator determine the execution boundary. Running the batch again selects new tickets.

The terminal emits one JSON record per observed admission or outcome. A waiting or cancelled outcome includes the reason. A failed admission or execution causes a nonzero exit after already admitted work settles. A service or GitHub read failure stops further selection. If an existing worker frees capacity, the same invocation can request another new ticket within its original limit. An interrupt cancels the foreground workers. No timer or server command starts another invocation. Successful output identifies local candidates; publication, merge and deployment retain their separate approval paths.

### Authorize unattended local work

Use `local-unattended` on the paired machine with a matching server and an approved workspace plan. Run `local-unattended observe --project PROJECT_ID` to read the same next actions as **Work** before authorizing execution. Configure the Claude API provider for the planning, implementation, and review stages, and provide `BUGSNITCH_ANTHROPIC_API_KEY` to the runner. Select up to 32 issue numbers already bound to canonical GitHub revisions in that plan.

```sh
bin/bugsnitch local-unattended arm --project PROJECT_ID --issues 12,14 --for 2h --parallel 2 --turns 12
bin/bugsnitch local-unattended arm --project PROJECT_ID --issues 12,14 --for 2h --parallel 2 --turns 12 --approve PREVIEW_DIGEST
nohup bin/bugsnitch local-unattended run --project PROJECT_ID </dev/null > unattended.log 2>&1 &
bin/bugsnitch local-unattended status --project PROJECT_ID
```

The first command prints the exact approval scope and digest. The second stores a grant on this device if the preview still matches. `--turns` caps total model starts for that grant across restarts. Add `--allow-corrections` to both previews and approval commands when the registered project has `autoCorrect` enabled and the grant should authorize those corrections.

The supervisor runs until its selected tickets have recorded attempts, authorization closes, or the process exits. It checks again when capacity or prerequisite evidence is pending. Use the same `run` command to relaunch a supervisor after an interruption. Previously attempted tickets retain their journal and worktree. Use `local-show` to inspect a held or interrupted attempt and `local-recover` when a commit may need reconciliation. Changes to an authorized pending issue revision, plan, or local project settings close the grant. Use `local-unattended stop --project PROJECT_ID` to close it locally and cancel active unattended work. Run `sync --watch` separately to report attempt progress to the Work board. Publication starts with a separate owner approval.

Include these options in the preview and its matching authorization to extend the batch beyond local candidates.

| Option | Effect |
| --- | --- |
| `--plan-approver owner` or an assigned approver ID | A required local plan review produces a decision in **Work**. The named recipient reviews the plan on the runner, then approves or holds its exact checkpoint. The paired runner consumes one answer. Owner questions and sensitive edits still need local feedback. |
| `--publish-target main` | The supervisor waits for the owner's existing local-ship approval for the candidate and target. It confirms the exact approval, reconciles uncertain pushes, and enrolls its draft in PR monitoring. It retains the inspected base and prepares review and combined-validation references. A reviewer attaches evidence and signs off through the existing PR workflow. |
| `--steward` | With a publication target, the supervisor prepares scoped corrections for observed failing checks or requested changes under the same model-turn budget. A correction goes through validation and independent review. The owner approves its publication in **Work**, where the request binds the old PR head, target, and exact correction. |

Typed actions in `status` include the version, approver, current PR observation, and any current deployment verdict. Signed GitHub pull request, review, and check notifications schedule an authoritative PR read. Project events wake a connected supervisor, with timed polling after missed events. After a restart the supervisor can recover a commit only when its parent, file set, modes and contents prove the recorded intent. It then validates that exact candidate. Execution whose outcome remains uncertain stays held on the owning machine.

### Choose review and correction settings

Set `requirePlanReview` to `true` in the private worker configuration to pause a batch attempt after planning. The Work view shows the wait reason and the version reported by the assigned runner. On that computer, inspect the full plan with `local-show --id ATTEMPT_ID` and run `local-continue --id ATTEMPT_ID --version VERSION` to approve that checkpoint. A changed version requires a fresh review. The device still checks GitHub issue identity, live admission and model capacity.

Set `autoCorrect` to `true` to allow at most two automatic corrections after independent review in a foreground batch or an exact-version continuation of a batch attempt. Each correction runs the registered validator and an independent review again. Owner questions, sensitive edits, pauses and execution failures stop the automatic sequence. The option defaults to false for existing and new registrations.

To allow **one correction after a blocking review**, set `"autoCorrect": true`, `"reviewDepth": "deep"` and `"reviewCorrectionLimit": 1` together in the project configuration. Omit the limit to keep the previous batch behavior. The one-correction mode also applies to a local plan approved with `local-continue --id ATTEMPT_ID --version VERSION`. An unversioned local continuation does not opt in. Unattended grants still need correction permission. This mode cannot be combined with `validationRepair`.

The worker checks the registered project and issue again, reads the rejected diff and findings, and records the blocking review ID on the corrective implementation. The new commit has to pass validation and two fresh reviews from separate threads. Another objection leaves the attempt waiting with `review_correction`. Inspect both revisions and the review evidence in `local-show` before deciding how to proceed. Correction permission never authorizes publication.


### Authorize one repair of a public check

For one approved issue, an operator can register a trusted executable that identifies behavioral mismatches without returning validator text. This optional profile replaces automatic review corrections with a single opportunity to repair a reproducible public failure. It requires explicit, non-sensitive files, an isolated validator and an unattended grant with `--allow-corrections`. Foreground runs, portal-initiated work, combined checks and PR stewardship cannot start this repair.

For example, the following registration targets only issue 17. Place the executable outside the checkout. Add the Claude stage settings described below before using `local-unattended`.

```json
{
  "files": ["src/format.ts"],
  "validate": ["/opt/validators/account-display"],
  "validationSandbox": "isolated",
  "autoCorrect": true,
  "validationRepair": {
    "issue": 17,
    "checks": [
      {"id": "display.leading-zeros", "criterion": "The display preserves leading zeros", "file": "src/format.ts", "line": 12},
      {"id": "display.regression", "criterion": "The formatting regression test passes", "file": "src/format.ts", "line": 20}
    ]
  }
}
```

Use one unique public ID for each approved acceptance criterion. The text and order must match the issue exactly. The file and line are operator-supplied hints. The adapter must be a reviewed, self-contained executable of up to 16 MiB with no arguments. `project-add` records its SHA-256 digest as part of the project authorization. To require a particular digest at registration, supply `validationRepair.validatorSha256` as lowercase hexadecimal. Every launch measures the exact bytes copied into a separate private directory. The sandbox sees that copy, a read-only worktree and fresh scratch storage. Re-register any changed adapter and authorize the new scope.

| Adapter exit | Required meaning |
| --- | --- |
| 0 | The complete public suite ran and all registered criteria passed. |
| 40 through 71 | The adapter observed a public mismatch. Use 40 for the first check, 41 for the second and so on. An unregistered index stops the attempt. |
| Other nonzero status | Hold for inspection. Use this for missing tools, malformed responses, setup failures and any uncertainty. |

The adapter owns these decisions. Validate the candidate's behavior independently and map child-process errors to a non-reserved status. Never forward an untrusted subprocess exit as the adapter result. Keep private acceptance cases and their expected values in a separate evaluator. The runner discards stdout and stderr. It trusts the registered adapter to implement the checks correctly.

Use the same `--allow-corrections` option on the preview and authorization commands. A successful one-repair path needs five model turns for planning, the first implementation, the repair and two reviews. Existing time limits and total turn budgets still apply. The runner checks the candidate revision and worktree before both isolated reproductions. It stores both receipts and reserves the single correction before starting that turn. Only matching public failures can trigger it. The model receives the approved check mapping and a versioned diagnostic with check ID, location, mismatch category, candidate revision, validator and registry digests, and a stable failure fingerprint. A changed or repeated failure after correction, a flaky result, changed authority, incomplete supervisor receipt, timeout or exhausted budget stops automatic progression.

After validation succeeds, two distinct review threads each challenge every criterion against the diff. The second reviewer sees the original evidence without the first verdict. Missing, uncertain or refuted results block completion. These probes record reviewer reasoning. Only the adapter executes the public checks. `local-show` includes the decision, validation artifacts and per-criterion challenges. Publication and deployment retain separate approvals.

To exercise the deterministic rehearsal with an installed native journal helper and platform sandbox, run the following command. It creates actual Git candidates and isolated validator processes with fixture issue, authority and model responses. Setting `BUGSNITCH_REPAIR_RECEIPT` to the absolute path of a new file also writes a compact JSON summary of the successful rehearsal.

```sh
BUGSNITCH_TEST_ISOLATED_VALIDATOR=1 go test -count=1 -v ./internal/runner -run '^TestValidationRepair'
```

When the paired service advertises `behaviorEvidence`, the runner can sync the outcome and registered check count of each verified public validation. The dashboard labels the source as the runner. A count describes the registered suite, including when execution stopped on a mismatch. Test bodies, names, paths and output stay local. A generic zero exit, an older device report or a missing receipt carries no behavioral claim. Independent grading and observation after release remain separate.

### Check retained sign-off evidence

Before reporting prepared evidence, the device reopens the latest local attempt and the most recent combined check for the inspected head and base. A later failure or unfinished check supersedes an earlier success. The review digest binds the approved issue and scope, inspected pull, project configuration, candidate validation, repair decision and retained artifacts including the actual review outputs. The combined digest also covers that review and the combined validation result. Cleanup preserves the evidence. A missing, conflicting or changed receipt requires inspection. Older combined results without a content digest need a fresh check.

These SHA-256 references provide consistency checks against retained local records. They rely on the owning device and its journal. A separate reviewer still approves the inspected PR.

### Route a stage to Claude

The default model backend is local Codex. To use the Claude Messages API for a stage, set `provider` to `claude` and supply an explicit Anthropic model ID in that stage's settings. For example, set `stages.review` to `{"provider":"claude","model":"YOUR_CLAUDE_MODEL_ID"}`. Choose a model that supports structured outputs and the optional effort setting you use. Set `BUGSNITCH_ANTHROPIC_API_KEY` in the environment of the foreground runner. That stage sends selected task context directly to Anthropic and can incur API charges. Usage counts, when returned, appear in the local artifact. A local worktree, validation command and edit scope apply to both providers. [Claude Messages API](https://platform.claude.com/docs/en/api/messages/create) · [Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)

Run `bugsnitch local-usage --id ATTEMPT_ID` for recorded token totals by model and a count of turns without metering. Optionally pass `--rates RATES.json` with model IDs mapped to `inputPerMillionUSD` and `outputPerMillionUSD`. The estimate covers the token counts in retained artifacts. Use the provider's billing record for actual spend.

## Check project readiness

Run `bugsnitch doctor --project PROJECT_ID` on the assigned, paired computer. It checks the registered Git checkout, the configured validator and its launcher, the GitHub connection, and the active deployment monitors. Use `--environment staging` to check a specific environment. Each missing prerequisite includes a setup action. Add `--run-validator` to execute the configured validator and sandbox on a disposable export of the committed `HEAD`. The export contains tracked files and follows Git archive attributes. It omits Git metadata, submodule contents and local build dependencies.

## Capture before-and-after browser QA

Add a `browserQA` entry for the incident’s canonical GitHub issue number in the private `project-add` configuration. Select a single assertion and a trusted check installed outside the checkout. For example, add this alongside `files` and `validate`.

```json
"browserQA": {
  "7": {
    "assertion": "An order of $50 ships free.",
    "command": ["/absolute/path/to/checkout-browser-check"]
  }
}
```

Bugsnitch invokes the same check against separate Git exports of the attempt’s original and candidate commits. Each invocation gets `{ "checkout": "…", "revision": "…", "assertion": "…" }` on standard input and a private working directory and home. The check starts the application from the supplied checkout, drives the browser and records what it observed. Its standard output is one JSON object with the supplied `revision`, a `result` of `pass` or `fail`, a short `observed` string, and a `screenshot` containing base64 PNG data. Each image can be up to 80 KiB and 1600 × 1200 pixels. Crop screenshots to the relevant interaction. Exit zero after observing either outcome. Use a nonzero exit for setup or browser failures. Use absolute paths for dependencies outside the check’s minimal `PATH`.

```sh
umask 077
bugsnitch local-browser-qa --id ATTEMPT_ID > browser-qa.json
bugsnitch sync
```

In the linked incident, open **Share a browser QA report**, select the JSON file, and review both screenshots before sharing. Project retention applies to shared reports. The existing environment verification flow records fresh observations after deployment. [Checkout browser-check example](../examples/checkout/README.md#browser-qa-evidence)

## Verify an issue on an existing deployment

Use `local-verify` when the code is already deployed and the issue needs observations. The command reads the open GitHub issue and records its identity, requirements digest, reviewed checklist, environment, build revision and one result per criterion in the local journal. It works from outside a checkout. Private issues can use `BUGSNITCH_GITHUB_READ_TOKEN` or the signed-in GitHub CLI. The verification run uses no model turn and creates no branch, commit or PR.

Write the reviewed criteria as a JSON array of strings. In this example, `criteria.json` contains `["A second team member can reopen the saved note"]`. For a manual walkthrough, write the observations to a file.

```json
[
  {
    "criterion": "A second team member can reopen the saved note",
    "result": "pending",
    "evidence": "The staging build responded. The second test account still needs to sign in."
  }
]
```

```sh
bin/bugsnitch local-verify --repository OWNER/REPO --number ISSUE_NUMBER \
  --criteria criteria.json --environment staging --revision "$DEPLOYED_REVISION" \
  --observer "Walkthrough operator" --observations observations.json
bin/bugsnitch local-verification --id RECEIPT_ID
```

Use an immutable deployment name, image digest or commit actually serving the tested environment. Each passed or failed row needs a concrete observation and a tested revision. Each pending row needs a reason. If every row is pending and the build is unknown, omit `--revision`. A failed row makes the overall result failed. Otherwise any pending row keeps it pending. The CLI prints the receipt for all three outcomes. Scripts that gate a release must inspect its `result` field. An invalid submission or unavailable issue returns a command error.

For an automated check, replace `--observations` with `-- /absolute/path/to/check` followed by its arguments. Bugsnitch sends the canonical issue, environment and revision as JSON on standard input. The trusted check inspects the target, then writes one JSON object with the observed `environment`, `revision` and `observations` array. It exits zero when it produced a valid report, even if an assertion failed. An unexpected exit, a target mismatch or an incomplete checklist cannot produce a passing receipt. The check runs in a temporary working directory with a private home. Pass any dedicated test configuration by file path and exclude credentials from observations.

Receipts distinguish a check launched by Bugsnitch (`runner-check`), manual observations (`operator`), and output imported from a named external check (`--source check --observer NAME --observations -`). A receipt stays on the runner until the operator shares it. Issue closure is a separate action.

## Recovery and retention

The SQLite journal keeps attempt identity, base and candidate revisions, approved files, versioned issue selection, worktree association and local artifacts. Duplicate starts for an existing issue return the existing ID. Use `local-retry --id ATTEMPT_ID --issue /private/path/current-issue.json --reason "Concrete reason"` for a failed or cancelled attempt when the problem has been addressed. Each explicit retry gets a separate ID, base, branch, worktree and evidence. The three-attempt budget includes the initial attempt. Repeating a prior retry returns the latest ID and does not start another worker. Concurrent continuations use an optimistic version check and per-attempt OS lock. Each stage acquires the required admission through the paired service. The runner releases its model permit when the provider turn ends and reconciles an uncertain release with the paired service.

A pause or stop receipt remains pending while a stage is active. The runner polls its SQLite mailbox, cancels the active model child or validation process group, and records quiescence after the call returns. Synchronous Git operations have a bounded timeout. Pausing preserves the attempt for explicit local continuation. Stopping produces a cancelled attempt. An unreachable or abruptly killed runner cannot confirm termination. A received control may remain pending until reconciliation. The validator must be safe to retry after an interrupted validation. Subprocesses that deliberately detach require OS-level isolation and separate inspection.

Use `local-show` and `git worktree list --porcelain` on the original computer after a hard crash. Never use a stored PID alone as evidence of process identity. Use `local-recover --id ATTEMPT_ID` when an implementation commit succeeded before its journal update. The runner acquires the attempt lock, checks the exact parent, paths, content digests and modes against the pre-commit intent, and returns a verified candidate to a waiting validation stage. Replaying recovery leaves the commit and artifacts intact. Partial edits and uncertain runtime stages require operator inspection on the original machine. Back up the private runner folder and the original Git repository together while the CLI and sync process are stopped. Use `local-cleanup --id ATTEMPT_ID` for completed or cancelled attempts. Cleanup verifies the path, branch, shared Git directory and revision and refuses dirty or ignored files. It removes only the clean linked checkout and retains the branch and journal. [Git worktree documentation](https://git-scm.com/docs/git-worktree)

## Verification

For an implementation trial, report where the issue, implementation and review came from alongside the candidate's validator result. [Generate a trial report and compare the stock and timer runs](TRIALS.md)

After the [focused test setup](../README.md#verification-and-operations), `go test -v ./internal/runner ./internal/agent` runs a real temporary Git repository and SQLite journal with labeled test doubles for GitHub issue reads and model outputs. The regression check fails on the broken baseline, passes on the committed candidate, and independently supplied review output is recorded against that candidate. Tests exercise admission subject binding, owner feedback, duplicate starts, recreation after a worktree side effect, dirty-worktree preservation, pending stop acknowledgment, command replay, credential exclusion, provider failure classes, commit-before-ack recovery, retention of ignored files during cleanup, bounded explicit retries and migration from the single-attempt journal. This fixture is evidence of the runner workflow. [Live integration status](CODEX.md)

## Draft a plan from a local brief

From the local terminal, run `bin/bugsnitch plan-draft --brief /private/path/brief.txt > proposal.json`. The planner receives that brief in a fresh read-only account-backed session. Its proposal includes a milestone, assumptions and uncertainty, distinct target/forecast dates, verifiable acceptance criteria, priorities, estimates, dependencies and resource locks. The CLI validates the result with the same domain rules as the hosted service. Ticket numbers in this output are provisional references within the proposal. Owner approval and publication must map them to actual GitHub issues. This command creates no GitHub tickets. To choose an available model and reasoning setting, add `--model` and `--reasoning` from the local model catalog.

Planning, manager conversations, authorization proofs and worker turns share the runner profile's model-turn limit. Paired computers also reserve a slot from the hosted workspace and device limits. The planner can draft before a project exists. A manager turn requires assignment to its selected project. The service checks enrollment and capacity, recording the role, opaque turn ID, workspace and device, optional project and start/end state. When supported, the paired device separately syncs the model and provider-reported token counts for that admission. The runner starts each turn. Paired general turns recheck the original grant every ten seconds, interrupting the local runtime on workspace stop, project pause, revocation or lost contact. An unreachable server can delay the final release acknowledgment. [Hosted usage fields](INTEGRATIONS.md#device-token-usage-and-cost)

Use `bugsnitch turns` to inspect unfinished local planning, manager and proof permits. After reconnection use `bugsnitch turn-reconcile --id PERMIT_ID` to replay an end acknowledgment or fence an acquisition that never started a model. If the local journal records a turn as running and the original CLI process has exited, confirm the runtime on that computer has terminated before using `--confirm-runtime-ended`. An OS lock prevents reconciliation while the owning CLI is still active. Lost contact alone keeps capacity reserved. A lost release response can be replayed with the original permit ID without another inference. Reconciliation of a revoked or replaced enrollment requires operator attention on the service.

## Active worker authority and lost acknowledgments

An enrolled worker verifies its original device, local repository mapping, issue, base SHA and admission sequence before a turn or validator. The service grants up to 15 seconds and the awake runner renews halfway through the remaining interval. A revoked credential, expired grant, matching stop or pause, suspended project, changed approved plan, or failed renewal cancels the active stage. The runner checks authority again before accepting successful output and before editing or committing. An interrupted validator records its actual exit when available. The worktree, candidate and partial edits remain available for inspection.

On macOS and Linux the Rust supervisor starts the approved command in a new process group with a private temporary home. A pause, stop, failed lease renewal, elapsed timeout or loss of the parent's control pipe ends validation. The supervisor signals the process group, verifies that its remaining foreground members have exited and reaps the direct child before returning an exit receipt. If the supervisor disappears before confirming the outcome, the attempt retains ownership and pending controls. Inspect the worktree and local processes on the original machine. Configure trusted foreground validators. A detached process, a validator with access to the owner’s credentials, or an external service it has already contacted can outlive the group. The runner cannot reverse those effects. The owner-initiated combined-candidate check on a completed attempt uses its own local timeout and sits outside worker admission.

The local SQLite journal retains confirmed end observations if an acknowledgment is lost. On reconnect, sync replays only the recorded ending operations under their original sequence and owning device. A held OS lock or changed local attempt version prevents background replay. The server keeps the original reservation while an end remains uncertain. Revoking the device can make that final acknowledgment impossible. A crash with an unconfirmed start or no observed process exit requires inspection on the original computer. Work never relaunches solely because a heartbeat, grant or acknowledgment expired.

A synchronized attempt includes a bounded reason code for missing sign-in, unavailable model, exhausted allowance, provider rate limit or service failure, admission or device denial, lost authority, local capacity, a pending control or ordinary task failure. Provider messages and credentials stay outside these records. A disconnected dashboard shows the last reported state and contact time. A newer local recovery reason becomes visible after a successful sync.

## Talk to the project manager locally

Write your question to a private text file, then run `bugsnitch manager --repository owner/repo --question /private/path/question.txt`. For idempotent retries, supply the same `--request-id` with 32 lowercase hexadecimal characters. The local SQLite conversation contains the actual owner message, final model reply, runtime thread and turn IDs, timestamps and completion state. Read it with `bugsnitch manager-history --repository owner/repo`. Only the current project's recent local conversation and bounded local attempt metadata enter model context. The role has read-only output and cannot change priority, create issues, approve decisions or merge.

The owner's local command starts each turn. Dashboard chat messages retain their hosted authorization status. No polling loop forwards a hosted prompt for local execution, and these local conversations remain on their original computer. An interrupted conversation may retain its last recorded start with no reply. Reusing that request ID returns its recorded disposition. A new question requires a new local action.

## Check a combined candidate

After a completed review, run `bin/bugsnitch local-integrate-check --id ATTEMPT_ID --target refs/heads/main`. A full `refs/remotes/origin/...` reference also works. Update remote-tracking references through your ordinary trusted Git workflow before selecting one. The runner creates a separate detached worktree at the exact selected target SHA, locally merges the reviewed candidate there, executes the registered validator and records the target, candidate and combined SHAs, exit code and issue revision. A stale ref or modified checkout invalidates the result. Read all receipts with `bin/bugsnitch local-integrations --id ATTEMPT_ID`.

The check retains the combined worktree for inspection. To explicitly remove a finished clean checkout, run `bin/bugsnitch local-cleanup --id ATTEMPT_ID --integration CHECK_ID`. Rust verifies its ownership marker, detached HEAD and clean index, keeps the combined commit reachable under `refs/bugsnitch/integration/CHECK_ID`, and records the cleanup in the receipt. Dirty, conflicted, unconfirmed or older unmarked checkouts require inspection. The original branches keep their revisions. The receipt applies to those exact revisions. It grants no merge authority. A service performing an actual merge still needs current policy, required checks, approvals and an enforceable base-freshness mechanism.

`TestIndependentlyPassingChangesFailInCombination` uses real temporary Git branches whose individual validators pass. Combining them violates a shared invariant. The runner records a failed combined validation while all original branches retain their tested revisions.

## Worker lease verification

The race-enabled runner tests interrupt a test model on revocation, observe a real validator process exit on renewal failure, retain its dirty worktree, and reject a renewal returned after expiry. Device tests simulate a lost end response and verify replay sends the original ending sequence without another start. The disposable PostgreSQL tests exercised competing general/worker capacity, the paired worker workflow and device-scoped renewal with stale sequences, matching stop controls, workspace pause and revocation.

## Plan delivery forecasts

The Plans view retains the owner's target and initial planning estimate. A separate forecast recalculates from evidence for the current approved version each time the service reads the plan. A ticket contributes its original estimated hours once the owner records an integrated revision and an acceptance summary through the plan evidence API. An open PR, a completed worker turn or a merged revision without that acceptance record contributes zero. Tracked GitHub issues must also retain their current authorized plan binding.

The projection uses calendar days in UTC, including the approval day and the current day. Divide completed estimate-hours by elapsed calendar days to obtain the observed pace, then divide remaining estimate-hours by that pace and round up to whole days. For example, integrating six of twelve estimate-hours over six calendar days gives six more calendar days at the same pace. Additional days without accepted work lower the measured pace. These are original scope weights, and forecast days include ordinary waits and past parallel work.

A projection requires accepted completions on at least two different UTC dates. An unapproved or superseded plan, stale GitHub evidence, or a paused project with unfinished work shows an explanation. Full acceptance shows the last recorded completion date. The target difference compares UTC dates. Positive values indicate a finish after the target. Later staffing, changed scope, new dependencies and future interruptions can change the outcome.
