"""Running the same study with each gate switched off, and tabulating what each one buys.

One command per configuration, the same targets, the same backend. The point is
not that the gates help; it is to find out whether they do. A gate that earns
nothing on real code is a negative result worth publishing, not something to
quietly drop from the table.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .baseline import run_baseline
from .classify import classify
from .coverage import measure
from .swarm import RunConfig, Swarm


@dataclass
class Ablation:
    name: str
    atomic_claims: bool = True
    integration_gate: bool = True
    mutation: bool = True
    baseline: bool = False


ABLATIONS = (
    Ablation("baseline", baseline=True),
    Ablation("full"),
    Ablation("no-claim-atomicity", atomic_claims=False),
    Ablation("no-integration-gate", integration_gate=False),
    Ablation("no-mutation-gate", mutation=False),
    # The reviewer's arm: per-file pytest and retries on, both gates off. This is the
    # honest single agent, and the only arm that separates "retries" from "gates".
    Ablation("no-gates", mutation=False, integration_gate=False),
)


def run_ablation(
    target: Path,
    scratch: Path,
    backend,
    ablation: Ablation,
    package: str | None = None,
    modules=(),
    workers: int = 3,
    max_retries: int = 3,
    mutation_limit: int = 4,
    flaky_check: bool = True,
    pytest_args=(),
    limit: int | None = None,
    resume: bool = False,
    stop_after: int | None = None,
) -> dict:
    config = RunConfig(
        target=Path(target),
        scratch=Path(scratch) / ablation.name,
        backend=backend,
        workers=workers,
        max_retries=max_retries,
        mutation=ablation.mutation,
        mutation_limit=mutation_limit,
        atomic_claims=ablation.atomic_claims,
        integration_gate=ablation.integration_gate,
        only_modules=tuple(modules),
        limit=limit,
        flaky_check=flaky_check,
        pytest_args=tuple(pytest_args),
        resume=resume,
        stop_after=stop_after,
    )
    swarm = Swarm(config)
    report = swarm.run()

    events = [json.loads(line) for line in open(report["events"]) if line.strip()]
    claims = Counter(event["ticket"] for event in events if event["event"] == "claim")
    retries = sum(ticket["attempts"] for ticket in report["tickets"])
    # A second claim on a ticket is usually a legitimate retry. It is only a duplicate
    # when the queue lets two workers take the same ticket, which is the racy arm.
    duplicates = 0
    if not ablation.atomic_claims:
        duplicates = max(sum(count - 1 for count in claims.values() if count > 1) - retries, 0)

    # only the files this arm wrote: the integration tree is a checkout of the repo,
    # so globbing its tests directory would count the repo's own suite as ours
    tree = Path(report["scratch"]) / "worktrees" / "integration"
    kept = sorted({ticket["test_file"] for ticket in report["tickets"] if ticket.get("test_file")})
    verdicts = {}
    for rel in kept:
        path = tree / rel
        if path.exists():
            verdicts[rel] = classify(path.read_text())

    coverage = None
    if package:
        try:
            after = measure(Path(report["scratch"]) / "worktrees" / "integration", package,
                            extra_args=pytest_args)
            coverage = {"total_after": round(after.total_percent, 1),
                        "statements": after.statements,
                        "covered": after.covered}
        except Exception as exc:  # coverage is evidence, not a reason to lose the run
            coverage = {"error": f"{type(exc).__name__}: {exc}"[:300]}

    invariants = report.get("invariants") or []
    row = {
        "ablation": ablation.name,
        "counts": report["counts"],
        # real calls this run, not claims replayed from the log of an earlier chunk
        "model_calls": getattr(backend, "calls", sum(1 for e in events if e["event"] == "claim")),
        "duplicate_claims": duplicates,
        "retries": retries,
        "wall_seconds": report["duration_s"],
        "kept_files": len(kept),
        "substantive": sum(1 for v in verdicts.values() if v == "substantive"),
        "tautological": sum(1 for v in verdicts.values() if v == "tautological"),
        "unclear": sum(1 for v in verdicts.values() if v == "unclear"),
        "kill_rates": {
            ticket["key"]: ticket["kill_rate"]
            for ticket in report["tickets"]
            if ticket.get("kill_rate") is not None
        },
        "coverage": coverage,
        "requests": (report.get("rate_limits") or {}).get("requests"),
        "rate_limited": (report.get("rate_limits") or {}).get("rate_limited"),
        "waited_seconds": (report.get("rate_limits") or {}).get("waited_seconds"),
        "stopped_reason": report.get("stopped_reason") or "",
        "final_suite_passed": report["final_suite_passed"],
        "report": report,
    }
    if invariants:
        # A run that cannot produce a wrong number is worth more than a fixed bug:
        # withhold every figure rather than print one nobody should quote.
        row["numbers_valid"] = False
        row["invalid_reason"] = "; ".join(invariants)
        for key in ("counts", "model_calls", "kept_files", "substantive", "tautological",
                    "kill_rates", "coverage", "duplicate_claims", "retries", "wall_seconds"):
            row[key] = None
    return row


def render_table(rows: list) -> str:
    header = (f"{'ablation':<22}{'merged':>7}{'quar':>6}{'calls':>7}{'429s':>6}{'dup':>5}"
              f"{'wall s':>8}{'retry':>6}{'kept':>6}{'subst':>7}{'taut':>6}{'suite':>7}")
    lines = [header, "-" * len(header)]
    for row in rows:
        if row.get("numbers_valid") is False:
            lines.append(f"{row['ablation']:<22}INVALID: {row['invalid_reason']}")
            continue
        lines.append(
            f"{row['ablation']:<22}{row['counts'].get('merged', 0):>7}"
            f"{row['counts'].get('quarantined', 0):>6}{row['model_calls']:>7}"
            f"{(row.get('rate_limited') or 0):>6}{row['duplicate_claims']:>5}{row['wall_seconds']:>8}"
            f"{row.get('retries', 0):>6}"
            f"{row['kept_files']:>6}{row['substantive']:>7}{row['tautological']:>6}"
            f"{('PASS' if row['final_suite_passed'] else 'FAIL'):>7}"
        )
    return "\n".join(lines)


def run_study(target, scratch, backend_factory, ablations=ABLATIONS, package=None,
              modules=(), workers=3, mutation_limit=4, flaky_check=True,
              pytest_args=(), limit=None, resume=False, stop_after=None) -> dict:
    rows = []
    for ablation in ablations:
        if ablation.baseline:
            rows.append(run_baseline(
                target=target, scratch=scratch, backend=backend_factory(ablation),
                package=package, modules=modules, pytest_args=pytest_args,
                mutation_limit=mutation_limit, limit=limit, resume=resume,
                stop_after=stop_after,
            ))
            continue
        rows.append(run_ablation(
            target=target, scratch=scratch, backend=backend_factory(ablation),
            ablation=ablation, package=package, modules=modules,
            workers=workers, mutation_limit=mutation_limit, flaky_check=flaky_check,
            pytest_args=pytest_args, limit=limit, resume=resume, stop_after=stop_after,
        ))
    return {"target": str(target), "modules": list(modules), "rows": rows, "table": render_table(rows)}
