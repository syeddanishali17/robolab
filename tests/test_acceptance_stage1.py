from __future__ import annotations

import pytest

from robot_link import (
    AttemptDecision,
    AttemptReason,
    FaultKind,
    IncomingArrival,
    LinkVerdict,
    LossPlan,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    ReceiverVerdict,
    Scenario,
    Settings,
    TransitionReason,
    build_send_plan,
    default_suite_settings,
    distance_behind_mm,
    fixed_loss_plan,
    run_simulation,
    simulate,
)


def _override_plan(
    base_plan: tuple[PlannedSend, ...],
    *,
    drop_seqs: frozenset[int] = frozenset(),
    custom_arrivals: dict[int, tuple[FaultKind, tuple[Milliseconds, ...]]] | None = None,
) -> tuple[PlannedSend, ...]:
    """Return a new immutable PlannedSend tuple with targeted per-command overrides."""
    overrides = custom_arrivals or {}
    updated: list[PlannedSend] = []
    for planned in base_plan:
        seq = planned.command.seq
        if seq in overrides:
            fault, arrivals = overrides[seq]
            updated.append(
                PlannedSend(
                    command=planned.command,
                    nominal_arrival_ms=planned.nominal_arrival_ms,
                    fault=fault,
                    scheduled_arrivals_ms=arrivals,
                )
            )
        elif seq in drop_seqs:
            updated.append(
                PlannedSend(
                    command=planned.command,
                    nominal_arrival_ms=planned.nominal_arrival_ms,
                    fault=FaultKind.DROP,
                    scheduled_arrivals_ms=(),
                )
            )
        else:
            updated.append(planned)
    return tuple(updated)


def _clean_settings() -> Settings:
    return Settings(
        scenario=Scenario.CLEAN,
        loss_plan=LossPlan.NONE,
        burst_start=90,
        burst_length=0,
    )


@pytest.mark.parametrize(
    (
        "index",
        "expected_scenario",
        "expected_lost",
        "expected_rejected",
        "expected_accepted",
        "expected_attempts",
        "expected_gap_ms",
        "expected_hold_ms",
        "expected_pos_mm",
        "expected_behind_mm",
        "expected_verdict",
        "expected_periods",
        "expected_distances",
    ),
    [
        (
            0,
            Scenario.CLEAN,
            0,
            0,
            200,
            200,
            50,
            0,
            9_990,
            0,
            LinkVerdict.MET,
            (),
            (),
        ),
        (
            1,
            Scenario.SCATTERED,
            10,
            0,
            190,
            190,
            100,
            0,
            9_990,
            0,
            LinkVerdict.MET,
            (1, 1, 1, 1, 1, 1, 1, 1, 1, 1),
            (0, 20, 20, 20, 20, 20, 20, 20, 20, 20),
        ),
        (
            2,
            Scenario.BURST,
            10,
            0,
            190,
            190,
            550,
            400,
            9_590,
            400,
            LinkVerdict.MISSED,
            (10,),
            (0, 1, 1, 1, 1, 1, 1, 1, 1, 1),
        ),
        (
            3,
            Scenario.DELAY_STALL,
            0,
            9,
            191,
            200,
            550,
            400,
            9_590,
            400,
            LinkVerdict.MISSED,
            (),
            (),
        ),
    ],
)
def test_e01_four_default_reference_runs(
    index: int,
    expected_scenario: Scenario,
    expected_lost: int,
    expected_rejected: int,
    expected_accepted: int,
    expected_attempts: int,
    expected_gap_ms: int,
    expected_hold_ms: int,
    expected_pos_mm: int,
    expected_behind_mm: int,
    expected_verdict: LinkVerdict,
    expected_periods: tuple[int, ...],
    expected_distances: tuple[int, ...],
) -> None:
    """E01: Every count, gap, HOLD, loss pattern, and position matches Section 1."""
    suite_settings = default_suite_settings()
    clean_result = simulate(suite_settings[0], run_id="e01-clean")
    result = simulate(suite_settings[index], run_id=f"e01-{expected_scenario.value}")

    assert result.settings.scenario is expected_scenario
    assert result.metrics.command_count == 200
    assert result.metrics.lost_commands == expected_lost
    assert result.metrics.rejected_commands == expected_rejected
    assert result.metrics.accepted_commands == expected_accepted
    assert result.metrics.total_attempts == expected_attempts
    assert result.metrics.longest_gap_ms == Milliseconds(expected_gap_ms)
    assert result.metrics.hold_ms == Milliseconds(expected_hold_ms)
    assert result.metrics.waiting_ms == Milliseconds(10)
    assert result.metrics.moving_ms == Milliseconds(9_990 - expected_hold_ms)
    assert result.metrics.final_position_mm == Millimetres(expected_pos_mm)
    assert distance_behind_mm(clean_result, result) == Millimetres(expected_behind_mm)
    assert result.metrics.loss_period_lengths == expected_periods
    assert result.metrics.loss_distances == expected_distances
    assert result.link_verdict is expected_verdict
    assert result.receiver_verdict is ReceiverVerdict.UNCHECKED
    assert result.checks == ()


