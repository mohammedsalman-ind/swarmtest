"""Tickets, an atomic claim queue, and the run event log.

The queue is a directory of JSON ticket files. A claim is an ``os.rename`` from
``queued/`` to ``claimed/``. Rename is atomic on a POSIX filesystem, so exactly
one worker can win a ticket no matter how many are racing for it. That single
line is the difference between a swarm and three workers doing the same job
twice, and it is the first thing the original sketch gets wrong: a bare
``listdir`` shows a ticket to every worker that looks at it.

A claim carries a lease. A worker that dies mid-ticket leaves its claim behind,
and the coordinator's reaper moves expired claims back to ``queued/`` instead of
losing the work. Nothing else in the system can recover a ticket, so the reaper
is what makes a killed worker a delay rather than a hole.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

QUEUED = "queued"
CLAIMED = "claimed"
MERGED = "merged"
FAILED = "failed"
CONFLICTED = "conflicted"
QUARANTINED = "quarantined"

TERMINAL = (MERGED, FAILED, CONFLICTED, QUARANTINED)
BOX = {MERGED: "done", FAILED: "failed", CONFLICTED: "conflicted", QUARANTINED: "quarantine"}


def atomic_write(path: Path, text: str) -> None:
    """Write via a sibling temp file and rename, so a reader never sees half a ticket.

    The temp name is unique per process *and* per thread: with a pid-only suffix two
    workers in one process wrote the same temp file, one renamed it, and the other's
    rename then failed with ENOENT.
    """
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(text)
    os.replace(tmp, path)


@dataclass
class Ticket:
    id: str
    file: str  # path of the module inside the target repo
    function: str
    module: str  # dotted import path of that module
    attempts: int = 0
    state: str = QUEUED
    claimed_by: str | None = None
    claimed_at: float | None = None
    last_error: str | None = None
    test_file: str | None = None
    kill_rate: float | None = None
    mutants_killed: int | None = None
    mutants_total: int | None = None
    note: str = ""
    history: list = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.module}.{self.function}"

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "Ticket":
        return cls(**json.loads(text))


class TicketQueue:
    """One file per ticket, one state field, one decider.

    The earlier design made the directory a ticket sits in carry its state, so every
    transition was a rename plus a write with a window in between, and claim, reap,
    finish and requeue could each disagree about a half-moved file. Four bugs of that
    one class came out of it. Here the state is a field inside the ticket's single
    file, every transition is one atomic replace of that file, and a threading lock
    makes the decision itself serial inside the process that owns the queue. A
    ticket cannot be in two places because there is only one place for it to be.
    """

    # Kept so callers that name the old boxes still import: no directory carries
    # meaning any more, and nothing here reads or writes one.
    BOXES = ("queued", "claimed", "done", "failed", "conflicted", "quarantine")

    def __init__(self, root: Path, atomic: bool = True):
        self.root = Path(root)
        self.dir = self.root / "tickets"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.atomic = atomic
        self._lock = threading.RLock()

    # -- storage -----------------------------------------------------------
    def _path(self, ticket_id: str) -> Path:
        return self.dir / f"{ticket_id}.json"

    def _write(self, ticket: Ticket) -> None:
        atomic_write(self._path(ticket.id), ticket.to_json())

    def tickets(self) -> list:
        """Every ticket, read from its one file. A file truncated by a crash is skipped."""
        out = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                out.append(Ticket.from_json(path.read_text()))
            except (json.JSONDecodeError, TypeError):
                continue
        return out

    # -- producing ---------------------------------------------------------
    def add(self, ticket: Ticket) -> None:
        with self._lock:
            self._write(ticket)

    # -- consuming ---------------------------------------------------------
    def claim(self, worker: str, lease_seconds: float, now: float | None = None) -> Ticket | None:
        """Take one queued ticket. The decision and the write happen under one lock."""
        now = now if now is not None else time.time()
        with self._lock:
            for ticket in self.tickets():
                if ticket.state != QUEUED:
                    continue
                if not self.atomic:
                    # The racy arm: hand the same ticket to whoever asks, which is what
                    # a listdir queue does. It exists to measure what atomicity buys.
                    ticket.state = CLAIMED
                    ticket.claimed_by = worker
                    ticket.claimed_at = now
                    return ticket
                ticket.state = CLAIMED
                ticket.claimed_by = worker
                ticket.claimed_at = now
                self._write(ticket)
                return ticket
        return None

    def renew(self, ticket: Ticket, now: float | None = None) -> None:
        with self._lock:
            current = self._get(ticket.id)
            if current is None or current.state != CLAIMED:
                return
            current.claimed_at = now if now is not None else time.time()
            self._write(current)

    def _get(self, ticket_id: str) -> Ticket | None:
        path = self._path(ticket_id)
        try:
            return Ticket.from_json(path.read_text())
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, TypeError):
            return None

    def _transition(self, ticket: Ticket, state: str, **fields) -> bool:
        with self._lock:
            current = self._get(ticket.id)
            if current is None:
                return False
            for key, value in fields.items():
                setattr(current, key, value)
            current.state = state
            if state in TERMINAL:
                current.claimed_by = None
                current.claimed_at = None
            current.history.append(state if state in TERMINAL else f"{state}")
            self._write(current)
            return True

    def finish(self, ticket: Ticket, state: str, **fields) -> None:
        """Move a ticket to a terminal state. One atomic replace, no directory move.

        A worker whose claim was already requeued by the reaper loses: the ticket is
        redone rather than counted twice, which is the rule the old boxes encoded by
        refusing to move a ticket that had gone back to the queue.
        """
        with self._lock:
            current = self._get(ticket.id)
            if current is None or current.state in TERMINAL:
                return
            if current.state == QUEUED:
                return  # the reaper took this claim back while the worker held it
            if (ticket.claimed_by and current.claimed_by
                    and current.claimed_by != ticket.claimed_by):
                return  # another worker owns it now
            self._transition(ticket, state, **fields)

    def save(self, ticket: Ticket) -> None:
        with self._lock:
            self._write(ticket)

    def release(self, ticket: Ticket, note: str = "") -> None:
        """Put a claim back untouched: no attempt spent, because the ticket was never wrong."""
        self._transition(ticket, QUEUED, note=note, claimed_by=None, claimed_at=None)

    def requeue(self, ticket: Ticket, error: str) -> None:
        """Send a failed ticket back with the error attached."""
        with self._lock:
            current = self._get(ticket.id)
            if current is None:
                return
            current.attempts += 1
            current.last_error = error[-4000:]
            current.state = QUEUED
            current.claimed_by = None
            current.claimed_at = None
            current.history.append(f"retry{current.attempts}")
            self._write(current)
            ticket.attempts = current.attempts

    # -- coordination ------------------------------------------------------
    def reap(self, lease_seconds: float, now: float | None = None) -> list:
        """Return claims whose worker stopped heartbeating to the queue."""
        now = now if now is not None else time.time()
        reclaimed = []
        with self._lock:
            for ticket in self.tickets():
                if ticket.state != CLAIMED:
                    continue
                if now - (ticket.claimed_at or 0.0) <= lease_seconds:
                    continue
                ticket.state = QUEUED
                ticket.claimed_by = None
                ticket.claimed_at = None
                self._write(ticket)
                reclaimed.append(ticket.id)
        return reclaimed

    def dedupe(self) -> list:
        """Nothing to dedupe: a ticket has exactly one file. Kept for callers."""
        return []

    def is_drained(self) -> bool:
        return not any(t.state in (QUEUED, CLAIMED) for t in self.tickets())

    def queued_ids(self) -> set:
        return {t.id for t in self.tickets() if t.state == QUEUED}


class EventLog:
    """One JSON line per thing that happened, so a run can be read back later."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def emit(self, event: str, **fields) -> None:
        record = {"ts": round(time.time(), 3), "event": event}
        record.update(fields)
        line = json.dumps(record, sort_keys=True, default=str)
        with self._lock:
            with self.path.open("a") as handle:
                handle.write(line + "\n")

    def read(self) -> list:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
