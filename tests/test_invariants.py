from __future__ import annotations

import itertools

import pytest

from robot_link import (
    FaultKind,
    IncomingArrival,
    LossPlan,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    ReceiverVerdict,
    RunResult,
    Scenario,
    Settings,
    build_send_plan,
    default_suite_settings,
    run_simulation,
    simulate,
)


def _assert_e11_invariants(result: RunResult) -> None:
    """Assert all Stage 1 trace conservation and monotonicity invariants (E11)."""
    cfg = result.settings
    metrics = result.metrics

    # 1. State durations sum exactly to the observation horizon.
    assert int(metrics.waiting_ms) + int(metrics.moving_ms) + int(metrics.hold_ms) == int(
        cfg.duration_ms
    )

    # 2. Intervals form a contiguous half-open partition of [0, duration_ms).
    assert len(result.intervals) >= 1
    assert result.intervals[0].start_ms == Milliseconds(0)
    assert result.intervals[-1].end_ms == cfg.duration_ms
    for prev_iv, next_iv in itertools.pairwise(result.intervals):
        assert prev_iv.end_ms == next_iv.start_ms
        assert prev_iv.end_position_mm == next_iv.start_position_mm
        assert prev_iv.state is not next_iv.state

    # 3. Position starts at 0, never decreases, is constant in WAITING/HOLD,
    # and advances at 1,000 mm/s during MOVING.
    assert result.intervals[0].start_position_mm == Millimetres(0)
    for iv in result.intervals:
        assert iv.end_ms > iv.start_ms
        assert iv.end_position_mm >= iv.start_position_mm
        if iv.state in (ReceiverState.WAITING, ReceiverState.HOLD):
            assert iv.end_position_mm == iv.start_position_mm
        else:
            expected_delta = (int(iv.end_ms) - int(iv.start_ms)) * cfg.speed_mm_s // 1_000
            assert int(iv.end_position_mm) - int(iv.start_position_mm) == expected_delta

    assert metrics.final_position_mm == result.intervals[-1].end_position_mm
    assert int(metrics.final_position_mm) == int(metrics.moving_ms) * cfg.speed_mm_s // 1_000

    # 4. Transitions align with interval boundaries and exact integrated positions.
    assert len(result.transitions) == len(result.intervals) - (
        0
        if result.intervals[0].start_ms == Milliseconds(0)
        and result.transitions
        and result.transitions[0].at_ms == Milliseconds(0)
        else 1
    )
    for idx, tr in enumerate(result.transitions):
        assert tr.event_index == idx
        assert Milliseconds(0) <= tr.at_ms < cfg.duration_ms
        assert tr.old_state is not tr.new_state
        # Check position matches integrated moving duration prior to tr.at_ms.
        moving_before = sum(
            int(iv.duration_ms)
            for iv in result.intervals
            if iv.state is ReceiverState.MOVING and iv.end_ms <= tr.at_ms
        )
        assert int(tr.position_mm) == moving_before * cfg.speed_mm_s // 1_000

    # 5. Attempts are sorted in canonical (arrival_ms, seq, attempt_no) order.
    attempt_keys = [(a.arrival_ms, a.seq, a.attempt_no) for a in result.attempts]
    assert attempt_keys == sorted(attempt_keys)

    # 6. Command and attempt totals reconcile exactly.
    assert (
        metrics.accepted_commands
        + metrics.rejected_commands
        + metrics.lost_commands
        + metrics.outside_window_commands
        == metrics.command_count
        == len(result.planned_sends)
    )
    assert (
        metrics.accepted_attempts + metrics.rejected_attempts + metrics.outside_window_attempts
        == metrics.total_attempts
        == len(result.attempts)
    )

    # 7. Stage 1 always leaves receiver verification Unchecked.
    assert result.receiver_verdict is ReceiverVerdict.UNCHECKED
    assert result.checks == ()


def _build_all_stage1_traces() -> list[tuple[str, RunResult]]:
    traces: list[tuple[str, RunResult]] = []

    for cfg in default_suite_settings():
        traces.append(
            (f"default-{cfg.scenario.value}", simulate(cfg, run_id=f"inv-{cfg.scenario.value}"))
        )

    for k in range(1, 11):
        cfg = Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=k,
        )
        traces.append((f"fixed-ten-k{k}", simulate(cfg, run_id=f"inv-k{k}")))

    # Zero-delay edge case (WAITING -> MOVING at t = 0 ms, zero waiting_ms).
    traces.append(
        (
            "zero-delay-clean",
            simulate(
                Settings(
                    delay_ms=Milliseconds(0),
                    scenario=Scenario.CLEAN,
                    loss_plan=LossPlan.NONE,
                    burst_start=0,
                    burst_length=0,
                ),
                run_id="inv-zero-delay",
            ),
        )
    )

    # Silent run (E07) and open HOLD (E06) and leading/trailing drops (E08).
    for label, bs, bl in (
        ("silent", 0, 200),
        ("open-hold", 90, 110),
        ("leading-3", 0, 3),
        ("trailing-3", 197, 3),
    ):
        traces.append(
            (
                label,
                simulate(
                    Settings(
                        scenario=Scenario.BURST,
                        loss_plan=LossPlan.SINGLE_BURST,
                        burst_start=bs,
                        burst_length=bl,
                    ),
                    run_id=f"inv-{label}",
                ),
            )
        )

    # Duplicate + foreign + outside-window boundary trace (E09).
    burst_cfg = Settings(
        scenario=Scenario.BURST,
        loss_plan=LossPlan.FIXED_TEN,
        burst_start=90,
        burst_length=10,
    )
    run_id = "inv-e09"
    base_plan = build_send_plan(burst_cfg, run_id)
    custom_plan = tuple(
        PlannedSend(
            command=p.command,
            nominal_arrival_ms=p.nominal_arrival_ms,
            fault=FaultKind.DUPLICATE,
            scheduled_arrivals_ms=(Milliseconds(4_460), Milliseconds(4_465)),
        )
        if p.command.seq == 89
        else (
            PlannedSend(
                command=p.command,
                nominal_arrival_ms=p.nominal_arrival_ms,
                fault=FaultKind.DELAY,
                scheduled_arrivals_ms=(Milliseconds(10_000),),
            )
            if p.command.seq == 199
            else p
        )
        for p in base_plan
    )
    traces.append(
        (
            "e09-duplicate-boundary",
            run_simulation(
                burst_cfg,
                custom_plan,
                run_id=run_id,
                extra_arrivals=(
                    IncomingArrival(run_id="foreign", seq=90, arrival_ms=Milliseconds(4_510)),
                ),
            ),
        )
    )

    return traces


_STAGE1_TRACES = _build_all_stage1_traces()


@pytest.mark.parametrize(
    ("label", "result"),
    _STAGE1_TRACES,
    ids=[label for label, _ in _STAGE1_TRACES],
)
def test_e11_trace_invariants_across_all_scenarios(label: str, result: RunResult) -> None:
    """E11: Every trace obeys horizon conservation, monotonic position, and Unchecked status."""
    assert label
    _assert_e11_invariants(result)