def test_e01_standard_suite_row_totals() -> None:
    """E01 / Section 5 cross-check: 800 total sends and 780 total arrivals across the 4 runs."""
    results = tuple(
        simulate(cfg, run_id=f"suite-{cfg.scenario.value}", suite_id="suite-std")
        for cfg in default_suite_settings()
    )
    assert sum(len(r.planned_sends) for r in results) == 800
    assert sum(len(r.attempts) for r in results) == 780


def test_e02_delay_stall_batch_at_5010ms() -> None:
    """E02: Simultaneous release at 5,010 ms rejects #90-#98, resumes on #99, accepts #100."""
    settings = Settings(
        scenario=Scenario.DELAY_STALL,
        loss_plan=LossPlan.NONE,
        burst_start=90,
        burst_length=10,
    )
    result = simulate(settings, run_id="e02-delay-stall")

    batch = [attempt for attempt in result.attempts if attempt.arrival_ms == Milliseconds(5_010)]
    assert [attempt.seq for attempt in batch] == list(range(90, 101))
    assert [int(attempt.age_ms) for attempt in batch] == [
        510,
        460,
        410,
        360,
        310,
        260,
        210,
        160,
        110,
        60,
        10,
    ]

    for stale_attempt in batch[:9]:
        assert stale_attempt.decision is AttemptDecision.REJECTED
        assert stale_attempt.reason is AttemptReason.TOO_OLD

    assert batch[9].seq == 99
    assert batch[9].decision is AttemptDecision.ACCEPTED
    assert batch[9].reason is AttemptReason.ACCEPTED

    assert batch[10].seq == 100
    assert batch[10].decision is AttemptDecision.ACCEPTED
    assert batch[10].reason is AttemptReason.ACCEPTED

    recoveries = [tr for tr in result.transitions if tr.reason is TransitionReason.RECOVERED]
    assert len(recoveries) == 1
    assert recoveries[0].at_ms == Milliseconds(5_010)
    assert recoveries[0].old_state is ReceiverState.HOLD
    assert recoveries[0].new_state is ReceiverState.MOVING
    assert recoveries[0].trigger_seq == 99
    assert recoveries[0].trigger_attempt_no == 1
    assert recoveries[0].position_mm == Millimetres(4_600)
    assert len(result.transitions) == 3


def test_e03_out_of_order_rejection_no_hold() -> None:
    """E03: #90 takes 80 ms (arrives 4,580 ms), #91 takes 10 ms (4,560 ms); #90 rejected."""
    settings = _clean_settings()
    run_id = "e03-ooo"
    base_plan = build_send_plan(settings, run_id)
    plan = _override_plan(
        base_plan,
        custom_arrivals={
            90: (FaultKind.DELAY, (Milliseconds(4_580),)),
        },
    )
    result = run_simulation(settings, plan, run_id=run_id)

    window_attempts = [a for a in result.attempts if a.seq in (90, 91)]
    assert [
        (a.seq, int(a.arrival_ms), int(a.age_ms), a.decision, a.reason) for a in window_attempts
    ] == [
        (91, 4_560, 10, AttemptDecision.ACCEPTED, AttemptReason.ACCEPTED),
        (90, 4_580, 80, AttemptDecision.REJECTED, AttemptReason.OUT_OF_ORDER),
    ]
    assert result.metrics.hold_ms == Milliseconds(0)
    assert result.metrics.accepted_commands == 199
    assert result.metrics.rejected_commands == 1
    assert result.metrics.final_position_mm == Millimetres(9_990)
    assert result.metrics.longest_gap_ms == Milliseconds(100)
    assert result.link_verdict is LinkVerdict.MET


