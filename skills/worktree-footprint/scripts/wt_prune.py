#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""wt_prune.py: prune git worktrees safely (inventory, rescue, back up, verify, remove).

Dry run by default; --apply is required to change anything. The procedure, the reasons and the
limits are in ../references/prune-procedure.md.

Exit codes: 0 done, 1 a selected prune failed, 2 usage, 3 UNKNOWN (a probe could not run).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Protocol

# ----------------------------------------------------------------------------- config


@dataclass(frozen=True)
class Cfg:
    ACTIVE_HOURS: float = 6.0
    SESSION_ACTIVE_DAYS: float = 2.0
    WALK_DEPTH: int = 5
    WALK_SKIP: frozenset[str] = frozenset(
        {
            ".git",
            "node_modules",
            ".venv",
            "venv",
            "target",
            "build",
            "dist",
            ".svelte-kit",
            "__pycache__",
            ".next",
            ".turbo",
            ".tmp",
            "data",
            "Library",
            ".cache",
        }
    )
    CONTAINER_PARENTS: frozenset[str] = frozenset({".claude", ".codex", ".grok", ".cursor"})
    BACKUP_IGNORED: tuple[str, ...] = (
        ".env",
        ".env.*",
        ".tmp",
        "data",
        "logs",
        ".claude/settings.local.json",
    )
    BACKUP_EXCLUDE: frozenset[str] = frozenset(
        {
            "node_modules",
            ".venv",
            "venv",
            "target",
            "build",
            "dist",
            ".svelte-kit",
            "__pycache__",
            ".next",
            ".turbo",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
        }
    )
    KEEP_MARKER: str = ".keep-worktree"
    RESCUE_PREFIX: str = "rescue/wt-"
    SESSION_MARK: str = "/.claude/worktrees/"
    STATE_DIR: Path = Path.home() / ".local/state/wt-prune"
    LSOF_TIMEOUT_S: int = 300
    GIT_TIMEOUT_S: int = 600
    CONTROL_NAME: str = "CONTROL-wrong-sum.sha256"
    SSH_OPTS: tuple[str, ...] = ("-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15")


CFG = Cfg()
EXIT_OK, EXIT_ERRORS, EXIT_USAGE, EXIT_UNKNOWN = 0, 1, 2, 3


class Unknown(RuntimeError):
    """A measurement the decision depends on could not be taken."""


@dataclass
class Entry:
    path: Path
    kind: str  # worktree | orphan-dir
    repo: str
    common_dir: Path | None = None
    branch: str | None = None
    head: str | None = None
    dirty: int = 0
    untracked: int = 0
    unpushed: int | None = None
    has_origin: bool = False
    pr: str = "-"
    last_active: float | None = None
    active_source: str = "-"
    busy_pids: list[int] = field(default_factory=list)
    keep: bool = False
    action: str = "?"
    reason: str = ""
    rescue: str = "-"
    archive: str = "-"
    error: str = ""
    status_paths: list[str] = field(default_factory=list)
    fingerprint: dict[str, tuple[int, int]] = field(default_factory=dict)


# ----------------------------------------------------------------------------- shell helpers


def _run(
    argv: list[str], cwd: Path | None = None, check: bool = True, timeout: int = CFG.GIT_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",  # file names and diffs need not be valid UTF-8
        timeout=timeout,
    )
    if check and cp.returncode != 0:
        raise RuntimeError(
            f"{shlex.join(argv)} (cwd={cwd}) rc={cp.returncode}: {cp.stderr.strip()}"
        )
    return cp


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run(["git", "--no-optional-locks", "-C", str(cwd), *args], check=check)


def _real(p: Path) -> Path:
    return Path(os.path.realpath(p))


# ----------------------------------------------------------------------------- discovery


def _is_container_child(d: Path, roots: list[Path]) -> bool:
    parent = d.parent
    return parent.name == "worktrees" and (
        parent.parent.name in CFG.CONTAINER_PARENTS or parent in roots
    )


def _has_git_within_two(d: Path) -> bool:
    if (d / ".git").exists():
        return True
    try:
        return any((c / ".git").exists() for c in d.iterdir() if c.is_dir())
    except OSError:
        return True  # cannot look: never call it an orphan


