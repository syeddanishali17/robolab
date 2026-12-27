from __future__ import annotations

from itertools import pairwise
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from streamlit.testing.v1 import AppTest

from robot_link import (
    LossPlan,
    Millimetres,
    Milliseconds,
    ReceiverState,
    Scenario,
    Settings,
    advance_playback_cursor,
    clustered_label,
    focused_window_ms,
    frame_at,
    simulate,
    teaching_event_timestamps,
)
from views.state import get_app_mode
from views.svg_visuals import build_replay_svg

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = REPO_ROOT / "app.py"


@pytest.mark.parametrize(
    (
        "cursor_ms",
        "expected_state",
        "expected_rem_ms",
        "expected_clean_mm",
        "expected_burst_mm",
        "expected_lag_mm",
        "expected_last_seq",
    ),
    [
        (4_460, ReceiverState.MOVING, 150, 4_450, 4_450, 0, 89),
        (4_500, ReceiverState.MOVING, 110, 4_490, 4_490, 0, 89),
        (4_560, ReceiverState.MOVING, 50, 4_550, 4_550, 0, 89),
        (4_610, ReceiverState.HOLD, 0, 4_600, 4_600, 0, 89),
        (4_810, ReceiverState.HOLD, 0, 4_800, 4_600, 200, 89),
        (5_010, ReceiverState.MOVING, 150, 5_000, 4_600, 400, 100),
        (5_210, ReceiverState.MOVING, 150, 5_200, 4_800, 400, 104),
    ],
)
def test_frame_at_matches_section_7_reference_table(
    cursor_ms: int,
    expected_state: ReceiverState,
    expected_rem_ms: int,
    expected_clean_mm: int,
    expected_burst_mm: int,
    expected_lag_mm: int,
    expected_last_seq: int,
) -> None:
    """Section 7 reference table: frame_at reproduces timer, state, positions, and lag."""
    clean = simulate(
        Settings(scenario=Scenario.CLEAN, loss_plan=LossPlan.NONE, burst_start=90, burst_length=0),
        run_id="ref-clean",
    )
    burst = simulate(
        Settings(
            scenario=Scenario.BURST, loss_plan=LossPlan.FIXED_TEN, burst_start=90, burst_length=10
        ),
        run_id="ref-burst",
    )

    t = Milliseconds(cursor_ms)
    clean_frame = frame_at(clean, t)
    burst_frame = frame_at(burst, t)

    assert burst_frame.state is expected_state
    assert burst_frame.remaining_timer_ms == Milliseconds(expected_rem_ms)
    assert clean_frame.position_mm == Millimetres(expected_clean_mm)
    assert burst_frame.position_mm == Millimetres(expected_burst_mm)
    assert int(clean_frame.position_mm) - int(burst_frame.position_mm) == expected_lag_mm
    assert burst_frame.last_accepted_seq == expected_last_seq

    if cursor_ms == 4_610:
        visible_seqs = [p.command.seq for p in burst_frame.visible_sends]
        assert 92 in visible_seqs
        assert 93 not in visible_seqs
        svg = build_replay_svg(clean_frame, burst_frame, burst, scenario_title="Clustered (k = 10)")
        assert "#92" in svg
        assert "#93" not in svg
        assert "ON HOLD" in svg


