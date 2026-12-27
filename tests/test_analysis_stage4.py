from __future__ import annotations

import math
import random
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from robot_link import (
    STUDY_MODELS,
    FaultKind,
    LossPlan,
    Millimetres,
    Milliseconds,
    PlannedSend,
    Scenario,
    Settings,
    build_send_plan,
    draw_trial_drops,
    evaluate_drop_pattern_hold_ms,
    exact_independent_hold_probability,
    interior_burst_expected,
    load_study_summary,
    run_random_model,
    run_simulation,
    run_stochastic_study,
    run_tolerance_sweep,
)
from robot_link.measurements import (
    MeasurementValidationError,
    simulate_slow_link_followup,
    validate_and_aggregate_csv,
    verify_reference_cells,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = REPO_ROOT / "data" / "latency_trials_raw_210.csv"
STUDY_JSON_PATH = REPO_ROOT / "data" / "study-summary.json"
APP_PATH = REPO_ROOT / "app.py"


def test_a01_sweep_all_189_cells_matches_interior_burst_formula() -> None:
    """A01: All 189 (0..20 burst x 100..500 ms timeout) cells agree exactly with closed-form."""
    cells = run_tolerance_sweep()
    assert len(cells) == 189
    assert all(cell.formula_matches for cell in cells)

    by_key = {(cell.burst_length, int(cell.timeout_ms)): cell for cell in cells}

    # Check every Section 8 reference table row explicitly.
    for timeout_ms, exp_tolerable, exp_travel_mm, exp_hold_10 in (
        (100, 1, 100, 450),
        (150, 2, 150, 400),
        (250, 4, 250, 300),
        (500, 9, 500, 50),
    ):
        c10 = by_key[(10, timeout_ms)]
        assert c10.tolerable_losses == exp_tolerable
        assert c10.travel_before_hold_mm == Millimetres(exp_travel_mm)
        assert c10.simulated_hold_ms == Milliseconds(exp_hold_10)
        assert c10.expected_hold_ms == Milliseconds(exp_hold_10)

        # Boundary check: tolerable losses -> 0 ms HOLD; tolerable + 1 -> 50 ms HOLD.
        assert by_key[(exp_tolerable, timeout_ms)].simulated_hold_ms == Milliseconds(0)
        assert by_key[(exp_tolerable + 1, timeout_ms)].simulated_hold_ms == Milliseconds(50)

    gap, hold, tol = interior_burst_expected(
        consecutive_losses=10,
        timeout_ms=Milliseconds(150),
    )
    assert (gap, hold, tol) == (Milliseconds(550), Milliseconds(400), 2)


def test_a02_independent_reproducibility_and_exact_probability_check() -> None:
    """A02: Repeated seeded independent runs agree identically and match exact 2.3132% check."""
    exact_prob = exact_independent_hold_probability(loss_prob=0.05, command_count=200)
    assert math.isclose(exact_prob, 0.023132, abs_tol=1e-5)

    indep_spec = STUDY_MODELS[0]
    run_a = run_random_model(indep_spec, seed=387, runs=10_000)
    run_b = run_random_model(indep_spec, seed=387, runs=10_000)
    assert run_a == run_b

    # Broad diagnostic tolerance (+-0.6 percentage points around 2.3132%) for 10,000 trials.
    assert abs(run_a.pct_runs_with_hold - exact_prob * 100.0) <= 0.6

    # Verify versioned data/study-summary.json matches fresh seeded run on all 4 models.
    saved = load_study_summary(STUDY_JSON_PATH)
    fresh = run_stochastic_study(seed=387, runs=10_000)
    assert saved.models == fresh.models
    assert math.isclose(saved.exact_independent_hold_prob, exact_prob, abs_tol=1e-9)

    # Cross-check fast evaluator against full run_simulation() across 50 random trials + examples.
    rng = random.Random(1234)
    base_cfg = Settings(
        scenario=Scenario.BURST,
        loss_plan=LossPlan.SINGLE_BURST,
        burst_start=0,
        burst_length=0,
    )
    for idx in range(50):
        drops = draw_trial_drops(rng, model=STUDY_MODELS[idx % 4])
        fast_hold = evaluate_drop_pattern_hold_ms(set(drops))
        run_id = f"xcheck-{idx}"
        drop_set = frozenset(drops)
        plan = tuple(
            PlannedSend(
                command=p.command,
                nominal_arrival_ms=p.nominal_arrival_ms,
                fault=FaultKind.DROP,
                scheduled_arrivals_ms=(),
            )
            if p.command.seq in drop_set
            else p
            for p in build_send_plan(base_cfg, run_id)
        )
        full_result = run_simulation(base_cfg, plan, run_id=run_id)
        assert fast_hold == full_result.metrics.hold_ms


def test_d01_validate_versioned_tu_wien_csv_and_reference_cells() -> None:
    """D01: Versioned CSV has 210 keys, 207 valid, 3 exclusions, 169 peaks > 100 ms, 3 ref cells."""
    summary = validate_and_aggregate_csv(CSV_PATH)
    assert summary.total_rows == 210
    assert summary.valid_trials == 207
    assert summary.excluded_trials == 3
    assert summary.peaks_above_100_ms_total == 169
    assert summary.mean_valid_loss_pct is not None
    assert math.isclose(summary.mean_valid_loss_pct, 0.0923, abs_tol=5e-4)

    # Exact three exclusions at Q1 @ 50 Mbps, trials 3, 4, 5.
    assert [(e.site, e.target_mbps, e.trial) for e in summary.exclusions] == [
        ("Q1", 50, 3),
        ("Q1", 50, 4),
        ("Q1", 50, 5),
    ]
    assert verify_reference_cells(summary) == []

    q1_50 = summary.cell(1, 50)
    assert q1_50.valid_count == 2
    assert q1_50.mean_avg_ms is not None
    assert math.isclose(q1_50.mean_avg_ms, 14.2395, abs_tol=1e-4)

    q5_200 = summary.cell(5, 200)
    assert q5_200.valid_count == 5
    assert q5_200.mean_avg_ms is not None
    assert math.isclose(q5_200.mean_avg_ms, 15.2628, abs_tol=1e-4)
    assert q5_200.peaks_above_100_ms == 4
    assert q5_200.max_peak_ms is not None
    assert math.isclose(q5_200.max_peak_ms, 502.663, abs_tol=1e-3)

    q5_500 = summary.cell(5, 500)
    assert q5_500.valid_count == 5
    assert q5_500.mean_avg_ms is not None
    assert math.isclose(q5_500.mean_avg_ms, 35.6446, abs_tol=1e-4)
    assert q5_500.peaks_above_100_ms == 5
    assert q5_500.max_peak_ms is not None
    assert math.isclose(q5_500.max_peak_ms, 413.467, abs_tol=1e-3)

    # Optional Section 9 follow-up: Q5 200 Mbps (15 ms) vs 500 Mbps (36 ms) against 25 ms target.
    run_200, run_500 = simulate_slow_link_followup(summary, delivery_target_ms=Milliseconds(25))
    assert run_200.rounded_delay_ms == Milliseconds(15)
    assert run_200.commands_meeting_target == 200
    assert run_200.commands_missing_target == 0
    assert run_200.result.metrics.hold_ms == Milliseconds(0)
    assert run_200.result.metrics.waiting_ms == Milliseconds(15)

    assert run_500.rounded_delay_ms == Milliseconds(36)
    assert run_500.commands_meeting_target == 0
    assert run_500.commands_missing_target == 200
    assert run_500.result.metrics.hold_ms == Milliseconds(0)
    assert run_500.result.metrics.waiting_ms == Milliseconds(36)
    assert int(run_500.result.metrics.waiting_ms) - int(run_200.result.metrics.waiting_ms) == 21


def test_d02_structural_errors_and_empty_valid_group(tmp_path: Path) -> None:
    """D02: Missing field, duplicate key, missing key abort; empty valid group shows no mean."""
    base_df = pd.read_csv(CSV_PATH)

    # 1. Missing required field (valid_owd).
    missing_field_csv = tmp_path / "missing_field.csv"
    base_df.drop(columns=["valid_owd"]).to_csv(missing_field_csv, index=False)
    with pytest.raises(
        MeasurementValidationError,
        match=r"The file is missing valid_owd\. No rows were imported\.",
    ):
        validate_and_aggregate_csv(missing_field_csv)

    # 2. Duplicate key (row count stays 210 by replacing trial 5 with duplicate trial 4).
    dup_df = base_df.copy()
    mask = (dup_df["qIdx"] == 2) & (dup_df["target_Mbps"] == 10) & (dup_df["trial"] == 5)
    dup_df.loc[mask, "trial"] = 4
    dup_csv = tmp_path / "duplicate_key.csv"
    dup_df.to_csv(dup_csv, index=False)
    with pytest.raises(MeasurementValidationError, match="Duplicate"):
        validate_and_aggregate_csv(dup_csv)

    # 3. Missing Cartesian combination (209 rows).
    missing_row_csv = tmp_path / "missing_combo.csv"
    base_df.iloc[:-1].to_csv(missing_row_csv, index=False)
    with pytest.raises(MeasurementValidationError, match="Missing 1 Cartesian combination"):
        validate_and_aggregate_csv(missing_row_csv)

    # 4. Empty valid group (all 5 trials at Q7 @ 500 Mbps have valid_owd == 0) -> no mean.
    empty_group_df = base_df.copy()
    empty_mask = (empty_group_df["qIdx"] == 7) & (empty_group_df["target_Mbps"] == 500)
    empty_group_df.loc[empty_mask, "valid_owd"] = 0
    empty_group_csv = tmp_path / "empty_group.csv"
    empty_group_df.to_csv(empty_group_csv, index=False)
    empty_summary = validate_and_aggregate_csv(empty_group_csv)
    q7_500 = empty_summary.cell(7, 500)
    assert q7_500.valid_count == 0
    assert q7_500.mean_avg_ms is None
    assert q7_500.max_peak_ms is None
    assert q7_500.display_mean == "No valid readings"


def test_stage4_tolerance_and_measured_views_in_apptest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UI check: Tolerance replay handoff (Variable total loss -> Back) and Measured delay view."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=20).run()
    assert not at.exception

    # Switch to Tolerance view and select burst=12, timeout=200 -> HOLD = 13*50 - 200 = 450 ms.
    at.segmented_control(key="nav_view_control").set_value("Tolerance").run()
    assert not at.exception
    at.selectbox(key="tol_burst_select").select(12).run()
    at.selectbox(key="tol_timeout_select").select(200).run()
    assert not at.exception

    # Replay this case -> opens Compare in Variable total loss mode, hiding fixed-ten slider.
    at.button(key="tol_replay_case_btn").click().run()
    assert not at.exception
    assert bool(at.session_state["variable_loss_mode"]) is True
    assert at.session_state["nav_view"] == "Compare"
    assert len(at.session_state["suite_runs"]) == 2
    assert at.session_state["suite_runs"][Scenario.BURST].metrics.hold_ms == Milliseconds(450)
    assert all(s.key != "compare_k_slider" for s in at.slider)

    # Back to comparison restores the 4-row fixed-ten comparison.
    at.button(key="variable_back_to_compare").click().run()
    assert not at.exception
    assert bool(at.session_state["variable_loss_mode"]) is False
    assert len(at.session_state["suite_runs"]) == 4

    # Switch to Measured delay view and inspect Q1 @ 50 Mbps (2/5 valid warning).
    at.segmented_control(key="nav_view_control").set_value("Measured delay").run()
    assert not at.exception
    assert any("Only 2 of 5 trials were valid" in w.value for w in at.warning)

    # Switch selector to Q5 @ 500 Mbps -> 5/5 valid, no limited-data warning.
    at.selectbox(key="measured_site_select").select(5).run()
    at.selectbox(key="measured_rate_select").select(500).run()
    assert not at.exception
    assert not at.warning
