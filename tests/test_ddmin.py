"""Delta debugging the merge: blame the smallest set that actually fails."""

from swarmtest.ddmin import minimal_failing_subset


def test_one_culprit_is_found_alone():
    def fails(subset):
        return "bad" in subset

    assert minimal_failing_subset(["a", "bad", "c", "d"], fails) == ["bad"]


def test_a_pair_that_only_fails_together_is_named_as_a_pair():
    def fails(subset):
        return "x" in subset and "y" in subset

    found = minimal_failing_subset(["a", "x", "b", "y", "c"], fails)
    assert sorted(found) == ["x", "y"]


def test_a_set_that_needs_every_member_is_returned_whole():
    files = ["a", "b", "c"]

    def fails(subset):
        return sorted(subset) == files

    assert minimal_failing_subset(files, fails) == files


def test_a_single_file_needs_no_search():
    calls = []

    def fails(subset):
        calls.append(subset)
        return True

    assert minimal_failing_subset(["only"], fails) == ["only"]
    assert calls == []


def test_the_search_is_bounded(monkeypatch=None):
    steps = []

    def fails(subset):
        steps.append(subset)
        return False

    files = [f"f{i}" for i in range(20)]
    minimal_failing_subset(files, fails, max_steps=5)
    assert len(steps) <= 5
