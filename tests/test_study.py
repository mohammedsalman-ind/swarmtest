from conftest import CASES, make_repo
from swarmtest.model import ScriptedBackend
from swarmtest.cli import PRESETS
from swarmtest.study import ABLATIONS, Ablation, render_table, run_ablation


def test_each_ablation_switches_exactly_one_thing():
    by_name = {a.name: a for a in ABLATIONS}
    assert set(by_name) == {"baseline", "full", "no-claim-atomicity",
                            "no-integration-gate", "no-mutation-gate", "no-gates"}
    assert by_name["baseline"].baseline is True
    assert by_name["no-claim-atomicity"].atomic_claims is False
    assert by_name["no-integration-gate"].integration_gate is False
    assert by_name["no-mutation-gate"].mutation is False
    assert by_name["full"].atomic_claims and by_name["full"].integration_gate and by_name["full"].mutation
    assert by_name["full"].baseline is False
    # no-gates is the one arm that switches two things, on purpose: it is the verified
    # single agent, per-file pytest and retries on, both gates off. Nothing else moves.
    assert by_name["no-gates"].mutation is False
    assert by_name["no-gates"].integration_gate is False
    assert by_name["no-gates"].atomic_claims is True
    assert by_name["no-gates"].baseline is False


def test_render_table_has_a_row_per_ablation():
    rows = [
        {"ablation": "full", "counts": {"merged": 3}, "model_calls": 3, "duplicate_claims": 0,
         "wall_seconds": 1.2, "kept_files": 3, "substantive": 3, "tautological": 0,
         "final_suite_passed": True},
        {"ablation": "no-mutation-gate", "counts": {"merged": 3}, "model_calls": 3,
         "duplicate_claims": 0, "wall_seconds": 1.0, "kept_files": 3, "substantive": 2,
         "tautological": 1, "final_suite_passed": True},
    ]
    table = render_table(rows)
    assert table.splitlines()[0].startswith("ablation")
    assert "full" in table and "no-mutation-gate" in table
    assert len(table.splitlines()) == 4  # header, rule, two rows


def test_one_ablation_records_claims_and_verdicts(tmp_path):
    repo = make_repo(tmp_path / "repo", {"m.py": "def add(a, b):\n    return a + b\n"})
    result = run_ablation(
        target=repo,
        scratch=tmp_path / "run",
        backend=ScriptedBackend(cases={"add": CASES["add"]}, plan={}),
        ablation=Ablation("full", mutation=False),
        workers=1,
        flaky_check=False,
    )

    assert result["counts"] == {"merged": 1}
    assert result["model_calls"] == 1
    assert result["duplicate_claims"] == 0
    assert result["substantive"] == 1
    assert result["final_suite_passed"] is True


def test_the_free_preset_is_control_plus_gated_arm():
    """32 tickets x 2 arms = 64 calls, the shape that fits a 100-request day."""
    assert PRESETS["full"] == {"package": None, "modules": "", "ablations": ""}
