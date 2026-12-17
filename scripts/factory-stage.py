#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Serve two private release instances and retain a signed, anonymous journey receipt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "web/tests/portal-probe.mjs"
SMOKE = ROOT / "scripts/smoke-pilot.py"
BINARIES = ("bugsnitch-server", "bugsnitch-server-migrate", "bugsnitch-domain", "bugsnitch-provider")
GUIDES = ["/github-issue-automation/", "/deployment-verification/"]
PAGES = ["/", *GUIDES, "/app/"]
IDENTITY = "stage-identity.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def clean(home):
    # Both Chrome and PostgreSQL need a HOME. Never inherit cloud/provider
    # tokens, proxies, owner credentials or database settings.
    return dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=str(home), LC_ALL="C", NO_PROXY="*")


def run(args, env, timeout=30, data=None):
    return subprocess.run(
        args, env=env, input=data, stdout=subprocess.PIPE, timeout=timeout, check=True
    ).stdout


def bundle(root):
    """Hash the four cooperating services and the exact web tree."""
    files = [root / "bin" / name for name in BINARIES]
    for file in files:
        require(file.is_file() and os.access(file, os.X_OK) and not file.is_symlink(), "Missing executable " + file.name)
    web = root / "web/dist"
    require(web.is_dir() and not web.is_symlink(), "Build the web bundle first")
    for path in sorted(web.rglob("*")):
        require(not path.is_symlink() and (path.is_file() or path.is_dir()), "Unexpected web asset type")
        if path.is_file():
            files.append(path)
    for page in PAGES:
        require((web / page.lstrip("/") / "index.html").is_file(), "Missing page " + page)
    require(not (web / IDENTITY).exists(), "Release contains a reserved staging identity")
    return {file.relative_to(root).as_posix(): sha(file.read_bytes()) for file in files}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url):
    with build_opener(ProxyHandler({}), NoRedirect()).open(url, timeout=4) as reply:
        require(reply.status == 200, "Unexpected staging HTTP status")
        data = reply.read(2_000_001)
        require(len(data) <= 2_000_000, "Oversized staging response")
        return data


def loopback(origin):
    require(re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", origin)
            and int(origin.rsplit(":", 1)[1]) <= 65535, "Only loopback is allowed")


def check_identity(target, files):
    origin = target["origin"]
    loopback(origin)
    require(json.loads(fetch(origin + "/" + IDENTITY)) == target, "Serving identity changed")
    ready = json.loads(fetch(origin + "/readyz"))
    require(ready.get("status") == "ready" and ready.get("protocol") == 1, "Instance is not ready")
    for page in PAGES:
        require(sha(fetch(origin + page)) == files["web/dist" + page + "index.html"], "Unexpected served page " + page)


def check_subject(targets, files):
    require(len(targets) == 2 and len({t["origin"] for t in targets}) == 2, "Expected distinct instances")
    require(len({t["activation"] for t in targets}) == 2, "Expected distinct activations")
    build = sha(encode(files))
    for target in targets:
        require(target["build"] == build, "Unexpected release digest")
        require(re.fullmatch(r"[0-9a-f]{32}", target["activation"]), "Invalid activation identifier")
        loopback(target["origin"])


def observe(targets, files, home):
    check_subject(targets, files)
    for target in targets:
        check_identity(target, files)
    for target in targets:
        origin = target["origin"]
        result = json.loads(run(["node", PROBE, origin], clean(home), timeout=120))
        require(result == {"probePassed": True, "origin": origin, "widths": [1440, 360], "guides": GUIDES},
                "Incomplete anonymous journey")
    for target in targets:
        check_identity(target, files)


def sign(folder, receipt, home):
    env = clean(home)
    private = home / "observer.key"
    run(["openssl", "genrsa", "-out", private, "2048"], env)
    public = run(["openssl", "rsa", "-in", private, "-pubout"], env)
    raw = encode(receipt) + b"\n"
    signature = run(["openssl", "dgst", "-sha256", "-sign", private], env, data=raw)
    private.unlink()
    for name, content in (("observer.pem", public), ("receipt.sig", signature), ("receipt.json", raw)):
        with (folder / name).open("xb") as file:
            file.write(content)
    return {"observerSha256": sha(public), "receiptSha256": sha(raw)}


def verify(folder, pin):
    public = (folder / "observer.pem").read_bytes()
    require(sha(public) == pin, "Unexpected observer key")
    raw = (folder / "receipt.json").read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        # Check exactly the pinned key bytes, even if the input folder changes.
        key = Path(tmp) / "public.pem"
        key.write_bytes(public)
        run(["openssl", "dgst", "-sha256", "-verify", key, "-signature", folder / "receipt.sig"],
            clean(tmp), data=raw)
    receipt = json.loads(raw)
    require(
        receipt["version"] == 1 and receipt["scope"] == "local anonymous release journeys"
        and receipt["identityStable"] is True and receipt["supervisorReportedOwnerIsolation"] is True
        and receipt["readiness"] == 200 and receipt["anonymousState"] == 401
        and receipt["widths"] == [1440, 360] and receipt["guides"] == GUIDES
        and receipt["started"] <= receipt["finished"],
        "Incomplete staging receipt",
    )
    check_subject(receipt["targets"], receipt["files"])
    return sha(raw)