def test_e04_age_boundaries_and_timer_non_reset() -> None:
    """E04: Age -1 (clock_error), 100 (accepted), 101 (too_old); rejections do not reset timer."""
    settings = _clean_settings()

    # Case 1: age -1 ms on #90 (sent 4,500 -> arrives 4,499) with #91-#92 dropped.
    run_neg = "e04-neg"
    plan_neg = _override_plan(
        build_send_plan(settings, run_neg),
        drop_seqs=frozenset({91, 92}),
        custom_arrivals={90: (FaultKind.DELAY, (Milliseconds(4_499),))},
    )
    res_neg = run_simulation(settings, plan_neg, run_id=run_neg)
    att_neg = next(a for a in res_neg.attempts if a.seq == 90)
    assert att_neg.age_ms == Milliseconds(-1)
    assert att_neg.decision is AttemptDecision.REJECTED
    assert att_neg.reason is AttemptReason.CLOCK_ERROR
    hold_neg = [iv for iv in res_neg.intervals if iv.state is ReceiverState.HOLD]
    assert len(hold_neg) == 1
    assert (hold_neg[0].start_ms, hold_neg[0].end_ms) == (
        Milliseconds(4_610),
        Milliseconds(4_660),
    )

    # Case 2: age 100 ms on #90 (sent 4,500 -> arrives 4,600) with #91-#92 dropped:
    # accepted and resets the active timer.
    run_100 = "e04-100"
    plan_100 = _override_plan(
        build_send_plan(settings, run_100),
        drop_seqs=frozenset({91, 92}),
        custom_arrivals={90: (FaultKind.DELAY, (Milliseconds(4_600),))},
    )
    res_100 = run_simulation(settings, plan_100, run_id=run_100)
    att_100 = next(a for a in res_100.attempts if a.seq == 90)
    assert att_100.age_ms == Milliseconds(100)
    assert att_100.decision is AttemptDecision.ACCEPTED
    assert att_100.reason is AttemptReason.ACCEPTED
    assert res_100.metrics.hold_ms == Milliseconds(0)
    assert res_100.metrics.final_position_mm == Millimetres(9_990)

    # Case 3: age 101 ms on #90 (sent 4,500 -> arrives 4,601) with #91-#92 dropped:
    # rejected and does NOT reset the active timer.
    run_101 = "e04-101"
    plan_101 = _override_plan(
        build_send_plan(settings, run_101),
        drop_seqs=frozenset({91, 92}),
        custom_arrivals={90: (FaultKind.DELAY, (Milliseconds(4_601),))},
    )
    res_101 = run_simulation(settings, plan_101, run_id=run_101)
    att_101 = next(a for a in res_101.attempts if a.seq == 90)
    assert att_101.age_ms == Milliseconds(101)
    assert att_101.decision is AttemptDecision.REJECTED
    assert att_101.reason is AttemptReason.TOO_OLD
    hold_101 = [iv for iv in res_101.intervals if iv.state is ReceiverState.HOLD]
    assert len(hold_101) == 1
    assert (hold_101[0].start_ms, hold_101[0].end_ms) == (
        Milliseconds(4_610),
        Milliseconds(4_660),
    )

    # Case 4: Strict precedence (negative age beats seq <= last_accepted; too_old beats dup).
    run_prec = "e04-precedence"
    plan_prec = _override_plan(
        build_send_plan(settings, run_prec),
        custom_arrivals={
            0: (FaultKind.DELAY, (Milliseconds(-1),)),  # negative arrival_ms < 0
            89: (
                FaultKind.DUPLICATE,
                (Milliseconds(4_460), Milliseconds(4_560)),  # age 110 > 100 AND duplicate seq
            ),
        },
    )
    res_prec = run_simulation(settings, plan_prec, run_id=run_prec)
    att_zero = next(a for a in res_prec.attempts if a.seq == 0)
    assert att_zero.decision is AttemptDecision.REJECTED
    assert att_zero.reason is AttemptReason.CLOCK_ERROR
    assert res_prec.intervals[0].start_ms == Milliseconds(0)
    dup_89_attempts = [a for a in res_prec.attempts if a.seq == 89]
    assert dup_89_attempts[1].decision is AttemptDecision.REJECTED
    assert dup_89_attempts[1].reason is AttemptReason.TOO_OLD


