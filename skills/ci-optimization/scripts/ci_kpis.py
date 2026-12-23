#!/usr/bin/env python3
"""CI KPIs for one GitHub Actions repository, read through the `gh` CLI.

Usage:
    python3 ci_kpis.py --repo OWNER/NAME --workflow ci.yml [--workflow e2e.yml] [--hours 24]

Prints push-to-verdict per workflow (the SLOWEST required one is a PR's verdict time), queue
time per runner label set, an infra vs suite split of failed jobs, and the self-hosted runner
census. Every number carries n. Pagination is explicit and `total_count` is checked, so a
truncated window fails loudly instead of returning a plausible subset.

The infra classifier is a heuristic. Add your own patterns with --infra-step and --infra-log,
and give it a --infra-control run so that a zero means something.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import subprocess
import sys
from datetime import datetime, timedelta, timezone

#: A failing STEP whose name contains one of these words is counted as infra-caused.
INFRA_STEP_KEYWORDS = [
    "preflight", "apt", "packages", "checkout", "provision", "install", "setup", "set up",
]
#: Infra causes that surface INSIDE a suite step only show in the log. Regexes, matched against
#: the lower-cased log: escape brackets and parentheses.
INFRA_LOG_SIGNATURES = [
    "address already in use",
    "could not get lock /var/lib/dpkg",
    "no space left on device",
    "runner has received a shutdown",
    "the operation was canceled",
    "failed to finalizeartifact",
    r"\(403\) forbidden",
    "disk i/o error",
]


def gh_api(path: str, paginate: bool = False) -> list | dict:
    cmd = ["gh", "api"] + (["--paginate", "--slurp"] if paginate else []) + [path]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if out.returncode != 0:
        sys.exit(f"[ERROR] gh api {path}: {out.stderr.strip()}")
    return json.loads(out.stdout)


def ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def med(xs: list[float]) -> str:
    return f"{int(statistics.median(xs))}s" if xs else "UNKNOWN"


def p90(xs: list[float]) -> str:
    if not xs:
        return "UNKNOWN"
    xs = sorted(xs)
    return f"{int(xs[math.ceil(len(xs) * 9 / 10) - 1])}s"  # nearest rank


def classify_failure(repo: str, job: dict) -> str:
    """Why this failed job is infra-caused, or "" when it is the suite's own failure."""
    steps = [s["name"] for s in job["steps"] if s["conclusion"] == "failure"]
    for s in steps:
        for k in INFRA_STEP_KEYWORDS:
            if re.search(rf"\b{re.escape(k)}\b", s.lower()):
                return f"step={s!r} matched {k!r}"
    out = subprocess.run(
        ["gh", "api", "--allow-escape-sequences", f"repos/{repo}/actions/jobs/{job['id']}/logs"],
        capture_output=True, text=True, errors="replace", check=False,
    )
    if out.returncode != 0:
        return f"UNKNOWN (log fetch failed: {out.stderr.strip()[:80]})"
    # The runner echoes each step's script (ANSI 36;1m lines) before running it, so an error
    # message inside an `echo` is not an error.
    low = "\n".join(
        line for line in out.stdout.lower().splitlines()
        if "\x1b[36;1m" not in line and "##[group]" not in line
    )
    for sig in INFRA_LOG_SIGNATURES:
        for m in re.finditer(sig, low):
            line = low[low.rfind("\n", 0, m.start()) + 1 :].split("\n", 1)[0]
            if "skipped [" in line:  # a test-runner skip reason is not an infra failure
                continue
            return f"log matched {sig!r} in step {steps[:1]}: {line.strip()[29:160]!r}"
    return ""


def runs_in_window(repo: str, workflow: str, since: str) -> list[dict]:
    # `>` is URL-encoded (%3E) and the path is passed as one argument, with no shell; --paginate
    # walks every page, --slurp returns one list of page objects.
    pages = gh_api(
        f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=100&created=%3E{since}",
        paginate=True,
    )
    runs = [r for page in pages for r in page["workflow_runs"]]
    total = pages[0]["total_count"] if pages else 0
    if len(runs) != total:
        sys.exit(f"[ERROR] {workflow}: fetched {len(runs)} runs but total_count={total}; pagination broke")
    return runs


