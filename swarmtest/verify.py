"""Running pytest and deciding what the output means.

Two checks, and the cheap one comes first: a file that never names the function
it was asked to test is rejected without spending a pytest run on it, which is
the hallucinated-function failure from the thread. Everything else is the exit
code of a real pytest process in the worker's own worktree.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class VerifyResult:
    passed: bool
    returncode: int
    output: str
    duration: float

    def tail(self, lines: int = 25) -> str:
        return "\n".join(self.output.strip().splitlines()[-lines:])


def mentions(code: str, function: str) -> bool:
    """Cheap existence gate: the test has to name the thing it claims to test."""
    name = function.rsplit(".", 1)[-1]
    return re.search(rf"\b{re.escape(name)}\b", code) is not None


def run_pytest(worktree: Path, targets, env: dict | None = None, timeout: float = 180.0,
               extra_args=()) -> VerifyResult:
    worktree = Path(worktree)
    targets = [str(t) for t in targets]
    command = [
        sys.executable, "-m", "pytest", "-q", "--tb=short", "--disable-warnings",
        "-p", "no:cacheprovider", *extra_args, *targets,
    ]
    run_env = env or dict(os.environ)
    run_env.setdefault("PYTHONPATH", str(worktree))
    # plugin deprecation warnings print after the failure summary and bury it
    run_env.setdefault("PYTHONWARNINGS", "ignore")
    started = time.time()
    try:
        proc = subprocess.run(
            command, cwd=str(worktree), capture_output=True, text=True,
            timeout=timeout, env=run_env,
        )
    except subprocess.TimeoutExpired as exc:
        return VerifyResult(
            passed=False,
            returncode=124,
            output=f"pytest timed out after {timeout}s\n{exc.stdout or ''}\n{exc.stderr or ''}",
            duration=time.time() - started,
        )
    return VerifyResult(
        passed=proc.returncode == 0,
        returncode=proc.returncode,
        output=(proc.stdout or "") + (proc.stderr or ""),
        duration=time.time() - started,
    )


def run_pytest_code(worktree: Path, code: str, rel_path: str, env: dict | None = None,
                    timeout: float = 180.0) -> VerifyResult:
    """Write a candidate file into a worktree and run just it."""
    target = Path(worktree) / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code)
    return run_pytest(worktree, [rel_path], env=env, timeout=timeout)