def test_e05_exact_deadline_boundary_fresh_vs_stale() -> None:
    """E05: Valid arrival at t == deadline prevents HOLD; only stale arrival there enters HOLD."""
    settings = _clean_settings()

    # Subcase A: Fresh #92 arrives exactly at 4,610 ms == deadline -> continues moving.
    run_fresh = "e05-fresh"
    plan_fresh = _override_plan(
        build_send_plan(settings, run_fresh),
        drop_seqs=frozenset({90, 91}),
    )
    res_fresh = run_simulation(settings, plan_fresh, run_id=run_fresh)
    assert res_fresh.metrics.hold_ms == Milliseconds(0)
    assert res_fresh.metrics.longest_gap_ms == Milliseconds(150)
    assert res_fresh.metrics.final_position_mm == Millimetres(9_990)
    assert res_fresh.link_verdict is LinkVerdict.MET

    # Subcase B: Only stale #90 (age 110 ms) arrives at 4,610 ms -> enters HOLD at 4,610 ms.
    run_stale = "e05-stale"
    plan_stale = _override_plan(
        build_send_plan(settings, run_stale),
        drop_seqs=frozenset({91, 92}),
        custom_arrivals={90: (FaultKind.DELAY, (Milliseconds(4_610),))},
    )
    res_stale = run_simulation(settings, plan_stale, run_id=run_stale)
    att_90 = next(a for a in res_stale.attempts if a.seq == 90)
    assert att_90.decision is AttemptDecision.REJECTED
    assert att_90.reason is AttemptReason.TOO_OLD
    hold_intervals = [iv for iv in res_stale.intervals if iv.state is ReceiverState.HOLD]
    assert len(hold_intervals) == 1
    assert (hold_intervals[0].start_ms, hold_intervals[0].end_ms) == (
        Milliseconds(4_610),
        Milliseconds(4_660),
    )
    assert res_stale.metrics.hold_ms == Milliseconds(50)
    assert res_stale.metrics.final_position_mm == Millimetres(9_940)
    assert res_stale.link_verdict is LinkVerdict.MISSED

    # Subcase C: Stale #90 AND fresh #92 both arrive at 4,610 ms:
    # the entire group finishes with #92 fresh, so no HOLD occurs.
    run_mixed = "e05-mixed"
    plan_mixed = _override_plan(
        build_send_plan(settings, run_mixed),
        drop_seqs=frozenset({91}),
        custom_arrivals={90: (FaultKind.DELAY, (Milliseconds(4_610),))},
    )
    res_mixed = run_simulation(settings, plan_mixed, run_id=run_mixed)
    assert res_mixed.metrics.hold_ms == Milliseconds(0)
    assert res_mixed.link_verdict is LinkVerdict.MET


def test_e06_open_hold_no_arrivals_after_89() -> None:
    """E06: Dropping #90..#199 yields an open 5,390 ms HOLD from 4,610 ms with no recovery."""
    settings = Settings(
        scenario=Scenario.BURST,
        loss_plan=LossPlan.SINGLE_BURST,
        burst_start=90,
        burst_length=110,
    )
    result = simulate(settings, run_id="e06-open-hold")

    assert result.metrics.waiting_ms == Milliseconds(10)
    assert result.metrics.moving_ms == Milliseconds(4_600)
    assert result.metrics.hold_ms == Milliseconds(5_390)
    assert result.metrics.final_position_mm == Millimetres(4_600)
    assert result.metrics.open_hold_at_end is True
    assert result.metrics.trailing_silence_ms == Milliseconds(5_540)
    assert len(result.transitions) == 2
    assert result.transitions[1].at_ms == Milliseconds(4_610)
    assert result.transitions[1].new_state is ReceiverState.HOLD
    assert result.intervals[-1].state is ReceiverState.HOLD
    assert (result.intervals[-1].start_ms, result.intervals[-1].end_ms) == (
        Milliseconds(4_610),
        Milliseconds(10_000),
    )
    assert result.intervals[-1].open_at_end is True
    assert result.link_verdict is LinkVerdict.MISSED


