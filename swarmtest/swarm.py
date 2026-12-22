"""The swarm: a coordinator, N workers, and the gates that decide what survives.

Flow per ticket: claim -> ask the model for one test file -> run it alone in the
worker's worktree -> merge it into the integration tree -> run the *whole* suite
there. A failure at any step sends the ticket back to the queue with the real
error text attached, up to a cap. After the queue drains, every merged file is
scored against mutants and quarantined if it killed nothing.

The interesting part is not the prompt. It is that no step is allowed to
declare success on its own: the per-file run says the test works in isolation,
the integration run says it works alongside its neighbours, and the mutation
score says it works at all.
"""

from __future__ import annotations

import ast
import json
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .core import (CONFLICTED, FAILED, MERGED, QUARANTINED, QUEUED, TERMINAL,
                    EventLog, Ticket, TicketQueue)
from .ddmin import minimal_failing_subset
from .source import context_for, find_node, is_overload
from .model import RateLimitExhausted, TestRequest
from .mutate import score as mutation_score
from .verify import mentions, run_pytest
from .worktree import Worktrees

SKIP_DIRS = {
    ".git", "tests", "test", "testing", "__pycache__", ".venv", "venv",
    "node_modules", ".mypy_cache", "build", "dist", "docs", "doc",
    "examples", "example", "scripts", ".tox", ".nox", ".eggs",
}
SOURCE_ROOTS = ("src", "lib")


def _module_name(rel: Path) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if parts and parts[0] in SOURCE_ROOTS:
        parts = parts[1:]  # src/ is a layout, not a package
    return ".".join(parts)


