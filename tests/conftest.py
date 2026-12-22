import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def make_repo(path: Path, files: dict) -> Path:
    """A throwaway git repo with one commit, which is what worktrees need."""
    path.mkdir(parents=True, exist_ok=True)
    for name, source in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        ["git", "-c", "user.name=test", "-c", "user.email=test@localhost", "commit", "-qm", "init"],
    ):
        subprocess.run(command, cwd=str(path), check=True, capture_output=True, text=True)
    return path


@pytest.fixture
def repo(tmp_path):
    return make_repo(
        tmp_path / "repo",
        {
            "m.py": (
                "def add(a, b):\n"
                "    return a + b\n"
                "\n"
                "\n"
                "def is_positive(x):\n"
                "    return x > 0\n"
                "\n"
                "\n"
                "def label(n):\n"
                "    if n > 10:\n"
                '        return "big"\n'
                '    return "small"\n'
            )
        },
    )


CASES = {
    "add": [
        {"args": [1, 2], "expected": 3},
        {"args": [-1, 1], "expected": 0},
    ],
    "is_positive": [
        {"args": [3], "expected": True},
        {"args": [0], "expected": False},
    ],
    "label": [
        {"args": [11], "expected": "big"},
        {"args": [2], "expected": "small"},
    ],
}
