"""Mutation scoring: does a passing test actually test anything?

A generated test that passes is not evidence of anything. It is evidence when
the code it covers is broken and the test notices. So for each merged test file
this module injects one small, single-site bug at a time into the function the
test targets and re-runs that test file. A test that still passes with a broken
function killed nothing and is quarantined.

Mutants are produced with the ``ast`` module: one edit per mutant, applied in
place, then the module is unparsed back to source. No external mutation tool,
because the point is a gate the harness owns, not a dependency it has to trust.
"""

from __future__ import annotations

import ast
import time
from dataclasses import dataclass, field
from pathlib import Path

from .source import find_node
from .verify import run_pytest

COMPARE_SWAP = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE, ast.LtE: ast.Lt,
    ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
    ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}
BIN_SWAP = {
    ast.Add: ast.Sub, ast.Sub: ast.Add,
    ast.Mult: ast.Div, ast.Div: ast.Mult,
    ast.FloorDiv: ast.Mult, ast.Mod: ast.Mult,
}
BOOL_SWAP = {ast.And: ast.Or, ast.Or: ast.And}


@dataclass
class Mutant:
    label: str
    source: str


@dataclass
class MutationScore:
    killed: int = 0
    total: int = 0
    survivors: list = field(default_factory=list)
    baseline_passed: bool = False
    note: str = ""

    @property
    def rate(self) -> float:
        return self.killed / self.total if self.total else 0.0

    def as_dict(self) -> dict:
        return {
            "killed": self.killed,
            "total": self.total,
            "rate": round(self.rate, 3),
            "survivors": self.survivors,
            "baseline_passed": self.baseline_passed,
            "note": self.note,
        }


def _function_node(tree: ast.Module, function: str) -> ast.AST | None:
    return find_node(tree, function)


def _is_docstring(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _slots(function_node: ast.AST) -> list:
    """Every node we know how to break, in a stable order."""
    out = []
    for node in ast.walk(function_node):
        if _is_docstring(node):
            continue
        if isinstance(node, (ast.Compare, ast.BinOp, ast.BoolOp, ast.If, ast.Return, ast.Constant)):
            out.append(node)
    return out


def _mutate(node: ast.AST) -> str | None:
    """Break one node in place. Returns a label, or None when the slot is not breakable."""
    if isinstance(node, ast.Compare) and node.ops:
        replacement = COMPARE_SWAP.get(type(node.ops[0]))
        if replacement:
            node.ops[0] = replacement()
            return f"compare:{replacement.__name__}"
        return None
    if isinstance(node, ast.BinOp):
        replacement = BIN_SWAP.get(type(node.op))
        if replacement:
            node.op = replacement()
            return f"binop:{replacement.__name__}"
        return None
    if isinstance(node, ast.BoolOp):
        replacement = BOOL_SWAP.get(type(node.op))
        if replacement:
            node.op = replacement()
            return f"boolop:{replacement.__name__}"
        return None
    if isinstance(node, ast.If):
        node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
        ast.fix_missing_locations(node)
        return "if:negate"
    if isinstance(node, ast.Return):
        if node.value is None:
            node.value = ast.Constant(value=0)
            ast.fix_missing_locations(node)
            return "return:0"
        return None  # a returned constant is handled by the Constant slot
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            node.value = not node.value
            return f"const:{node.value}"
        if isinstance(node.value, (int, float)):
            node.value = node.value + 1
            return "const:+1"
        return None
    return None


def generate(source: str, function: str, limit: int = 6) -> list:
    """One-site mutants of one function, skipping anything that does not compile."""
    try:
        base = ast.parse(source)
    except SyntaxError:
        return []
    target = _function_node(base, function)
    if target is None:
        return []
    slot_count = len(_slots(target))

    mutants: list = []
    for index in range(slot_count):
        if len(mutants) >= limit:
            break
        tree = ast.parse(source)
        node = _function_node(tree, function)
        slots = _slots(node) if node is not None else []
        if index >= len(slots):
            break
        label = _mutate(slots[index])
        if not label:
            continue
        try:
            ast.fix_missing_locations(tree)
            mutated = ast.unparse(tree) + "\n"
            compile(mutated, "<mutant>", "exec")
        except (SyntaxError, ValueError):
            continue
        if mutated == source:
            continue
        mutants.append(Mutant(label=f"{function}#{len(mutants)}:{label}", source=mutated))
    return mutants


def _clear_bytecode(module_path: Path) -> None:
    """Drop cached bytecode for a module so the next import compiles what is on disk."""
    cache = Path(module_path).parent / "__pycache__"
    if not cache.is_dir():
        return
    stem = Path(module_path).stem
    for path in cache.glob(f"{stem}.*.pyc"):
        try:
            path.unlink()
        except OSError:
            pass


def score(
    worktree: Path,
    module_file: str,
    function: str,
    test_file: str,
    env: dict | None = None,
    limit: int = 6,
    timeout: float = 120.0,
    extra_args=(),
) -> MutationScore:
    """Kill rate of one test file against single-site mutants of one function."""
    worktree = Path(worktree)
    path = worktree / module_file
    original = path.read_text()

    # A mutant is written over the module and Python validates a cached .pyc on
    # (mtime, size); two mutations of the same site can share both, so a stale cache
    # can answer for a mutant that was never imported. Clear it before every run.
    _clear_bytecode(path)
    baseline = run_pytest(worktree, [test_file], env=env, timeout=timeout, extra_args=extra_args)
    if not baseline.passed:
        return MutationScore(note="baseline test does not pass; nothing to score")

    mutants = generate(original, function, limit=limit)
    result = MutationScore(total=len(mutants), baseline_passed=True)
    if not mutants:
        result.note = "no breakable sites found in this function"
        return result

    try:
        for mutant in mutants:
            path.write_text(mutant.source)
            _clear_bytecode(path)
            run = run_pytest(worktree, [test_file], env=env, timeout=timeout, extra_args=extra_args)
            if run.passed:
                result.survivors.append(mutant.label)
            else:
                result.killed += 1
    finally:
        path.write_text(original)
        _clear_bytecode(path)
    return result
