from __future__ import annotations

from pathlib import Path

from robot_link import (
    LinkVerdict,
    Millimetres,
    Milliseconds,
    ReceiverState,
    ReceiverVerdict,
    TransitionReason,
    load_settings_json,
    simulate,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_default_burst_produces_single_400ms_hold() -> None:
    """First vertical slice: default 10-loss burst yields one 400 ms HOLD (4,610 to 5,010 ms)."""
    settings = load_settings_json(REPO_ROOT / "scenarios" / "default.json")
    result = simulate(settings)

    assert result.settings.duration_ms == Milliseconds(10_000)
    assert result.settings.timeout_ms == Milliseconds(150)
    assert result.dropped_seqs == (90, 91, 92, 93, 94, 95, 96, 97, 98, 99)

    assert result.metrics.command_count == 200
    assert result.metrics.lost_commands == 10
    assert result.metrics.rejected_commands == 0
    assert result.metrics.accepted_commands == 190
    assert result.metrics.longest_gap_ms == Milliseconds(550)
    assert result.metrics.waiting_ms == Milliseconds(10)
    assert result.metrics.moving_ms == Milliseconds(9_590)
    assert result.metrics.hold_ms == Milliseconds(400)
    assert result.metrics.hold_count == 1
    assert result.metrics.final_position_mm == Millimetres(9_590)

    hold_intervals = [iv for iv in result.intervals if iv.state is ReceiverState.HOLD]
    assert len(hold_intervals) == 1
    assert hold_intervals[0].start_ms == Milliseconds(4_610)
    assert hold_intervals[0].end_ms == Milliseconds(5_010)
    assert hold_intervals[0].start_position_mm == Millimetres(4_600)
    assert hold_intervals[0].end_position_mm == Millimetres(4_600)
    assert hold_intervals[0].open_at_end is False

    assert [
        (
            tr.at_ms,
            tr.old_state,
            tr.new_state,
            tr.trigger_seq,
            tr.position_mm,
            tr.reason,
        )
        for tr in result.transitions
    ] == [
        (
            Milliseconds(10),
            ReceiverState.WAITING,
            ReceiverState.MOVING,
            0,
            Millimetres(0),
            TransitionReason.FIRST_ACCEPTED,
        ),
        (
            Milliseconds(4_610),
            ReceiverState.MOVING,
            ReceiverState.HOLD,
            None,
            Millimetres(4_600),
            TransitionReason.TIMEOUT,
        ),
        (
            Milliseconds(5_010),
            ReceiverState.HOLD,
            ReceiverState.MOVING,
            100,
            Millimetres(4_600),
            TransitionReason.RECOVERED,
        ),
    ]

    assert result.link_verdict is LinkVerdict.MISSED
    assert result.receiver_verdict is ReceiverVerdict.UNCHECKED
    assert result.checks == ()