def test_e07_all_commands_dropped_silent_run() -> None:
    """E07: Dropping all 200 commands stays in WAITING 10,000 ms, pos 0, No connection, gap N/A."""
    settings = Settings(
        scenario=Scenario.BURST,
        loss_plan=LossPlan.SINGLE_BURST,
        burst_start=0,
        burst_length=200,
    )
    result = simulate(settings, run_id="e07-silent")

    assert result.metrics.waiting_ms == Milliseconds(10_000)
    assert result.metrics.moving_ms == Milliseconds(0)
    assert result.metrics.hold_ms == Milliseconds(0)
    assert result.metrics.final_position_mm == Millimetres(0)
    assert result.metrics.lost_commands == 200
    assert result.metrics.accepted_commands == 0
    assert result.metrics.total_attempts == 0
    assert result.metrics.longest_gap_ms is None
    assert result.metrics.continuity_after_startup is None
    assert result.metrics.trailing_silence_ms is None
    assert result.metrics.motion_share == 0.0
    assert result.transitions == ()
    assert len(result.intervals) == 1
    assert result.intervals[0].state is ReceiverState.WAITING
    assert result.link_verdict is LinkVerdict.NO_CONNECTION
    assert result.receiver_verdict is ReceiverVerdict.UNCHECKED


def test_e08_leading_and_trailing_three_losses() -> None:
    """E08: Drop #0-#2 waits 160 ms with 0 HOLD; drop #197-#199 holds 40 ms at the end."""
    leading = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=0,
            burst_length=3,
        ),
        run_id="e08-leading",
    )
    assert leading.metrics.waiting_ms == Milliseconds(160)
    assert leading.metrics.hold_ms == Milliseconds(0)
    assert leading.metrics.moving_ms == Milliseconds(9_840)
    assert leading.metrics.final_position_mm == Millimetres(9_840)
    assert leading.transitions[0].at_ms == Milliseconds(160)
    assert leading.transitions[0].trigger_seq == 3
    assert leading.link_verdict is LinkVerdict.MET

    trailing = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=197,
            burst_length=3,
        ),
        run_id="e08-trailing",
    )
    assert trailing.metrics.waiting_ms == Milliseconds(10)
    assert trailing.metrics.moving_ms == Milliseconds(9_950)
    assert trailing.metrics.hold_ms == Milliseconds(40)
    assert trailing.metrics.final_position_mm == Millimetres(9_950)
    assert trailing.metrics.open_hold_at_end is True
    assert trailing.intervals[-1].state is ReceiverState.HOLD
    assert (trailing.intervals[-1].start_ms, trailing.intervals[-1].end_ms) == (
        Milliseconds(9_960),
        Milliseconds(10_000),
    )
    assert trailing.link_verdict is LinkVerdict.MISSED


def test_e09_duplicate_foreign_run_and_boundary_arrival() -> None:
    """E09: Duplicate #89 keeps 4,610 ms deadline, foreign ignored, 10,000 ms outside window."""
    burst_settings = Settings(
        scenario=Scenario.BURST,
        loss_plan=LossPlan.FIXED_TEN,
        burst_start=90,
        burst_length=10,
    )
    run_id = "e09-burst"
    base_plan = build_send_plan(burst_settings, run_id)
    plan = _override_plan(
        base_plan,
        custom_arrivals={
            89: (FaultKind.DUPLICATE, (Milliseconds(4_460), Milliseconds(4_465))),
            199: (FaultKind.DELAY, (Milliseconds(10_000),)),
        },
    )
    extra_arrivals = (
        IncomingArrival(run_id="foreign-run-id", seq=90, arrival_ms=Milliseconds(4_510)),
        IncomingArrival(run_id=run_id, seq=999, arrival_ms=Milliseconds(4_520)),
    )
    result = run_simulation(
        burst_settings,
        plan,
        run_id=run_id,
        extra_arrivals=extra_arrivals,
    )

    # Duplicate #89 check: attempt 1 accepted, attempt 2 duplicate_seq, deadline NOT extended.
    attempts_89 = [a for a in result.attempts if a.seq == 89]
    assert [
        (a.attempt_no, int(a.arrival_ms), int(a.age_ms), a.decision, a.reason) for a in attempts_89
    ] == [
        (1, 4_460, 10, AttemptDecision.ACCEPTED, AttemptReason.ACCEPTED),
        (2, 4_465, 15, AttemptDecision.REJECTED, AttemptReason.DUPLICATE_SEQ),
    ]
    hold_intervals = [iv for iv in result.intervals if iv.state is ReceiverState.HOLD]
    assert len(hold_intervals) == 1
    assert (hold_intervals[0].start_ms, hold_intervals[0].end_ms) == (
        Milliseconds(4_610),
        Milliseconds(5_010),
    )
    assert result.metrics.hold_ms == Milliseconds(400)

    # Foreign run and unknown seq counted outside the command ledger.
    assert result.diagnostics.foreign_run_arrivals == 1
    assert result.diagnostics.unknown_seq_arrivals == 1
    assert all(a.run_id == run_id and a.seq < 200 for a in result.attempts)

    # Boundary arrival at 10,000 ms classified outside_window.
    attempts_199 = [a for a in result.attempts if a.seq == 199]
    assert len(attempts_199) == 1
    assert attempts_199[0].decision is AttemptDecision.OUTSIDE_WINDOW
    assert attempts_199[0].reason is AttemptReason.OUTSIDE_WINDOW
    assert result.metrics.outside_window_commands == 1
    assert result.metrics.outside_window_attempts == 1
    assert result.metrics.accepted_commands == 189
    assert result.metrics.rejected_commands == 0  # #89 stays accepted despite rejected duplicate!
    assert result.metrics.rejected_attempts == 1
    assert result.metrics.total_attempts == 191

    # Subcheck: Arrival at 10,000 ms during an open HOLD must NOT fabricate a recovery.
    run_boundary = "e09-open-boundary"
    clean_cfg = _clean_settings()
    boundary_plan = _override_plan(
        build_send_plan(clean_cfg, run_boundary),
        drop_seqs=frozenset({197, 198}),
        custom_arrivals={199: (FaultKind.DELAY, (Milliseconds(10_000),))},
    )
    res_boundary = run_simulation(clean_cfg, boundary_plan, run_id=run_boundary)
    assert res_boundary.metrics.hold_ms == Milliseconds(40)
    assert res_boundary.metrics.open_hold_at_end is True
    assert len(res_boundary.transitions) == 2


