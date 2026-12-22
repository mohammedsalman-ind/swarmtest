from swarmtest.verify import mentions, run_pytest


def test_mentions_finds_the_function_it_was_asked_for():
    assert mentions("from m import add\n\ndef test_add():\n    assert add(1, 2) == 3\n", "add")
    assert not mentions("from m import is_positive\n", "add")


def test_run_pytest_separates_pass_from_fail(tmp_path):
    (tmp_path / "m.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "test_pass.py").write_text("from m import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    (tmp_path / "test_fail.py").write_text("from m import add\n\ndef test_add():\n    assert add(1, 2) == 4\n")

    good = run_pytest(tmp_path, ["test_pass.py"])
    bad = run_pytest(tmp_path, ["test_fail.py"])

    assert good.passed and good.returncode == 0
    assert not bad.passed and bad.returncode != 0
    assert "assert 3 == 4" in bad.output
