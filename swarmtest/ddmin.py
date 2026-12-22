"""Shrink a failing set of test files to the smallest set that still fails.

The merge gate used to blame whichever file it had just copied in: copy, run the
suite, and on failure remove the newcomer. That is right when one file is bad and
wrong when two files are only bad together, which is the case that resurfaces later
as a suite nobody can fix. Delta debugging answers the question the gate actually
asks: what is the smallest subset of these files that fails?

Every call runs the suite, so the search is bounded: one pytest run per step, and a
cap on steps. On a suite that fails for one file it usually costs two runs.
"""

from __future__ import annotations


def minimal_failing_subset(files, fails, max_steps: int = 12):
    """Return a 1-minimal subset of ``files`` for which ``fails(subset)`` is true.

    ``fails`` takes a list of file names and returns True when that subset fails.
    Assumes ``fails(files)`` is already known to be True, so it never re-tests the
    whole set. Returns ``files`` unchanged when nothing smaller fails, which is the
    honest answer for a set whose failure needs every member.
    """
    current = list(files)
    if len(current) <= 1:
        return current
    steps = 0
    n = 2
    while len(current) >= 2 and steps < max_steps:
        chunk_size = max(1, len(current) // n)
        chunks = [current[i:i + chunk_size] for i in range(0, len(current), chunk_size)]
        reduced = False
        for chunk in chunks:
            complement = [name for name in current if name not in chunk]
            if not complement:
                continue
            steps += 1
            if fails(complement):
                current = complement
                n = max(n - 1, 2)
                reduced = True
                break
            if steps >= max_steps:
                break
        if not reduced:
            if n >= len(current):
                break
            n = min(len(current), n * 2)
    return current
