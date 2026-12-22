from conftest import make_repo
from swarmtest.swarm import discover_functions

MODULE = (
    "from typing import overload\n"
    "\n"
    "\n"
    "@overload\n"
    "def f(x: int) -> int: ...\n"
    "\n"
    "\n"
    "@overload\n"
    "def f(x: str) -> str: ...\n"
    "\n"
    "\n"
    "def f(x):\n"
    "    return x\n"
    "\n"
    "\n"
    "def _private():\n"
    "    return 1\n"
    "\n"
    "\n"
    "def other():\n"
    "    return 2\n"
)


def test_src_layout_overloads_and_private_functions(tmp_path):
    repo = make_repo(tmp_path / "repo", {"src/pkg/mod.py": MODULE, "tests/test_mod.py": "def test_x():\n    pass\n"})

    keys = sorted(ticket.key for ticket in discover_functions(repo))

    assert keys == ["pkg.mod.f", "pkg.mod.other"]  # overload stubs and _private are skipped


def test_context_for_a_method_carries_the_constructor_the_model_kept_inventing():
    from swarmtest.source import context_for

    text = (
        "import os\n\n\n"
        "class Bucket:\n"
        "    def __init__(self, environment, key, checksum):\n"
        "        self.key = key\n\n"
        "    def reset(self):\n"
        "        self.code = None\n"
    )
    context = context_for(text, "Bucket.reset")

    assert "import os" in context
    assert "class Bucket" in context
    assert "__init__" in context and "checksum" in context
    assert context_for(text, "plain_function") == "import os"
