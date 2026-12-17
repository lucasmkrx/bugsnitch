#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Trusted adapter for a public example. Candidate code runs only inside the OS sandbox."""

import ast
import json
from pathlib import Path
import re
import runpy
import sys

C = runpy.run_path(str(Path(__file__).with_name("pilot-corpus.py")))
H = C["H"]
require, sha = H["require"], H["sha"]
MISMATCH, SCOPE = 40, 41
MAX_BUNDLE = 8 << 20


def prepare(case, base):
    # Explicit allowlist. Never serialize the evaluator case or reference tree.
    return dict(
        schema=1, project=case["project"], source=case["source"], definitions=case["definitions"],
        interfaceChanges=case.get("interfaceChanges", []), publicProbe=case["publicProbe"],
        modules={path: data.decode("utf-8") for path, data in base.items()},
    )


def load(path, expected):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_BUNDLE, "bad bundle")
    raw = path.read_bytes()
    require(sha(raw) == expected, "public verification bundle changed")
    data = json.loads(raw)
    require(set(data) == {"schema", "project", "source", "definitions", "interfaceChanges",
                          "publicProbe", "modules"} and data["schema"] == 1, "unexpected bundle")
    project = data["project"]
    require(project in C["PROJECTS"], "unknown package")
    pattern = (r"src/attrs?/[a-zA-Z_0-9]+\.py" if project == "attrs"
               else r"(?:src/semver/[a-zA-Z_0-9]+\.py|semver\.py)")
    modules = data.pop("modules")
    require(isinstance(modules, dict) and 0 < len(modules) <= 32 and data["source"] in modules,
            "invalid modules")
    require(all(re.fullmatch(pattern, k) and isinstance(v, str) and len(v.encode()) <= 2**20
                for k, v in modules.items()), "invalid module")
    require(0 < len(data["publicProbe"].encode()) <= 1600 and data["publicProbe"].strip(), "bad test")
    ast.parse(data["publicProbe"])
    return data, {k: v.encode() for k, v in modules.items()}


def validate(path, expected):
    case, base = load(path, expected)
    edit = Path("repair.py")
    require(not edit.is_symlink() and edit.is_file() and 0 < edit.stat().st_size <= 65536, "bad candidate")
    old = base[case["source"]]
    patch = edit.read_bytes()
    try:
        source = C["integrate_case"](case, old, patch)
    except (ValueError, SyntaxError, UnicodeError):
        return SCOPE
    public = dict(case, probe=case["publicProbe"])
    # An infrastructure failure, malformed output or timeout raises and cannot
    # become an actionable mismatch. Repeat a failure on pristine inputs.
    failure = C["check"](public, base, source, supervised=True)
    if failure is None:
        return 0
    require(failure and failure == C["check"](public, base, source, supervised=True),
            "public check was unstable")
    return MISMATCH


if __name__ == "__main__":
    require(len(sys.argv) == 3, "expected bundle and digest")
    sys.exit(validate(Path(sys.argv[1]), sys.argv[2]))
