# Production portal health

[Production health](../.github/workflows/production-health.yml) runs on the project's main branch at minutes 13 and 43 of every UTC hour. It also supports a manual run on main. It needs only read access to repository contents. It uses no cloud credentials, owner tokens, database access or deployment permissions. It never adjusts traffic.

## What a sample measures

The monitor sends anonymous GET requests to `https://bugsnitch.com` only. It checks that `/readyz` reports ready with protocol 1 and that `/api/v1/state` returns 401. It fingerprints the paths and bytes of the homepage and workspace JavaScript entry modules before and after [the browser probe](../web/tests/portal-probe.mjs). A fresh browser profile exercises the GitHub issue automation and deployment verification guides, mobile navigation and the signed-out workspace at 360 and 1440 pixels. The browser receives a temporary home and the executable search path.

The receipt stores the origin, Unix timestamps, check outcome, check name, a digest of both probe scripts and the client fingerprint when available. It excludes response bodies, screenshots, browser logs and workspace records. The workflow uploads `receipt.json` under `production-health-<run ID>-<attempt>` for 14 days, including failed observations. If startup or the runner fails before a receipt exists, the missing observation counts as a coverage gap.

A failed contract or browser check fails the job. A timeout, unstable fingerprint, unreadable identity, clock anomaly or measurement lasting over five minutes also fails the job. Investigate the reported check against the production rollout history. Review the original failed run even if a repeat succeeds.

## Run a sample

Use a checkout with Chrome, Node from `.nvmrc`, the locked web dependencies and Python 3.9 or later. Use a fresh output path on each run. The offline tests make no network requests.

```sh
python3 -B scripts/test_production_health.py
npm --prefix web ci --ignore-scripts --no-audit --no-fund
run=$(mktemp -d)
node_bin=$(dirname "$(node -p process.execPath)")
env -i PATH="$node_bin:$PATH" python3 -I -B scripts/production-health.py probe --output "$run/receipt.json"
```

## Assess seven days offline

Record the expected `clientSha256` from an independently checked production release. Choose a start at a UTC hour or half hour in Unix seconds before collecting the week. Use a new window when the client or probe changes. Preserve earlier results.

Download every **Production health** artifact in the window from trusted main runs, including reruns and failures. Extract each in its own subdirectory under `$RECEIPTS` before retention expires. Keep the original run IDs and artifact digests. Reconcile missing artifacts against workflow history. The evaluator reads local files named `receipt.json` recursively. It cannot authenticate the files or detect the omission of a failure if another successful sample covers the same slot. Use the checked-out probe version that ran during the window.

```sh
python3 -I -B scripts/production-health.py assess \
  --receipts "$RECEIPTS" --start "$START_EPOCH" --client-sha256 "$CLIENT_SHA256"
```

The window includes its start and excludes its end. Each sample belongs to the half hour in which it started. Only `complete-synthetic` returns zero after the week ends. This requires all 336 slots covered by successful matching samples, a longest gap of at most 45 minutes, and no failed, uncertain or malformed evidence. Extra samples cannot fill other slots. The report includes the first failed and uncertain sample times. The other possible states are `failed`, `incomplete` and `in-progress`. A scheduling delay can leave a gap even when the site is healthy.

This measures sampled public journeys. Server revision, real user exposure, authenticated work, billing and recurrence of a specific incident remain unmeasured. Keep these receipts separate from [the live recovery study](FACTORY_STUDY.md) and [traffic decisions](FACTORY_OPERATIONS.md#progressive-portal-delivery).