def jobs_of(repo: str, run_id: int | str) -> list[dict]:
    pages = gh_api(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100", paginate=True)
    return [j for page in pages for j in page["jobs"]]


def queue_seconds(job: dict) -> float:
    return (ts(job["started_at"]) - ts(job["created_at"])).total_seconds()


def runner_census(repo: str) -> None:
    """Self-hosted runners. Listing them needs admin access, so a refusal is UNKNOWN."""
    out = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", f"repos/{repo}/actions/runners?per_page=100"],
        capture_output=True, text=True, check=False,
    )
    if out.returncode != 0:
        print(f"runners UNKNOWN ({out.stderr.strip()[:120]})")
        return
    runners = [r for page in json.loads(out.stdout) for r in page["runners"]]
    online = sum(r["status"] == "online" for r in runners)
    busy = sum(bool(r["busy"]) for r in runners)
    print(f"self-hosted runners total={len(runners)} online={online} busy={busy}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", required=True, help="OWNER/NAME")
    ap.add_argument("--workflow", action="append", required=True, help="workflow file name (repeatable)")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--infra-step", action="append", default=[], help="extra step-name word meaning infra")
    ap.add_argument("--infra-log", action="append", default=[], help="extra lower-case log regex meaning infra")
    ap.add_argument("--infra-control", help="run id known to have failed on infra; the classifier must flag it")
    args = ap.parse_args(argv)
    INFRA_STEP_KEYWORDS.extend(k.lower() for k in args.infra_step)
    INFRA_LOG_SIGNATURES.extend(args.infra_log)
    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"window: last {args.hours}h since {since} (UTC)  repo: {args.repo}")

    all_jobs: list[dict] = []
    for wf in args.workflow:
        runs = runs_in_window(args.repo, wf, since)
        done = [r for r in runs if r["status"] == "completed"]
        for event in ("pull_request", "push"):
            green = [r for r in done if r["event"] == event and r["conclusion"] == "success"]
            d = [(ts(r["updated_at"]) - ts(r["run_started_at"])).total_seconds() for r in green]
            fails = sum(1 for r in done if r["event"] == event and r["conclusion"] == "failure")
            print(f"{wf:8} {event:13} push-to-verdict median={med(d)} p90={p90(d)} n={len(d)} green, failures={fails}")
        for r in done:
            for j in jobs_of(args.repo, r["id"]):
                j["_run"] = r["id"]
                all_jobs.append(j)
    print("verdict time for a PR = the slowest required workflow above, not any single one")

    # Completed success/failure jobs only: skipped jobs carry same-second or inverted stamps.
    measured = [
        j for j in all_jobs
        if j["conclusion"] in ("success", "failure") and j.get("started_at") and j.get("completed_at")
    ]
    by_labels: dict[str, list[dict]] = {}
    for j in measured:
        by_labels.setdefault(",".join(j.get("labels") or []) or "none", []).append(j)
    for labels, js in sorted(by_labels.items()):
        q = [queue_seconds(j) for j in js]
        print(f"queue [{labels}] median={med(q)} p90={p90(q)} n={len(q)}")

    failed = [j for j in measured if j["conclusion"] == "failure"]
    infra, suite, unknown = [], [], []
    for j in failed:
        why = classify_failure(args.repo, j)
        bucket = unknown if why.startswith("UNKNOWN") else infra if why else suite
        bucket.append((j["_run"], j["name"], why))
    print(
        f"failures: infra={len(infra)} suite={len(suite)} unknown={len(unknown)} "
        f"of {len(measured)} completed jobs"
    )
    for run_id, name, why in unknown:
        print(f"   unknown: run={run_id} job={name[:40]} {why}")
    for run_id, name, why in infra:
        print(f"   infra: run={run_id} job={name[:40]} {why}")
    if args.infra_control:
        ctrl = jobs_of(args.repo, args.infra_control)
        hits = [classify_failure(args.repo, j) for j in ctrl if j["conclusion"] == "failure"]
        fired = [h for h in hits if h and not h.startswith("UNKNOWN")]
        verdict = f"FIRES {fired}" if fired else "DOES NOT FIRE (classifier or control is wrong)"
        print(f"infra classifier positive control run {args.infra_control}: {verdict}")
    else:
        print("infra classifier: NO positive control given; a zero above is unconfirmed")

    runner_census(args.repo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
