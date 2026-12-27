from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from robot_link.models import (
    AttemptDecision,
    AttemptReason,
    CheckRecord,
    CheckResult,
    LinkVerdict,
    Millimetres,
    Milliseconds,
    ReceiverState,
    ReceiverVerdict,
    RunResult,
    TransitionReason,
)


@dataclass(frozen=True, slots=True)
class _MergedSegment:
    start_ms: Milliseconds
    end_ms: Milliseconds
    trigger_seq: int
    trigger_attempt_no: int


def _format_interval_list(
    intervals: tuple[tuple[Milliseconds, Milliseconds, bool], ...],
) -> str:
    if not intervals:
        return "[]"
    parts = [
        f"[{int(start)}, {int(end)}){' (open)' if is_open else ''}"
        for start, end, is_open in intervals
    ]
    return "[" + ", ".join(parts) + "]"


def _format_state_intervals(
    intervals: tuple[tuple[ReceiverState, Milliseconds, Milliseconds, bool], ...],
) -> str:
    parts = [
        f"{state.value}[{int(start)}, {int(end)}){' (open)' if is_open else ''}"
        for state, start, end, is_open in intervals
    ]
    return ", ".join(parts)


def verify(result: RunResult) -> CheckResult:
    """Independently verify a RunResult without calling the receiver or engine.

    Derives expected acceptance decisions in a separate reference pass over the
    send schedule and sorted arrivals, constructs expected MOVING intervals via
    interval merging over `[a, min(a + timeout_ms, duration_ms))`, and compares
    HOLD endpoints, full state intervals, transitions, totals, and verdicts.
    """
    cfg = result.settings
    duration_ms = cfg.duration_ms
    timeout_ms = cfg.timeout_ms
    max_age_ms = cfg.max_age_ms
    speed_mm_s = cfg.speed_mm_s

    sent_by_seq: dict[int, Milliseconds] = {
        planned.command.seq: planned.command.sent_ms for planned in result.planned_sends
    }
    scheduled_by_seq: dict[int, Counter[int]] = {
        planned.command.seq: Counter(int(ts) for ts in planned.scheduled_arrivals_ms)
        for planned in result.planned_sends
    }

    checks: list[CheckRecord] = []

    def add_check(
        requirement_id: str,
        expected: str,
        observed: str,
        status: str,
        explanation: str,
    ) -> None:
        checks.append(
            CheckRecord(
                check_index=len(checks),
                requirement_id=requirement_id,
                expected=expected,
                observed=observed,
                status=status,
                explanation=explanation,
            )
        )

    # Check 0: Arrival ledger integrity (run_id, known seq, sorting, attempts, scheduled coverage).
    ledger_issues: list[str] = []
    observed_keys = [(a.arrival_ms, a.seq, a.attempt_no) for a in result.attempts]
    if observed_keys != sorted(observed_keys):
        ledger_issues.append("attempts are not sorted by (arrival_ms, seq, attempt_no)")

    observed_by_seq: dict[int, list[tuple[int, Milliseconds]]] = defaultdict(list)
    for att in result.attempts:
        if att.run_id != result.run_id:
            ledger_issues.append(f"foreign run_id {att.run_id!r} in attempts for seq #{att.seq}")
        if att.seq not in sent_by_seq:
            ledger_issues.append(f"unknown seq #{att.seq} in attempts")
        else:
            observed_by_seq[att.seq].append((att.attempt_no, att.arrival_ms))

    for seq, items in observed_by_seq.items():
        by_attempt_no = sorted(items, key=lambda pair: pair[0])
        expected_nos = list(range(1, len(items) + 1))
        if [pair[0] for pair in by_attempt_no] != expected_nos:
            ledger_issues.append(f"seq #{seq} attempt numbers are not consecutive 1..{len(items)}")
        arrival_order = [pair[1] for pair in by_attempt_no]
        if arrival_order != sorted(arrival_order):
            ledger_issues.append(f"seq #{seq} attempt numbers are not in arrival order")

    for seq, scheduled_counts in scheduled_by_seq.items():
        observed_counts = Counter(int(ts) for _no, ts in observed_by_seq.get(seq, []))
        missing = scheduled_counts - observed_counts
        if missing:
            ledger_issues.append(
                f"seq #{seq} missing scheduled arrival(s) {sorted(missing.elements())}"
            )

    if ledger_issues:
        add_check(
            "arrival_ledger",
            "valid sorted attempts covering all scheduled arrivals",
            f"{len(ledger_issues)} ledger issue(s)",
            "Failed",
            "; ".join(ledger_issues),
        )
    else:
        add_check(
            "arrival_ledger",
            f"{len(result.attempts)} valid sorted attempts",
            f"{len(result.attempts)} valid sorted attempts",
            "Passed",
            "All scheduled arrivals are present in (arrival_ms, seq, attempt_no) order.",
        )

    # Check 1: Independent acceptance decision pass.
    sorted_attempts = sorted(result.attempts, key=lambda a: (a.arrival_ms, a.seq, a.attempt_no))
    last_accepted_seq: int | None = None
    accepted_seqs: set[int] = set()
    accepted_events: list[tuple[Milliseconds, int, int]] = []
    decision_mismatches: list[str] = []

    for att in sorted_attempts:
        sent_ms = sent_by_seq.get(att.seq)
        if sent_ms is None:
            continue
        exp_age = Milliseconds(att.arrival_ms - sent_ms)
        if att.arrival_ms >= duration_ms:
            exp_decision = AttemptDecision.OUTSIDE_WINDOW
            exp_reason = AttemptReason.OUTSIDE_WINDOW
        elif exp_age < 0:
            exp_decision = AttemptDecision.REJECTED
            exp_reason = AttemptReason.CLOCK_ERROR
        elif exp_age > max_age_ms:
            exp_decision = AttemptDecision.REJECTED
            exp_reason = AttemptReason.TOO_OLD
        elif last_accepted_seq is not None and att.seq <= last_accepted_seq:
            exp_decision = AttemptDecision.REJECTED
            exp_reason = (
                AttemptReason.DUPLICATE_SEQ
                if att.seq in accepted_seqs
                else AttemptReason.OUT_OF_ORDER
            )
        else:
            exp_decision = AttemptDecision.ACCEPTED
            exp_reason = AttemptReason.ACCEPTED
            last_accepted_seq = att.seq
            accepted_seqs.add(att.seq)
            accepted_events.append((att.arrival_ms, att.seq, att.attempt_no))

        if (att.age_ms, att.decision, att.reason) != (exp_age, exp_decision, exp_reason):
            decision_mismatches.append(
                f"seq #{att.seq} attempt {att.attempt_no} at {int(att.arrival_ms)} ms: "
                f"expected ({int(exp_age)}, {exp_decision.value}, {exp_reason.value}) "
                f"!= observed ({int(att.age_ms)}, {att.decision.value}, {att.reason.value})"
            )

    if decision_mismatches:
        add_check(
            "acceptance_decisions",
            f"{len(accepted_events)} accepted, all decisions matching rules",
            f"{len(decision_mismatches)} decision mismatch(es)",
            "Failed",
            "; ".join(decision_mismatches[:5]),
        )
    else:
        add_check(
            "acceptance_decisions",
            f"{len(accepted_events)} accepted across {len(sorted_attempts)} attempts",
            f"{len(accepted_events)} accepted across {len(sorted_attempts)} attempts",
            "Passed",
            "Every attempt age, decision, and reason matches the independent reference pass.",
        )

    # Branch A: Silent run (zero independently accepted commands).
    if not accepted_events:
        expected_silent_intervals = ((ReceiverState.WAITING, Milliseconds(0), duration_ms, False),)
        observed_intervals = tuple(
            (iv.state, iv.start_ms, iv.end_ms, iv.open_at_end) for iv in result.intervals
        )
        add_check(
            "motion_intervals",
            "No motion to assess (0 accepted commands)",
            f"moving_ms={int(result.metrics.moving_ms)}, hold_ms={int(result.metrics.hold_ms)}",
            "No motion to assess",
            "No command was accepted; motion continuity has no motion to assess.",
        )

        silent_issues: list[str] = []
        if observed_intervals != expected_silent_intervals:
            silent_issues.append(
                f"intervals expected {_format_state_intervals(expected_silent_intervals)} "
                f"!= observed {_format_state_intervals(observed_intervals)}"
            )
        if result.transitions:
            silent_issues.append(f"expected 0 transitions, observed {len(result.transitions)}")
        if result.metrics.waiting_ms != duration_ms:
            silent_issues.append(
                f"waiting_ms expected {int(duration_ms)} "
                f"!= observed {int(result.metrics.waiting_ms)}"
            )
        if result.metrics.moving_ms != Milliseconds(0) or result.metrics.hold_ms != Milliseconds(0):
            silent_issues.append(
                f"expected moving_ms=0 and hold_ms=0, "
                f"observed moving_ms={int(result.metrics.moving_ms)}, "
                f"hold_ms={int(result.metrics.hold_ms)}"
            )
        if result.metrics.final_position_mm != Millimetres(0):
            silent_issues.append(
                f"final_position_mm expected 0 != observed {int(result.metrics.final_position_mm)}"
            )
        if result.link_verdict is not LinkVerdict.NO_CONNECTION:
            silent_issues.append(
                f"link_verdict expected 'No connection' != observed {result.link_verdict.value!r}"
            )

        if silent_issues:
            add_check(
                "silent_waiting",
                f"WAITING[0, {int(duration_ms)}), 0 transitions, pos=0, No connection",
                "; ".join(silent_issues),
                "Failed",
                "Silent run did not remain exclusively in WAITING: " + "; ".join(silent_issues),
            )
        else:
            add_check(
                "silent_waiting",
                f"WAITING[0, {int(duration_ms)}), 0 transitions, pos=0, No connection",
                f"WAITING[0, {int(duration_ms)}), 0 transitions, pos=0, No connection",
                "Passed",
                "Receiver remained in WAITING for the entire horizon with zero motion.",
            )

        all_passed = all(c.status in ("Passed", "No motion to assess") for c in checks)
        verdict = ReceiverVerdict.NO_MOTION_TO_ASSESS if all_passed else ReceiverVerdict.FAILED
        return CheckResult(
            run_id=result.run_id,
            passed=all_passed,
            receiver_verdict=verdict,
            checks=tuple(checks),
            expected_intervals=expected_silent_intervals,
            expected_hold_intervals=(),
        )

    # Branch B: Active run — merge `[a, min(a + timeout_ms, duration_ms))` movement intervals.
    merged_moving: list[_MergedSegment] = []
    for arrival_ms, seq, attempt_no in accepted_events:
        seg_start = arrival_ms
        seg_end = Milliseconds(min(int(arrival_ms) + int(timeout_ms), int(duration_ms)))
        if not merged_moving:
            merged_moving.append(_MergedSegment(seg_start, seg_end, seq, attempt_no))
            continue
        last_seg = merged_moving[-1]
        if seg_start <= last_seg.end_ms:
            if seg_end > last_seg.end_ms:
                merged_moving[-1] = _MergedSegment(
                    last_seg.start_ms,
                    seg_end,
                    last_seg.trigger_seq,
                    last_seg.trigger_attempt_no,
                )
        else:
            merged_moving.append(_MergedSegment(seg_start, seg_end, seq, attempt_no))

    expected_intervals_list: list[tuple[ReceiverState, Milliseconds, Milliseconds, bool]] = []
    expected_holds_list: list[tuple[Milliseconds, Milliseconds, bool]] = []
    expected_transitions_list: list[
        tuple[
            Milliseconds,
            ReceiverState,
            ReceiverState,
            int | None,
            int | None,
            Millimetres,
            TransitionReason,
        ]
    ] = []

    first_start = merged_moving[0].start_ms
    if first_start > 0:
        expected_intervals_list.append((ReceiverState.WAITING, Milliseconds(0), first_start, False))

    moving_accum_ms = 0
    for idx, seg in enumerate(merged_moving):
        pos_at_start = Millimetres((moving_accum_ms * speed_mm_s) // 1_000)
        expected_transitions_list.append(
            (
                seg.start_ms,
                ReceiverState.WAITING if idx == 0 else ReceiverState.HOLD,
                ReceiverState.MOVING,
                seg.trigger_seq,
                seg.trigger_attempt_no,
                pos_at_start,
                TransitionReason.FIRST_ACCEPTED if idx == 0 else TransitionReason.RECOVERED,
            )
        )
        expected_intervals_list.append((ReceiverState.MOVING, seg.start_ms, seg.end_ms, False))
        moving_accum_ms += int(seg.end_ms) - int(seg.start_ms)

        if idx + 1 < len(merged_moving):
            next_start = merged_moving[idx + 1].start_ms
            pos_at_end = Millimetres((moving_accum_ms * speed_mm_s) // 1_000)
            expected_transitions_list.append(
                (
                    seg.end_ms,
                    ReceiverState.MOVING,
                    ReceiverState.HOLD,
                    None,
                    None,
                    pos_at_end,
                    TransitionReason.TIMEOUT,
                )
            )
            expected_intervals_list.append((ReceiverState.HOLD, seg.end_ms, next_start, False))
            expected_holds_list.append((seg.end_ms, next_start, False))
        elif seg.end_ms < duration_ms:
            pos_at_end = Millimetres((moving_accum_ms * speed_mm_s) // 1_000)
            expected_transitions_list.append(
                (
                    seg.end_ms,
                    ReceiverState.MOVING,
                    ReceiverState.HOLD,
                    None,
                    None,
                    pos_at_end,
                    TransitionReason.TIMEOUT,
                )
            )
            expected_intervals_list.append((ReceiverState.HOLD, seg.end_ms, duration_ms, True))
            expected_holds_list.append((seg.end_ms, duration_ms, True))

    expected_intervals = tuple(expected_intervals_list)
    expected_holds = tuple(expected_holds_list)
    expected_transitions = tuple(expected_transitions_list)

    # Check 2: HOLD interval endpoints (catches E12 shifted HOLDs even when total duration matches).
    observed_holds = tuple(
        (iv.start_ms, iv.end_ms, iv.open_at_end)
        for iv in result.intervals
        if iv.state is ReceiverState.HOLD
    )
    if observed_holds == expected_holds:
        add_check(
            "hold_intervals",
            _format_interval_list(expected_holds),
            _format_interval_list(observed_holds),
            "Passed",
            "Observed HOLD interval boundaries match the independently merged schedule.",
        )
    else:
        boundary_diffs: list[str] = []
        if len(observed_holds) != len(expected_holds):
            boundary_diffs.append(
                f"HOLD count expected {len(expected_holds)} != observed {len(observed_holds)}"
            )
        for idx, (exp_h, obs_h) in enumerate(zip(expected_holds, observed_holds, strict=False), 1):
            exp_s, exp_e, exp_open = exp_h
            obs_s, obs_e, obs_open = obs_h
            if exp_s != obs_s:
                boundary_diffs.append(
                    f"HOLD #{idx} start_ms expected {int(exp_s)} != observed {int(obs_s)}"
                )
            if exp_e != obs_e:
                boundary_diffs.append(
                    f"HOLD #{idx} end_ms expected {int(exp_e)} != observed {int(obs_e)}"
                )
            if exp_open != obs_open:
                boundary_diffs.append(
                    f"HOLD #{idx} open_at_end expected {exp_open} != observed {obs_open}"
                )
        add_check(
            "hold_intervals",
            _format_interval_list(expected_holds),
            _format_interval_list(observed_holds),
            "Failed",
            "HOLD boundary mismatch: " + "; ".join(boundary_diffs),
        )

    # Check 3: Full state interval partition [0, duration_ms).
    observed_intervals = tuple(
        (iv.state, iv.start_ms, iv.end_ms, iv.open_at_end) for iv in result.intervals
    )
    if observed_intervals == expected_intervals:
        add_check(
            "state_intervals",
            _format_state_intervals(expected_intervals),
            _format_state_intervals(observed_intervals),
            "Passed",
            "All WAITING, MOVING, and HOLD interval endpoints match the independent calculation.",
        )
    else:
        add_check(
            "state_intervals",
            _format_state_intervals(expected_intervals),
            _format_state_intervals(observed_intervals),
            "Failed",
            "Observed state interval partition differs from independently expected intervals.",
        )

    # Check 4: Exact state transitions (time, states, triggers, positions, reasons).
    observed_transitions = tuple(
        (
            tr.at_ms,
            tr.old_state,
            tr.new_state,
            tr.trigger_seq,
            tr.trigger_attempt_no,
            tr.position_mm,
            tr.reason,
        )
        for tr in result.transitions
    )
    if observed_transitions == expected_transitions:
        add_check(
            "transitions",
            f"{len(expected_transitions)} transition(s) matching timestamps and triggers",
            f"{len(observed_transitions)} transition(s) matching timestamps and triggers",
            "Passed",
            "All transition timestamps, states, trigger sequences, and positions match.",
        )
    else:
        tr_diffs: list[str] = []
        if len(observed_transitions) != len(expected_transitions):
            tr_diffs.append(
                f"transition count expected {len(expected_transitions)} "
                f"!= observed {len(observed_transitions)}"
            )
        for idx, (exp_t, obs_t) in enumerate(
            zip(expected_transitions, observed_transitions, strict=False)
        ):
            if exp_t != obs_t:
                tr_diffs.append(
                    f"transition #{idx}: expected at={int(exp_t[0])} "
                    f"{exp_t[1].value}->{exp_t[2].value} seq={exp_t[3]} pos={int(exp_t[5])} "
                    f"!= observed at={int(obs_t[0])} "
                    f"{obs_t[1].value}->{obs_t[2].value} seq={obs_t[3]} pos={int(obs_t[5])}"
                )
        add_check(
            "transitions",
            f"{len(expected_transitions)} expected transition(s)",
            f"{len(observed_transitions)} observed transition(s)",
            "Failed",
            "; ".join(tr_diffs[:5]),
        )

    # Check 5: Totals, integrated position, and link verdict.
    exp_waiting = sum(
        int(e) - int(s) for st, s, e, _o in expected_intervals if st is ReceiverState.WAITING
    )
    exp_moving = sum(
        int(e) - int(s) for st, s, e, _o in expected_intervals if st is ReceiverState.MOVING
    )
    exp_hold = sum(
        int(e) - int(s) for st, s, e, _o in expected_intervals if st is ReceiverState.HOLD
    )
    exp_pos = (exp_moving * speed_mm_s) // 1_000
    exp_link = LinkVerdict.MISSED if exp_hold > 0 else LinkVerdict.MET

    expected_summary = (
        f"waiting={exp_waiting}, moving={exp_moving}, hold={exp_hold}, "
        f"pos={exp_pos}, link={exp_link.value}"
    )
    observed_summary = (
        f"waiting={int(result.metrics.waiting_ms)}, moving={int(result.metrics.moving_ms)}, "
        f"hold={int(result.metrics.hold_ms)}, pos={int(result.metrics.final_position_mm)}, "
        f"link={result.link_verdict.value}"
    )
    if expected_summary == observed_summary:
        add_check(
            "totals_and_position",
            expected_summary,
            observed_summary,
            "Passed",
            "State durations, final position, and link continuity verdict match.",
        )
    else:
        add_check(
            "totals_and_position",
            expected_summary,
            observed_summary,
            "Failed",
            f"Summary mismatch: expected ({expected_summary}) != observed ({observed_summary}).",
        )

    all_passed = all(c.status == "Passed" for c in checks)
    verdict = ReceiverVerdict.PASSED if all_passed else ReceiverVerdict.FAILED
    return CheckResult(
        run_id=result.run_id,
        passed=all_passed,
        receiver_verdict=verdict,
        checks=tuple(checks),
        expected_intervals=expected_intervals,
        expected_hold_intervals=expected_holds,
    )


def apply_verification(
    result: RunResult,
    check_result: CheckResult | None = None,
) -> RunResult:
    """Return a new verified RunResult without mutating the original trace."""
    evaluated = check_result if check_result is not None else verify(result)
    if evaluated.run_id != result.run_id:
        raise ValueError(
            f"CheckResult run_id {evaluated.run_id!r} does not match RunResult {result.run_id!r}."
        )
    return replace(
        result,
        receiver_verdict=evaluated.receiver_verdict,
        checks=evaluated.checks,
    )
