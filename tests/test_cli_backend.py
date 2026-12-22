import sys

import pytest

from swarmtest.model import CliBackend, ScriptedBackend, TestRequest, strip_fences


def test_strip_fences_takes_the_code_out_of_markdown():
    text = "here you go\n```python\nfrom m import f\n\ndef test_f():\n    assert f() == 1\n```\n"
    assert strip_fences(text).startswith("from m import f")


def test_cli_backend_runs_a_command_and_returns_its_code(tmp_path):
    script = tmp_path / "fake_model.py"
    script.write_text(
        "import sys\n"
        "prompt = sys.stdin.read()\n"
        "assert 'Function under test: f' in prompt\n"
        "print('```python')\n"
        "print('from m import f')\n"
        "print()\n"
        "print('def test_f():')\n"
        "print('    assert f() == 1')\n"
        "print('```')\n"
    )
    backend = CliBackend(f"{sys.executable} {script}")
    request = TestRequest(worktree=tmp_path, module="m", function="f", source="def f():\n    return 1\n")

    code = backend.write_tests(request)

    assert code.startswith("from m import f")
    assert "def test_f():" in code
    assert "```" not in code


def test_cli_backend_raises_when_the_command_fails(tmp_path):
    backend = CliBackend(f"{sys.executable} -c 'import sys; sys.exit(3)'")
    request = TestRequest(worktree=tmp_path, module="m", function="f", source="def f():\n    return 1\n")
    with pytest.raises(RuntimeError):
        backend.write_tests(request)


def test_scripted_backend_falls_back_to_a_weak_test_without_cases(tmp_path):
    backend = ScriptedBackend(cases={}, plan={})
    request = TestRequest(worktree=tmp_path, module="m", function="f", source="def f():\n    return 1\n")
    assert "assert callable(f)" in backend.write_tests(request)
