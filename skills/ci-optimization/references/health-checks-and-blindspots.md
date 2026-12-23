# Health checks and blindspots

## Start of session

1. Main branch: last completed verdict, and any red in the last 24 hours with its cause.
2. Runners per host: online, busy, labels, and whether the service manager agrees.
3. Load, memory and kernel crashes per host.
4. Held ports and orphaned processes in runner workspaces.
5. Anything queued longer than one job length.
6. Open PRs with merge conflicts: they may get no CI at all, a backlog that hides the true
   verdict rate.

## After each round

- The guard test fails on the old state.
- Before and after used the same instrument and window shape.
- The revert command is written down.
- Every host that can run the job was provisioned for it.

## Periodic sweep (answer each with a fact)

- Which hosts can run which jobs, and why not the others?
- Which binaries, libraries and services does the suite need, and does every host have them?
- Which caches are per job, runner or host, and when are they wiped?
- Which steps install packages on every run?
- Which suites use fixed ports or paths that collide on a shared host?
- What is quarantined, since when, and does a scheduled run still cover it?
- Are scheduled workflows alerting anyone? They are attached to no PR.
- How many artifacts are live, with what retention? A storage limit can fail an upload step,
  so diagnostic uploads should be non-fatal.
- Who else spends the API quota your pollers use? They should skip a tick on 403, not exit.

## Signs the instrument is broken, not the system

- A zero with stderr suppressed.
- A clean verdict on a case that should be messy.
- "All done" on a check set that had not registered yet.
- A dashboard failure rate that counts cancelled, superseded runs: read its denominator.
- A runner that looks idle or stuck in the API while its host is running a job: check the host.

## Blindspot report (end of every report)

List plainly what was not verified and how it could bite: small samples, code paths never
exercised, hosts not tested, numbers from one job, unusual load. A report with no such section
is claiming full verification.
