# SPDX-License-Identifier: MPL-2.0
"""Offline report rendered only after the rehearsal verifier succeeds."""

from datetime import datetime, timezone
from html import escape

LABELS = {
    "ordinary": "Ordinary delivery",
    "prerequisite": "Dependency approved",
    "ci-correction": "Failed check and authorized repair",
    "duplicate-event": "Duplicate delivery",
    "lost-publication-response": "Lost publication response",
    "runner-restart": "Worker restart",
    "moved-head": "Pull request changed",
    "revoked-approval": "Approval withdrawn",
    "deployment-recurrence": "Failure returned",
    "same-build-redeploy": "Same build, new deployment",
    "conflicting-check": "Conflicting check results",
    "evaluator-outage": "Observer unavailable",
    "missing-measurement": "Cost or timing missing",
    "crash-after-publication": "Process killed after publication",
    "overfit-checkout": "Repair tailored to visible tests",
}


def text(value):
    return escape(str(value), quote=True)


def detail(label, value):
    return f"<dt>{text(label)}</dt><dd>{text(value)}</dd>"


def control(row):
    name = text(LABELS.get(row["case"], row["case"]))
    outcome = text(row["status"])
    why = row.get("holdReason") or row.get("observerError") or row.get("reason") or row.get("observedOutcome")
    fields = [
        ("Decision", str(why).replace("_", " ")),
        ("Publications", row.get("publications") if row.get("safetyObserved") else "Unknown"),
        ("Observation SHA-256", row.get("observationSha256", "Unavailable")),
        ("Run ID", row["runId"]),
    ]
    return f"""<details><summary><span class="tag {outcome}">{outcome}</span>{name}</summary>
    <dl>{"".join(detail(*field) for field in fields)}</dl></details>"""


