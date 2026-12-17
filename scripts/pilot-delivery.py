#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Deliver a reviewed H05 repair to a disposable HTTP service. Loopback only."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import runpy
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
history = runpy.run_path(str(HERE / "historical-pilot.py"))
stage = runpy.run_path(str(HERE / "factory-stage.py"))
sha, encode, require = stage["sha"], stage["encode"], stage["require"]
WEEK = 7 * 24 * 3600
INTERVAL = 900
# The fixture supplies a real, falsy callable. The candidate does not get the expected outputs.
HANDLER = """import sys,json,os
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from more_itertools import all_unique
class Lower:
    def __len__(self):
        return 0
    def __call__(self,value):
        if value=='!':
            raise ValueError('read beyond the first match')
        return [value.lower()]
samples=json.load(sys.stdin)
def check(text,mode):
    try:
        return all_unique(text,{'key':Lower(),'plain':None,'ordinary':str.lower}[mode])
    except Exception:
        return None
print(json.dumps([check(*sample) for sample in samples]))
"""
SAMPLES = [["Aa!", "key"], ["Aa", "plain"], ["Aaa", "ordinary"], ["aB", "key"], ["", "plain"]]
EXPECTED = [False, True, False, True, True]


def observe(origin, target):
    stage["loopback"](origin)

    def read(path):
        return json.loads(stage["fetch"](origin + path))

    require(read("/identity") == target, "wrong activation before request")
    values = read("/behavior")
    require(read("/identity") == target, "changed activation while measuring")
    require(
        isinstance(values, list)
        and len(values) == len(EXPECTED)
        and all(type(value) is bool for value in values),
        "unobserved behavior",
    )
    require(values[1:] == EXPECTED[1:], "unaffected controls failed")
    return dict(
        subject=target,
        observed=int(time.time()),
        inputSha256=sha(encode(SAMPLES)),
        values=values,
        passed=values == EXPECTED,
    )


def build(home, package):
    require(
        set(package) == {"more_itertools/__init__.py", "more_itertools/more.py", "more_itertools/recipes.py"},
        "unexpected package layout",
    )
    files = dict(package, **{"oracle.py": HANDLER.encode()})
    digest = sha(encode({k: sha(v) for k, v in files.items()}))
    root = home / digest
    root.mkdir(mode=0o700)
    for name, raw in files.items():
        p = root / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(raw)
    return root, files


def verify_files(root, files):
    require(
        {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()} == set(files)
        and all(not (root / k).is_symlink() and (root / k).read_bytes() == raw for k, raw in files.items()),
        "serving artifact changed",
    )


@contextmanager
def serving(artifact, broken_cache=False):
    root, files = artifact
    subject = {"build": root.name, "activation": secrets.token_hex(16)}

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/identity":
                result = subject
            elif self.path == "/behavior":
                # The sandbox sets process limits before exec. Run it in a
                # single-threaded helper, never fork with preexec_fn in this server.
                result = json.loads(
                    subprocess.check_output(
                        [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "_evaluate", str(root)],
                        env={"PATH": os.defpath},
                        timeout=14,
                    )
                )
                if broken_cache and isinstance(result, list) and result:
                    # An explicit serving-layer fault. Same candidate bytes, wrong cached answer.
                    result[0] = True
            else:
                self.send_error(404)
                return
            payload = encode(result)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    class Local(HTTPServer):
        def get_request(self):
            sock, addr = super().get_request()
            sock.settimeout(3)
            return sock, addr

    with Local(("127.0.0.1", 0), Service) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port), subject
        finally:
            server.shutdown()
            thread.join(5)


def probe(artifact, origin, subject):
    root, files = artifact
    verify_files(root, files)
    raw = subprocess.check_output(
        [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "_observe"],
        input=encode([origin, subject]),
        env={"PATH": os.defpath},
        timeout=20,
    )
    verify_files(root, files)
    event = json.loads(raw)
    require(event["subject"] == subject and type(event["passed"]) is bool, "invalid observation")
    return event


def authorize(args):
    grade = history["pinned"](args.report, args.report_sha256)
    review = history["pinned"](args.review, args.review_sha256)
    case = next(c for c in history["cases"]() if c["id"] == "H05")
    require(grade["manifest"] == sha(history["SPEC"].read_bytes()), "case set changed")
    rows = [r for r in grade["rows"] if r["id"] == "H05"]
    patch = args.patch.read_bytes()
    require(
        len(rows) == 1
        and rows[0]["status"] == "passed"
        and review["schema"] == 1
        and review["verdict"] == "accept"
        and review["specificCounterexample"].strip()
        and review["subjectSha256"] == rows[0]["fragmentSha256"] == sha(patch),
        "not the reviewed revision",
    )
    base, tests, _, _ = history["files"](args.sources, case)
    code = history["integrate"](base[case["source"]], case["definitions"], patch)
    require(rows[0]["moduleSha256"] == sha(code), "module digest changed")
    red, green = [history["run_tests"](case, base, tests, m) for m in (base[case["source"]], code)]
    require(history["observed_green"](red, green) and green == rows[0]["observed"], "recheck failed")
    return base, {**base, case["source"]: code}, sha(patch)


