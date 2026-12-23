---
name: worktree-footprint
description: Work out how much disk git worktrees use and reduce it without losing work. Use for "not enough disk to create a worktree", "how big are our worktrees", "the checkout folder is huge", "too many worktrees", "clean up worktrees", "prune worktrees", "disk full", "can I gc or repack this clone". Holds the hard rules (no gc or full repack in a partial clone, no rm -rf of a worktree, no removing another session's worktree without backup), the damage checks to run afterwards, and a backup-verified prune script (scripts/wt_prune.py).
---

# worktree-footprint

## Where the bytes are

A fresh worktree costs the tracked files at HEAD plus a first install. The large numbers
usually come from somewhere else:

| # | Source | Why it bites |
|:--|:--|:--|
| a | The main checkout folder | The git object store plus anything nested inside it, such as agent worktrees under `<repo>/.claude/worktrees`. Some tools compare this whole folder with free disk before creating a worktree |
| b | Worktrees nobody removed | Each is small; hundreds are not |
| c | Ignored build and scratch folders inside worktrees | `.venv`, `node_modules`, `target`, `.tmp` are invisible to `git status` and grow without limit |

## Measure first (all read-only)

| Question | Command |
|:--|:--|
| Free disk | `df -h <repo>` |
| Object store size and pack count | `git -C <repo> count-objects -vH` |
| Main checkout folder | `du -sh <repo>` |
| Biggest worktrees | `git -C <repo> worktree list --porcelain \| sed -n 's/^worktree //p' \| while IFS= read -r p; do du -sk "$p"; done \| sort -n \| tail -15` |
| What fills one worktree | `du -k -d 2 <worktree> \| sort -n \| tail -15` |
| Why is one dirty | `git -C <worktree> status --porcelain` |
| Is this a partial clone | `git -C <repo> config --get-regexp '^remote\..*\.(promisor\|partialclonefilter)$'` (any output means partial, as does any `*.promisor` file in `objects/pack/` of the common git dir) |

The main checkout figure includes nested worktrees, so do not add the two together. `du`
over-counts copy-on-write clones and hardlinked files; judge the result by `df`.

## The levers, safest first

Measure before and after each with the same command. Stop when you have enough space.

1. **Remove your own finished worktrees:** `git worktree remove <path>` with no `--force`.
   Branches stay, so `git worktree add <path> <branch>` brings one back.
2. **Keep tool stamps ignored.** A tool that writes an untracked folder into every worktree
   makes every worktree look dirty forever. Add that folder to `<common-dir>/info/exclude`,
   only for a regenerated folder, never for real work.
3. **Put scratch outside the repo folder**, in a temp dir or `~/.cache/<tool>/`.
4. **Share caches instead of copying them per worktree:** keep uv's cache on the same
   filesystem (`UV_LINK_MODE=hardlink`, or `clone` on macOS), pnpm's store likewise, and use
   sccache for Rust. One shared `CARGO_TARGET_DIR` for parallel agents makes them queue on
   Cargo's lock and rebuild each other's branches.
5. **Consolidate packs without dropping objects:** `git repack -d --geometric=2`, or
   `git multi-pack-index write` then `git multi-pack-index repack`. Order:
   1. Run damage checks 1 to 4 in the live repo and keep the output as the baseline.
   2. Copy the common git dir to scratch space with room to spare. If checks fail on the
      fresh copy, another session was writing: copy again.
   3. Repack the copy (`git --git-dir=<copy> repack -d --geometric=2`) and run checks 1, 3, 4.
   4. Only if they match the baseline, run the same command live, then run the checks again.

   In a partial clone, count `*.promisor` files before and after on the copy. If they vanish,
   do not run that command live; use the `multi-pack-index` pair.
6. **Backup-verified prune**, when the user asks for worktrees to be cleared:
   `scripts/wt_prune.py`. Dry run by default. It skips worktrees that look in use, pushes
   unpushed commits to `rescue/`, archives dirty files to a destination you choose, verifies
   checksums there, and only then removes. Read
   [references/prune-procedure.md](references/prune-procedure.md) before `--apply`.

If the safe levers do not free enough, stop and report what you measured, what each lever
freed, and what is still kept and why. A deadline never loosens a hard rule.

## Hard rules

1. **Never `git gc`, `git repack -a -d`, `git prune` or `git maintenance run --task=gc` in a
   partial clone.** Full repacks there can leave objects missing, and objects that were never
   pushed cannot be fetched back. If you cannot tell whether it is partial, treat it as
   partial. In a full clone shared by several sessions, gc can still delete unreachable
   objects another session relies on: use lever 5.
2. **Never `rm -rf` a worktree.** If `git worktree remove` refuses, that is information: it is
   dirty, locked or in use.
3. **Never delete a branch to free space, and never hand-run `--force`.** The one exception is
   `wt_prune.py --apply`, which forces only after its backup is verified.
4. **Never remove another session's worktree or scratch without its owner's answer**, or the
   user's explicit request to prune. Mark your own long-lived one with a `.keep-worktree` file.
5. **Never read an exit code through a pipe.** `cmd | tail; echo $?` reports `tail`.
6. **Treat a detached HEAD with care:** no branch holds its commit.
7. **Worktrees with submodules need a human.** The workarounds are all forms of force.
8. **No stash and no hard reset in a shared checkout.** The stash stack is shared by all its
   worktrees.

## Damage checks after any reduction

Run checks 1 to 4 before too, so an old hole is not blamed on your change. `$S` is a scratch
folder outside the repo (`S=$(mktemp -d)`).

```bash
cd <repo>
# needs git 2.45+ (or a patched release that knows GIT_NO_LAZY_FETCH). Older git ignores the
# variable and may fetch a missing object, hiding the hole; the control below cannot tell.
git --version
# 1. every ref tip resolves locally, with no lazy fetch hiding a hole
git for-each-ref --format='%(objectname) %(refname)' > $S/refs.txt
missing=0
while read -r sha ref; do
  GIT_NO_LAZY_FETCH=1 git cat-file -e "${sha}^{object}" 2>/dev/null || { echo "MISSING $ref $sha"; missing=$((missing+1)); }
done < $S/refs.txt
echo "refs checked: $(wc -l < $S/refs.txt), missing: $missing"
# control: a bogus id must read as missing, or this probe cannot see holes
GIT_NO_LAZY_FETCH=1 git cat-file -e 0123456789abcdef0123456789abcdef01234567 2>/dev/null \
  && echo "CONTROL BROKEN" || echo "control ok"

# 2. every worktree HEAD resolves
git worktree list --porcelain | awk '/^HEAD /{print $2}' > $S/heads.txt
while read -r sha; do
  GIT_NO_LAZY_FETCH=1 git cat-file -e "${sha}^{commit}" 2>/dev/null || echo "MISSING worktree HEAD $sha"
done < $S/heads.txt

# 3. no local branch is missing a commit or tree (missing blobs are normal in a partial clone)
GIT_NO_LAZY_FETCH=1 git rev-list --branches --objects --missing=print > $S/revlist.txt 2> $S/revlist.err; echo "rev-list rc=$?"
grep -c '^?' $S/revlist.txt

# 4. connectivity
git fsck --connectivity-only > $S/fsck.txt 2>&1; echo "fsck rc=$?"; tail -5 $S/fsck.txt

# 5. worktrees still answer: sample several, oldest and newest
git -C <worktree> status --short > $S/status.txt 2>&1; echo "status rc=$?"
```

If a check gets worse, stop. Do not run more git maintenance on top; report exactly which ref
or worktree is affected.