def discover(roots: list[Path]) -> tuple[set[Path], set[Path], set[Path]]:
    """Return (linked worktrees, orphan dirs, clones' main worktrees), all realpaths."""
    linked: set[Path] = set()
    orphans: set[Path] = set()
    mains: set[Path] = set()

    def walk(d: Path, depth: int) -> None:
        git = d / ".git"
        if git.is_file():
            linked.add(d)
        elif git.is_dir():
            mains.add(d)
        elif _is_container_child(d, roots) and not _has_git_within_two(d):
            orphans.add(d)
            return
        if depth >= CFG.WALK_DEPTH:
            return
        try:
            kids = sorted(c for c in d.iterdir() if c.is_dir() and not c.is_symlink())
        except OSError:
            return
        for c in kids:
            if c.name not in CFG.WALK_SKIP:
                walk(c, depth + 1)

    for r in roots:
        if r.is_dir():
            walk(r, 0)
    for clone in list(mains) + list(linked):
        cp = _git(clone, "worktree", "list", "--porcelain", check=False)
        if cp.returncode != 0:
            continue
        paths = [Path(ln[9:]) for ln in cp.stdout.splitlines() if ln.startswith("worktree ")]
        if paths:
            mains.add(_real(paths[0]))
        for p in paths[1:]:
            if p.is_dir():
                linked.add(_real(p))
    return {d for d in linked - mains if _is_linked_worktree(d)}, orphans, mains


def _is_linked_worktree(d: Path) -> bool:
    """A `.git` FILE also marks a submodule checkout; only a linked worktree has its own git dir
    beside the common one, and no superproject."""
    cp = _git(
        d,
        "rev-parse",
        "--path-format=absolute",
        "--git-dir",
        "--git-common-dir",
        "--show-superproject-working-tree",
        check=False,
    )
    lines = cp.stdout.splitlines()
    return cp.returncode == 0 and len(lines) == 2 and lines[0] != lines[1]


# ----------------------------------------------------------------------------- measurement


def _lsof_paths(name: str) -> list[Path]:
    """The path or paths an lsof name field may stand for.

    In a C locale lsof writes non-ASCII bytes as \\xNN and a backslash as two. It also appends
    notes such as " (deleted)", which cannot be told from a folder name, so both readings count."""
    esc = {b"\\": b"\\", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"f": b"\f", b"r": b"\r"}
    raw = re.sub(
        rb"\\(x[0-9a-fA-F]{2}|[\\btnfr])",
        lambda m: bytes.fromhex(m[1][1:].decode()) if len(m[1]) == 3 else esc[m[1]],
        os.fsencode(name),
    )
    full = os.fsdecode(raw)
    return [Path(p) for p in {full, re.sub(r" \([^()]*\)$", "", full)}]


