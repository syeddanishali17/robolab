from __future__ import annotations

import itertools
from collections import defaultdict

from robot_link.models import (
    AttemptDecision,
    CommandOutcome,
    DeliveryAttempt,
    FaultKind,
    LinkVerdict,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    RunMetrics,
    RunResult,
    Settings,
    StateInterval,
)


def classify_commands(
    planned_sends: tuple[PlannedSend, ...],
    attempts: tuple[DeliveryAttempt, ...],
) -> tuple[CommandOutcome, ...]:
    """Classify each unique sent command using the Section 5 counting rule.

    A command is accepted if any in-window attempt was accepted; otherwise rejected if at least
    one in-window attempt failed; lost if deliberately dropped with no in-window attempt; or
    outside_window if all scheduled arrivals fell at or beyond the observation boundary.
    """
    attempts_by_seq: dict[int, list[DeliveryAttempt]] = defaultdict(list)
    for attempt in attempts:
        attempts_by_seq[attempt.seq].append(attempt)

    outcomes: list[CommandOutcome] = []
    for planned in planned_sends:
        seq_attempts = attempts_by_seq.get(planned.command.seq, [])
        if any(a.decision is AttemptDecision.ACCEPTED for a in seq_attempts):
            outcomes.append(CommandOutcome.ACCEPTED)
        elif any(a.decision is AttemptDecision.REJECTED for a in seq_attempts):
            outcomes.append(CommandOutcome.REJECTED)
        elif planned.fault is FaultKind.DROP and not seq_attempts:
            outcomes.append(CommandOutcome.LOST)
        elif any(a.decision is AttemptDecision.OUTSIDE_WINDOW for a in seq_attempts):
            outcomes.append(CommandOutcome.OUTSIDE_WINDOW)
        else:
            outcomes.append(CommandOutcome.LOST)
    return tuple(outcomes)


def loss_periods(dropped_seqs: tuple[int, ...]) -> tuple[int, ...]:
    """Return lengths of consecutive dropped sequence runs (RFC 3357 style)."""
    if not dropped_seqs:
        return ()
    sorted_seqs = sorted(dropped_seqs)
    periods: list[int] = []
    run_length = 1
    for prev_seq, curr_seq in itertools.pairwise(sorted_seqs):
        if curr_seq == prev_seq + 1:
            run_length += 1
        else:
            periods.append(run_length)
            run_length = 1
    periods.append(run_length)
    return tuple(periods)


def loss_distances(dropped_seqs: tuple[int, ...]) -> tuple[int, ...]:
    """Return loss distances: 0 for the first dropped seq, then seq[i] - seq[i - 1]."""
    if not dropped_seqs:
        return ()
    sorted_seqs = sorted(dropped_seqs)
    distances: list[int] = [0]
    for prev_seq, curr_seq in itertools.pairwise(sorted_seqs):
        distances.append(curr_seq - prev_seq)
    return tuple(distances)


def compute_metrics(
    *,
    settings: Settings,
    planned_sends: tuple[PlannedSend, ...],
    attempts: tuple[DeliveryAttempt, ...],
    intervals: tuple[StateInterval, ...],
    dropped_seqs: tuple[int, ...],
) -> RunMetrics:
    """Compute all Stage 1 interval, gap, loss-pattern, and distance metrics."""
    outcomes = classify_commands(planned_sends, attempts)
    accepted_commands = sum(1 for o in outcomes if o is CommandOutcome.ACCEPTED)
    rejected_commands = sum(1 for o in outcomes if o is CommandOutcome.REJECTED)
    lost_commands = sum(1 for o in outcomes if o is CommandOutcome.LOST)
    outside_window_commands = sum(1 for o in outcomes if o is CommandOutcome.OUTSIDE_WINDOW)

    accepted_attempts = sum(1 for a in attempts if a.decision is AttemptDecision.ACCEPTED)
    rejected_attempts = sum(1 for a in attempts if a.decision is AttemptDecision.REJECTED)
    outside_window_attempts = sum(
        1 for a in attempts if a.decision is AttemptDecision.OUTSIDE_WINDOW
    )

    waiting_total = sum(
        int(iv.duration_ms) for iv in intervals if iv.state is ReceiverState.WAITING
    )
    moving_total = sum(int(iv.duration_ms) for iv in intervals if iv.state is ReceiverState.MOVING)
    hold_total = sum(int(iv.duration_ms) for iv in intervals if iv.state is ReceiverState.HOLD)

    waiting_ms = Milliseconds(waiting_total)
    moving_ms = Milliseconds(moving_total)
    hold_ms = Milliseconds(hold_total)

    final_position_mm = intervals[-1].end_position_mm if intervals else Millimetres(0)

    accepted_times = [a.arrival_ms for a in attempts if a.decision is AttemptDecision.ACCEPTED]
    longest_gap_ms: Milliseconds | None
    if len(accepted_times) < 2:
        longest_gap_ms = None
    else:
        longest_gap_ms = Milliseconds(
            max(curr - prev for prev, curr in itertools.pairwise(accepted_times))
        )

    trailing_silence_ms: Milliseconds | None = (
        Milliseconds(settings.duration_ms - accepted_times[-1]) if accepted_times else None
    )
    open_hold_at_end = bool(intervals and intervals[-1].open_at_end)
    motion_share = moving_total / int(settings.duration_ms)

    active_ms = moving_total + hold_total
    continuity_after_startup: float | None = None if active_ms == 0 else moving_total / active_ms
    hold_count = sum(1 for iv in intervals if iv.state is ReceiverState.HOLD)

    return RunMetrics(
        command_count=len(planned_sends),
        accepted_commands=accepted_commands,
        rejected_commands=rejected_commands,
        lost_commands=lost_commands,
        outside_window_commands=outside_window_commands,
        total_attempts=len(attempts),
        accepted_attempts=accepted_attempts,
        rejected_attempts=rejected_attempts,
        outside_window_attempts=outside_window_attempts,
        waiting_ms=waiting_ms,
        moving_ms=moving_ms,
        hold_ms=hold_ms,
        final_position_mm=final_position_mm,
        longest_gap_ms=longest_gap_ms,
        startup_wait_ms=waiting_ms,
        trailing_silence_ms=trailing_silence_ms,
        open_hold_at_end=open_hold_at_end,
        motion_share=motion_share,
        continuity_after_startup=continuity_after_startup,
        hold_count=hold_count,
        loss_period_lengths=loss_periods(dropped_seqs),
        loss_distances=loss_distances(dropped_seqs),
    )


def compute_link_verdict(metrics: RunMetrics) -> LinkVerdict:
    """Evaluate link continuity over the full run."""
    if metrics.accepted_commands == 0:
        return LinkVerdict.NO_CONNECTION
    if metrics.hold_ms > 0:
        return LinkVerdict.MISSED
    return LinkVerdict.MET


def distance_behind_mm(clean: RunResult, tested: RunResult) -> Millimetres:
    """Return clean final position minus tested final position in millimetres."""
    return Millimetres(clean.metrics.final_position_mm - tested.metrics.final_position_mm)