def test_u01_compare_control_2_to_3_swaps_only_92_and_170(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U01: Moving k from 2 to 3 keeps 10 unique losses, changes HOLD 0 -> 50 ms, swaps #170/#92."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception

    at.slider(key="compare_k_slider").set_value(2).run()
    assert not at.exception
    runs_k2 = at.session_state["suite_runs"]
    burst_k2 = runs_k2[Scenario.BURST]
    assert len(set(burst_k2.dropped_seqs)) == 10
    assert burst_k2.metrics.hold_ms == Milliseconds(0)

    at.slider(key="compare_k_slider").set_value(3).run()
    assert not at.exception
    runs_k3 = at.session_state["suite_runs"]
    burst_k3 = runs_k3[Scenario.BURST]
    assert len(set(burst_k3.dropped_seqs)) == 10
    assert burst_k3.metrics.hold_ms == Milliseconds(50)

    # Only #92 and #170 exchange outcomes.
    assert set(burst_k2.dropped_seqs) - set(burst_k3.dropped_seqs) == {170}
    assert set(burst_k3.dropped_seqs) - set(burst_k2.dropped_seqs) == {92}

    summary_df = at.dataframe[0].value
    clustered_row = summary_df[summary_df["Scenario"].str.startswith("Clustered")].iloc[0]
    assert clustered_row["HOLD"] == "50 ms"
    assert clustered_row["Link"] == "Missed"


def test_u02_seek_forward_and_backward_no_future_command_at_4610(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U02: Seeking forward and backward yields exact frame state and hides #93 at 4,610 ms."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 4_610

    # Seek forward to 5,010 ms (recovery), then backward to 4,610 ms (timeout expiry).
    at.slider(key="replay_cursor_slider").set_value(5_010).run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 5_010

    runs = at.session_state["suite_runs"]
    frame_5010 = frame_at(runs[Scenario.BURST], Milliseconds(5_010))
    assert frame_5010.state is ReceiverState.MOVING
    assert frame_5010.remaining_timer_ms == Milliseconds(150)

    at.slider(key="replay_cursor_slider").set_value(4_610).run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 4_610

    frame_4610 = frame_at(runs[Scenario.BURST], Milliseconds(4_610))
    assert frame_4610.state is ReceiverState.HOLD
    assert frame_4610.remaining_timer_ms == Milliseconds(0)
    assert frame_4610.position_mm == Millimetres(4_600)
    assert all(p.command.seq <= 92 for p in frame_4610.visible_sends)
    assert all(att.seq <= 89 for att in frame_4610.visible_attempts)

    svg_4610 = build_replay_svg(
        frame_at(runs[Scenario.CLEAN], Milliseconds(4_610)),
        frame_4610,
        runs[Scenario.BURST],
        scenario_title="Clustered (k = 10)",
    )
    assert "#92" in svg_4610
    assert "#93" not in svg_4610


def test_u03_pause_seek_speed_and_tour_exit_preserve_cursor_without_simulation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U03: Pause, seek, speed change, scenario switch, and tour exit never simulate or write DB."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception

    # Configure k = 3 and seek to 4,700 ms first.
    at.slider(key="compare_k_slider").set_value(3).run()
    at.slider(key="replay_cursor_slider").set_value(4_700).run()
    assert at.session_state["cursor_ms"] == 4_700

    # Patch simulate and save_suite during interactive replay/navigation/tour-exit operations.
    with (
        patch("views.state.simulate", side_effect=AssertionError("Unexpected simulate()")) as m_sim,
        patch(
            "views.compare.save_suite", side_effect=AssertionError("Unexpected DB write")
        ) as m_save,
    ):
        # Step +50 ms and -50 ms.
        at.button(key="replay_step_fwd").click().run()
        assert not at.exception
        assert at.session_state["cursor_ms"] == 4_750

        at.button(key="replay_step_back").click().run()
        assert not at.exception
        assert at.session_state["cursor_ms"] == 4_700

        # Change playback speed -> cursor preserved.
        at.segmented_control(key="replay_speed_control").set_value(1.0).run()
        assert not at.exception
        assert at.session_state["cursor_ms"] == 4_700
        assert at.session_state["playback_speed"] == 1.0

        # Switch scenario row -> shared cursor preserved.
        at.segmented_control(key="compare_scenario_select").set_value(Scenario.DELAY_STALL).run()
        assert not at.exception
        assert at.session_state["selected_scenario"] is Scenario.DELAY_STALL
        assert at.session_state["cursor_ms"] == 4_700

        assert m_sim.call_count == 0
        assert m_save.call_count == 0

    # Enter Guided Tour (temporarily sets k=10), then Exit -> restores k=3, Delay stall, 4,700 ms.
    at.button(key="top_guided_tour_btn").click().run()
    assert not at.exception
    assert bool(at.session_state["tour_active"]) is True
    assert at.session_state["k_losses"] == 10

    with patch("views.state.simulate", side_effect=AssertionError("Exit must not simulate!")):
        at.button(key="tour_exit").click().run()
    assert not at.exception
    assert bool(at.session_state["tour_active"]) is False
    assert at.session_state["k_losses"] == 3
    assert at.session_state["selected_scenario"] is Scenario.DELAY_STALL
    assert at.session_state["cursor_ms"] == 4_700


def test_u04_clustered_k1_and_k10_labels_retain_ten_unique_losses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U04: k=1 shows Same pattern as Scattered; k=10 shows Full burst; both have 10 drops."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")

    label_1, acc_1 = clustered_label(1)
    assert "Same pattern as Scattered" in label_1
    assert "1 consecutive drop, 9 isolated drops, 5% total" in acc_1

    label_10, acc_10 = clustered_label(10)
    assert "Full burst" in label_10
    assert "10 consecutive drops, 0 isolated drops, 5% total" in acc_10

    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception

    # Set k = 1.
    at.slider(key="compare_k_slider").set_value(1).run()
    assert not at.exception
    assert len(set(at.session_state["suite_runs"][Scenario.BURST].dropped_seqs)) == 10
    df_k1 = at.dataframe[0].value
    assert len(df_k1) == 4  # Both Scattered and Clustered retained.
    assert any("Same pattern as Scattered" in s for s in df_k1["Scenario"].tolist())

    # Set k = 10.
    at.slider(key="compare_k_slider").set_value(10).run()
    assert not at.exception
    assert len(set(at.session_state["suite_runs"][Scenario.BURST].dropped_seqs)) == 10
    df_k10 = at.dataframe[0].value
    assert any("Full burst" in s for s in df_k10["Scenario"].tolist())


def test_u05_guided_clock_slow_refresh_and_keyboard_step_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U05: Slow guided refresh 4,500 -> 4,800 ms with k=3 still exposes 4,610 and 4,660 ms."""
    burst_k3 = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=3,
        ),
        run_id="u05-k3",
    )
    stops = teaching_event_timestamps(burst_k3)
    assert stops == (Milliseconds(4_460), Milliseconds(4_610), Milliseconds(4_660))
    assert focused_window_ms(burst_k3) == (Milliseconds(4_210), Milliseconds(4_910))

    # One slow 300 ms refresh starting at 4,500 ms (proposed 4,800 ms) must pause at 4,610 ms.
    cursor_1, stopped_1, hit_1 = advance_playback_cursor(
        anchor_ms=Milliseconds(4_500),
        elapsed_ns=300_000_000,
        speed=1.0,
        duration_ms=burst_k3.settings.duration_ms,
        stop_targets=stops,
    )
    assert cursor_1 == Milliseconds(4_610)
    assert stopped_1 is True
    assert hit_1 == Milliseconds(4_610)

    # Next 300 ms refresh from 4,610 ms must pause at 4,660 ms (recovery).
    cursor_2, stopped_2, hit_2 = advance_playback_cursor(
        anchor_ms=Milliseconds(4_610),
        elapsed_ns=300_000_000,
        speed=1.0,
        duration_ms=burst_k3.settings.duration_ms,
        stop_targets=stops,
    )
    assert cursor_2 == Milliseconds(4_660)
    assert stopped_2 is True
    assert hit_2 == Milliseconds(4_660)

    # Keyboard-only Step mode in AppTest: Next event button walks directly to 4,610 -> 4,660 ms.
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    at.slider(key="compare_k_slider").set_value(3).run()
    at.toggle(key="replay_step_mode_toggle").set_value(True).run()
    at.slider(key="replay_cursor_slider").set_value(4_600).run()

    at.button(key="replay_next_event").click().run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 4_610

    at.button(key="replay_next_event").click().run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 4_650  # #93 sent at 4,650 ms

    at.button(key="replay_next_event").click().run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 4_660  # #93 accepted -> recovery


def test_mode_validation_and_public_save_and_reopen_readonly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Section 10: Invalid ROBOT_LINK_MODE fails; public saves in session and opens read-only."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "invalid-mode")
    with pytest.raises(ValueError, match="Invalid ROBOT_LINK_MODE"):
        get_app_mode()

    at_bad = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert at_bad.error
    assert "Invalid ROBOT_LINK_MODE" in at_bad.error[0].value

    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception

    # Save current comparison for this session (never writes SQLite).
    at.button(key="compare_save_run").click().run()
    assert not at.exception
    assert len(at.session_state["public_saved_suites"]) == 1

    # Switch to Saved runs and open snapshot read-only.
    at.segmented_control(key="nav_view_control").set_value("Saved runs").run()
    assert not at.exception
    at.button(key="runs_open_0").click().run()
    assert not at.exception
    assert bool(at.session_state["archive_mode"]) is True
    assert at.slider(key="compare_k_slider").disabled is True

    # Edit a copy unlocks editing.
    at.button(key="archive_edit_copy").click().run()
    assert not at.exception
    assert bool(at.session_state["archive_mode"]) is False
    assert at.slider(key="compare_k_slider").disabled is False


def test_compare_settings_survive_navigation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    at.button(key="compare_preset_k3").click().run()
    at.slider(key="replay_cursor_slider").set_value(4_639).run()
    at.segmented_control(key="compare_scenario_select").set_value(Scenario.DELAY_STALL).run()
    for tab in ("Saved runs", "Compare"):
        at.segmented_control(key="nav_view_control").set_value(tab).run()
        assert not at.exception
    assert at.slider(key="compare_k_slider").value == 3
    assert at.slider(key="compare_timeout_slider").value == 150
    assert at.slider(key="replay_cursor_slider").value == 4_639
    assert at.session_state["selected_scenario"] == Scenario.DELAY_STALL
    assert at.session_state["suite_key"] == (3, 150)
    at.button(key="compare_preset_k3").click().run()
    assert not at.exception
    assert at.session_state["selected_scenario"] == Scenario.BURST
    assert at.session_state["cursor_ms"] == 4610


@pytest.mark.parametrize("dark", [False, True])
def test_replay_holds_the_robot_and_wheels_in_place(dark: bool) -> None:
    clean = simulate(Settings(scenario=Scenario.CLEAN, loss_plan=LossPlan.NONE, burst_length=0))
    burst = simulate(
        Settings(scenario=Scenario.BURST, loss_plan=LossPlan.FIXED_TEN, burst_length=10)
    )
    poses: list[list[str]] = []
    references: list[float] = []
    for t in range(4610, 5011, 25):
        svg = build_replay_svg(
            frame_at(clean, Milliseconds(t)),
            frame_at(burst, Milliseconds(t)),
            burst,
            scenario_title="Clustered",
            dark=dark,
            animate=False,
        )
        root = ElementTree.fromstring(svg)
        robot = root.find(".//*[@id='tested-robot']")
        reference = root.find(".//*[@id='reference-robot']")
        assert robot is not None and reference is not None
        poses.append(
            [node.attrib["transform"] for node in robot.iter() if "transform" in node.attrib]
        )
        references.append(float(reference.attrib["transform"].split("(")[1].split()[0]))
        assert not root.findall(".//*[@class='ping-ring']")
        assert bool(root.findall(".//*[@class='brake-light']")) is (t < 5010)
    assert len(poses[0]) == 3
    assert all(pose == poses[0] for pose in poses)
    assert all(b > a for a, b in pairwise(references))


def test_stale_slider_callback_ignored_while_playing(monkeypatch: pytest.MonkeyPatch) -> None:
    import streamlit as st

    from views import replay as replay_view

    fake_state: dict[str, object] = {
        "playing": True,
        "cursor_ms": 6_200,
        "replay_cursor_slider": 4_810,
    }
    monkeypatch.setattr(st, "session_state", fake_state)
    replay_view._on_cursor_slider_change()
    assert fake_state["cursor_ms"] == 6_200
    assert fake_state["playing"] is True
