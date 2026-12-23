# Notes for coding agents

- Layout: `skills/<name>/SKILL.md` with `references/`, `scripts/`, `tests/`, `templates/`.
- Test: `uv run --with pytest pytest skills -q`. Scripts use the standard library only.
- `wt_prune.py` deletes things: never loosen a skip rule or the verification without a test.
  Do not run `--apply` against real repositories while developing.
- Do not load launchd or systemd units, or register scheduled tasks, from tests or CI.
- Keep each claim in the docs true of the code. Plain English.
