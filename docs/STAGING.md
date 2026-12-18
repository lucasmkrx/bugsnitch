# Local portal staging

Use this drill to test a built release on two real portal instances before a hosted staging trial. It runs on macOS and Linux as a regular user. Both listeners bind to random ports on `127.0.0.1`. Each instance starts with an empty PostgreSQL cluster on a private Unix socket and a random owner token. All projects and credentials expire when staging stops.

## Run a short drill

Use Python 3.9 or later, PostgreSQL server tools available through `pg_config`, OpenSSL, Node, Chrome and the locked dependencies in `web/node_modules`. On a fresh checkout, `make build` builds the binaries and frontend and installs the web dependencies. To test an existing release, pass its checkout to `--build-root`. This must contain matching `bin/bugsnitch-server`, `bin/bugsnitch-server-migrate`, `bin/bugsnitch-domain`, `bin/bugsnitch-provider` and `web/dist`. The current checkout supplies the probes.

Run from the repository root and choose a new output directory for each run.

```sh
python3 -B scripts/test_factory_stage.py
release="$PWD"
out=".local/stage-$(date -u +%Y%m%dT%H%M%SZ)"
python3 -B scripts/factory-stage.py serve --build-root "$release" --output "$out" --once
```

The supervisor checks the copied release against the original file hashes. Each instance serves a separate activation identifier at `/stage-identity.json`. The supervisor runs `scripts/smoke-pilot.py` against the two new instances. It creates one fixture project on each, verifies that each instance rejects the other owner's credentials and session, and checks that their project lists remain separate.

A separate observer process receives no owner, database, GitHub or cloud credentials in its environment. It checks the local release files, readiness, activation identities and served page hashes before and after both browser journeys. Chrome exercises the GitHub issue automation and deployment verification guides, their links and images, horizontal fit, anonymous state denial and the signed-out workspace at widths of 1440 and 360 pixels. A failed check stops staging. The observer reports owner isolation as a result supplied by the supervisor.

## Keep the instances running

Omit `--once` to stay in the foreground. After the checks pass, the supervisor prints both URLs and the path to a temporary, owner-only JSON file mapping URLs to owner tokens. Keep that file private. Use separate browser profiles or independent private contexts when signing in to both portals. Cookies on the same host can overlap across ports.

The supervisor rechecks liveness, readiness and serving identity every five seconds. Stop with Ctrl+C or send SIGTERM to the supervisor. Normal shutdown stops both listeners and both database servers and discards the temporary release, databases and token file. A forced kill or machine failure can interrupt cleanup. This environment is disposable and has no public DNS, TLS, remote provider accounts or production traffic.

## Verify the receipt

Retain the printed `observerSha256` outside the evidence directory when the run finishes. This fingerprint anchors a one-use RSA public key. The observer creates its signing key after Chrome exits and destroys the private key after signing. The output folder retains `observer.pem`, `receipt.sig` and `receipt.json`. Use the fingerprint saved at run time to verify the original bytes offline.

```sh
python3 -B scripts/factory-stage.py verify --output "$out" --observer-sha256 "$saved_fingerprint"
```

The receipt records the initial observation window. It cannot establish ongoing health. Separate processes on one machine share the host's trust boundary. Use [the progressive delivery runbook](FACTORY_OPERATIONS.md#progressive-portal-delivery) for an independent observer on protected infrastructure, hosted release provenance, canary evidence and rollback approval.
