#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Sample the public production portal or inspect a week of downloaded receipts offline."""

import argparse
import hashlib
from html.parser import HTMLParser
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ORIGIN = "https://bugsnitch.com"
BROWSER = Path(__file__).resolve().parents[1] / "web/tests/portal-probe.mjs"
GUIDES = ["/github-issue-automation/", "/deployment-verification/"]
INTERVAL = 1800
WEEK = 7 * 86400
LIMIT = 300
FIELDS = {"schema", "origin", "startedAt", "finishedAt", "probeSha256", "clientSha256", "state", "check"}
CHECKS = {"readiness", "state-denial", "client", "browser", "identity", "clock", "complete"}


class ContractFailure(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def probe_hash():
    return digest(Path(__file__).read_bytes() + b"\0" + BROWSER.read_bytes())


def fetch(path, expected=200):
    req = Request(ORIGIN + path, headers={"Cache-Control": "no-cache"})
    try:
        response = build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=8)
    except HTTPError as error:
        response = error
    with response:
        if response.code != expected:
            raise ContractFailure
        if expected == 401:
            return None  # Never read workspace state, even for a denial.
        raw = response.read(2**20 + 1)
        if not 0 < len(raw) <= 2**20:
            raise ValueError("invalid response size")
        return raw


class Modules(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type") == "module":
            self.entries.append(attrs.get("src"))


def client():
    # The served client fingerprint is not a Cloud Run revision or API build identifier.
    hashes = {}
    for page in ("/", "/app/"):
        parser = Modules()
        parser.feed(fetch(page).decode("utf-8"))
        parser.close()
        if len(parser.entries) != 1 or not re.fullmatch(
            r"/assets/[A-Za-z0-9_-]{1,150}\.js", parser.entries[0] or ""
        ):
            raise ValueError("missing client identity")
        path = parser.entries[0]
        raw = fetch(path)
        if raw.lstrip().startswith(b"<"):
            raise ValueError("missing JavaScript")
        hashes[page] = [path, digest(raw)]
    return digest(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())


def browser():
    # Resolve version-manager shims before replacing HOME for the browser.
    runtime = subprocess.check_output(
        ["node", "-p", "process.execPath"],
        env={key: os.environ[key] for key in ("HOME", "PATH") if key in os.environ},
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=10,
    ).strip()
    if not Path(runtime).is_absolute() or not Path(runtime).is_file():
        raise ValueError("missing Node runtime")
    with tempfile.TemporaryDirectory() as home:
        result = subprocess.run(
            [runtime, str(BROWSER), ORIGIN],
            env={"HOME": home, "TMPDIR": home, "PATH": os.environ["PATH"]},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=140,
        )
        if result.returncode or json.loads(result.stdout) != {
            "probePassed": True,
            "origin": ORIGIN,
            "widths": [1440, 360],
            "guides": GUIDES,
        }:
            raise ContractFailure


def observe():
    started = int(time.time())
    clock = time.monotonic()
    entry = dict(
        schema=1,
        origin=ORIGIN,
        startedAt=started,
        probeSha256=probe_hash(),
        clientSha256=None,
        state="unknown",
        check="readiness",
    )
    try:
        ready = json.loads(fetch("/readyz"), object_pairs_hook=unique)
        if (
            not isinstance(ready, dict)
            or ready.get("status") != "ready"
            or type(ready.get("protocol")) is not int
            or ready["protocol"] != 1
        ):
            raise ContractFailure
        entry["check"] = "state-denial"
        fetch("/api/v1/state", 401)
        entry["check"] = "client"
        entry["clientSha256"] = client()
        entry["check"] = "browser"
        browser()
        entry["check"] = "identity"
        if client() == entry["clientSha256"]:
            entry.update(state="passed", check="complete")
    except ContractFailure:
        entry["state"] = "failed"
    except (OSError, HTTPException, ValueError, RecursionError, subprocess.SubprocessError):
        pass  # No response bodies, URLs from the page, browser logs or exception text in evidence.
    entry["finishedAt"] = int(time.time())
    elapsed = time.monotonic() - clock
    span = entry["finishedAt"] - started
    if not 0 <= span <= LIMIT or abs(span - elapsed) > 2:
        entry.update(state="unknown", check="clock")
    return entry


def is_hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("duplicate fields")
    return dict(items)


def parse(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
        raise ValueError("invalid receipt file")
    entry = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if (
        not isinstance(entry, dict)
        or set(entry) != FIELDS
        or type(entry["schema"]) is not int
        or entry["schema"] != 1
        or entry["origin"] != ORIGIN
        or not is_hash(entry["probeSha256"])
        or (entry["clientSha256"] is not None and not is_hash(entry["clientSha256"]))
        or any(type(entry[k]) is not int for k in ("startedAt", "finishedAt"))
        or not 0 <= entry["finishedAt"] - entry["startedAt"] <= LIMIT
        or entry["state"] not in ("unknown", "failed", "passed")
        or entry["check"] not in CHECKS
        or (entry["state"] == "passed") != (entry["check"] == "complete")
    ):
        raise ValueError("invalid receipt")
    return entry


def assess(folder, start, expected, now):
    if not folder.is_dir() or not is_hash(expected) or start <= 0 or start % INTERVAL or start > now:
        raise ValueError("use a receipt folder, pinned client SHA-256 and past UTC half-hour boundary")
    end = start + WEEK
    deadline = min(end, now)
    passed, failed, unknown = [], [], []
    invalid = 0
    contract = probe_hash()
    for path in folder.rglob("receipt.json"):
        try:
            entry = parse(path)
        except (OSError, ValueError, TypeError, RecursionError):
            invalid += 1
            continue
        stamp = entry["startedAt"]
        if not start <= stamp < end:
            continue
        if entry["finishedAt"] > now:
            unknown.append(stamp)
            continue
        if entry["state"] == "failed":
            failed.append(stamp)
        elif (
            entry["state"] != "passed" or entry["probeSha256"] != contract or entry["clientSha256"] != expected
        ):
            unknown.append(stamp)
        else:
            passed.append(stamp)
    stamps = [start, *sorted(set(passed)), deadline]
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    slots = {(t - start) // INTERVAL for t in passed}
    missing = sum(i not in slots for i in range((deadline - start) // INTERVAL))
    state = "complete-synthetic" if now >= end else "in-progress"
    if unknown or invalid or missing or max(gaps) > 45 * 60:
        state = "incomplete"
    if failed:
        state = "failed"
    return dict(
        state=state,
        start=start,
        end=end,
        asOf=now,
        clientSha256=expected,
        probeSha256=contract,
        coveredSlots=len(slots),
        totalSlots=WEEK // INTERVAL,
        missingElapsedSlots=missing,
        longestGapSeconds=max(gaps),
        failures=len(failed),
        firstFailureAt=min(failed, default=None),
        uncertain=len(unknown),
        firstUncertainAt=min(unknown, default=None),
        invalidFiles=invalid,
        userExposures=None,
        serverRevision=None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("probe")
    sample.add_argument("--output", type=Path, required=True)
    report = commands.add_parser("assess")
    report.add_argument("--receipts", type=Path, required=True)
    report.add_argument("--start", type=int, required=True, help="UTC half-hour boundary in Unix seconds")
    report.add_argument("--client-sha256", required=True)
    args = parser.parse_args()
    if args.command == "probe":
        data = observe()
        with args.output.open("x", encoding="utf-8") as stream:
            print(json.dumps(data, sort_keys=True), file=stream)
    else:
        data = assess(args.receipts, args.start, args.client_sha256, int(time.time()))
    print(json.dumps(data, sort_keys=True))
    return 0 if data["state"] in ("passed", "complete-synthetic") else 2


if __name__ == "__main__":
    sys.exit(main())
