# agent-skills-af

Three skills for coding agents, as Claude Code style `SKILL.md` folders: quiet scheduled jobs, git worktree disk use, and faster CI. They are for people who let agents do chores on their own machines and repositories and want those agents to follow careful rules.

Started Mon 28 Sep 2026 as private skills. This public copy was cleaned up and published, with a fresh history, on Wed 23 Dec 2026.

![A dry run lists two finished git worktrees and one in use; applying it backs up and removes the two and skips the busy one, and the unpushed commit and edited file are still there afterwards.](docs/demo.svg)

| Skill | What it does |
|:--|:--|
| [scheduled-tasks-no-focus-steal](skills/scheduled-tasks-no-focus-steal/SKILL.md) | Schedule jobs that do not take the screen: Windows Task Scheduler, launchd, systemd |
| [worktree-footprint](skills/worktree-footprint/SKILL.md) | Measure worktree disk use and prune safely, with a backup-verified script |
| [ci-optimization](skills/ci-optimization/SKILL.md) | Speed up CI without removing coverage, with a GitHub Actions measurement script |

## Requirements

- An agent that reads `SKILL.md` folders, such as Claude Code. The files are also plain
  Markdown you can follow yourself.
- `wt_prune.py`: Linux or macOS, Python 3.11+, git 2.31+, `lsof`, `sha256sum` or `shasum`;
  `ssh` for an ssh destination. The damage checks in the skill need git 2.45+.
- `ci_kpis.py`: Python 3.11+ and a recent GitHub CLI (`gh`), logged in. It uses
  `gh api --slurp` and `--allow-escape-sequences`.

## Install

Copy the folder of each skill you want:

```bash
git clone https://github.com/alex-foster-personal/agent-skills-af
mkdir -p ~/.claude/skills
cp -R agent-skills-af/skills/worktree-footprint ~/.claude/skills/
cp -R agent-skills-af/skills/ci-optimization ~/.claude/skills/
cp -R agent-skills-af/skills/scheduled-tasks-no-focus-steal ~/.claude/skills/
```

## Use

Ask the agent in plain words, for example "a terminal keeps flashing every five minutes",
"how much disk are my worktrees using?" or "CI takes too long, find the bottleneck".

The scripts also run on their own:

```bash
# dry run: lists what would be pruned and why, changes nothing
python3 ~/.claude/skills/worktree-footprint/scripts/wt_prune.py --root ~/code

# CI numbers for the last day
python3 ~/.claude/skills/ci-optimization/scripts/ci_kpis.py --repo OWNER/NAME --workflow ci.yml
```

Read [the prune procedure](skills/worktree-footprint/references/prune-procedure.md) before
using `--apply`: it removes worktrees, including ones stored outside `--root` that belong to a
clone found under it.

## How it works

Each `SKILL.md` has a description the agent matches against your request, then rules and
commands it follows, with longer detail in `references/`. The pruner inventories worktrees,
skips any that look in use, pins unpushed commits, archives local changes, checks the
checksums at the destination and only then removes. `ci_kpis.py` reads runs, jobs and logs
through `gh` and prints counts beside every number.

## Test

```bash
uv run --with pytest pytest skills -q
```

(or `pip install pytest` in a virtual environment, then `pytest skills -q`). The pruner tests
use real git repositories in a temp folder and a real `lsof` scan; without `lsof` they are
skipped. The `ci_kpis.py` tests use a fake `gh` and no network.

## Uninstall

Delete the skill folder from `~/.claude/skills/`. The pruner leaves run logs in
`~/.local/state/wt-prune/`; keep them as long as you want the record of backups, then delete.
Remove any scheduled job you created from the examples.

## Known gaps

- CI runs on Linux only. The tests also passed once by hand on macOS 27.
- The Windows and macOS commands are not exercised by CI. CI only parses the example plist and
  systemd units.
- The ssh destination of `wt_prune.py` is tested against a stand-in `ssh` that runs the remote
  command locally, not against a real server. The remote needs a POSIX shell and `sha256sum`.
- `wt_prune.py` does not run on native Windows.
- `lsof` without root sees only your own processes, so another user's use of a worktree is
  not detected. A program that holds no file open and has its working directory elsewhere
  is not detected either; the reflog window is the other guard.
- There is a short gap between the last check and removal.
- Ignored files outside a fixed list are not backed up. See the prune procedure.
- A clone more than five levels below `--root`, or inside a skipped folder such as `data` or
  `.tmp`, is not detected inside a worktree. Ignored clones there can be lost.
- `ci_kpis.py` is tested against a fake `gh`, not the live API. Its infra classifier is a
  keyword heuristic, and the runner census needs admin access.

## Licence

Apache-2.0, see [LICENSE](LICENSE). Copyright 2026 Alex Foster.
