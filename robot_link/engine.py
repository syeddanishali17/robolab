from __future__ import annotations

import itertools
import uuid
from collections import defaultdict
from datetime import UTC, datetime

from robot_link.metrics import compute_link_verdict, compute_metrics
from robot_link.models import (
    ENGINE_VERSION,
    Command,
    DeliveryAttempt,
    FaultKind,
    IncomingArrival,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    ReceiverVerdict,
    RunDiagnostics,
    RunResult,
    Settings,
    StateInterval,
    Transition,
    TransitionReason,
)
from robot_link.network import build_send_plan
from robot_link.receiver import ReceiverMachine


def _advance_position_mm(
    start_pos_mm: Millimetres,
    elapsed_ms: int,
    state: ReceiverState,
    speed_mm_s: int,
) -> Millimetres:
    if state is not ReceiverState.MOVING:
        return start_pos_mm
    return Millimetres(start_pos_mm + (elapsed_ms * speed_mm_s) // 1_000)


def run_simulation(
    settings: Settings,
    planned_sends: tuple[PlannedSend, ...],
    *,
    run_id: str,
    suite_id: str | None = None,
    extra_arrivals: tuple[IncomingArrival, ...] = (),
    created_at_utc: str | None = None,
    source: str = "simulation",
) -> RunResult:
    """Execute the deterministic event loop over a planned send schedule and optional arrivals."""
    if not run_id:
        raise ValueError("run_id must be a non-empty string.")

    command_by_seq: dict[int, Command] = {}
    for planned in planned_sends:
        if planned.command.run_id != run_id:
            raise ValueError(
                f"PlannedSend seq={planned.command.seq} has run_id={planned.command.run_id!r}, "
                f"expected {run_id!r}."
            )
        if planned.command.seq in command_by_seq:
            raise ValueError(f"Duplicate PlannedSend seq={planned.command.seq}.")
        command_by_seq[planned.command.seq] = planned.command

    dropped_seqs = tuple(
        sorted(
            planned.command.seq
            for planned in planned_sends
            if planned.fault is FaultKind.DROP and len(planned.scheduled_arrivals_ms) == 0
        )
    )

    foreign_run_arrivals = 0
    unknown_seq_arrivals = 0
    per_seq_raw: dict[int, list[tuple[Milliseconds, int]]] = defaultdict(list)
    input_index = 0

    for planned in planned_sends:
        for arrival_ms in planned.scheduled_arrivals_ms:
            per_seq_raw[planned.command.seq].append((arrival_ms, input_index))
            input_index += 1

    for incoming in extra_arrivals:
        if incoming.run_id != run_id:
            foreign_run_arrivals += 1
            continue
        if incoming.seq not in command_by_seq:
            unknown_seq_arrivals += 1
            continue
        per_seq_raw[incoming.seq].append((incoming.arrival_ms, input_index))
        input_index += 1

    ordered_arrivals: list[tuple[Milliseconds, int, int]] = []
    for seq, raw_items in per_seq_raw.items():
        raw_items.sort(key=lambda item: (item[0], item[1]))
        for attempt_no, (arrival_ms, _idx) in enumerate(raw_items, start=1):
            ordered_arrivals.append((arrival_ms, seq, attempt_no))

    ordered_arrivals.sort(key=lambda item: (item[0], item[1], item[2]))

    in_window = [item for item in ordered_arrivals if item[0] < settings.duration_ms]
    outside_window = [item for item in ordered_arrivals if item[0] >= settings.duration_ms]

    receiver = ReceiverMachine(
        timeout_ms=settings.timeout_ms,
        max_age_ms=settings.max_age_ms,
        duration_ms=settings.duration_ms,
    )

    interval_start_ms = Milliseconds(0)
    interval_start_pos_mm = Millimetres(0)
    attempts: list[DeliveryAttempt] = []
    transitions: list[Transition] = []
    intervals: list[StateInterval] = []

    def record_transition(
        at_ms: Milliseconds,
        old_state: ReceiverState,
        new_state: ReceiverState,
        trigger_seq: int | None,
        trigger_attempt_no: int | None,
        reason: TransitionReason,
    ) -> None:
        nonlocal interval_start_ms, interval_start_pos_mm
        elapsed = at_ms - interval_start_ms
        new_pos_mm = _advance_position_mm(
            interval_start_pos_mm, elapsed, old_state, settings.speed_mm_s
        )
        if at_ms > interval_start_ms:
            intervals.append(
                StateInterval(
                    state=old_state,
                    start_ms=interval_start_ms,
                    end_ms=at_ms,
                    start_position_mm=interval_start_pos_mm,
                    end_position_mm=new_pos_mm,
                    open_at_end=False,
                )
            )
        transitions.append(
            Transition(
                event_index=len(transitions),
                at_ms=at_ms,
                old_state=old_state,
                new_state=new_state,
                trigger_seq=trigger_seq,
                trigger_attempt_no=trigger_attempt_no,
                position_mm=new_pos_mm,
                reason=reason,
            )
        )
        interval_start_ms = at_ms
        interval_start_pos_mm = new_pos_mm

    for group_time, group_iter in itertools.groupby(in_window, key=lambda item: item[0]):
        group_items = list(group_iter)

        if group_time < 0:
            for arr_ms, seq, attempt_no in group_items:
                attempt, _maybe_tr = receiver.process_arrival(
                    run_id=run_id,
                    seq=seq,
                    attempt_no=attempt_no,
                    arrival_ms=arr_ms,
                    sent_ms=command_by_seq[seq].sent_ms,
                )
                attempts.append(attempt)
            continue

        if receiver.should_expire_before(group_time):
            expiry_time = receiver.deadline_ms
            if expiry_time is None:  # pragma: no cover - defensive guard
                raise RuntimeError("Active deadline unexpectedly None before expiry.")
            old_state, new_state, reason = receiver.expire_to_hold()
            record_transition(expiry_time, old_state, new_state, None, None, reason)

        for arr_ms, seq, attempt_no in group_items:
            attempt, maybe_tr = receiver.process_arrival(
                run_id=run_id,
                seq=seq,
                attempt_no=attempt_no,
                arrival_ms=arr_ms,
                sent_ms=command_by_seq[seq].sent_ms,
            )
            attempts.append(attempt)
            if maybe_tr is not None:
                old_state, new_state, reason = maybe_tr
                record_transition(group_time, old_state, new_state, seq, attempt_no, reason)

        if receiver.should_expire_at(group_time):
            old_state, new_state, reason = receiver.expire_to_hold()
            record_transition(group_time, old_state, new_state, None, None, reason)

    if receiver.should_expire_before(settings.duration_ms):
        expiry_time = receiver.deadline_ms
        if expiry_time is None:  # pragma: no cover - defensive guard
            raise RuntimeError("Active deadline unexpectedly None before horizon expiry.")
        old_state, new_state, reason = receiver.expire_to_hold()
        record_transition(expiry_time, old_state, new_state, None, None, reason)

    end_ms = settings.duration_ms
    final_elapsed = end_ms - interval_start_ms
    final_pos_mm = _advance_position_mm(
        interval_start_pos_mm, final_elapsed, receiver.state, settings.speed_mm_s
    )
    if end_ms > interval_start_ms:
        intervals.append(
            StateInterval(
                state=receiver.state,
                start_ms=interval_start_ms,
                end_ms=end_ms,
                start_position_mm=interval_start_pos_mm,
                end_position_mm=final_pos_mm,
                open_at_end=receiver.state is ReceiverState.HOLD,
            )
        )

    for arr_ms, seq, attempt_no in outside_window:
        attempt, _maybe_tr = receiver.process_arrival(
            run_id=run_id,
            seq=seq,
            attempt_no=attempt_no,
            arrival_ms=arr_ms,
            sent_ms=command_by_seq[seq].sent_ms,
        )
        attempts.append(attempt)

    attempts_tuple = tuple(attempts)
    transitions_tuple = tuple(transitions)
    intervals_tuple = tuple(intervals)

    metrics = compute_metrics(
        settings=settings,
        planned_sends=planned_sends,
        attempts=attempts_tuple,
        intervals=intervals_tuple,
        dropped_seqs=dropped_seqs,
    )
    link_verdict = compute_link_verdict(metrics)
    diagnostics = RunDiagnostics(
        foreign_run_arrivals=foreign_run_arrivals,
        unknown_seq_arrivals=unknown_seq_arrivals,
    )

    timestamp_utc = created_at_utc if created_at_utc is not None else datetime.now(UTC).isoformat()

    return RunResult(
        run_id=run_id,
        suite_id=suite_id,
        settings=settings,
        dropped_seqs=dropped_seqs,
        planned_sends=planned_sends,
        attempts=attempts_tuple,
        transitions=transitions_tuple,
        intervals=intervals_tuple,
        metrics=metrics,
        diagnostics=diagnostics,
        link_verdict=link_verdict,
        receiver_verdict=ReceiverVerdict.UNCHECKED,
        checks=(),
        created_at_utc=timestamp_utc,
        source=source,
        engine_version=ENGINE_VERSION,
    )


def simulate(
    settings: Settings,
    *,
    run_id: str | None = None,
    suite_id: str | None = None,
    created_at_utc: str | None = None,
    source: str = "simulation",
) -> RunResult:
    """Run one deterministic command-link simulation from validated settings."""
    effective_run_id = run_id if run_id is not None else uuid.uuid4().hex
    planned_sends = build_send_plan(settings, effective_run_id)
    return run_simulation(
        settings,
        planned_sends,
        run_id=effective_run_id,
        suite_id=suite_id,
        created_at_utc=created_at_utc,
        source=source,
    )
