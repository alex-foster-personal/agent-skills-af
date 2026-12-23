# Backup-verified prune: `scripts/wt_prune.py`

Python 3.11+, standard library only, Linux and macOS. Needs `git` 2.31+ and `lsof`, plus
`sha256sum` or `shasum`.

## Steps

```bash
P=~/.claude/skills/worktree-footprint/scripts/wt_prune.py
# 1. Dry run: inventory and plan. Changes nothing, writes nothing.
python3 $P --root ~/code
# 2. Read every row. A skip or prune you do not expect is a finding.
# 3. Apply: rescue, back up, copy, verify at the destination, remove.
python3 $P --root ~/code --apply --dest dir:/mnt/backup/worktrees
python3 $P --root ~/code --apply --dest ssh:backup.example.com:/srv/backups/worktrees
```

Exit codes: 0 done, 1 something selected for pruning was not pruned (see the `[ERROR]` lines), 2 usage, 3 UNKNOWN
(a probe could not run).

**Scope is wider than `--root`.** Every clone found under a root has its whole
`git worktree list` inventoried, including worktrees stored elsewhere.

## Options

| Option | Default | Meaning |
|:--|:--|:--|
| `--root DIR` | required, repeatable | where to look for clones and worktrees (5 levels deep) |
| `--apply` | off | act; needs `--dest` |
| `--dest` | none | `dir:<path>` or `ssh:<host>:<path>` (no `~` in an ssh path). Use another disk or machine |
| `--active-hours` | 6 | skip anything with a reflog entry newer than this |
| `--session-active-days` | 2 | longer window for `<repo>/.claude/worktrees` |
| `--override-keep` | off | prune despite a keep marker; logged |
| `--state-dir` | `~/.local/state/wt-prune` | staging and run logs |
| `--json` | off | also print the run record |

## What it does

1. **Inventory:** linked worktrees (by their `.git` file and each clone's worktree list), and
   leftover folders with no `.git` directly under a `.claude`, `.codex`, `.grok` or `.cursor`
   `worktrees` folder, or under a `--root` that is itself named `worktrees` (`orphan-dir`). Submodule checkouts are not worktrees.
2. **Skip** anything with open file handles or a process working inside it, recent reflog
   activity, a `.keep-worktree` file or `git config wtprune.keep true`, a `git worktree lock`,
   a rebase, merge, cherry-pick, revert or bisect in progress, populated submodules, another
   checkout nested inside, or git state that could not be read.
3. **Rescue** commits on no `origin` ref (and every detached HEAD) to
   `rescue/wt-<date>/<dir>-<sha>` on `origin`, confirmed with `git ls-remote`. It never pushes
   to a branch name. With no `origin`, a `git bundle` goes into the backup.
4. **Back up** one `<dir>.tar.gz` per folder: everything git reports as modified or untracked,
   these ignored files: `.env`, `.env.*`, `.tmp/`, `data/`, `logs/`,
   `.claude/settings.local.json` (only at the top of the worktree; regenerable folders such as
   `node_modules` inside them are left out), and `WORKTREE-INFO.txt` with branch, HEAD, status
   and diffs. Orphan folders are archived whole.
5. **Verify** `sha256sum -c MANIFEST.txt` at the destination, then a negative control with a
   wrong checksum that must FAIL. If either misbehaves, nothing is removed.
6. **Remove** after checking again for open handles, new reflog entries, a moved HEAD and
   changed files. Local archives are then deleted; `MANIFEST.txt` and `run.json` stay.

If `gh` is installed and `origin` is on github.com, the table also shows the branch's open PR.
It is information only and never decides anything.

## What is NOT kept

- Ignored files outside the list above, for example a local database at the top level.
- Edits to files marked `assume-unchanged` or `skip-worktree`.
- Which changes were staged (the staged diff is in `WORKTREE-INFO.txt`, the index is not).

A `dir:` destination inside a worktree that would be pruned is refused.

Archives can contain secrets (`.env`). Choose a destination only you can read. If a run fails
before verification, the archives stay in the state dir.

## Restore

```bash
git -C <clone> worktree add <path> <branch>      # or origin/rescue/wt-<date>/<dir>-<sha>
tar -xzf <dir>.tar.gz -C <scratch> && cp -R <scratch>/<dir>/. <path>/
```

For an ssh destination, copy the archive back first, for example with `scp`.
