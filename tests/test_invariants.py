"""The report refuses to print numbers a run cannot stand behind."""

from swarmtest.core import MERGED, QUEUED, Ticket
from swarmtest.study import render_table
from swarmtest.swarm import check_invariants


def ticket(identifier, state=QUEUED):
    return Ticket(id=identifier, file="m.py", function=identifier, module="m", state=state)


def test_a_clean_run_has_no_problems():
    tickets = [ticket("a", MERGED), ticket("b", QUEUED)]
    assert check_invariants(tickets, ["tests/test_a.py"]) == []


def test_more_merges_than_tickets_is_a_problem():
    tickets = [ticket("a", MERGED), ticket("a", MERGED)]
    problems = check_invariants(tickets, ["tests/test_a.py"])
    assert any("more than once" in problem for problem in problems)
    assert any("merged twice" in problem for problem in problems)


def test_more_files_kept_than_tickets_could_produce_is_a_problem():
    tickets = [ticket("a", MERGED)]
    problems = check_invariants(tickets, ["tests/test_a.py", "tests/test_a_again.py"])
    assert any("files kept" in problem for problem in problems)


def test_an_invalid_row_prints_no_numbers():
    row = {"ablation": "full", "numbers_valid": False,
           "invalid_reason": "2 ticket id(s) exist more than once",
           "counts": None, "model_calls": None, "duplicate_claims": None,
           "wall_seconds": None, "kept_files": None, "substantive": None,
           "tautological": None, "final_suite_passed": False}
    table = render_table([row])
    assert "INVALID" in table
    assert "2 ticket id(s) exist more than once" in table
    assert "PASS" not in table and "FAIL" not in table


def test_a_ticket_lost_from_the_queue_is_put_back_from_the_plan(tmp_path):
    """A restart can leave a ticket file truncated or gone; the plan knows the set."""
    from swarmtest.swarm import RunConfig, Swarm

    class Backend:
        calls = 0

        def write_tests(self, request):
            return "def test_x():\n    assert True\n"

    target = tmp_path / "target"
    (target / "pkg").mkdir(parents=True)
    (target / "pkg" / "__init__.py").write_text("")
    (target / "pkg" / "m.py").write_text("def f(x):\n    return x + 1\n")
    scratch = tmp_path / "scratch"
    config = RunConfig(target=target, scratch=scratch, backend=Backend(), resume=True,
                       only_modules=("pkg.m",), workers=1)
    swarm = Swarm(config)
    planned = swarm.plan()
    assert planned
    for path in (scratch / "queue" / "tickets").glob("*.json"):
        path.unlink()

    restored = swarm._repair_plan()

    assert restored == [ticket.id for ticket in planned]
    assert len(swarm.queue.tickets()) == len(planned)
