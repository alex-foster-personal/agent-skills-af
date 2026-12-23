"""Regression tests for scripts/wt_prune.py against real git: a throwaway clone, a bare repo as
the "remote", real worktrees, a real lsof scan and a dir: destination.

Run: uv run --with pytest pytest skills -q
Each test prints its "if ... then broken" line as PASS or FAIL.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
import wt_prune  # loaded by conftest.py
from conftest import SCRIPT

pytestmark = pytest.mark.skipif(
    shutil.which("lsof") is None, reason="lsof is the liveness probe under test; not installed"
)

# ----------------------------------------------------------------------------- helpers


def _check(line: str, ok: bool) -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {line}")
    assert ok, line


def _env(tmp: Path) -> dict[str, str]:
    cfg = tmp / "gitconfig"
    if not cfg.exists():
        cfg.write_text(
            "[user]\n\tname = t\n\temail = t@example.invalid\n"
            '[init]\n\tdefaultBranch = main\n[protocol "file"]\n\tallow = always\n'
        )
    return {**os.environ, "GIT_CONFIG_GLOBAL": str(cfg), "GIT_CONFIG_NOSYSTEM": "1"}


def _git(tmp: Path, cwd: Path, *args: str) -> str:
    cp = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, env=_env(tmp)
    )
    assert cp.returncode == 0, f"git {args}: {cp.stderr}"
    return cp.stdout.strip()


@dataclass
class Fx:
    tmp: Path
    root: Path
    remote: Path
    proj: Path
    wts: dict[str, Path]
    unpushed_sha: str


def _make(tmp: Path) -> Fx:
    tmp = Path(os.path.realpath(tmp))
    remote = tmp / "remote.git"
    _git(tmp, tmp, "init", "-q", "--bare", str(remote))
    root = tmp / "code"
    root.mkdir()
    proj = root / "proj"
    _git(tmp, tmp, "clone", "-q", str(remote), str(proj))
    (proj / "README.md").write_text("hello\n")
    (proj / ".gitignore").write_text("node_modules/\n.env\n.tmp/\n.claude/worktrees/\n")
    _git(tmp, proj, "add", ".")
    _git(tmp, proj, "commit", "-qm", "init")
    _git(tmp, proj, "push", "-q", "origin", "HEAD:main")
    wts: dict[str, Path] = {}
    for name in ("clean", "dirty", "unpushed", "live", "keep"):
        wts[name] = root / f"proj-wt-{name}"
        _git(tmp, proj, "worktree", "add", "-q", "-b", name, str(wts[name]))
        if name != "unpushed":
            _git(tmp, wts[name], "push", "-q", "origin", name)
    wts["desktop"] = proj / ".claude" / "worktrees" / "session-example"
    _git(tmp, proj, "worktree", "add", "-q", "-b", "desk", str(wts["desktop"]))
    _git(tmp, wts["desktop"], "push", "-q", "origin", "desk")
    wts["orphan"] = proj / ".claude" / "worktrees" / "leftover"
    wts["orphan"].mkdir(parents=True)
    (wts["orphan"] / "notes.txt").write_text("orphaned scratch\n")
    # dirty: a modified tracked file, an untracked file, a useful ignored .env, regenerable junk
    d = wts["dirty"]
    (d / "README.md").write_text("hello, edited\n")
    (d / "new.txt").write_text("untracked work\n")
    (d / ".env").write_text("PORT=1\n")
    (d / "node_modules" / "pkg").mkdir(parents=True)
    (d / "node_modules" / "pkg" / "index.js").write_text("junk\n")
    (d / ".tmp" / "node_modules").mkdir(parents=True)  # junk nested inside a backed-up ignored dir
    (d / ".tmp" / "scratch.txt").write_text("keep me\n")
    (d / ".tmp" / "node_modules" / "x.js").write_text("junk\n")
    # unpushed: a commit no origin ref holds
    (wts["unpushed"] / "work.txt").write_text("local only\n")
    _git(tmp, wts["unpushed"], "add", "work.txt")
    _git(tmp, wts["unpushed"], "commit", "-qm", "local only")
    sha = _git(tmp, wts["unpushed"], "rev-parse", "HEAD")
    (wts["keep"] / ".keep-worktree").write_text("mine\n")
    # a second clone whose worktree lives OUTSIDE every root
    proj2 = root / "proj2"
    _git(tmp, tmp, "clone", "-q", str(remote), str(proj2))
    wts["outside"] = tmp / "elsewhere" / "p2-wt"
    _git(tmp, proj2, "worktree", "add", "-q", "-b", "p2", str(wts["outside"]))
    _git(tmp, wts["outside"], "push", "-q", "origin", "p2")
    return Fx(tmp, root, remote, proj, wts, sha)


def _run(fx: Fx, *extra: str) -> subprocess.CompletedProcess[str]:
    argv = [
        sys.executable,
        str(SCRIPT),
        "--root",
        str(fx.root),
        "--state-dir",
        str(fx.tmp / "state"),
        *extra,
    ]
    cp = subprocess.run(argv, capture_output=True, text=True, env=_env(fx.tmp), timeout=600)
    print(cp.stdout[-3000:], cp.stderr[-2000:])
    return cp


IDLE = ("--active-hours", "0", "--session-active-days", "0")


def _snapshot(fx: Fx) -> tuple[str, str, list[str]]:
    files = sorted(
        str(p.relative_to(fx.tmp)) + f":{p.stat().st_size}"
        for p in fx.tmp.rglob("*")
        if p.is_file() and "/state/" not in str(p)
    )
    return (
        _git(fx.tmp, fx.proj, "worktree", "list", "--porcelain"),
        _git(fx.tmp, fx.tmp, "ls-remote", str(fx.remote)),
        files,
    )


# ----------------------------------------------------------------------------- tests


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    before = _snapshot(fx)
    cp = _run(fx, *IDLE)
    _check("if a dry run exits non-zero then broken", cp.returncode == 0)
    _check("if a dry run does not say DRY-RUN then broken", "[DRY-RUN]" in cp.stdout)
    _check("if a dry run changes a worktree, a ref or a file then broken", _snapshot(fx) == before)
    _check("if a dry run writes a backup or run log then broken", not (fx.tmp / "state").exists())


def test_inventory_finds_every_kind(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    out = _run(fx, *IDLE).stdout
    rows = {ln.rsplit("| ", 1)[-1].strip(): ln for ln in out.splitlines() if " | " in ln}
    for name, p in fx.wts.items():
        _check(f"if worktree '{name}' is not inventoried then broken", str(p) in rows)
    _check(
        "if a clone's main worktree is a candidate then broken",
        str(fx.proj) not in rows and str(fx.root / "proj2") not in rows,
    )
    _check(
        "if a dir with no .git is not inventoried as orphan-dir then broken",
        "orphan-dir" in rows[str(fx.wts["orphan"])],
    )


def test_default_thresholds_keep_fresh_worktrees(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    out = _run(fx).stdout
    row = next(ln for ln in out.splitlines() if ln.endswith(str(fx.wts["clean"])))
    _check(
        "if a worktree active minutes ago (by reflog) is not skipped then broken",
        row.startswith("skip") and "(reflog) < 6h" in row,
    )
    desk = next(ln for ln in out.splitlines() if ln.endswith(str(fx.wts["desktop"])))
    _check("if a session worktree does not get the 2-day threshold then broken", "< 48h" in desk)


def test_apply_rescues_backs_up_and_skips_live(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    dest = fx.tmp / "dest"
    with (fx.wts["live"] / "README.md").open() as _held:  # an open handle = a live worktree
        cp = _run(fx, *IDLE, "--apply", "--dest", f"dir:{dest}")
    _check("if a clean apply run exits non-zero then broken", cp.returncode == 0)
    for name in ("clean", "dirty", "unpushed", "desktop", "orphan", "outside"):
        _check(
            f"if idle '{name}' is still on disk after apply then broken", not fx.wts[name].exists()
        )
    _check("if a worktree with an open file handle is removed then broken", fx.wts["live"].exists())
    _check(
        "if a .keep-worktree worktree is removed without --override-keep then broken",
        fx.wts["keep"].exists(),
    )
    _check(
        "if a clone's main worktree is touched then broken",
        (fx.proj / "README.md").read_text() == "hello\n",
    )
    listed = _git(fx.tmp, fx.proj, "worktree", "list", "--porcelain")
    _check("if git still lists a removed worktree then broken", str(fx.wts["clean"]) not in listed)

    stamp = time.strftime("%Y%m%d", time.gmtime())
    ref = f"refs/heads/rescue/wt-{stamp}/proj-wt-unpushed-{fx.unpushed_sha[:8]}"
    remote_refs = _git(fx.tmp, fx.tmp, "ls-remote", str(fx.remote), ref)
    _check(
        "if the unpushed commit has no rescue ref at its exact SHA then broken",
        remote_refs.split()[:1] == [fx.unpushed_sha],
    )

    group = next(dest.glob(f"proj-worktrees-{stamp}-*"))
    with tarfile.open(group / "proj-wt-dirty.tar.gz") as tar:
        names = set(tar.getnames())
        info = tar.extractfile("proj-wt-dirty/WORKTREE-INFO.txt").read().decode()  # type: ignore[union-attr]
        readme = tar.extractfile("proj-wt-dirty/README.md").read().decode()  # type: ignore[union-attr]
    for member in ("README.md", "new.txt", ".env", ".tmp/scratch.txt", "WORKTREE-INFO.txt"):
        _check(
            f"if the dirty worktree's tar lacks {member} then broken",
            f"proj-wt-dirty/{member}" in names,
        )
    _check(
        "if the tar holds the committed README, not the edit, then broken",
        readme == "hello, edited\n",
    )
    _check("if node_modules is backed up then broken", not any("node_modules" in n for n in names))
    _check(
        "if WORKTREE-INFO lacks branch and diff then broken",
        "branch: dirty" in info and "+hello, edited" in info,
    )
    with tarfile.open(group / "leftover.tar.gz") as tar:
        _check(
            "if an orphan dir is not tarred whole then broken",
            "leftover/notes.txt" in tar.getnames(),
        )
    check = subprocess.run(
        [*wt_prune._sha_cmd(), "MANIFEST.txt"], cwd=group, capture_output=True, text=True
    )
    _check("if the destination MANIFEST does not verify then broken", check.returncode == 0)
    _check(
        "if the negative-control file is not shipped then broken",
        (group / wt_prune.CFG.CONTROL_NAME).exists(),
    )
    _check("if df before/after is not reported then broken", "[df] " in cp.stdout)


def test_override_keep_is_logged(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    cp = _run(fx, *IDLE, "--apply", "--override-keep", "--dest", f"dir:{fx.tmp / 'dest'}")
    _check(
        "if --override-keep does not remove the .keep-worktree worktree then broken",
        cp.returncode == 0 and not fx.wts["keep"].exists(),
    )
    _check(
        "if the override is not logged as a WARN line then broken",
        f"--override-keep: will prune {fx.wts['keep']}" in cp.stdout,
    )
    logs = list((fx.tmp / "state").glob("*/run.json"))
    _check(
        "if run.json does not record the override then broken",
        len(logs) == 1 and '"override_keep": true' in logs[0].read_text(),
    )


class _CorruptingDest(wt_prune.DirDest):
    """A destination that corrupts one archive in transit: a double for the transport only."""

    def put(self, stage: Path) -> None:
        super().put(stage)
        victim = next((self.base / stage.name).glob("*.tar.gz"))
        victim.write_bytes(victim.read_bytes() + b"corrupt")


def test_unverified_backup_removes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _make(tmp_path)
    for k, v in _env(fx.tmp).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(wt_prune, "parse_dest", lambda spec: _CorruptingDest(fx.tmp / "dest"))
    rc = wt_prune.main(
        [
            "--root",
            str(fx.root),
            "--state-dir",
            str(fx.tmp / "state"),
            *IDLE,
            "--apply",
            "--dest",
            "dir:unused",
        ]
    )
    _check("if a corrupt destination copy does not fail the run then broken", rc == 1)
    for name in ("clean", "dirty", "unpushed", "orphan"):
        _check(f"if '{name}' is removed after a failed verify then broken", fx.wts[name].exists())


def test_negative_control_must_fire(tmp_path: Path) -> None:
    class _BlindDest:
        label = "blind"

        def put(self, stage: Path) -> None: ...

        def check(self, group: str, manifest: str) -> tuple[int, str]:
            return 0, "a.tar.gz: OK\n"  # a checker that says OK to everything

    with pytest.raises(RuntimeError, match="negative control"):
        wt_prune.verify_at_dest(_BlindDest(), "g", ["a.tar.gz"])


def test_ssh_dest_copies_and_verifies_an_awkward_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # stand-in ssh: runs the remote command (the last argument) in a local POSIX shell
    fake = tmp_path / "bin" / "ssh"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nfor last; do :; done\nexec sh -c "$last"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    stage = tmp_path / "stage" / "g"
    stage.mkdir(parents=True)
    (stage / "a.tar.gz").write_bytes(b"\x00data")
    digest = wt_prune._sha256(stage / "a.tar.gz")
    (stage / "MANIFEST.txt").write_text(f"{digest}  a.tar.gz\n")
    (stage / wt_prune.CFG.CONTROL_NAME).write_text(f"{'0' * 64}  a.tar.gz\n")
    base = tmp_path / "a b; touch INJECTED $(touch INJECTED2)"
    monkeypatch.chdir(tmp_path)
    dest = wt_prune.parse_dest(f"ssh:host.example.com:{base}")
    dest.put(stage)
    wt_prune.verify_at_dest(dest, "g", ["a.tar.gz"])
    _check("if the archive does not arrive intact then broken",
           (base / "g" / "a.tar.gz").read_bytes() == b"\x00data")
    _check("if the ssh path is run as shell code then broken", not list(tmp_path.glob("INJECTED*")))
    with pytest.raises(RuntimeError, match="mkdir"):
        dest.put(stage)  # an existing backup is never overwritten


def test_ssh_dest_rejects_a_tilde_path() -> None:
    with pytest.raises(SystemExit, match="home-relative"):
        wt_prune.parse_dest("ssh:host.example.com:~/backups")


def test_submodule_checkout_is_not_a_worktree(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    sub_remote = fx.tmp / "sub.git"
    _git(fx.tmp, fx.tmp, "init", "-q", "--bare", str(sub_remote))
    seed = fx.tmp / "seed"
    _git(fx.tmp, fx.tmp, "clone", "-q", str(sub_remote), str(seed))
    (seed / "s.txt").write_text("s\n")
    _git(fx.tmp, seed, "add", ".")
    _git(fx.tmp, seed, "commit", "-qm", "s")
    _git(fx.tmp, seed, "push", "-q", "origin", "HEAD:main")
    wt = fx.wts["clean"]
    _git(fx.tmp, wt, "submodule", "add", "-q", str(sub_remote), "vendor/sub")
    _git(fx.tmp, wt, "commit", "-qm", "add sub")
    _git(fx.tmp, wt, "push", "-q", "origin", "clean")
    out = _run(fx, *IDLE).stdout
    _check(
        "if a submodule checkout (a .git FILE) is inventoried as a worktree then broken",
        str(wt / "vendor" / "sub") not in out,
    )
    row = next(ln for ln in out.splitlines() if ln.endswith(str(wt)))
    _check(
        "if a worktree with a populated submodule is not skipped then broken",
        row.startswith("skip") and "submodules" in row,
    )


def test_new_worktree_on_an_old_commit_is_active(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    env = {**_env(fx.tmp), "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z"}
    for args in (("checkout", "-q", "--orphan", "old"), ("commit", "-qm", "old commit")):
        subprocess.run(["git", "-C", str(fx.proj), *args], check=True, env=env)
    _git(fx.tmp, fx.proj, "checkout", "-q", "main")
    wt = fx.root / "proj-wt-old"
    _git(fx.tmp, fx.proj, "worktree", "add", "-q", "--detach", str(wt), "old")
    out = _run(fx).stdout
    row = next(ln for ln in out.splitlines() if ln.endswith(str(wt)))
    _check(
        "if idle time comes from the commit date, not the reflog, then broken",
        row.startswith("skip") and "(reflog) < 6h" in row,
    )


def test_untracked_work_in_build_named_folders_is_backed_up(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    wt = fx.root / "build"
    _git(fx.tmp, fx.proj, "worktree", "add", "-q", "-b", "b", str(wt))
    (wt / "dist").mkdir()
    (wt / "dist" / "handwritten.txt").write_text("not regenerable\n")
    (wt / "top.txt").write_text("work\n")
    dest = fx.tmp / "dest"
    cp = _run(fx, *IDLE, "--apply", "--dest", f"dir:{dest}")
    _check("if the run fails then broken", cp.returncode == 0)
    with tarfile.open(next(dest.glob("*/build.tar.gz"))) as tar:
        names = tar.getnames()
    for member in ("build/top.txt", "build/dist/handwritten.txt"):
        _check(f"if the tar lacks {member} then broken", member in names)


def test_detached_head_gets_a_rescue_ref(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    wt = fx.root / "proj-wt-detached"
    _git(fx.tmp, fx.proj, "worktree", "add", "-q", "--detach", str(wt))
    head = _git(fx.tmp, wt, "rev-parse", "HEAD")
    cp = _run(fx, *IDLE, "--apply", "--dest", f"dir:{fx.tmp / 'dest'}")
    _check("if the run fails then broken", cp.returncode == 0 and not wt.exists())
    refs = _git(fx.tmp, fx.tmp, "ls-remote", str(fx.remote))
    _check(
        "if a detached HEAD is removed without a rescue ref then broken",
        any(ln.startswith(head) and "proj-wt-detached" in ln for ln in refs.splitlines()),
    )


def test_merge_in_progress_is_skipped(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    wt = fx.wts["clean"]
    git_dir = Path(_git(fx.tmp, wt, "rev-parse", "--absolute-git-dir"))
    (git_dir / "MERGE_HEAD").write_text(_git(fx.tmp, wt, "rev-parse", "HEAD") + "\n")
    row = next(ln for ln in _run(fx, *IDLE).stdout.splitlines() if ln.endswith(str(wt)))
    _check("if a half-finished merge is prunable then broken", row.startswith("skip"))


class _EditingDest(wt_prune.DirDest):
    """Edits an already-backed-up file while the copy is in flight."""

    victim: Path

    def put(self, stage: Path) -> None:
        super().put(stage)
        self.victim.write_text("written after the backup\n")


def test_change_during_copy_keeps_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _make(tmp_path)
    for k, v in _env(fx.tmp).items():
        monkeypatch.setenv(k, v)
    dest = _EditingDest(fx.tmp / "dest")
    dest.victim = fx.wts["dirty"] / "new.txt"
    monkeypatch.setattr(wt_prune, "parse_dest", lambda spec: dest)
    argv = ["--root", str(fx.root), "--state-dir", str(fx.tmp / "state"), *IDLE]
    rc = wt_prune.main([*argv, "--apply", "--dest", "dir:unused"])
    _check("if a late edit does not fail the run then broken", rc == 1)
    _check("if a worktree edited after its backup is removed then broken", dest.victim.exists())


def test_dest_inside_a_pruned_worktree_is_refused(tmp_path: Path) -> None:
    fx = _make(tmp_path)
    wt = fx.wts["clean"]
    cp = _run(fx, *IDLE, "--apply", "--dest", f"dir:{wt / 'node_modules' / 'dest'}")
    _check("if a backup inside a doomed worktree is accepted then broken", cp.returncode == 2)
    _check("if anything is removed on that refusal then broken", wt.exists())


@pytest.mark.parametrize(
    "field, real",
    [
        (r"/w/\xc3\xa9/f", "/w/\u00e9/f"),  # C locale escaping of a non-ASCII name
        ("/w/copy (2)/f", "/w/copy (2)/f"),
        ("/w/gone/f (deleted)", "/w/gone/f"),
    ],
)
def test_lsof_names_are_read_back_as_paths(field: str, real: str) -> None:
    _check(f"if lsof name {field!r} does not yield {real!r} then broken",
           Path(real) in wt_prune._lsof_paths(field))


def test_ssh_dest_host_cannot_be_an_option() -> None:
    with pytest.raises(SystemExit, match="ssh host"):
        wt_prune.parse_dest("ssh:-oProxyCommand=true:/x")


@pytest.mark.parametrize("spec", ["bogus", "ssh:-oProxyCommand=true:/x"])
def test_bad_dest_is_a_usage_error(tmp_path: Path, spec: str) -> None:
    argv = ["--root", str(tmp_path), "--apply", "--dest", spec]
    with pytest.raises(SystemExit) as exc:
        wt_prune.main(argv)
    _check("if a bad --dest does not exit 2 then broken", exc.value.code == 2)