def observer():
    # This child receives an expected manifest over stdin. It has no access
    # credentials in its environment. Generate its one-use key after Chrome exits.
    request = json.load(sys.stdin)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="bs-observer-") as tmp:
        home = Path(tmp)
        files, targets = request["files"], request["targets"]
        started = int(time.time())
        release = Path(request["release"])
        require(bundle(release) == files, "Unexpected release at observer startup")
        probe_hash = sha(PROBE.read_bytes())
        observe(targets, files, home)
        require(bundle(release) == files and sha(PROBE.read_bytes()) == probe_hash, "Release or probe changed")
        receipt = dict(
            version=1, scope="local anonymous release journeys", started=started, finished=int(time.time()),
            targets=targets, files=files, widths=[1440, 360], guides=GUIDES, identityStable=True,
            probeSha256=probe_hash, supervisorReportedOwnerIsolation=request["ownerIsolation"],
            smokeSha256=sha(SMOKE.read_bytes()), readiness=200, anonymousState=401,
        )
        print(json.dumps(sign(Path(request["output"]), receipt, home)))


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def process(argv, env):
    child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def ready(child, check):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError("Staging process exited during startup")
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(0.15)
    raise TimeoutError("Staging readiness deadline expired")


def start_instance(stack, root, home, files, pg, owner):
    home.mkdir(mode=0o700)
    env = clean(home)
    data = home / "data"
    run([pg / "initdb", "-D", data, "-U", "runner", "--no-locale", "--encoding=UTF8", "-A", "trust"], env)
    dbport = str(port())
    postgres = stack.enter_context(process([
        pg / "postgres", "-D", data, "-h", "", "-k", home, "-p", dbport, "-c", "unix_socket_permissions=0700",
    ], env))
    ready(postgres, lambda: subprocess.run(
        [pg / "pg_isready", "-h", home, "-p", dbport, "-U", "runner", "-d", "postgres"],
        stdout=subprocess.DEVNULL, env=env, timeout=5,
    ).returncode == 0)
    address = "127.0.0.1:" + str(port())
    target = {"origin": "http://" + address, "activation": secrets.token_hex(16), "build": sha(encode(files))}
    web = home / "web"
    shutil.copytree(root / "web/dist", web)
    (web / IDENTITY).write_bytes(encode(target))
    server = stack.enter_context(process([root / "bin/bugsnitch-server"], dict(
        env, BUGSNITCH_LISTEN=address, BUGSNITCH_ORIGIN=target["origin"], BUGSNITCH_WEB_DIR=str(web),
        BUGSNITCH_OWNER_TOKEN=owner, DATABASE_URL=f"postgresql:///postgres?host={home}&port={dbport}&user=runner&sslmode=disable",
    )))
    ready(server, lambda: fetch(target["origin"] + "/readyz"))
    check_identity(target, files)
    return target, [server, postgres]


def serve(build, output, once):
    files = bundle(build)
    require(not output.is_relative_to(build / "web/dist"), "Keep staging data outside the public web bundle")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="bs-stage-") as tmp, ExitStack() as stack:
        home = Path(tmp)
        pg = Path(run(["pg_config", "--bindir"], clean(home)).decode().strip())
        # Snapshot the release so another build cannot replace a running helper.
        root = home / "release"
        for name in files:
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(build / name, destination)
        require(bundle(root) == files, "Build changed during staging")
        owners = [secrets.token_hex(32) for _ in range(2)]
        targets, services = [], []
        for i, owner in enumerate(owners):
            target, children = start_instance(stack, root, home / str(i), files, pg, owner)
            targets.append(target)
            services.extend(children)
        run([sys.executable, "-I", "-B", SMOKE, *(t["origin"] for t in targets)], dict(
            clean(home), BUGSNITCH_OWNER_TOKEN=owners[0], BUGSNITCH_SECOND_OWNER_TOKEN=owners[1],
        ), timeout=60)
        staging_proof = home / "proof"
        staging_proof.mkdir()
        request = encode(dict(files=files, targets=targets, output=str(staging_proof), release=str(root), ownerIsolation=True))
        proof = json.loads(run([sys.executable, "-I", "-B", Path(__file__).resolve(), "_observe"],
                               clean(staging_proof), timeout=300, data=request))
        require(all(p.poll() is None for p in services), "Staging process stopped during observation")
        require(verify(staging_proof, proof["observerSha256"]) == proof["receiptSha256"], "Changed receipt")
        for name in ("observer.pem", "receipt.sig", "receipt.json"):
            with (output / name).open("xb") as file:
                file.write((staging_proof / name).read_bytes())
        print(json.dumps(dict(proof, output=str(output), targets=targets, ownerIsolation=True)), flush=True)
        if once:
            return
        # Only interactive staging needs operator access. Discard it at exit.
        tokens = home / "owners.json"
        tokens.write_bytes(encode(dict(zip((t["origin"] for t in targets), owners))))
        print("Temporary owner credentials in", tokens, "until shutdown. Press Ctrl+C to stop.", flush=True)
        while True:
            time.sleep(5)
            require(all(p.poll() is None for p in services), "A staging process exited")
            for target in targets:
                check_identity(target, files)


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["_observe"]:
        observer()
        return
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    stage = commands.add_parser("serve", help="Run foreground staging, stop with Ctrl+C")
    stage.add_argument("--build-root", type=Path, default=ROOT)
    stage.add_argument("--output", type=Path, required=True, help="New private evidence folder")
    stage.add_argument("--once", action="store_true", help="Stop as soon as verification finishes")
    replay = commands.add_parser("verify", help="Verify a saved receipt offline")
    replay.add_argument("--output", type=Path, required=True)
    replay.add_argument("--observer-sha256", required=True)
    args = cli.parse_args()
    if args.command == "verify":
        print("Verified receipt SHA-256", verify(args.output, args.observer_sha256))
        return

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        serve(args.build_root.resolve(), args.output.resolve(), args.once)
    except KeyboardInterrupt:
        print("Stopped staging.", flush=True)
        if args.once:
            raise SystemExit(130)


if __name__ == "__main__":
    main()
