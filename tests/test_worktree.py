import subprocess
from pathlib import Path

from swarmtest.worktree import Worktrees

PACKAGE = Path(__file__).resolve().parent.parent / "swarmtest"


def test_worktrees_do_not_share_files(tmp_path, repo):
    trees = Worktrees(repo, tmp_path / "trees")
    one, two = trees.create("one"), trees.create("two")

    (one / "scratch.txt").write_text("one")
    assert not (two / "scratch.txt").exists()
    assert one != two


def test_the_stash_stack_is_shared_which_is_why_we_never_use_it(tmp_path, repo):
    """A documented hazard, not a bug in this harness: git stash is per-repo."""
    trees = Worktrees(repo, tmp_path / "trees")
    one, two = trees.create("one"), trees.create("two")

    (one / "m.py").write_text("# worker one's in-progress edit\n")
    subprocess.run(["git", "-C", str(one), "stash", "push", "-q"], check=True,
                   capture_output=True, text=True)
    listing = subprocess.run(["git", "-C", str(two), "stash", "list"], check=True,
                             capture_output=True, text=True).stdout
    assert "stash@{0}" in listing  # two can see one's stash

    subprocess.run(["git", "-C", str(two), "stash", "pop", "-q"], check=True,
                   capture_output=True, text=True)
    assert "worker one" in (two / "m.py").read_text()  # and pop it into its own tree


def test_the_harness_never_calls_git_stash():
    """The hazard above is avoided by never invoking it, which this checks at the source."""
    offenders = [
        path.name
        for path in PACKAGE.glob("*.py")
        if '"stash"' in path.read_text() or "'stash'" in path.read_text()
    ]
    assert offenders == []


def test_each_worker_gets_its_own_tmpdir_and_import_root(tmp_path, repo):
    trees = Worktrees(repo, tmp_path / "trees")
    one, two = trees.create("one"), trees.create("two")

    assert trees.env(one)["TMPDIR"] != trees.env(two)["TMPDIR"]
    assert trees.env(one)["PYTHONPATH"] == str(one)
    assert "GIT_DIR" not in trees.env(one)
