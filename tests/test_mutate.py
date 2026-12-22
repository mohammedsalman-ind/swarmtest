from swarmtest.mutate import generate, score

SOURCE = (
    "def clamp(value, low, high):\n"
    "    if value < low:\n"
    "        return low\n"
    "    if value > high:\n"
    "        return high\n"
    "    return value\n"
)


def test_generate_breaks_one_site_at_a_time():
    mutants = generate(SOURCE, "clamp", limit=4)
    assert len(mutants) >= 2
    for mutant in mutants:
        assert mutant.source != SOURCE
        compile(mutant.source, "<mutant>", "exec")
        assert "def clamp(" in mutant.source


def test_generate_ignores_a_function_that_is_not_there():
    assert generate(SOURCE, "nope") == []


def _repo_with(tmp_path, test_source):
    (tmp_path / "m.py").write_text(SOURCE)
    (tmp_path / "test_m.py").write_text(test_source)
    return tmp_path


def test_a_real_test_kills_mutants(tmp_path):
    repo = _repo_with(
        tmp_path,
        "from m import clamp\n\n"
        "def test_clamp():\n"
        "    assert clamp(5, 0, 3) == 3\n"
        "    assert clamp(-1, 0, 3) == 0\n"
        "    assert clamp(2, 0, 3) == 2\n",
    )
    result = score(repo, "m.py", "clamp", "test_m.py", limit=4)

    assert result.baseline_passed
    assert result.total >= 2
    assert result.killed >= 1
    assert result.rate > 0


def test_a_test_that_asserts_nothing_kills_nothing(tmp_path):
    repo = _repo_with(
        tmp_path,
        "from m import clamp\n\ndef test_clamp():\n    assert callable(clamp)\n",
    )
    result = score(repo, "m.py", "clamp", "test_m.py", limit=4)

    assert result.baseline_passed
    assert result.killed == 0
    assert result.rate == 0.0
    assert result.survivors


def test_an_unpassing_baseline_is_not_scored(tmp_path):
    repo = _repo_with(tmp_path, "from m import clamp\n\ndef test_clamp():\n    assert clamp(1, 0, 3) == 99\n")
    result = score(repo, "m.py", "clamp", "test_m.py", limit=2)

    assert result.baseline_passed is False
    assert result.total == 0
    assert "baseline" in result.note