def test_e10_two_disjoint_three_loss_bursts() -> None:
    """E10: Separate bursts at #40-#42 and #90-#92 yield two 50 ms HOLDs and no obsolete stop."""
    settings = _clean_settings()
    run_id = "e10-two-bursts"
    plan = _override_plan(
        build_send_plan(settings, run_id),
        drop_seqs=frozenset({40, 41, 42, 90, 91, 92}),
    )
    result = run_simulation(settings, plan, run_id=run_id)

    hold_intervals = [iv for iv in result.intervals if iv.state is ReceiverState.HOLD]
    assert [(iv.start_ms, iv.end_ms) for iv in hold_intervals] == [
        (Milliseconds(2_110), Milliseconds(2_160)),
        (Milliseconds(4_610), Milliseconds(4_660)),
    ]
    assert result.metrics.hold_count == 2
    assert result.metrics.hold_ms == Milliseconds(100)
    assert result.metrics.waiting_ms == Milliseconds(10)
    assert result.metrics.moving_ms == Milliseconds(9_890)
    assert result.metrics.final_position_mm == Millimetres(9_890)
    assert result.metrics.loss_period_lengths == (3, 3)
    assert result.metrics.loss_distances == (0, 1, 1, 48, 1, 1)
    assert len(result.transitions) == 5


def test_fixed_ten_k_threshold_2_to_3() -> None:
    """Section 1 & Section 6 check: moving one loss from #170 to #92 flips HOLD from 0 to 50 ms."""
    drops_k2 = fixed_loss_plan(2)
    drops_k3 = fixed_loss_plan(3)
    assert len(drops_k2) == 10
    assert len(drops_k3) == 10
    assert set(drops_k2) - set(drops_k3) == {170}
    assert set(drops_k3) - set(drops_k2) == {92}

    res_k2 = simulate(
        Settings(
            scenario=Scenario.BURST, loss_plan=LossPlan.FIXED_TEN, burst_start=90, burst_length=2
        ),
        run_id="k2",
    )
    res_k3 = simulate(
        Settings(
            scenario=Scenario.BURST, loss_plan=LossPlan.FIXED_TEN, burst_start=90, burst_length=3
        ),
        run_id="k3",
    )
    assert res_k2.metrics.hold_ms == Milliseconds(0)
    assert res_k2.link_verdict is LinkVerdict.MET
    assert res_k3.metrics.hold_ms == Milliseconds(50)
    assert res_k3.link_verdict is LinkVerdict.MISSED
