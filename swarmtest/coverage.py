"""Measuring what a repo's own suite covers, before and after the swarm touches it.

The unit is a module, because the study question is "which modules are worst
covered and did the swarm move them", not "did the repo total tick up". The
numbers come from coverage.py's own JSON report, run with branch coverage on,
so a stranger can reproduce them with one command.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ModuleCoverage:
    module: str
    statements: int
    covered: int
    missing_lines: int
    branches: int
    missed_branches: int
    percent: float

    def as_dict(self) -> dict:
        return {
            "module": self.module,
            "statements": self.statements,
            "covered": self.covered,
            "missing_lines": self.missing_lines,
            "branches": self.branches,
            "missed_branches": self.missed_branches,
            "percent": round(self.percent, 1),
        }


@dataclass
class CoverageReport:
    total_percent: float
    statements: int
    covered: int
    modules: dict

    def worst(self, minimum_statements: int = 40, limit: int = 10) -> list:
        rows = [m for m in self.modules.values() if m.statements >= minimum_statements]
        return sorted(rows, key=lambda m: m.percent)[:limit]

    def as_dict(self) -> dict:
        return {
            "total_percent": round(self.total_percent, 1),
            "statements": self.statements,
            "covered": self.covered,
            "modules": {name: m.as_dict() for name, m in self.modules.items()},
        }


def measure(
    repo: Path,
    package: str,
    pytest_args=None,
    env: dict | None = None,
    timeout: float = 900.0,
    extra_args=(),
) -> CoverageReport:
    """Run the repo's own suite under branch coverage and parse the per-module report."""
    repo = Path(repo)
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as handle:
        out = Path(handle.name)
    command = [
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        f"--cov={package}", "--cov-branch", f"--cov-report=json:{out}",
    ]
    command.extend(extra_args)
    if pytest_args:
        command.extend(pytest_args)
    proc = subprocess.run(
        command, cwd=str(repo), capture_output=True, text=True,
        timeout=timeout, env=env or None,
    )
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError(
            "coverage report was not written; is pytest-cov installed?\n"
            f"pytest said:\n{(proc.stdout or '')[-2000:]}\n{(proc.stderr or '')[-2000:]}"
        )
    data = json.loads(out.read_text())
    out.unlink(missing_ok=True)

    modules = {}
    for name, info in data["files"].items():
        summary = info["summary"]
        modules[name] = ModuleCoverage(
            module=name,
            statements=summary["num_statements"],
            covered=summary["covered_lines"],
            missing_lines=summary["missing_lines"],
            branches=summary.get("num_branches", 0),
            missed_branches=summary.get("missing_branches", 0),
            percent=summary["percent_covered"],
        )
    totals = data["totals"]
    return CoverageReport(
        total_percent=totals["percent_covered"],
        statements=totals["num_statements"],
        covered=totals["covered_lines"],
        modules=modules,
    )


def diff(before: CoverageReport, after: CoverageReport) -> dict:
    """Per-module change, plus the total. Positive means more covered."""
    changes = {}
    for name, module in after.modules.items():
        old = before.modules.get(name)
        changes[name] = {
            "before": round(old.percent, 1) if old else None,
            "after": round(module.percent, 1),
            "delta_percent": round(module.percent - old.percent, 1) if old else None,
            "statements": module.statements,
            "covered_before": old.covered if old else None,
            "covered_after": module.covered,
        }
    return {
        "total_before": round(before.total_percent, 1),
        "total_after": round(after.total_percent, 1),
        "total_delta": round(after.total_percent - before.total_percent, 1),
        "statements_before": before.statements,
        "statements_after": after.statements,
        "modules": changes,
    }
