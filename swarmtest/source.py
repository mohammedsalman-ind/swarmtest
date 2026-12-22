"""Finding one function or method inside a module, by qualified name."""

from __future__ import annotations

import ast
import textwrap

NODE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def find_node(tree: ast.Module, qualname: str):
    """Resolve ``fn`` or ``Class.method`` (or deeper) to its AST node."""
    body = tree.body
    node = None
    for part in qualname.split("."):
        node = next((n for n in body if isinstance(n, NODE_TYPES) and n.name == part), None)
        if node is None:
            return None
        body = getattr(node, "body", [])
    return node


def is_overload(node) -> bool:
    for decorator in node.decorator_list:
        name = decorator.id if isinstance(decorator, ast.Name) else getattr(decorator, "attr", "")
        if name == "overload":
            return True
    return False


def context_for(text: str, qualname: str) -> str:
    """The imports and the class surface a model needs to construct the object.

    Without this, a model asked to test ``Bucket.reset`` invents a constructor:
    on the first real run it wrote ``Bucket(environment=None, name=...)`` against
    a class that takes no ``name``, so four of five files never ran. The prompt
    was the weak link, not the coordination.
    """
    tree = ast.parse(text)
    lines = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    imports = "\n".join(ast.get_source_segment(text, node) or "" for node in lines)

    parts = qualname.split(".")
    if len(parts) < 2:
        return imports
    klass = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == parts[0]), None)
    if klass is None:
        return imports

    header = f"class {klass.name}(" + ", ".join(
        (ast.get_source_segment(text, base) or "") for base in klass.bases
    ) + "):"
    init = next((n for n in klass.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "__init__"), None)
    pieces = [imports, "", header]
    signatures = []
    for node in klass.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            signatures.append("    " + (ast.get_source_segment(text, node) or "").split(":\n")[0] + ": ...")
    if signatures:
        pieces.append("    # other public methods on this class, signatures only:")
        pieces.extend(signatures)
    if init is not None:
        # get_source_segment drops the first line's indent and keeps the rest,
        # which would hand the model invalid Python. Re-indent under the class.
        body = textwrap.dedent(ast.get_source_segment(text, init) or "")
        pieces.append(textwrap.indent(body, "    "))
    return "\n".join(pieces)
