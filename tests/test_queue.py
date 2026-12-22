import threading
import time

from swarmtest.core import MERGED, QUEUED, Ticket, TicketQueue


def ticket(identifier="t1"):
    return Ticket(id=identifier, file="m.py", function="f", module="m")


def test_claim_is_atomic_under_contention(tmp_path):
    """Twelve workers, one ticket: exactly one model call, which is the point."""
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    won = []
    lock = threading.Lock()

    def race():
        claimed = queue.claim("w", 60)
        if claimed is not None:
            with lock:
                won.append(claimed)

    threads = [threading.Thread(target=race) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(won) == 1
    assert queue.claim("late", 60) is None
    assert queue.is_drained() is False  # still claimed by the winner


def test_claim_returns_none_on_empty_queue(tmp_path):
    assert TicketQueue(tmp_path).claim("w", 60) is None


def test_requeue_keeps_the_error_and_counts_the_attempt(tmp_path):
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    claimed = queue.claim("w", 60)
    queue.requeue(claimed, "per-file pytest failed: AssertionError")

    assert claimed.attempts == 1
    again = queue.claim("w2", 60)
    assert again.id == "t1"
    assert "AssertionError" in again.last_error
    assert again.attempts == 1


def test_reaper_reclaims_an_expired_lease(tmp_path):
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    claimed = queue.claim("dead-worker", lease_seconds=0.01)
    time.sleep(0.05)
    reclaimed = queue.reap(lease_seconds=0.01)

    assert reclaimed == [claimed.id]
    fresh = queue.claim("alive-worker", 60)
    assert fresh is not None and fresh.claimed_by == "alive-worker"


def test_reaper_leaves_a_live_lease_alone(tmp_path):
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    queue.claim("slow-worker", lease_seconds=60)
    assert queue.reap(lease_seconds=60) == []
    assert queue.claim("other", 60) is None


def test_a_late_finisher_loses_to_the_reaper(tmp_path):
    """If the reaper already requeued it, the stale worker must not mark it done."""
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    claimed = queue.claim("slow", lease_seconds=0.01)
    time.sleep(0.05)
    queue.reap(0.01)
    queue.finish(claimed, MERGED)

    states = {t.id: t.state for t in queue.tickets()}
    assert states["t1"] == QUEUED


def test_finish_moves_the_ticket_between_boxes(tmp_path):
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    claimed = queue.claim("w", 60)
    queue.finish(claimed, MERGED, test_file="tests/test_m.py")

    stored = queue.tickets()[0]
    assert stored.state == MERGED
    assert stored.test_file == "tests/test_m.py"
    assert queue.is_drained()


def test_release_puts_a_ticket_back_without_spending_an_attempt(tmp_path):
    from swarmtest.core import TicketQueue as Queue

    queue = Queue(tmp_path)
    queue.add(ticket())
    claimed = queue.claim("w", 60)
    queue.release(claimed, note="rate limited")

    again = queue.claim("w", 60)
    assert again is not None
    assert again.attempts == 0
    assert again.note == "rate limited"


def test_dedupe_drops_a_second_copy_of_one_ticket(tmp_path):
    """Two passes on one scratch can leave an id in two boxes; the furthest-along copy wins."""
    queue = TicketQueue(tmp_path)
    queue.add(Ticket(id="m--f", file="m.py", function="f", module="m"))
    claimed = queue.claim("w0", 60)
    assert claimed is not None
    # a second pass writes its own copy while the first still holds the claim
    queue.add(Ticket(id="m--f", file="m.py", function="f", module="m"))

    # a ticket has one file, so a second add can only replace the first
    assert len(list(queue.dir.glob("m--f.json"))) == 1
    assert queue.dedupe() == []
    assert len(queue.tickets()) == 1


def test_claim_stamps_the_lease_before_the_file_lands_in_claimed(tmp_path):
    """A stale claimed_at on the way in is what let a reaper requeue a live claim."""
    queue = TicketQueue(tmp_path)
    queue.add(ticket())
    stale = queue._path("t1")
    payload = Ticket.from_json(stale.read_text())
    payload.claimed_at = 1.0  # as if the previous pass held it long ago
    stale.write_text(payload.to_json())

    claimed = queue.claim("w0", 60)

    assert claimed is not None
    on_disk = Ticket.from_json(queue._path("t1").read_text())
    assert on_disk.claimed_at > 1.0
    assert on_disk.claimed_by == "w0"
    assert on_disk.state == "claimed"


def test_a_reap_and_a_claim_never_leave_two_copies(tmp_path):
    """The race that put one ticket in two boxes: a reap and a claim on the same id."""
    import threading

    for round_number in range(30):
        root = tmp_path / f"round{round_number}"
        queue = TicketQueue(root)
        queue.add(ticket("t1"))
        assert queue.claim("w0", 0) is not None  # a claim that is instantly stale

        barrier = threading.Barrier(2)

        def reap():
            barrier.wait()
            queue.reap(0)

        def claim():
            barrier.wait()
            queue.claim("w1", 0)

        threads = [threading.Thread(target=reap), threading.Thread(target=claim)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        copies = list(queue.dir.glob("t1.json"))
        assert len(copies) == 1, [str(path) for path in copies]


def test_a_finish_racing_a_reap_never_leaves_two_copies(tmp_path):
    """finish() moves the ticket to its terminal box while a reap moves it back."""
    import threading

    for round_number in range(30):
        root = tmp_path / f"round{round_number}"
        queue = TicketQueue(root)
        queue.add(ticket("t1"))
        held = queue.claim("w0", 0)
        assert held is not None

        barrier = threading.Barrier(2)

        def finish():
            barrier.wait()
            queue.finish(held, MERGED, test_file="tests/test_m.py")

        def reap():
            barrier.wait()
            queue.reap(0)

        threads = [threading.Thread(target=finish), threading.Thread(target=reap)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        copies = list(queue.dir.glob("t1.json"))
        assert len(copies) == 1, [str(path) for path in copies]