def _targets(tree: ast.Module):
    """Public module-level functions and public methods, as (node, qualname)."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_") and not is_overload(node):
                yield node, node.name
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not sub.name.startswith("_") and not is_overload(sub):
                        yield sub, f"{node.name}.{sub.name}"


def discover_functions(target: Path) -> list:
    """Every top-level public function in every module that is not itself a test."""
    target = Path(target)
    tickets = []
    seen = set()
    for path in sorted(target.rglob("*.py")):
        rel = path.relative_to(target)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if rel.name.startswith("test_") or rel.name == "conftest.py":
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue
        module = _module_name(rel)
        for node, qualname in _targets(tree):
            if (module, qualname) in seen:
                continue
            seen.add((module, qualname))
            tickets.append(
                Ticket(
                    id=f"{module.replace('.', '-')}--{qualname.replace('.', '-')}",
                    file=rel.as_posix(),
                    function=qualname,
                    module=module,
                )
            )
    return tickets


@dataclass
class RunConfig:
    target: Path
    scratch: Path
    backend: object
    workers: int = 3
    max_retries: int = 3
    lease_seconds: float = 300.0
    test_dir: str = "tests"
    mutation: bool = True
    mutation_gate: bool = True
    gate_mutants: int = 3
    mutation_limit: int = 4
    require_kill: bool = True
    min_kill_rate: float = 0.0
    timeout: float = 180.0
    mutation_timeout: float = 120.0
    flaky_check: bool = True
    pytest_args: tuple = ()
    resume: bool = False
    atomic_claims: bool = True
    integration_gate: bool = True
    only_modules: tuple = ()
    limit: int | None = None
    stop_after: int | None = None


class Swarm:
    def __init__(self, config: RunConfig):
        self.cfg = config
        self.cfg.scratch.mkdir(parents=True, exist_ok=True)
        self.queue = TicketQueue(self.cfg.scratch / "queue", atomic=self.cfg.atomic_claims)
        self.log = EventLog(self.cfg.scratch / "events.jsonl")
        self.worktrees = Worktrees(self.cfg.target, self.cfg.scratch / "worktrees")
        self.integration = None
        self._merge_lock = threading.Lock()
        self._stop = threading.Event()
        self.stopped_reason = ""
        self.run_id = time.strftime("%Y%m%d-%H%M%S")
        self.log.emit("run_start", run_id=self.run_id, target=str(self.cfg.target),
                      workers=self.cfg.workers, backend=getattr(self.cfg.backend, "name", "?"),
                      model=getattr(self.cfg.backend, "model", None))

    # -- planning ----------------------------------------------------------
    def plan(self) -> list:
        tickets = [
            t for t in discover_functions(self.cfg.target)
            if not self.cfg.only_modules or t.module in self.cfg.only_modules
        ]
        if self.cfg.limit:
            tickets = tickets[:self.cfg.limit]
        for ticket in tickets:
            self.queue.add(ticket)
        self.log.emit("planned", count=len(tickets))
        # The plan is the record of what the set is, so a resumed pass can put back
        # a ticket whose file did not survive a restart instead of quietly shrinking.
        (self.cfg.scratch / "plan.json").write_text(
            json.dumps([ticket.to_json() for ticket in tickets], indent=1))
        return tickets

    def _repair_plan(self) -> list:
        """Re-add tickets the plan knows about that are missing from every box."""
        path = self.cfg.scratch / "plan.json"
        if not path.exists():
            return []
        known = [Ticket.from_json(text) for text in json.loads(path.read_text())]
        present = {ticket.id for ticket in self.queue.tickets()}
        restored = []
        for ticket in known:
            if ticket.id in present:
                continue
            ticket.state = QUEUED
            ticket.claimed_by = None
            ticket.claimed_at = None
            ticket.attempts = 0
            self.queue.add(ticket)
            restored.append(ticket.id)
        if restored:
            self.log.emit("plan_repaired", restored=restored)
        return restored

    # -- workers -----------------------------------------------------------
    def _terminal_count(self) -> int:
        return sum(1 for ticket in self.queue.tickets() if ticket.state in TERMINAL)

    def _worker(self, name: str) -> None:
        worktree = self.worktrees.create(name)
        seen = set()
        try:
            while not self._stop.is_set():
                if (self.cfg.stop_after is not None
                        and self._terminal_count() >= self._chunk_target):
                    return  # this pass has done its share; the next one resumes
                ticket = self.queue.claim(name, self.cfg.lease_seconds)
                # In racy mode a worker can be handed the same ticket twice, and a
                # requeued ticket would then never be retried. Only the racy mode needs
                # this memory; with atomic claims a second sighting is a real retry.
                if ticket is not None and not self.cfg.atomic_claims and ticket.id in seen:
                    ticket = None
                if ticket is not None:
                    seen.add(ticket.id)
                if ticket is None:
                    if self.queue.is_drained() or (not self.cfg.atomic_claims
                                                   and self.queue.queued_ids() <= seen):
                        time.sleep(0.2)
                        if self.queue.is_drained():
                            return
                    else:
                        time.sleep(0.05)
                    continue
                try:
                    self._process(name, worktree, ticket)
                except Exception as exc:  # a worker never takes the run down with it
                    self.log.emit("worker_error", worker=name, ticket=ticket.id, error=repr(exc))
                    self.queue.finish(ticket, FAILED, last_error=f"{type(exc).__name__}: {exc}")
        finally:
            self.worktrees.remove(worktree)

    def _process(self, worker: str, worktree: Path, ticket: Ticket) -> None:
        self.log.emit("claim", ticket=ticket.id, worker=worker, attempt=ticket.attempts)
        source = self._function_source(ticket)
        request = TestRequest(
            worktree=worktree,
            module=ticket.module,
            function=ticket.function,
            source=source,
            attempt=ticket.attempts,
            prior_error=ticket.last_error,
            context=self._function_context(ticket),
        )
        try:
            code = self.cfg.backend.write_tests(request)
        except RateLimitExhausted as exc:
            self.queue.release(ticket, note=str(exc)[:300])
            self.stopped_reason = f"rate limit: {exc}"
            self.log.emit("rate_limit_stop", ticket=ticket.id, error=str(exc)[:300])
            self._stop.set()
            return
        if not mentions(code, ticket.function):
            self._retry(ticket, f"generated file never mentions {ticket.function}")
            return

        rel = (f"{self.cfg.test_dir}/test_{ticket.module.replace('.', '_')}__"
               f"{ticket.function.replace('.', '_')}.py")
        target = worktree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code)
        local = run_pytest(worktree, [rel], env=self.worktrees.env(worktree),
                           timeout=self.cfg.timeout, extra_args=self.cfg.pytest_args)
        self.log.emit("verify_local", ticket=ticket.id, passed=local.passed,
                      duration=round(local.duration, 2))
        if not local.passed:
            self._retry(ticket, f"per-file pytest failed:\n{local.tail()}")
            return

        if self.cfg.flaky_check:
            again = run_pytest(worktree, [rel], env=self.worktrees.env(worktree),
                               timeout=self.cfg.timeout, extra_args=self.cfg.pytest_args)
            self.log.emit("flaky_check", ticket=ticket.id, passed=again.passed)
            if not again.passed:
                self._retry(ticket, (
                    "test is flaky: it passed once and failed on a second run, so it is "
                    f"worse than no test:\n{again.tail()}"
                ))
                return

        if self.cfg.mutation and self.cfg.mutation_gate:
            verdict = mutation_score(
                worktree, ticket.file, ticket.function, rel,
                env=self.worktrees.env(worktree), limit=self.cfg.gate_mutants,
                timeout=self.cfg.mutation_timeout, extra_args=self.cfg.pytest_args,
            )
            ticket.mutants_killed = verdict.killed
            ticket.mutants_total = verdict.total
            ticket.kill_rate = round(verdict.rate, 3)
            self.log.emit("mutation_gate", ticket=ticket.id, **verdict.as_dict())
            if verdict.total and verdict.killed == 0:
                self.queue.save(ticket)
                self._reject(ticket, (
                    f"test kills none of the {verdict.total} mutants of {ticket.function} "
                    f"(survivors: {', '.join(verdict.survivors[:3])}). A test that passes "
                    "with the function broken proves nothing: assert a concrete value that "
                    "changes when the logic changes."
                ))
                return
            if verdict.total == 0:
                # The scorer distinguishes "no breakable site" from "the baseline did
                # not pass"; collapsing both into one note made the artifact unable to
                # tell a gate that did not apply from a test that did not run.
                ticket.note = verdict.note or "no mutants generated"
                ticket.mutation_note = verdict.note or "no mutants generated"

        with self._merge_lock:
            ok, error = self._merge(worktree, rel, ticket)
        if not ok:
            self._retry(ticket, error)
            return

        self.queue.finish(ticket, MERGED, test_file=rel)
        self.log.emit("merged", ticket=ticket.id, file=rel)

    def _merge(self, worktree: Path, rel: str, ticket: Ticket) -> tuple:
        """Copy one file into the integration tree and prove the whole suite still passes."""
        dest = self.integration / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(worktree / rel, dest)
        if not self.cfg.integration_gate:
            self.worktrees.commit_all(self.integration, f"merge {ticket.key} (no integration gate)")
            return True, ""
        files = sorted(p.relative_to(self.integration).as_posix()
                       for p in (self.integration / self.cfg.test_dir).glob("*.py"))
        suite = run_pytest(self.integration, files, env=self.worktrees.env(self.integration),
                           timeout=self.cfg.timeout, extra_args=self.cfg.pytest_args)
        self.log.emit("verify_integration", ticket=ticket.id, passed=suite.passed,
                      files=len(files), duration=round(suite.duration, 2))
        if suite.passed:
            self.worktrees.commit_all(self.integration, f"merge {ticket.key}")
            return True, ""
        dest.unlink(missing_ok=True)
        # The suite failed with this file in it, but the culprit may be a pair rather
        # than this file: two tests that pass alone and fail together. Shrink the set
        # to the smallest one that still fails, so the reason names the real conflict
        # instead of blaming whichever file arrived last.
        culprits = self._minimal_conflict(rel, files)
        if len(culprits) > 1:
            self.log.emit("conflict", ticket=ticket.id, files=culprits)
            return False, (
                "conflicts with " + ", ".join(name for name in culprits if name != rel)
                + ": these files pass alone but fail together, so one of them would be "
                f"blamed at random.\n{suite.tail()}"
            )
        return False, (
            "merged suite failed (this file passed alone, so it depends on state the "
            f"integration tree does not have):\n{suite.tail()}"
        )

    def _minimal_conflict(self, rel: str, files) -> list:
        """The smallest set of files that still fails, or just ``rel`` if it is alone."""
        if len(files) <= 1:
            return [rel]
        candidates = [name for name in files if name != rel][-11:] + [rel]
        if len(candidates) > 12:  # bound the search: one suite run per step
            candidates = candidates[-12:]
        def fails(subset):
            if not subset:
                return False
            result = run_pytest(self.integration, subset,
                                env=self.worktrees.env(self.integration),
                                timeout=self.cfg.timeout, extra_args=self.cfg.pytest_args)
            return not result.passed
        if not fails(candidates):
            return [rel]
        return minimal_failing_subset(candidates, fails)

    def _reject(self, ticket: Ticket, reason: str) -> None:
        """Reject a test that would be kept but proves nothing, with the reason attached."""
        if ticket.attempts + 1 >= self.cfg.max_retries:
            self.queue.finish(ticket, QUARANTINED, note=reason[:400], last_error=reason)
            self.log.emit("quarantined_by_gate", ticket=ticket.id, reason=reason[:300])
            return
        self.queue.requeue(ticket, reason)
        self.log.emit("rejected_by_gate", ticket=ticket.id, attempt=ticket.attempts)

    def _retry(self, ticket: Ticket, error: str) -> None:
        if ticket.attempts + 1 >= self.cfg.max_retries:
            self.queue.finish(ticket, FAILED, last_error=error[-4000:])
            self.log.emit("failed", ticket=ticket.id, error=error[-300:])
            return
        self.queue.requeue(ticket, error)
        self.log.emit("requeue", ticket=ticket.id, attempt=ticket.attempts, error=error[-300:])

    def _function_context(self, ticket: Ticket) -> str:
        path = Path(self.cfg.target) / ticket.file
        return context_for(path.read_text(), ticket.function)

    def _function_source(self, ticket: Ticket) -> str:
        path = Path(self.cfg.target) / ticket.file
        text = path.read_text()
        node = find_node(ast.parse(text), ticket.function)
        return ast.get_source_segment(text, node) or "" if node is not None else ""

    # -- run ---------------------------------------------------------------
    def run(self) -> dict:
        started = time.time()
        self.duplicates_seen: list = []
        self.run_ids = getattr(self, "run_ids", []) + [self.run_id]
        self._chunk_target = self._terminal_count() + (self.cfg.stop_after or 0)
        existing_integration = self.cfg.scratch / "worktrees" / "integration"
        if self.cfg.resume and existing_integration.exists():
            self.integration = existing_integration  # keep the merges a previous run made
        else:
            self.integration = self.worktrees.create("integration")
        if self.cfg.resume:
            # Leftovers from a killed pass are expected and cleaned here, before the
            # pass starts; they are not counted against this pass's numbers.
            dropped = self.queue.dedupe()
            if dropped:
                self.log.emit("deduped", removed=dropped, phase="resume")
        if self.cfg.resume:
            self._repair_plan()
        existing = self.queue.tickets()
        planned = existing if (self.cfg.resume and existing) else self.plan()
        threads = [threading.Thread(target=self._worker, args=(f"w{i}",), daemon=True)
                   for i in range(self.cfg.workers)]
        for thread in threads:
            thread.start()
        while any(thread.is_alive() for thread in threads):
            reclaimed = self.queue.reap(self.cfg.lease_seconds)
            if reclaimed:
                self.log.emit("reaped", tickets=reclaimed)
                dropped = self.queue.dedupe()  # never work one ticket twice
                if dropped:
                    # The dedupe keeps the run going, but a duplicate is a broken
                    # invariant: the numbers this pass would print cannot be trusted.
                    self.duplicates_seen.extend(dropped)
                    self.log.emit("duplicate_ticket", removed=dropped)
            time.sleep(0.2)
        for thread in threads:
            thread.join()

        report = self._finalize(started)
        self.log.emit("run_end", run_id=self.run_id, counts=report["counts"])
        (self.cfg.scratch / "report.json").write_text(json.dumps(report, indent=2))
        return report

    def _finalize(self, started: float) -> dict:
        # Only the files this arm wrote. The integration tree is a checkout of the
        # target repo, so globbing its test directory counts the repo's own suite as
        # ours: on jinja that was 34 files against 32 tickets, which tripped the
        # files-per-ticket invariant on a run that had written 11.
        tickets = self.queue.tickets()
        files = sorted({ticket.test_file for ticket in tickets if ticket.test_file})
        final = run_pytest(self.integration, files, env=self.worktrees.env(self.integration),
                           timeout=self.cfg.timeout)
        merged = [t for t in tickets if t.state == MERGED]

        if self.cfg.mutation:
            for ticket in merged:
                if not ticket.test_file or ticket.kill_rate is not None:
                    continue
                result = mutation_score(
                    self.integration, ticket.file, ticket.function, ticket.test_file,
                    env=self.worktrees.env(self.integration),
                    limit=self.cfg.mutation_limit, timeout=self.cfg.mutation_timeout,
                    extra_args=self.cfg.pytest_args,
                )
                ticket.mutants_killed = result.killed
                ticket.mutants_total = result.total
                ticket.kill_rate = round(result.rate, 3)
                self.log.emit("mutation", ticket=ticket.id, **result.as_dict())
                self.queue.save(ticket)
                weak = result.total > 0 and result.killed == 0
                below = result.total > 0 and result.rate < self.cfg.min_kill_rate
                if (self.cfg.require_kill and weak) or below:
                    (self.integration / ticket.test_file).unlink(missing_ok=True)
                    removed = ticket.test_file
                    ticket.test_file = None  # a deleted file is not a kept file
                    self.queue.finish(ticket, QUARANTINED,
                                      note=f"kill rate {result.rate:.2f} over {result.total} mutants; "
                                           f"removed {removed}")
                    self.log.emit("quarantined", ticket=ticket.id, rate=round(result.rate, 3))

        tickets = self.queue.tickets()
        counts = {}
        for ticket in tickets:
            counts[ticket.state] = counts.get(ticket.state, 0) + 1
        kept = sorted({ticket.test_file for ticket in tickets if ticket.test_file})
        final = run_pytest(self.integration, kept, env=self.worktrees.env(self.integration),
                           timeout=self.cfg.timeout, extra_args=self.cfg.pytest_args) if kept else final
        self.worktrees.commit_all(self.integration, "final state")
        invariants = check_invariants(tickets, kept)
        if self.duplicates_seen:
            invariants.append(
                "a ticket existed in two boxes during this run: "
                + ", ".join(sorted(self.duplicates_seen)))
        if invariants:
            self.log.emit("invariant_violation", problems=invariants)

        return {
            "run_id": self.run_id,
            "run_ids": self.run_ids,
            "passes": len(self.run_ids),
            "model": getattr(self.cfg.backend, "model", None),
            "backend": getattr(self.cfg.backend, "name", "?"),
            "target": str(self.cfg.target),
            "workers": self.cfg.workers,
            "duration_s": round(time.time() - started, 1),
            "counts": counts,
            "invariants": invariants,
            "numbers_valid": not invariants,
            "planned": len(tickets),
            "final_suite_passed": final.passed,
            "final_files": kept,
            "events": str(self.log.path),
            "stopped_reason": self.stopped_reason,
            "mutants_killed": sum(t.mutants_killed or 0 for t in tickets),
            "mutants_generated": sum(t.mutants_total or 0 for t in tickets),
            "yield_per_ticket": round(
                sum(t.mutants_killed or 0 for t in tickets) / max(len(tickets), 1), 3),
            "rate_limits": (self.cfg.backend.stats()
                            if hasattr(self.cfg.backend, "stats") else None),
            "scratch": str(self.cfg.scratch),
            "tickets": [
                {
                    "key": t.key,
                    "state": t.state,
                    "attempts": t.attempts,
                    "test_file": t.test_file,
                    "kill_rate": t.kill_rate,
                    "mutation_note": getattr(t, "mutation_note", None),
                    "mutants": f"{t.mutants_killed}/{t.mutants_total}",
                    "note": t.note,
                    "error": (t.last_error or "")[:200] + " … " + (t.last_error or "")[-600:] if t.last_error else "",
                }
                for t in sorted(tickets, key=lambda t: t.key)
            ],
        }


def check_invariants(tickets, kept, files_per_ticket: int = 1) -> list:
    """Reasons a run's numbers cannot be trusted, or an empty list.

    Every one of these guards a number that looked plausible while it was wrong:
    a merge count larger than the ticket set, a ticket worked twice, more files
    kept than tickets could produce. A run that trips one writes no numbers.
    """
    problems = []
    ids = [ticket.id for ticket in tickets]
    unique = set(ids)
    if len(unique) != len(ids):
        problems.append(f"{len(ids) - len(unique)} ticket id(s) exist more than once")
    merged = [ticket.id for ticket in tickets if ticket.state == MERGED]
    if len(merged) > len(unique):
        problems.append(f"{len(merged)} merges over {len(unique)} tickets")
    if len(set(merged)) != len(merged):
        problems.append("the same ticket was merged twice")
    if len(kept) > len(unique) * files_per_ticket:
        problems.append(f"{len(kept)} files kept for {len(unique)} tickets "
                        f"({files_per_ticket} per ticket at most)")
    return problems


def summary(report: dict) -> str:
    lines = [
        f"run {report['run_id']}  target={report['target']}  workers={report['workers']}  "
        f"{report['duration_s']}s",
        f"tickets {report['planned']}  " + "  ".join(f"{k}={v}" for k, v in sorted(report["counts"].items())),
        f"final suite: {'PASS' if report['final_suite_passed'] else 'FAIL'}  "
        f"({len(report['final_files'])} test files kept)",
    ]
    for ticket in report["tickets"]:
        line = f"  {ticket['state']:<11} {ticket['key']:<28} tries={ticket['attempts']}"
        if ticket.get("kill_rate") is not None:
            line += f" kill={ticket['mutants']} ({ticket['kill_rate']:.2f})"
        if ticket["state"] in (FAILED, QUARANTINED, CONFLICTED) and ticket["error"]:
            line += f"  <- {ticket['error'].strip().splitlines()[-1][:90]}"
        lines.append(line)
    return "\n".join(lines)
