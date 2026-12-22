"""The control: one agent, sequential, no queue, no gates, no retries.

Every gated number in the study is only interesting next to this. The baseline
asks the same model for the same tests on the same functions, one after another,
and keeps whatever comes back. It never runs pytest on what it wrote, so a broken
test stays in the tree and a tautology counts as a success, which is exactly what
a single agent in a loop does by default.

If the gated swarm and this control land in the same place, the coordination
bought nothing, and that is a result worth publishing rather than a failure.
"""

from __future__ import annotations

import ast
import json
import time
from pathlib import Path

from .classify import classify
from .coverage import measure
from .model import TestRequest
from .mutate import score as mutation_score
from .source import context_for, find_node
from .swarm import discover_functions
from .verify import run_pytest
from .worktree import Worktrees


def _source(target: Path, ticket) -> str:
    path = Path(target) / ticket.file
    text = path.read_text()
    node = find_node(ast.parse(text), ticket.function)
    return (ast.get_source_segment(text, node) or "") if node is not None else ""


def run_baseline(
    target,
    scratch,
    backend,
    package=None,
    modules=(),
    pytest_args=(),
    mutation_limit: int = 4,
    limit: int | None = None,
    resume: bool = False,
    stop_after: int | None = None,
) -> dict:
    started = time.time()
    target = Path(target)
    scratch = Path(scratch) / "baseline"
    scratch.mkdir(parents=True, exist_ok=True)
    worktrees = Worktrees(target, scratch / "worktrees")
    existing_tree = scratch / "worktrees" / "baseline"
    if resume and existing_tree.exists():
        tree = existing_tree  # keep the files an earlier chunk wrote
    else:
        tree = worktrees.create("baseline")
    env = worktrees.env(tree)

    tickets = [t for t in discover_functions(target) if not modules or t.module in modules]
    if limit:
        tickets = tickets[:limit]

    kept, failed, calls = [], [], 0
    done_at_start = sum(1 for t in tickets if (tree / (f"tests/test_{t.module.replace('.', '_')}__"
                                                      f"{t.function.replace('.', '_')}.py")).exists())
    budget = None if stop_after is None else done_at_start + stop_after
    for ticket in tickets:
        if budget is not None and len(kept) + len(failed) >= budget:
            break
        rel = (f"tests/test_{ticket.module.replace('.', '_')}__"
               f"{ticket.function.replace('.', '_')}.py")
        if resume and (tree / rel).exists():
            kept.append((ticket, rel))  # already written in an earlier chunk
            continue
        calls += 1
        try:
            code = backend.write_tests(TestRequest(
                worktree=tree, module=ticket.module, function=ticket.function,
                source=_source(target, ticket),
                context=context_for((Path(target) / ticket.file).read_text(), ticket.function),
            ))
        except Exception as exc:  # a control that dies on the first bad reply is not a control
            failed.append({"key": ticket.key, "error": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        path = tree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code)
        kept.append((ticket, rel))

    verdicts = {rel: classify((tree / rel).read_text()) for _, rel in kept}
    kills = {}
    for ticket, rel in kept:
        try:
            result = mutation_score(tree, ticket.file, ticket.function, rel, env=env,
                                    limit=mutation_limit, extra_args=pytest_args)
            kills[ticket.key] = round(result.rate, 3) if result.total else None
        except Exception:
            kills[ticket.key] = None

    # The same command the gated arm's finalize uses: the files this arm wrote, not the
    # whole test directory (which includes the target repo's own suite).
    own_files = [rel for _, rel in kept]
    suite = run_pytest(tree, own_files, env=env, extra_args=pytest_args) if own_files else None
    coverage = None
    if package:
        try:
            report = measure(tree, package)
            coverage = {"total_after": round(report.total_percent, 1),
                        "statements": report.statements, "covered": report.covered}
        except Exception as exc:
            coverage = {"error": f"{type(exc).__name__}: {exc}"[:300]}

    stats = backend.stats() if hasattr(backend, "stats") else {}
    per_file = []
    for ticket, rel in kept:
        verdict = verdicts.get(rel)
        per_file.append({"key": ticket.key, "test_file": rel, "verdict": verdict,
                         "kill_rate": kills.get(ticket.key)})
    log = scratch / "events.jsonl"
    with log.open("a") as handle:
        for ticket, rel in kept:
            handle.write(json.dumps({"event": "kept", "ticket": ticket.key, "test_file": rel,
                                     "verdict": verdicts.get(rel),
                                     "kill_rate": kills.get(ticket.key)}) + "\n")
        for failure in failed:
            handle.write(json.dumps({"event": "failed", **failure}) + "\n")
        handle.write(json.dumps({"event": "suite", "passed": bool(suite.passed) if suite else False,
                                 "files": own_files}) + "\n")
    report = {
        "ablation": "baseline",
        "counts": {"merged": len(kept), "failed": len(failed)},
        "model_calls": calls,
        "duplicate_claims": 0,
        "wall_seconds": round(time.time() - started, 1),
        "kept_files": len(kept),
        "substantive": sum(1 for v in verdicts.values() if v == "substantive"),
        "tautological": sum(1 for v in verdicts.values() if v == "tautological"),
        "unclear": sum(1 for v in verdicts.values() if v == "unclear"),
        "kill_rates": kills,
        "coverage": coverage,
        "requests": stats.get("requests"),
        "rate_limited": stats.get("rate_limited"),
        "waited_seconds": stats.get("waited_seconds"),
        "stopped_reason": "",
        "final_suite_passed": bool(suite.passed) if suite else False,
        "final_files": own_files,
        "files": per_file,
        "model": getattr(backend, "model", None),
        "backend": getattr(backend, "name", "?"),
        "target": str(target),
        "events": str(log),
        "failures": failed,
    }
    (scratch / "report.json").write_text(json.dumps(report, indent=2))
    return report
