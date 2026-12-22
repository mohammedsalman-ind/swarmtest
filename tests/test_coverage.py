from swarmtest.coverage import diff, measure


def _repo(tmp_path):
    repo = tmp_path / "repo"
    package = repo / "pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "core.py").write_text(
        "def used(x):\n"
        "    return x + 1\n"
        "\n"
        "\n"
        "def partly(x):\n"
        "    if x:\n"
        "        return 1\n"
        "    return 0\n"
    )
    (repo / "test_core.py").write_text(
        "from pkg.core import used\n\n\ndef test_used():\n    assert used(1) == 2\n"
    )
    return repo


def test_measure_reports_per_module_and_finds_the_gap(tmp_path):
    report = measure(_repo(tmp_path), "pkg")

    module = report.modules["pkg/core.py"]
    assert module.statements >= 4
    assert 0 < module.percent < 100
    assert module.missing_lines > 0
    assert report.total_percent < 100


def test_diff_shows_what_the_new_tests_bought(tmp_path):
    repo = _repo(tmp_path)
    before = measure(repo, "pkg")

    (repo / "test_more.py").write_text(
        "from pkg.core import partly\n\n\ndef test_partly():\n    assert partly(1) == 1\n    assert partly(0) == 0\n"
    )
    after = measure(repo, "pkg")
    changes = diff(before, after)

    assert changes["modules"]["pkg/core.py"]["delta_percent"] > 0
    assert changes["total_delta"] > 0