def open_handles() -> list[tuple[int, Path]]:
    """Every (pid, path) lsof can see, cwd included. Raises Unknown if lsof cannot run."""
    if shutil.which("lsof") is None:
        raise Unknown("lsof not installed: cannot tell a live worktree from an idle one")
    try:
        cp = _run(["lsof", "-n", "-P", "-w", "-F", "pn"], check=False, timeout=CFG.LSOF_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise Unknown(f"lsof timed out after {CFG.LSOF_TIMEOUT_S}s") from exc
    if cp.returncode not in (0, 1) or not cp.stdout.strip():
        raise Unknown(f"lsof rc={cp.returncode} with no output: {cp.stderr.strip()[:300]}")
    out: list[tuple[int, Path]] = []
    pid = -1
    for ln in cp.stdout.splitlines():
        if ln.startswith("p"):
            pid = int(ln[1:])
        elif ln.startswith("n/"):
            out.extend((pid, p) for p in _lsof_paths(ln[1:]))
    return out


def busy_pids(path: Path, handles: list[tuple[int, Path]]) -> list[int]:
    return sorted({pid for pid, p in handles if p == path or path in p.parents})


def _parse_status(z: str) -> tuple[int, int, list[str]]:
    dirty = untracked = 0
    paths: list[str] = []
    parts = z.split("\0")
    i = 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if len(rec) < 4:
            continue
        code, p = rec[:2], rec[3:]
        if code == "??":
            untracked += 1
        else:
            dirty += 1
        if code[0] in "RC":
            i += 1  # the rename source follows as its own record
        paths.append(p)
    return dirty, untracked, paths


def _status(wt: Path) -> tuple[int, int, list[str]]:
    z = _git(wt, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    return _parse_status(z)


def _reflog_time(wt: Path, ref: str) -> float | None:
    """When the newest reflog entry was written (not the date of the commit it points at)."""
    cp = _git(wt, "log", "-g", "-1", "--date=unix", "--format=%gd", ref, "--", check=False)
    m = re.search(r"@\{(\d+)\}", cp.stdout)
    return float(m.group(1)) if cp.returncode == 0 and m else None


def _newest_mtime(d: Path) -> float | None:
    best: float | None = None
    stack = [d]
    while stack:
        cur = stack.pop()
        try:
            for c in cur.iterdir():
                st = c.lstat()
                best = st.st_mtime if best is None else max(best, st.st_mtime)
                if c.is_dir() and not c.is_symlink():
                    stack.append(c)
        except OSError:
            continue
    return best


def _repo_label(common_dir: Path) -> str:
    return (common_dir.parent if common_dir.name == ".git" else common_dir).name.removesuffix(
        ".git"
    )


def _origin_slug(wt: Path) -> str | None:
    cp = _git(wt, "remote", "get-url", "origin", check=False)
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", cp.stdout.strip())
    return m.group(1) if m else None


_PR_CACHE: dict[str, dict[str, str] | str] = {}


def open_prs(slug: str) -> dict[str, str] | str:
    """branch -> 'PR#N [labels]' for every open PR, fully paginated; or an UNKNOWN reason."""
    if slug not in _PR_CACHE:
        jq = '.[] | [.head.ref, (.number|tostring), ([.labels[].name]|join(","))] | @tsv'
        cp = (
            _run(
                [
                    "gh",
                    "api",
                    "--paginate",
                    f"repos/{slug}/pulls?state=open&per_page=100",
                    "--jq",
                    jq,
                ],
                check=False,
            )
            if shutil.which("gh")
            else None
        )
        if cp is None or cp.returncode != 0:
            _PR_CACHE[slug] = f"UNKNOWN ({'no gh' if cp is None else cp.stderr.strip()[:80]})"
        else:
            prs: dict[str, str] = {}
            for ln in cp.stdout.splitlines():
                ref, num, labels = (ln.split("\t") + ["", ""])[:3]
                prs[ref] = f"#{num}" + (f" [{labels}]" if labels else "")
            _PR_CACHE[slug] = prs
    return _PR_CACHE[slug]


def inspect_worktree(wt: Path) -> Entry:
    common = Path(
        _git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    )
    e = Entry(path=wt, kind="worktree", repo=_repo_label(common), common_dir=common)
    e.head = _git(wt, "rev-parse", "HEAD").stdout.strip()
    sym = _git(wt, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    e.branch = sym.stdout.strip() or None
    times = [
        t
        for t in (
            _reflog_time(wt, "HEAD"),
            _reflog_time(wt, f"refs/heads/{e.branch}") if e.branch else None,
        )
        if t
    ]
    if times:
        e.last_active, e.active_source = max(times), "reflog"
    else:
        e.last_active = float(_git(wt, "log", "-1", "--format=%ct").stdout.strip())
        e.active_source = "commit"
    e.dirty, e.untracked, e.status_paths = _status(wt)
    e.has_origin = _git(wt, "remote", "get-url", "origin", check=False).returncode == 0
    exclude = "--remotes=origin" if e.has_origin else "--remotes"
    e.unpushed = int(_git(wt, "rev-list", "--count", "HEAD", "--not", exclude).stdout.strip())
    keep_cfg = _git(wt, "config", "--get", "wtprune.keep", check=False).stdout.strip() == "true"
    e.keep = (wt / CFG.KEEP_MARKER).exists() or keep_cfg
    git_dir = Path(_git(wt, "rev-parse", "--path-format=absolute", "--git-dir").stdout.strip())
    if (git_dir / "locked").exists():
        e.error = "git worktree lock: never overridden"
    in_progress = (
        "rebase-merge",
        "rebase-apply",
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "BISECT_LOG",
    )
    if any((git_dir / n).exists() for n in in_progress) and not e.error:
        e.error = "rebase, merge, cherry-pick, revert or bisect in progress"
    slug = _origin_slug(wt)
    if slug is None:
        e.pr = "UNKNOWN (origin is not GitHub)"
    elif e.branch:
        prs = open_prs(slug)
        e.pr = prs if isinstance(prs, str) else prs.get(e.branch, "none")
    else:
        e.pr = "none (detached)"
    if _populated_submodules(wt) and not e.error:
        e.error = "populated submodules: needs a human to remove"
    return e


def _populated_submodules(wt: Path) -> list[str]:
    """Gitlinks checked out here: git refuses to remove those; uninitialized ones are fine."""
    if not (wt / ".gitmodules").exists():
        return []
    staged = _git(wt, "ls-files", "-s").stdout.splitlines()
    links = [ln.split("\t", 1)[1] for ln in staged if ln.startswith("160000 ")]
    return [p for p in links if (wt / p / ".git").exists()]


def inspect_orphan(d: Path, mains: set[Path]) -> Entry:
    owner = next((m for m in sorted(mains, key=lambda p: -len(p.parts)) if m in d.parents), None)
    e = Entry(path=d, kind="orphan-dir", repo=owner.name if owner else "no-repo")
    e.last_active, e.active_source = _newest_mtime(d), "mtime"
    e.keep = (d / CFG.KEEP_MARKER).exists()
    return e


def decide(e: Entry, now: float, args: argparse.Namespace) -> None:
    age_h = (now - e.last_active) / 3600 if e.last_active else None
    limit_h = (
        args.session_active_days * 24 if CFG.SESSION_MARK in f"{e.path}/" else args.active_hours
    )
    if e.error:
        e.action, e.reason = "skip", e.error
    elif e.busy_pids:
        e.action, e.reason = "skip", f"busy: open handles/cwd from pid {e.busy_pids[:5]}"
    elif e.keep and not args.override_keep:
        e.action, e.reason = "skip", f"{CFG.KEEP_MARKER} marker or wtprune.keep"
    elif age_h is None:
        e.action, e.reason = "skip", "UNKNOWN last activity"
    elif age_h < limit_h:
        e.action, e.reason = "skip", f"active {age_h:.1f}h ago ({e.active_source}) < {limit_h:g}h"
    else:
        e.action = "prune"
        e.reason = f"idle {age_h:.0f}h ({e.active_source})" + (
            "; keep marker OVERRIDDEN" if e.keep else ""
        )


# ----------------------------------------------------------------------------- destinations


class Dest(Protocol):
    label: str

    def put(self, stage: Path) -> None: ...

    def check(self, group: str, manifest: str) -> tuple[int, str]: ...


def _sha_cmd() -> list[str]:
    if shutil.which("sha256sum"):
        return ["sha256sum", "-c"]
    if shutil.which("shasum"):
        return ["shasum", "-a", "256", "-c"]
    raise Unknown("neither sha256sum nor shasum is installed")


@dataclass
class DirDest:
    base: Path
    label: str = ""

    def __post_init__(self) -> None:
        self.label = f"dir:{self.base}"

    def put(self, stage: Path) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, self.base / stage.name)

    def check(self, group: str, manifest: str) -> tuple[int, str]:
        cp = _run([*_sha_cmd(), manifest], cwd=self.base / group, check=False)
        return cp.returncode, cp.stdout + cp.stderr


@dataclass
class SshDest:
    host: str
    base: str
    label: str = ""

    def __post_init__(self) -> None:
        self.label = f"ssh:{self.host}:{self.base}"

    def put(self, stage: Path) -> None:
        """Stream each file over ssh. scp is not used: whether the remote path of scp goes
        through a shell depends on its version, so one quoting cannot be right for both."""
        target = f"{self.base}/{stage.name}"
        # mkdir without -p on the last level fails if it exists: never overwrite a backup
        mkdir = f"mkdir -p {shlex.quote(self.base)} && mkdir {shlex.quote(target)}"
        _run(["ssh", *CFG.SSH_OPTS, self.host, mkdir])
        for f in sorted(stage.iterdir()):
            cmd = f"cat > {shlex.quote(target + '/' + f.name)}"
            with f.open("rb") as data:
                cp = subprocess.run(
                    ["ssh", *CFG.SSH_OPTS, self.host, cmd],
                    stdin=data,
                    capture_output=True,
                    timeout=86400,
                )
            if cp.returncode != 0:
                err = cp.stderr.decode(errors="replace").strip()
                raise RuntimeError(f"{self.label}: copying {f.name} rc={cp.returncode}: {err}")

    def check(self, group: str, manifest: str) -> tuple[int, str]:
        cmd = f"cd {shlex.quote(self.base + '/' + group)} && sha256sum -c {shlex.quote(manifest)}"
        cp = _run(["ssh", *CFG.SSH_OPTS, self.host, cmd], check=False, timeout=3600)
        return cp.returncode, cp.stdout + cp.stderr


def parse_dest(spec: str) -> Dest:
    kind, _, rest = spec.partition(":")
    if kind == "dir" and rest:
        return DirDest(Path(rest).expanduser())
    if kind == "ssh" and ":" in rest:
        host, _, base = rest.partition(":")
        if not host or host.startswith("-"):  # ssh would read it as an option
            raise SystemExit(f"--dest has no usable ssh host: {spec!r}")
        if base.startswith("~"):  # quoted on the remote side, so it would not expand
            raise SystemExit(f"--dest ssh path: use an absolute or home-relative path: {spec!r}")
        return SshDest(host, base)
    raise SystemExit(f"--dest must be dir:<path> or ssh:<host>:<path>, got {spec!r}")


def verify_at_dest(dest: Dest, group: str, files: list[str]) -> None:
    """sha256sum -c at the destination must pass every file, and the wrong-sum control must fail."""
    rc, out = dest.check(group, "MANIFEST.txt")
    ok = [f for f in files if re.search(rf"^{re.escape(f)}: OK$", out, re.M)]
    if rc != 0 or len(ok) != len(files):
        raise RuntimeError(
            f"{dest.label}/{group}: sha256sum -c rc={rc}, {len(ok)}/{len(files)} OK\n{out[-800:]}"
        )
    rc, out = dest.check(group, CFG.CONTROL_NAME)
    if rc == 0 or "FAILED" not in out:
        raise RuntimeError(
            f"{dest.label}/{group}: negative control did not report a mismatch "
            f"(rc={rc}); the checker cannot be trusted\n{out[-400:]}"
        )


# ----------------------------------------------------------------------------- rescue + backup


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rescue(e: Entry, name: str, stamp: str, stage: Path) -> None:
    """Pin commits that are on no origin ref. Never pushes to a branch name, only rescue/*.

    A detached HEAD is always pinned: no local branch holds it, and the remote-tracking ref that
    seems to may be stale."""
    assert e.common_dir and e.head
    if e.branch and not e.unpushed:
        return
    if not e.has_origin:
        bundle = stage / f"{name}.bundle"
        _git(e.path, "bundle", "create", str(bundle), "HEAD")
        e.rescue = f"bundle {bundle.name}"
        return
    ref = f"refs/heads/{CFG.RESCUE_PREFIX}{stamp}/{name}-{e.head[:8]}"
    assert ref.startswith("refs/heads/rescue/"), ref
    _git(e.path, "push", "origin", f"{e.head}:{ref}")
    seen = _git(e.path, "ls-remote", "origin", ref).stdout.split()
    if not seen or seen[0] != e.head:
        raise RuntimeError(f"ls-remote {ref} = {seen[:1]}, want {e.head}")
    e.rescue = f"origin {ref} @ {e.head[:12]}"


def _excluded(name: str) -> Callable[[tarfile.TarInfo], tarfile.TarInfo | None]:
    def keep(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(tarinfo.name).relative_to(name).parts  # the worktree's own name is exempt
        return None if CFG.BACKUP_EXCLUDE & set(parts) else tarinfo

    return keep


def _info_text(e: Entry) -> str:
    wt = e.path
    last = _git(wt, "log", "-1", "--format=%H %ci %s").stdout.strip()
    status = _git(wt, "status", "--porcelain=v1", "--untracked-files=all").stdout
    diff = _git(wt, "diff", "HEAD", "--binary").stdout
    staged = _git(wt, "diff", "--cached", "--binary").stdout
    return (
        f"path: {wt}\nclone: {e.common_dir}\nrepo: {e.repo}\nbranch: {e.branch or '(detached)'}\n"
        f"head: {e.head}\npr: {e.pr}\nrescue: {e.rescue}\nlast commit: {last}\n"
        f"last active: {e.last_active} ({e.active_source})\n\n## git status\n{status}\n"
        f"## git diff HEAD\n{diff}\n## git diff --cached\n{staged}"
    )


def _members(e: Entry) -> dict[str, bool]:
    """Relative path -> whether regenerable folders are left out of it.

    Whatever git reports as modified or untracked is backed up whole, even under a folder named
    build or dist. Only the ignored extras are filtered."""
    members: dict[str, bool] = {}
    for pat in CFG.BACKUP_IGNORED:
        members |= {str(m.relative_to(e.path)): True for m in e.path.glob(pat)}
    for p in e.status_paths:
        if (e.path / p).exists() or (e.path / p).is_symlink():
            members[p] = False
    return members


def _fingerprint(e: Entry) -> dict[str, tuple[int, int]]:
    """Size and mtime of everything a backup of this entry holds, to spot later changes."""
    if e.kind == "worktree":
        e.status_paths = _status(e.path)[2]
        members = _members(e)
    else:
        members = {".": False}
    seen: dict[str, tuple[int, int]] = {}
    for rel, filtered in members.items():
        stack = [e.path / rel]
        while stack:
            cur = stack.pop()
            relative = cur.relative_to(e.path)
            if filtered and CFG.BACKUP_EXCLUDE & set(relative.parts):
                continue
            st = cur.lstat()
            if cur.is_dir() and not cur.is_symlink():
                stack.extend(cur.iterdir())
            else:
                seen[str(relative)] = (st.st_size, st.st_mtime_ns)
    return seen


def backup(e: Entry, name: str, stage: Path) -> Path:
    out = stage / f"{name}.tar.gz"
    e.fingerprint = _fingerprint(e)  # taken first, so a write during the tar is noticed
    with tarfile.open(out, "w:gz") as tar:
        if e.kind == "orphan-dir":
            tar.add(e.path, arcname=name)
        else:
            for rel, filtered in sorted(_members(e).items()):
                tar.add(
                    e.path / rel,
                    arcname=f"{name}/{rel}",
                    filter=_excluded(name) if filtered else None,
                )
            data = _info_text(e).encode("utf-8", "surrogateescape")
            ti = tarfile.TarInfo(f"{name}/WORKTREE-INFO.txt")
            ti.size, ti.mtime = len(data), int(time.time())
            tar.addfile(ti, io.BytesIO(data))
    e.archive = out.name
    return out


def remove(e: Entry, handles: list[tuple[int, Path]]) -> None:
    pids = busy_pids(e.path, handles)
    if pids:
        raise RuntimeError(f"became busy before removal (pid {pids[:5]})")
    if e.kind == "worktree":
        assert e.common_dir
        if e.active_source == "reflog" and (_reflog_time(e.path, "HEAD") or 0) > (
            e.last_active or 0
        ):
            raise RuntimeError("new reflog entry since inventory: someone is using it")
        if _git(e.path, "rev-parse", "HEAD").stdout.strip() != e.head:
            raise RuntimeError("HEAD moved since inventory: someone is using it")
    if _fingerprint(e) != e.fingerprint:
        raise RuntimeError("files changed since the backup: someone is using it")
    if e.kind == "worktree":
        _run(["git", "--git-dir", str(e.common_dir), "worktree", "remove", "--force", str(e.path)])
    else:
        shutil.rmtree(e.path)
    if e.path.exists():
        raise RuntimeError("still on disk after removal")


# ----------------------------------------------------------------------------- run


def free_bytes(roots: list[Path]) -> dict[str, int]:
    seen: dict[int, str] = {}
    for r in roots:
        if r.exists():
            seen.setdefault(os.stat(r).st_dev, str(r))
    return {path: shutil.disk_usage(path).free for path in seen.values()}


def _gib(n: int) -> str:
    return f"{n / 2**30:.1f} GiB"


def _unique_names(entries: list[Entry]) -> dict[Path, str]:
    names: dict[Path, str] = {}
    used: set[tuple[str, str]] = set()
    for e in entries:
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", e.path.name).strip("-") or "dir"
        name, n = base, 2
        while (e.repo, name) in used:
            name, n = f"{base}-{n}", n + 1
        used.add((e.repo, name))
        names[e.path] = name
    return names


def inventory(roots: list[Path], args: argparse.Namespace) -> list[Entry]:
    linked, orphans, mains = discover(roots)
    handles = open_handles()
    now = time.time()
    entries: list[Entry] = []
    for wt in sorted(linked):
        try:
            e = inspect_worktree(wt)
        except (RuntimeError, ValueError) as exc:
            e = Entry(path=wt, kind="worktree", repo="?", error=f"UNKNOWN git state: {exc}"[:300])
        entries.append(e)
    entries += [inspect_orphan(d, mains) for d in sorted(orphans)]
    everything = linked | orphans | mains
    for e in entries:
        nested = sorted(p for p in everything if e.path in p.parents)
        if nested and not e.error:
            e.error = (
                f"contains {len(nested)} nested checkout(s), e.g. {nested[0]}: prune those first"
            )
        e.busy_pids = busy_pids(e.path, handles)
        decide(e, now, args)
    return entries


def print_table(entries: list[Entry]) -> None:
    print(
        f"{'action':6} | {'kind':10} | {'dirty':>5} | {'untr':>4} | {'unpush':>6} | {'pr':14} | "
        "reason | path"
    )
    print(
        "-" * 6 + "-+-" + "-" * 10 + "-+-------+------+--------+-" + "-" * 14 + "-+--------+------"
    )
    for e in entries:
        unp = "-" if e.unpushed is None else str(e.unpushed)
        print(
            f"{e.action:6} | {e.kind:10} | {e.dirty:>5} | {e.untracked:>4} | {unp:>6} | "
            f"{e.pr[:14]:14} | {e.reason} | {e.path}"
        )


def apply(entries: list[Entry], dest: Dest, run_dir: Path) -> int:
    stamp = time.strftime("%Y%m%d", time.gmtime())
    todo = [e for e in entries if e.action == "prune"]
    names = _unique_names(todo)
    errors = 0
    for repo in sorted({e.repo for e in todo}):
        group = [e for e in todo if e.repo == repo]
        stage = run_dir / f"{repo}-worktrees-{stamp}-{time.strftime('%H%M%S', time.gmtime())}"
        stage.mkdir(parents=True)
        ready: list[Entry] = []
        for e in group:
            try:
                if e.kind == "worktree":
                    rescue(e, names[e.path], stamp, stage)
                backup(e, names[e.path], stage)
                ready.append(e)
            except (RuntimeError, OSError, AssertionError) as exc:
                e.action, e.error, errors = "error", f"rescue/backup: {exc}"[:500], errors + 1
                print(f"[ERROR] {e.path}: {e.error}")
        files = sorted(p.name for p in stage.iterdir())
        (stage / "MANIFEST.txt").write_text(
            "".join(f"{_sha256(stage / f)}  {f}\n" for f in files), encoding="utf-8", newline="\n"
        )
        try:
            if not files:
                raise RuntimeError("nothing was backed up")
            # negative control: a deliberately wrong sum the destination's checker must reject
            (stage / CFG.CONTROL_NAME).write_text(
                f"{'0' * 64}  {files[0]}\n", encoding="utf-8", newline="\n"
            )
            dest.put(stage)
            verify_at_dest(dest, stage.name, files)
            print(
                f"[OK] {dest.label}/{stage.name}: {len(files)} files sha256-verified at the "
                "destination; negative control reported a mismatch"
            )
        except (RuntimeError, OSError, Unknown, subprocess.TimeoutExpired) as exc:
            for e in ready:
                e.action, e.error = "error", f"backup not verified: {exc}"[:500]
            print(f"[ERROR] {repo}: backup not verified, removing nothing: {exc}")
            errors += 1
            continue
        handles = open_handles()
        for e in ready:
            try:
                remove(e, handles)
                e.action = "pruned"
            except (RuntimeError, OSError) as exc:
                e.action, e.error, errors = "error", f"remove: {exc}"[:500], errors + 1
                print(f"[ERROR] {e.path}: {e.error}")
        for f in stage.glob("*"):
            if f.name not in ("MANIFEST.txt",):
                f.unlink()  # verified at the destination; MANIFEST stays as the local record
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", action="append", required=True, help="dir to inventory (repeatable)")
    ap.add_argument("--apply", action="store_true", help="really rescue, back up and remove")
    ap.add_argument(
        "--dest",
        help="dir:<path> or ssh:<host>:<path>, e.g. ssh:backup.example.com:/srv/backups/wt",
    )
    ap.add_argument("--override-keep", action="store_true", help="prune despite a keep marker (logged)")
    ap.add_argument("--active-hours", type=float, default=CFG.ACTIVE_HOURS)
    ap.add_argument("--session-active-days", type=float, default=CFG.SESSION_ACTIVE_DAYS)
    ap.add_argument("--state-dir", type=Path, default=CFG.STATE_DIR)
    ap.add_argument("--json", action="store_true", help="print the run record as JSON")
    args = ap.parse_args(argv)
    if args.apply and not args.dest:
        ap.error("--apply needs --dest")
    roots = [_real(Path(r).expanduser()) for r in args.root]
    try:
        dest = parse_dest(args.dest) if args.apply else None
    except SystemExit as exc:
        ap.error(str(exc))  # a bad --dest is a usage error: exit 2
    before = free_bytes(roots)
    try:
        entries = inventory(roots, args)
    except Unknown as exc:
        print(f"[UNKNOWN] {exc}; nothing changed")
        return EXIT_UNKNOWN
    print_table(entries)
    for e in entries:
        if e.action == "prune" and e.keep:
            print(f"[WARN] --override-keep: will prune {e.path} despite {CFG.KEEP_MARKER}")
    n_prune = sum(e.action == "prune" for e in entries)
    errors = 0
    run_dir = args.state_dir / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    if not args.apply:
        print(
            f"[DRY-RUN] {n_prune} of {len(entries)} would be pruned; nothing changed. "
            "Re-run with --apply --dest ... to act."
        )
    else:
        assert dest
        if isinstance(dest, DirDest):
            target = _real(dest.base)
            for e in entries:
                if e.action == "prune" and (target == e.path or e.path in target.parents):
                    print(f"[ERROR] --dest is inside {e.path}, which would be pruned; nothing changed")
                    return EXIT_USAGE
        run_dir.mkdir(parents=True)
        try:
            errors = apply(entries, dest, run_dir)
        except Unknown as exc:
            print(f"[UNKNOWN] {exc}")
            return EXIT_UNKNOWN
    after = free_bytes(roots)
    for path, free in before.items():
        print(f"[df] {path}: free {_gib(free)} -> {_gib(after.get(path, free))}")
    record = {
        "apply": args.apply,
        "dest": args.dest,
        "override_keep": args.override_keep,
        "df_before": before,
        "df_after": after,
        "entries": [
            {**asdict(e), "status_paths": len(e.status_paths), "fingerprint": len(e.fingerprint)}
            for e in entries
        ],
    }
    if args.apply:
        (run_dir / "run.json").write_text(
            json.dumps(record, default=str, indent=1), encoding="utf-8"
        )
        print(f"[log] {run_dir / 'run.json'}")
    if args.json:
        print(json.dumps(record, default=str))
    pruned = sum(e.action == "pruned" for e in entries)
    if args.apply:
        print(f"[{'OK' if not errors else 'ERROR'}] pruned {pruned}, errors {errors}")
    return EXIT_ERRORS if errors else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
