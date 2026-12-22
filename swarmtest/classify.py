"""Is a kept test worth keeping?

Mutation scoring answers this with evidence, but it only runs when the repo
imports cleanly and the mutants compile. This is the cheap read: does the file
assert a concrete value, or does it only assert that something is callable? The
study reports both numbers and attaches the files, because a classifier is an
opinion and a kill rate is not.
"""

from __future__ import annotations

import ast

WEAK_CALLS = {"callable", "hasattr", "isinstance", "bool", "print"}
COMPARISONS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Is, ast.IsNot)
LITERALS = (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.JoinedStr)


def _is_raises(node: ast.AST) -> bool:
    if not isinstance(node, ast.With):
        return False
    for item in node.items:
        call = item.context_expr
        if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "raises":
            return True
    return False


def classify(source: str) -> str:
    """``substantive``, ``tautological`` or ``unclear``."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return "unclear"

    asserts = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
    raises = any(_is_raises(node) for node in ast.walk(tree))
    if not asserts and not raises:
        return "tautological"

    verdicts = []
    for node in asserts:
        test = node.test
        if isinstance(test, ast.Call):
            func = test.func
            name = getattr(func, "id", None) or getattr(func, "attr", None) or ""
            verdicts.append("weak" if name in WEAK_CALLS else "substantive")
            continue
        if isinstance(test, ast.Compare):
            sides = [test.left, *test.comparators]
            if any(isinstance(op, (ast.Is, ast.IsNot)) for op in test.ops) and any(
                isinstance(side, ast.Constant) and side.value is None for side in sides
            ):
                verdicts.append("weak")  # `is not None` proves nothing
            elif any(isinstance(side, LITERALS) for side in sides):
                verdicts.append("substantive")
            else:
                verdicts.append("unclear")
            continue
        if isinstance(test, (ast.Name, ast.Constant)):
            verdicts.append("weak")
            continue
        verdicts.append("unclear")
    if raises:
        verdicts.append("substantive")

    if "substantive" in verdicts:
        return "substantive"
    if verdicts and all(v == "weak" for v in verdicts):
        return "tautological"
    return "unclear"
