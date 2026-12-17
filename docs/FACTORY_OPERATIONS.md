# Operating the Bugsnitch software factory

Start with an isolated rehearsal. Proceed to shadow decisions on a disposable service, then evaluate a reversible production change with its owner. Keep publication, queue, handover and traffic permissions separate. The new evaluator cannot grant production access.

## Choose the evidence you need

For a direct production release, first [measure the public portal](PRODUCTION_HEALTH.md) and retain the active revision and digest. The scheduled observer runs outside the service. It cannot authorize a release or infer customer exposure. Use a new observation window after each activation. A separate staging service is optional.

1. [Start two isolated portals](STAGING.md) and retain the signed browser receipt.
2. [Replay historical failures](HISTORICAL_PILOT.md) and prepare fresh tickets without the upstream fixes.
3. [Run a bounded incident](INCIDENT_DRIVER.md) or [a pinned batch](INCIDENT_BATCH.md) through the native CLI. Keep the evaluator and its tests outside the worker's checkout.
4. Follow [progressive delivery](#progressive-portal-delivery) to verify the serving revision or a restored baseline.
5. [Measure a preregistered comparison](FACTORY_STUDY.md) with exposure, time, intervention and cost evidence.
6. [Retire failures and recheck them](FACTORY_STUDY.md#5-retire-failures-and-verify-repairs) on fresh activations.

## Rehearse a recovery

Use the toolchain versions in the repository, Python 3.9 or later, OpenSSL, Git, Chrome, PostgreSQL 17 with its server tools, and the platform sandbox. Linux requires Bubblewrap at `/usr/bin/bwrap` and a host that permits its user namespaces. Run as an ordinary user. Chrome can be selected by absolute path through `BUGSNITCH_TEST_CHROME`.

```sh
make factory-tests
make factory-acceptance
```

The first command tests evaluation and rollout behavior. The second builds the release helpers, installs locked browser dependencies, runs the product exercises and replays their evidence. It creates a private temporary PostgreSQL cluster by default. A supplied `BUGSNITCH_TEST_DATABASE_URL` must identify a disposable database. Use a new `FACTORY_OUTPUT` directory per run or keep the default under `.local/factory-runs/`. An unavailable or skipped required exercise fails the rehearsal.

| Exercise | Implementation exercised | Evidence retained |
| --- | --- | --- |
| Isolated repair | Native validation, local journal, one authorized retry, two separate reviewer threads, local sign-off preparation | Original and corrected fixture values, validator digest, two matching failures, passing checks and criterion-level counterexamples |
| Checkout | Chromium, signed fixture events, PostgreSQL, actual runner and draft worker, Git remote, real process termination before the creation response | Exact candidate, reviewed stages, one recovered draft, identical build on two distinct deployments, both behavior measurements, recurrence hold |
| Ordered delivery | Two projects, signed provider fixtures, release plan, queue, Work and GitHub Projects | Named test outcomes including disputed evidence, inactive deployments, a changed target and an invalidation during queue inspection |
| Fault controls | Isolated adapter processes, Git-backed provider, independent observation and scoring | Per-run events, receipts, expected holds, detected failures and unknown observations |
| Traffic recovery | Simulated Cloud Run and independent gate with generated observer keys | Tests exercise lost responses, stale samples, revocation, narrow traffic updates and rollback. Actual traffic changes require the separate procedure below. |

Repair and checkout are distinct fixtures. They use scripted models. The checkout oracle checks every integer subtotal from 0 through 100,000 cents and seven invalid cases. The browser measures the serving identity and asset hashes on both sides of the check. A real model comparison requires the [private pilot](FACTORY_EVAL.md#run-a-private-pilot).

Open `index.html` in the evidence directory to inspect the decisions. Save the manifest hash printed by the run in a separately controlled record. CI puts it in the run summary and retains the report and JSON evidence for 14 days. Download and extract the evidence into a directory outside the trusted checkout. Use the source revision that ran the experiment. To regenerate the report after successful verification, append `--report "$EVIDENCE_DIR/replayed.html"` with a new filename.

```sh
python3 -B scripts/factory-rehearsal.py replay "$EVIDENCE_DIR" --sha256 "$TRUSTED_MANIFEST_SHA256"
```

Replay recomputes the expected result digest, checks review and deployment bindings, and regenerates the deterministic provider cases in scratch space. It never executes a candidate from the evidence directory. The retained fixture records establish consistency with the original trusted run. They cannot recreate a model's reasoning or establish independent production performance.

## Authorize repair

See [runner configuration](RUNNER.md) for `validationRepair`, the pinned adapter format and the local correction grant. Protect the adapter, scope, policy, reviewer and held-out cases from changes by the implementation worker. Only an explicit grant with available turns can repair a repeated public behavioral failure. Two independent review turns must cover each registered check. An uncertain or refuted criterion requires intervention.

Before sign-off the device reads the retained evidence again under its lock. Changed evidence or a newer failed combined validation invalidates preparation. Older undigested combined checks require a fresh run. Preserve the local journal. A digest identifies retained evidence and does not independently attest the honesty of the device. Revoking an approval already sent to a provider remains a separate operation.

For ordered releases, migration 050 preserves historical handovers. The current active deployment and every required monitor determine what may advance. Inspect release status and monitor history when a stage returns to waiting. Cancelling the release removes its ordering constraint, so only do this when replacing an obsolete plan. See [ordered releases](INTEGRATIONS.md#ordered-releases-and-workspace-budget).

## Progressive portal delivery

After both Linux CI and the macOS package jobs pass on main, CI calls the publication workflow at the same revision. To repeat it manually, dispatch **CI** on main. The workflow runs the portal against temporary PostgreSQL, checks readiness and denial of anonymous workspace access, and runs anonymous desktop and mobile journeys before publishing a candidate to GHCR. A fresh runner signs the image digest using [GitHub build attestations](https://github.com/actions/attest/releases/tag/v4.2.2). Publication alone grants no authority to promote a revision. For a direct public journey check use `node web/tests/portal-probe.mjs https://bugsnitch.com`. This checks the active deployment only.

[The controller](../deploy/portal_rollout.py) applies at most one traffic adjustment per invocation. It is specific to the existing Bugsnitch portal in us-central1. It uses the [Cloud Run service resource](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.services) and [traffic-only update mask](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.services/patch). Keep its runtime separate from the candidate service.

### Preflight

1. Inspect the reviewed merge, CI results and signed image. Copy the image from GHCR to Artifact Registry without changing its digest. A rebuild or a manifest conversion breaks this binding. Protect the main branch and require independent review of changes to CI, the release workflow and Dockerfile.
2. Back up the database and rehearse restoration. Check forward and backward compatibility with the previous image, including migrations. Set `rollbackCompatible` true only after the prior version has passed that check. The controller never reverses database migrations.
3. Stage at zero traffic. Record the Cloud Run service UID and both revision UIDs from the v2 API. Pin both revisions by name with distinct traffic tags, including the 100% control. Provision a trusted origin for each probe that enforces the real host policy. Preserve the portal's access checks. Mark the plan's initial generation after Cloud Run converges. Any unrelated change requires a fresh review.
4. Use an independent Bugsnitch control service on a dedicated HTTPS domain. Set `BUGSNITCH_CONTROL_ORIGIN` in the protected release environment to that exact origin. The control service must never route to the application under test. Configure a deployment monitor on the merged revision with distinct deployer and verifier identities. Use the image digest without the `sha256:` prefix as its build ID.
5. Keep the observer's private signing key exclusively in the measurement job. Provision a reviewed RSA public key in PEM format to the controller. Keep the journal key, gate credential and short-lived Cloud Run credential exclusively in the release job. Run the script from trusted infrastructure code. The project worker must have access to none of these secrets, the journal or the command environment.

### Release plan

The following values illustrate the schema. Replace every example identity, choose thresholds from measured traffic and provide a short expiry in epoch seconds. A basis point is 0.01 percentage points. The observer key hash covers the exact public PEM bytes including newlines.

```json
{
  "version": 1,
  "service": "projects/bugsnitch/locations/us-central1/services/bugsnitch",
  "serviceUid": "aaaa1111-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  "revisionUid": "bbbb2222-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
  "baselineUid": "cccc3333-cccc-cccc-cccc-cccccccccccc",
  "revisionTag": "staged",
  "baselineTag": "control",
  "controlOrigin": "https://control.example.org",
  "observerKeySha256": "1111111111111111111111111111111111111111111111111111111111111111",
  "candidate": "2222222222222222222222222222222222222222",
  "monitor": "33333333333333333333333333333333",
  "deployment": 52,
  "status": 53,
  "revision": "bugsnitch-candidate",
  "baseline": "bugsnitch-control",
  "image": "us-central1-docker.pkg.dev/bugsnitch/bugsnitch-web/portal@sha256:4444444444444444444444444444444444444444444444444444444444444444",
  "priorImage": "us-central1-docker.pkg.dev/bugsnitch/bugsnitch-web/portal@sha256:5555555555555555555555555555555555555555555555555555555555555555",
  "startGeneration": 10,
  "canary": 5,
  "minSamples": 100,
  "windowSeconds": 300,
  "maxErrorBps": 50,
  "maxIncreaseBps": 20,
  "expiresAt": 1700000000,
  "rollbackCompatible": false
}
```

For a release pinned to a single manifest, use version 1. If either image is a signed OCI index, set `version` to 2 and add an `indexes` object. Include only the indexed entries, named `image` or `priorImage`. Each value is a JSON string containing the exact UTF-8 index bytes. Preserve whitespace and newlines. For example, use `crane manifest "$IMAGE" > index.json` and `jq --rawfile raw index.json '.version = 2 | .indexes.image = $raw' original-plan.json > plan.json`.

The attestation and deployment gate still use the signed index digest. The controller hashes the embedded bytes against that digest, requires a single Linux amd64 manifest and matches the serving revision to that manifest in the original repository. A different child, an ambiguous platform or identical resolved images prevent activation.

Compute the identifier with `python3 deploy/portal_rollout.py plan.json --plan-id`. Have the owner inspect the plan and store the approved identifier outside the checkout. Never derive authorization automatically from the plan supplied to a release job.

### Independent measurement

A trusted probe job can exercise a tagged revision on the production service. Set `BUGSNITCH_PROBE_ORIGIN` in protected configuration to the exact HTTPS origin from the verified Cloud Run traffic record. The argument must match that origin. For pinned Bugsnitch service tags the browser uses `https://bugsnitch.com` while its anonymous GET requests go to the selected revision. This keeps the application's origin checks intact. A tagged URL opened as a top-level site may correctly receive 403 for its assets. Always repeat the journey directly on the public domain after activation. Use an otherwise empty environment and no signing keys in the browser job.

```sh
env -i HOME="$HOME" PATH="$PATH" BUGSNITCH_PROBE_ORIGIN="$BUGSNITCH_PROBE_ORIGIN" \
  node web/tests/portal-probe.mjs "$PREVIEW_ORIGIN"
```

A trusted observer collects both cohorts over the same interval and verifies the exact service generation, revision tags, image digests, behavior and instrumentation before and after. At zero traffic use isolated synthetic journeys. During a canary use measured exposure, with separate probes for any revision receiving zero traffic. A drop in reporting is missing coverage. Integration with the team's telemetry source is required. Never sign samples supplied by the worker.

```json
{
  "plan": "<canonical plan digest>",
  "generation": 10,
  "percent": 0,
  "startedAt": 1699999400,
  "endedAt": 1699999700,
  "coverage": true,
  "identityStable": true,
  "candidate": {"samples": 240, "failures": 0, "probePassed": true},
  "control": {"samples": 245, "failures": 0, "probePassed": true}
}
```

The signing job reads `BUGSNITCH_OBSERVER_PRIVATE_KEY_FILE`. Samples must end within the previous 120 seconds. Keep the signing environment isolated from any candidate JS.

```sh
python3 deploy/portal_rollout.py plan.json --observer-public-key observer.pem \
  --sign-samples samples.json > observation.json
```

### Shadow, activation and recovery

Install the [GitHub CLI with attestation verification](https://cli.github.com/manual/gh_attestation_verify) on the protected release host with read access to GitHub attestations and the GHCR image. Supply `GH_TOKEN` and Docker registry authentication there. Before proposing or applying a canary or promotion, the controller verifies the immutable GHCR digest against the planned commit, main ref, hosted runner and `lucasmkrx/bugsnitch/.github/workflows/publish-portal.yml` signer. It checks deployment permission again after verification. An unavailable attestation blocks expansion. Recovery to a separately approved baseline can still proceed under the rollback conditions.

The protected job needs `BUGSNITCH_CONTROL_ORIGIN`, `BUGSNITCH_GATE_TOKEN`, `CLOUD_RUN_ACCESS_TOKEN` and `BUGSNITCH_JOURNAL_KEY` (32 random bytes as 64 lowercase hex characters). Use one persistent, private journal directory per plan with POSIX file locking. Serialize jobs for the same service. Run the following command without write permission first.

```sh
python3 deploy/portal_rollout.py plan.json --observer-public-key observer.pem \
  --journal "$RELEASE_DIR" --observation observation.json
```

Only a protected release job may append `--apply "$APPROVED_PLAN_SHA256"` to that command. Require fresh authorization at each execution. Withdrawing that permission stops future writes. The code rechecks the exact deployment gate and sends only a traffic patch with the observed service etag. Start with a reversible, low-risk workload. Keep identity, billing, data, permission, migration and CI changes under human review.

| Decision | Operator response |
| --- | --- |
| `canary` or `promote` | In shadow mode this is a proposal. With approval it submits one patch. Wait for convergence, collect a new signed window and run again. |
| `hold` | Inspect the reason. Restore missing coverage or resolve stale authority. No traffic write occurs. |
| `rollback` | A compatible, preauthorized baseline and independent adverse evidence are required. Confirm the restored revision using a fresh signed window. An unrelated project-wide hold alone cannot authorize rollback. |
| `verified` or `recovered` | Save the final receipt digest and continue monitoring for recurrence. Recovery applies to the baseline. The candidate still needs investigation. |

Exit 0 indicates a verified terminal observation or successful utility command. Exit 2 from a valid transition indicates follow-up is required. Errors also stop progression. A timeout after writing an intent leaves the outcome ambiguous. Re-read Cloud Run, retain the journal, and bring fresh evidence for the exact next generation. Never delete an intent to force another submission. If the previous generation remains or another revision intervened, reconcile manually and prepare a newly reviewed plan.

Replay the latest intent's final decision offline using the retained journal, journal key, public key and separately stored receipt digest. A later rollback supersedes the earlier verification. Archive a snapshot of the journal at each terminal observation for historical replay. Replay checks the recorded verification policy and the authenticated decision. It does not query current GitHub signatures or cloud state.

```sh
python3 deploy/portal_rollout.py plan.json --observer-public-key observer.pem \
  --journal "$RELEASE_DIR" --replay "$TERMINAL_RECEIPT_SHA256"
```

## Production evidence

Follow the [paired pilot protocol](FACTORY_EVAL.md#run-a-private-pilot). Keep scripted drills and live measurements in separate reports. The seven-day analysis emits a private regression backlog keyed by scenario digest and run IDs. Reproduce each recurrence, retire disclosed examples into the regression suite, and keep replacement holdouts separate. Missing telemetry is an observation defect to repair. A known regression or a false verification suspends expansion of the affected grant.

A local pass qualifies this build for a staging trial. Live provider permissions, control-plane isolation, independent measurement, production compatibility, restore time and seven-day incident outcomes require evidence from the target environment.