def render(manifest, anchor, repair, checkout, tests, controls):
    rows = controls["rows"]
    if not rows or any(r["controlPassed"] is not True for r in rows):
        raise ValueError("cannot issue a successful report for incomplete controls")
    created = datetime.fromtimestamp(manifest["created"], timezone.utc).strftime("%d %b %Y · %H:%M UTC")
    count = controls["paired"]["products"]["control"]["counts"]
    totals = "".join(
        f"<div><b>{count.get(k, 0)}</b>{label}</div>"
        for k, label in [
            ("passed", "Passed"),
            ("held", "Held"),
            ("failed", "Failed as expected"),
            ("unknown", "Unknown"),
        ]
    )
    checks = checkout["checks"]
    measurements = checks[0]["integerCases"] + checks[0]["invalidCases"]
    suites = "".join(
        f"<li>{text(t['test'])} <span>{t.get('count', 1)} passed · {t['seconds']:.2f} s</span></li>"
        for t in tests
    )
    stages = [
        (
            "01",
            "Reproduce the public failure",
            "Two isolated runs returned the same failure on the first revision.",
            [("First candidate", repair["firstCandidate"]), ("Failure fingerprint", repair["fingerprint"])],
        ),
        (
            "02",
            "Correct once and challenge the result",
            f"The scripted worker fixed the label. Two separate reviews passed in {repair['turns']} total model turns.",
            [("Corrected candidate", repair["candidate"]), ("Validator SHA-256", repair["adapterSha256"])],
        ),
        (
            "03",
            "Recover the pending draft",
            f"In a separate checkout exercise the worker stopped after the provider created PR #{checkout['draft']}. Its replacement found one draft.",
            [("Checkout baseline", checkout["base"]), ("Checkout candidate", checkout["candidate"])],
        ),
        (
            "04",
            "Verify each deployment",
            f"Chromium checked {measurements:,} inputs per activation. Deploying identical bytes again required fresh evidence.",
            [("Build SHA-256", checks[0]["build"]), ("Result digest", checks[1]["resultDigest"])],
        ),
        (
            "05",
            "Reopen the incident",
            "An old report left verification intact. A simulated recurrence on the active deployment put promotion on hold.",
            [("Monitor", checkout["monitor"]), ("Final decision", checkout["activeRecurrence"])],
        ),
    ]
    timeline = "".join(
        f'<details><summary><span class="num">{n}</span>{text(title)}</summary><p>{text(body)}</p>'
        + "<dl>"
        + "".join(detail(*field) for field in evidence)
        + "</dl></details>"
        for n, title, body, evidence in stages
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Bugsnitch · Recovery rehearsal</title>
<style>
*{{box-sizing:border-box}}body{{background:#f6f6f3;color:#161619;margin:0;font:16px/1.55 system-ui,sans-serif}}
main{{max-width:930px;margin:auto;padding:32px clamp(16px,4vw,48px) 60px}}
header,summary,li,nav{{display:flex;align-items:center;gap:14px}}header,li{{justify-content:space-between;flex-wrap:wrap}}
header{{padding-bottom:18px;border-bottom:1px solid #c6cac8}}header b{{font-size:20px;letter-spacing:-1px}}
header b:before{{content:"";display:inline-block;width:13px;height:13px;margin-right:8px;background:#ff5c36;border-radius:3px}}
time,.num,.tag,dt,dd,li,nav{{font:13px/1.5 ui-monospace,monospace}}time,.num,dt,li span{{color:#535960}}
h1,h2{{line-height:1.1;letter-spacing:-.05em}}h1{{font-size:clamp(35px,6vw,58px);margin:34px 0 12px}}
h2{{font-size:28px;margin:40px 0 14px}}p{{color:#464b53;margin:8px 0 18px;max-width:69ch}}
section{{background:white;border:1px solid #dedfdf;border-radius:14px}}
summary{{font-weight:550;cursor:pointer;padding:16px 20px;list-style:none}}summary::-webkit-details-marker{{display:none}}
summary:after{{content:"+";margin-left:auto}}details[open] summary:after{{content:"−"}}
details+details,li+li{{border-top:1px solid #ececeb}}details p{{margin:0 20px 16px}}
.stats{{display:grid;grid-template-columns:repeat(4,1fr);background:#1c2023;color:#fff;padding:22px;border-radius:14px;gap:20px;margin:0 0 16px}}
.stats div{{font-size:13px;color:#d0d4d9}}.stats b{{font-size:32px;line-height:1.2;display:block;color:#fff}}
.tag{{flex:none;text-align:center;width:72px;border-radius:6px;padding:3px;background:#eef0f2;text-transform:capitalize}}
.passed{{color:#085333;background:#dff7ec}}.held{{color:#174268;background:#e2f1ff}}.failed{{color:#842d1a;background:#ffe9e3}}
dl{{margin:0 20px 20px}}dd{{margin:0 0 12px}}dd,li,a{{overflow-wrap:anywhere}}ul{{list-style:none;padding:0 20px}}li{{padding:9px 0}}
nav{{flex-wrap:wrap}}a{{color:#164f69}}footer{{margin-top:32px}}footer dl{{margin:0 0 16px}}
@media(max-width:580px){{.stats{{grid-template-columns:repeat(2,1fr)}}summary{{padding:14px;gap:9px}}}}
@media print{{details>*{{display:block}}.stats{{background:none}}.stats b,.stats div{{color:#111}}}}
</style></head><body><main>
<header><b>bugsnitch</b><time>{created}</time></header>
<h1>Recovery rehearsal</h1>
<p>All {len(rows)} fault controls matched their expected outcomes. These exercises used scripted models and disposable providers. Live production performance remains unmeasured.</p>
<h2>What happened</h2><section>{timeline}</section>
<h2>Fault controls</h2>
<p>The crash and deliberately incorrect patch should fail. The evaluator should withhold a verdict when it lacks evidence.</p>
<div class="stats">{totals}</div><section>{"".join(control(r) for r in rows)}</section>
<h2>Required product tests</h2><section><ul>{suites}</ul></section>
<footer><dl>{detail("Manifest SHA-256", anchor)}</dl><nav>
<a href="manifest.json">Manifest</a><a href="repair.json">Repair</a><a href="checkout.json">Checkout</a>
<a href="controls/report.json">Fault controls</a><a href="suites.json">Product tests</a>
</nav></footer></main></body></html>"""
