# CI optimization playbook

## The three numbers

| number | definition | where it hides |
|---|---|---|
| push-to-verdict | run `updated_at - run_started_at` for the workflow that gates the PR, green runs, median and p90, `pull_request` and `push` apart | the longest job, not the sum; in a matrix, the slowest shard |
| queue | per job `started_at - created_at`, by runner label set | a scarce label, bursts larger than the runner pool |
| infra failure rate | failed jobs whose cause is provisioning, packages, ports, disk or runner shutdown | a shard green on one host and red on another |

## The script

Needs a recent, logged-in `gh`.

```bash
python3 ~/.claude/skills/ci-optimization/scripts/ci_kpis.py \
  --repo OWNER/NAME --workflow ci.yml --hours 24 --infra-control <run id that failed on infra>
```

It reports each workflow apart, fails loudly if pagination returns fewer runs than
`total_count`, ignores skipped jobs in durations and never counts an unreadable log as infra.
It makes one request per run plus one per failed job, and prints little until it has them all,
so run long windows in the background without piping through `tail`. The runs API caps a
filtered listing at 1,000 results; shorten the window if it complains. Queue time may include
waiting on `needs:` dependencies, so read queue numbers for dependent jobs with care.

Traps in hand-written queries: an unquoted `>` in `created=>...` is a shell redirect (encode
it as `%3E`), and `per_page=100` alone silently truncates.

## Levers, usually in this order

1. **Shard the suite using measured durations** from CI itself, never local timings.
2. **Pin native thread pools** (`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`)
   to one thread on shared hosts.
3. **Persist caches that recreating the environment wipes** (JIT and compile caches), keyed by
   toolchain identity and stamped so a half-written cache is never loaded.
4. **Widen a scarce runner label** before adding hardware.
5. **Make waits visible:** have locks print how long they waited. A suite queued behind itself
   looks like a slow suite.
6. **Serialize singular resources** (package manager, fixed ports) with a named lock, and reap
   the orphans a cancelled job leaves holding them.
7. Only then: more shards, more runners, path filters.

CPU oversubscription slows jobs; running out of memory breaks them. Size runner pools on each
separately.

## Union defects

A test that needs a host binary, library, browser or service passes or fails by which host its
shard lands on. Provision every host identically, declare each dependency in the install step
and check it by name in a preflight step. Design shared resources for two concurrent jobs:
unique names and safe restore.

## Unreachable hosts

Retry, then report UNKNOWN by name for every number that host owns. Never skip the section.
If several sessions share one jump host, check sshd's `MaxStartups` before calling it flaky.
