"""One git worktree per worker, plus the integration tree.

Worktrees isolate the filesystem, which is what stops two workers from writing
the same file. They do not isolate git's own state: the stash stack, the ref
namespace and the reflog are shared by every worktree of a repository, so one
worker can pop another's stashed changes. This harness never calls ``git stash``
and each worker gets its own ``TMPDIR``, because the shared-tmp collision is the
same class of bug one layer down.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


class Worktrees:
    def __init__(self, repo: Path, root: Path):
        self.repo = Path(repo).resolve()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # git worktree add takes the repo's own locks

    def create(self, name: str) -> Path:
        path = self.root / name
        with self._lock:
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
            git(self.repo, "worktree", "prune", check=False)
            subprocess.run(
                ["git", "-C", str(self.repo), "worktree", "add", "--detach", str(path), "HEAD"],
                capture_output=True,
                text=True,
                check=True,
            )
        return path

    def remove(self, path: Path) -> None:
        subprocess.run(
            ["git", "-C", str(self.repo), "worktree", "remove", "--force", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        shutil.rmtree(path, ignore_errors=True)

    def env(self, path: Path) -> dict:
        """A worker's environment: its own import root, its own temp dir, no inherited git env."""
        path = Path(path)
        tmp = path / ".tmp"
        tmp.mkdir(exist_ok=True)
        env = dict(os.environ)
        # a src/ layout is not importable from the repo root, and an editable install
        # would otherwise shadow the worktree copy, so the source root goes first
        roots = [str(path)]
        for name in ("src", "lib"):
            candidate = path / name
            if candidate.is_dir():
                roots.insert(0, str(candidate))
        env["PYTHONPATH"] = os.pathsep.join(roots)
        env["TMPDIR"] = str(tmp)
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
            env.pop(key, None)
        return env

    def commit_all(self, path: Path, message: str) -> None:
        git(path, "add", "-A", check=False)
        subprocess.run(
            [
                "git", "-C", str(path),
                "-c", "user.name=swarmtest",
                "-c", "user.email=swarmtest@localhost",
                "commit", "-m", message,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
