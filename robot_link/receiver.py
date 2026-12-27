from __future__ import annotations

from robot_link.models import (
    AttemptDecision,
    AttemptReason,
    DeliveryAttempt,
    Milliseconds,
    ReceiverState,
    TransitionReason,
)


def remaining_ms(deadline: Milliseconds, now: Milliseconds) -> Milliseconds:
    """Return remaining timer budget at time `now`, floored at 0 ms."""
    return Milliseconds(max(0, deadline - now))


def evaluate_arrival(
    *,
    arrival_ms: Milliseconds,
    sent_ms: Milliseconds,
    seq: int,
    max_age_ms: Milliseconds,
    duration_ms: Milliseconds,
    last_accepted_seq: int | None,
    accepted_seqs: frozenset[int],
) -> tuple[AttemptDecision, AttemptReason, Milliseconds]:
    """Classify one command arrival with strict precedence.

    Precedence:
    1. arrival_ms >= duration_ms -> outside_window
    2. age_ms < 0 -> rejected (clock_error)
    3. age_ms > max_age_ms -> rejected (too_old)
    4. seq <= last_accepted_seq -> rejected (duplicate_seq vs out_of_order)
    5. otherwise -> accepted
    """
    age_ms = Milliseconds(arrival_ms - sent_ms)
    if arrival_ms >= duration_ms:
        return (AttemptDecision.OUTSIDE_WINDOW, AttemptReason.OUTSIDE_WINDOW, age_ms)
    if age_ms < 0:
        return (AttemptDecision.REJECTED, AttemptReason.CLOCK_ERROR, age_ms)
    if age_ms > max_age_ms:
        return (AttemptDecision.REJECTED, AttemptReason.TOO_OLD, age_ms)
    if last_accepted_seq is not None and seq <= last_accepted_seq:
        if seq in accepted_seqs:
            return (AttemptDecision.REJECTED, AttemptReason.DUPLICATE_SEQ, age_ms)
        return (AttemptDecision.REJECTED, AttemptReason.OUT_OF_ORDER, age_ms)
    return (AttemptDecision.ACCEPTED, AttemptReason.ACCEPTED, age_ms)


class ReceiverMachine:
    """Deterministic single-deadline receiver state machine."""

    __slots__ = (
        "_accepted_seqs",
        "deadline_ms",
        "duration_ms",
        "last_accepted_seq",
        "max_age_ms",
        "state",
        "timeout_ms",
    )

    def __init__(
        self,
        *,
        timeout_ms: Milliseconds,
        max_age_ms: Milliseconds,
        duration_ms: Milliseconds,
    ) -> None:
        self.timeout_ms: Milliseconds = timeout_ms
        self.max_age_ms: Milliseconds = max_age_ms
        self.duration_ms: Milliseconds = duration_ms
        self.state: ReceiverState = ReceiverState.WAITING
        self.last_accepted_seq: int | None = None
        self._accepted_seqs: set[int] = set()
        self.deadline_ms: Milliseconds | None = None

    def should_expire_before(self, time_ms: Milliseconds) -> bool:
        """True when an active deadline expires strictly earlier than `time_ms`."""
        return (
            self.state is ReceiverState.MOVING
            and self.deadline_ms is not None
            and self.deadline_ms < time_ms
        )

    def should_expire_at(self, time_ms: Milliseconds) -> bool:
        """True when an active deadline remains equal to `time_ms` after processing a group."""
        return (
            self.state is ReceiverState.MOVING
            and self.deadline_ms is not None
            and self.deadline_ms == time_ms
        )

    def expire_to_hold(self) -> tuple[ReceiverState, ReceiverState, TransitionReason]:
        """Transition from MOVING to HOLD and clear the active deadline."""
        if self.state is not ReceiverState.MOVING or self.deadline_ms is None:
            raise RuntimeError("Cannot expire to HOLD without an active MOVING deadline.")
        self.state = ReceiverState.HOLD
        self.deadline_ms = None
        return (ReceiverState.MOVING, ReceiverState.HOLD, TransitionReason.TIMEOUT)

    def process_arrival(
        self,
        *,
        run_id: str,
        seq: int,
        attempt_no: int,
        arrival_ms: Milliseconds,
        sent_ms: Milliseconds,
    ) -> tuple[DeliveryAttempt, tuple[ReceiverState, ReceiverState, TransitionReason] | None]:
        """Evaluate an arrival and update receiver state/deadline only on acceptance."""
        decision, reason, age_ms = evaluate_arrival(
            arrival_ms=arrival_ms,
            sent_ms=sent_ms,
            seq=seq,
            max_age_ms=self.max_age_ms,
            duration_ms=self.duration_ms,
            last_accepted_seq=self.last_accepted_seq,
            accepted_seqs=frozenset(self._accepted_seqs),
        )
        attempt = DeliveryAttempt(
            run_id=run_id,
            seq=seq,
            attempt_no=attempt_no,
            arrival_ms=arrival_ms,
            age_ms=age_ms,
            decision=decision,
            reason=reason,
        )

        if decision is not AttemptDecision.ACCEPTED:
            return (attempt, None)

        self.last_accepted_seq = seq
        self._accepted_seqs.add(seq)
        self.deadline_ms = Milliseconds(arrival_ms + self.timeout_ms)

        if self.state is ReceiverState.WAITING:
            self.state = ReceiverState.MOVING
            return (
                attempt,
                (ReceiverState.WAITING, ReceiverState.MOVING, TransitionReason.FIRST_ACCEPTED),
            )
        if self.state is ReceiverState.HOLD:
            self.state = ReceiverState.MOVING
            return (
                attempt,
                (ReceiverState.HOLD, ReceiverState.MOVING, TransitionReason.RECOVERED),
            )
        return (attempt, None)