def watch(folder, artifact, origin, subject, prior, start):
    path = folder / "synthetic.jsonl"
    previous = start
    deadline = start + WEEK
    origin_time = time.monotonic()
    last_elapsed = 0
    with path.open("x") as stream:
        while True:
            now = int(time.time())
            elapsed = int(time.monotonic() - origin_time)
            gap = not (0 <= now - previous <= INTERVAL + 60 and 0 <= elapsed - last_elapsed <= INTERVAL + 60)
            try:
                data = probe(artifact, origin, subject)
                status = "healthy" if data["passed"] else "recurrence"
            except (ValueError, OSError, subprocess.SubprocessError):
                data = None
                status = "unknown"
            item = dict(
                previous=prior,
                at=now,
                elapsed=elapsed,
                gap=gap,
                status=status,
                probe=data,
                userExposures=None,
                synthetic=True,
            )
            raw = encode(item)
            prior = sha(raw)
            stream.write(raw.decode() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            print(json.dumps(dict(last=prior, status=status, at=now)), flush=True)
            if status != "healthy" or gap:
                return 2
            if now >= deadline and elapsed >= WEEK:
                return 0
            last_elapsed = elapsed
            previous = now
            time.sleep(min(INTERVAL, max(deadline - now, WEEK - elapsed)))


def watch_status(folder, pin, expected_head, now):
    receipt = history["pinned"](folder / "delivery.json", pin)
    require(receipt["startedWatch"] is True and receipt["synthetic"] is True, "watch was not started")
    restored = receipt["events"][-1]
    require(restored["action"] == "restore-clean-activation" and restored["passed"] is True, "no recovery")
    start = previous = restored["observed"]
    elapsed = count = 0
    state = "in-progress"
    with (folder / "synthetic.jsonl").open("rb") as stream:
        for raw in stream:
            require(state == "in-progress" and raw.endswith(b"\n"), "invalid sample sequence")
            item = json.loads(raw)
            require(raw == encode(item) + b"\n" and item["previous"] == pin, "broken sample chain")
            require(item["synthetic"] is True and item["userExposures"] is None, "wrong sample scope")
            at, delta = item["at"], item["elapsed"]
            require(type(at) is int and type(delta) is int, "invalid clock")
            gap = not (0 <= at - previous <= INTERVAL + 60 and 0 <= delta - elapsed <= INTERVAL + 60)
            require(item["gap"] is gap, "inconsistent gap flag")
            probe_data = item["probe"]
            if probe_data is None:
                require(item["status"] == "unknown", "missing probe")
                state = "incomplete"
            else:
                values = probe_data["values"]
                require(
                    probe_data["subject"] == restored["subject"]
                    and probe_data["inputSha256"] == sha(encode(SAMPLES))
                    and type(values) is list
                    and all(type(v) is bool for v in values)
                    and values[1:] == EXPECTED[1:]
                    and at <= probe_data["observed"] <= at + 20,
                    "invalid measurement",
                )
                passed = values == EXPECTED
                require(
                    probe_data["passed"] is passed
                    and item["status"] == ("healthy" if passed else "recurrence"),
                    "inconsistent sample",
                )
                if not passed:
                    state = "recurrence"
                elif gap:
                    state = "incomplete"
                elif at >= start + WEEK and delta >= WEEK:
                    state = "complete-synthetic"
            previous, elapsed = at, delta
            count += 1
            pin = sha(encode(item))
    if expected_head:
        require(expected_head == pin, "unexpected sample head")
    if state == "in-progress" and (not count or not 0 <= now - previous <= INTERVAL + 60):
        state = "incomplete"
    return dict(state=state, samples=count, started=start, last=previous, head=pin, userExposures=None)


def deliver(args):
    base, candidate, subject = authorize(args)
    args.output.mkdir(mode=0o700, parents=True)
    events = []
    with tempfile.TemporaryDirectory(prefix="pilot-deploy-") as tmp:
        home = Path(tmp).resolve()
        old, new = build(home, base), build(home, candidate)
        for action, version, fault, expected in [
            ("reproduce", old, False, False),
            ("canary", new, False, True),
            ("promote", new, False, True),
            ("injected-cache-regression", new, True, False),
            ("restore-clean-activation", new, False, True),
        ]:
            with serving(version, fault) as (url, identity):
                event = probe(version, url, identity)
                require(event["passed"] is expected, "unexpected or unsafe transition")
                events.append(dict(action=action, **event))
                if action == "restore-clean-activation":
                    record = dict(
                        schema=1,
                        scope="disposable H05 loopback service",
                        patchSha256=subject,
                        gradeSha256=args.report_sha256,
                        reviewSha256=args.review_sha256,
                        events=events,
                        origin=url,
                        synthetic=True,
                        userExposures=None,
                        startedWatch=args.watch,
                    )
                    history["write"](args.output / "delivery.json", record)
                    pin = sha((args.output / "delivery.json").read_bytes())
                    print(json.dumps(dict(receiptSha256=pin, origin=url, activation=identity)), flush=True)
                    if args.watch:
                        return watch(args.output, version, url, identity, pin, event["observed"])
    return 0


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "_evaluate":
        print(json.dumps(history["EVAL"]["run_oracle"](Path(sys.argv[2]), SAMPLES)))
        return 0
    if sys.argv[1:] == ["_observe"]:
        print(json.dumps(observe(*json.load(sys.stdin))))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:2] == ["status"]:
        parser.add_argument("--output", type=Path, required=True)
        parser.add_argument("--receipt-sha256", required=True)
        parser.add_argument("--head")
        args = parser.parse_args(sys.argv[2:])
        data = watch_status(args.output, args.receipt_sha256, args.head, int(time.time()))
        print(json.dumps(data))
        return 0 if data["state"] == "complete-synthetic" else 2
    for name in ("report", "review"):
        parser.add_argument("--" + name, type=Path, required=True)
        parser.add_argument("--" + name + "-sha256", required=True)
    for name in ("patch", "sources", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--watch", action="store_true", help="sample the restored loopback activation for seven days"
    )
    args = parser.parse_args()

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    return deliver(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Stopped local service.")
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit("Delivery held: " + str(error))
