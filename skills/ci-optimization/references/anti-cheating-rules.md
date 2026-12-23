# What counts as a win

The metric is time to verdict AND truth of verdict. A faster verdict that says less is a
regression.

## Hard (reject the change)

- H1. Deleting, skipping, quarantining or filtering out a check to go faster, without an
  equivalent fast check in the same change and the slow one still running on a schedule.
- H2. Raising a timeout or budget without a measurement showing the real duration under real
  load.
- H3. Marking flaky and moving on. Fix it, or quarantine it WITH an issue, a scheduled run that
  stays visibly red, and an owner.
- H4. Reporting a green not measured on the current head (stale commit, checks not yet
  registered, a rerun of an earlier attempt).
- H5. Reusing cached state across jobs without evidence of who wrote it and with which
  toolchain. A cache that survives an upgrade untouched is purged, not loaded.
- H6. Changing what the instrument measures and calling the difference a result.
- H7. Removing a required check, editing repository variables or bypassing a merge gate.
  Humans only.

## Soft (allowed with a written reason, and reversible)

- S1. Moving a slow, low-signal suite to a nightly or every-Nth-merge run, if a faster proxy
  runs on every PR, the slow run stays visibly red on failure, and the lost signal is logged.
- S2. Path filters that skip jobs for docs-only changes. They must never skip on a change to
  workflows, provisioning or tests.
- S3. Adding runners or moving a job to another host, if it is provisioned identically.
- S4. Raising a budget, per H2, with the measurement in the comment.
- S5. Logging a minor review finding as debt to merge a green PR, naming the fix. Never for a
  serious one.

## The tell

Ask of every change: "what would this make us stop noticing?" If the answer is a class of real
failure, it is H1 in a different coat.
