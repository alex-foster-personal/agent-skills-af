---
name: ci-optimization
description: Make CI faster and less flaky without cheating. Use when asked to speed up CI, cut the failure rate, find the bottleneck, tune self-hosted runners, or keep the main branch green. Numbered rounds, an idea ledger, biggest wins first, health checks, blindspot reporting, and hard rules against getting speed by removing coverage.
---

# ci-optimization

## The loop (one round at a time)

1. **Write the priority order down before measuring.** Default: (1) main branch green,
   (2) time to verdict, (3) infrastructure health, (4) merge flow. A latency win that turns
   main red is a loss.
2. **Measure the baseline yourself**, with a named denominator and window. Never quote a
   remembered number. Record what, window, n, median, p90 and the constraint behind it.
3. **Decompose the long pole, not the average.** Per job: queue against run. Per step inside
   the longest job. Per runner. The slice is often not where intuition points: a warm-up
   repeated on every shard hides inside "the tests are slow".
4. **Ledger before build.** Every idea goes in the ledger (`templates/ledger.md`) with
   impact, confidence, cost and a test that would refute it. Pick the best ratio. One change
   per round.
5. **Build with a guard:** a test that fails on the old state, a measurement plan and the
   revert command.
6. **Measure after on the same instrument.** Same window shape, denominator and scorer.
7. **Log the round** (`templates/round-log.md`). Numbering continues across sessions.
8. **Run the health checks** and report blindspots.

## Rules

- A speedup that removes or narrows coverage is a regression:
  [references/anti-cheating-rules.md](references/anti-cheating-rules.md).
- A red main branch outranks everything. Read the failing log before any theory. A rerun is
  allowed once, for a known cause that has been removed, never as a storm.
- Merge only when checks are green on the current head, nothing is pending and blocking review
  threads are resolved.
- Do not remove runner capacity without measuring queue time on a comparable burst before and
  after. Fix a reliability problem at its cause.
- Host configuration changes are reversible by one recorded command, or they do not ship.
  Repository settings, variables and branch protection belong to humans.
- Never restart a busy runner.
- A tool that cannot measure says UNKNOWN, never a verdict.

## Report shape

Verdict first (green or red, faster or not, by how much). Then what broke and what landed,
each number with its constraint, what is still running, what was NOT verified, and last the
decisions only a human can make, each with its trade-off.

## References

- [references/playbook.md](references/playbook.md): the numbers, the script, levers in order
- [references/health-checks-and-blindspots.md](references/health-checks-and-blindspots.md)
- `templates/ledger.md`, `templates/round-log.md`, `templates/blindspot-report.md`
