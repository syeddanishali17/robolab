from __future__ import annotations

from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from robot_link import (
    DEFAULT_SWEEP_BURST_LENGTHS,
    DEFAULT_SWEEP_TIMEOUTS_MS,
    ENGINE_VERSION,
    StudySummary,
    ToleranceCell,
    load_study_summary,
    run_tolerance_sweep,
)
from views.state import (
    REPO_ROOT,
    open_random_trial_case,
    open_variable_loss_case,
)

STUDY_SUMMARY_PATH: Path = REPO_ROOT / "data" / "study-summary.json"


@st.cache_data(max_entries=1)
def _cached_tolerance_sweep(_engine_version: str = ENGINE_VERSION) -> tuple[ToleranceCell, ...]:
    return run_tolerance_sweep()


@st.cache_data(max_entries=1)
def _cached_study_summary(_engine_version: str = ENGINE_VERSION) -> StudySummary | None:
    if not STUDY_SUMMARY_PATH.exists():
        return None
    return load_study_summary(STUDY_SUMMARY_PATH)


def _is_dark_theme() -> bool:
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def _build_tolerance_heatmap(
    sweep_df: pd.DataFrame,
    *,
    selected_burst: int,
    selected_timeout: int,
    dark: bool = False,
) -> alt.LayerChart | alt.FacetChart:
    cell_select = alt.selection_point(
        name="cell_select",
        fields=["burst_length", "timeout_ms"],
        on="click",
        clear=False,
    )
    tile_stroke = "#111820" if dark else "#FFFFFF"
    ring_color = "#86B5FF" if dark else "#1F5FBF"

    base = alt.Chart(sweep_df).encode(
        x=alt.X(
            "burst_length:O",
            title="Consecutive losses starting at #90 (0 to 20)",
            axis=alt.Axis(labelAngle=0),
        ),
        y=alt.Y(
            "timeout_ms:O",
            title="Receiver timeout (ms)",
            sort="descending",
        ),
        tooltip=[
            alt.Tooltip("burst_length:Q", title="Consecutive losses"),
            alt.Tooltip("timeout_ms:Q", title="Timeout (ms)"),
            alt.Tooltip("simulated_hold_ms:Q", title="HOLD (ms)"),
            alt.Tooltip("simulated_gap_ms:Q", title="Gap (ms)"),
            alt.Tooltip("tolerable_losses:Q", title="Max tolerable losses"),
            alt.Tooltip("travel_before_hold_m:Q", title="Travel before HOLD (m)", format=".2f"),
        ],
    )
    rects = base.mark_rect(stroke=tile_stroke, strokeWidth=1.2).encode(
        color=alt.Color(
            "simulated_hold_ms:Q",
            title="HOLD (ms)",
            scale=alt.Scale(scheme="oranges", domain=[0, 950]),
        ),
        opacity=alt.condition(cell_select, alt.value(1.0), alt.value(0.88)),
    )
    labels = base.mark_text(fontSize=10, font="monospace").encode(
        text=alt.Text("simulated_hold_ms:Q", format="d"),
        color=alt.condition(
            alt.datum.simulated_hold_ms >= 450,
            alt.value("#FFFFFF"),
            alt.value("#17212B"),
        ),
    )
    selected_df = sweep_df[
        (sweep_df["burst_length"] == selected_burst) & (sweep_df["timeout_ms"] == selected_timeout)
    ]
    highlight = (
        alt.Chart(selected_df)
        .mark_rect(fill="none", stroke=ring_color, strokeWidth=3)
        .encode(
            x=alt.X("burst_length:O"),
            y=alt.Y("timeout_ms:O", sort="descending"),
        )
    )
    return alt.layer(rects, labels, highlight).add_params(cell_select).properties(height=360)


def render_tolerance_view() -> None:
    """Render Stage 4 Tolerance view: Experiment A (189-cell sweep) and Experiment B (40k study)."""
    st.title("Tolerance and random loss")
    st.markdown(
        "Experiment A sweeps a single interior burst (`0\u201320` drops at `#90`) across "
        "`100\u2013500 ms` timeouts (variable total loss). Experiment B measures pause frequency "
        "across 40,000 seeded ten-second trials at `L = 0.05`."
    )

    # --- Experiment A: 189-cell Tolerance sweep ---
    st.subheader(
        "Experiment A \u00b7 Find the boundary (189 simulated cells)",
        icon=":material/grid_on:",
    )
    cells = _cached_tolerance_sweep(ENGINE_VERSION)
    all_match = all(c.formula_matches for c in cells)
    cell_map = {(c.burst_length, int(c.timeout_ms)): c for c in cells}

    sweep_df = pd.DataFrame(
        [
            {
                "burst_length": c.burst_length,
                "timeout_ms": int(c.timeout_ms),
                "loss_pct": c.loss_pct,
                "simulated_gap_ms": int(c.simulated_gap_ms),
                "simulated_hold_ms": int(c.simulated_hold_ms),
                "expected_hold_ms": int(c.expected_hold_ms),
                "tolerable_losses": c.tolerable_losses,
                "travel_before_hold_m": int(c.travel_before_hold_mm) / 1_000.0,
            }
            for c in cells
        ]
    )

    # Initialize keyed widget defaults once so both heatmap clicks and keyboard selectboxes sync.
    st.session_state.setdefault("tol_burst_select", 10)
    st.session_state.setdefault("tol_timeout_select", 150)
    cur_burst = int(st.session_state["tol_burst_select"])
    cur_timeout = int(st.session_state["tol_timeout_select"])
    dark_mode = _is_dark_theme()

    chart = _build_tolerance_heatmap(
        sweep_df,
        selected_burst=cur_burst,
        selected_timeout=cur_timeout,
        dark=dark_mode,
    )
    event = st.altair_chart(
        chart,
        on_select="rerun",
        key="tolerance_heatmap",
        alt=(
            "Tolerance heatmap of 189 burst and timeout combinations showing HOLD duration "
            "from 0 ms along the tolerable diagonal up to 950 ms at 20 drops and 100 ms timeout"
        ),
    )

    # Sync new chart clicks directly into widget state (without clobbering manual dropdown changes).
    if hasattr(event, "selection") and event.selection:
        clicked = event.selection.get("cell_select")
        if isinstance(clicked, list) and clicked:
            first_hit = clicked[0]
            if isinstance(first_hit, dict):
                raw_b = first_hit.get("burst_length")
                raw_t = first_hit.get("timeout_ms")
                try:
                    parsed_b = int(raw_b) if raw_b is not None else None
                    parsed_t = int(raw_t) if raw_t is not None else None
                except (TypeError, ValueError):
                    parsed_b, parsed_t = None, None
                timeout_ints_check = {int(t) for t in DEFAULT_SWEEP_TIMEOUTS_MS}
                if (
                    parsed_b is not None
                    and parsed_t is not None
                    and parsed_b in DEFAULT_SWEEP_BURST_LENGTHS
                    and parsed_t in timeout_ints_check
                ):
                    click_pair = (parsed_b, parsed_t)
                    if st.session_state.get("_last_tol_chart_click") != click_pair:
                        st.session_state["_last_tol_chart_click"] = click_pair
                        st.session_state["tol_burst_select"] = parsed_b
                        st.session_state["tol_timeout_select"] = parsed_t
                        st.session_state["tol_selected_burst"] = parsed_b
                        st.session_state["tol_selected_timeout"] = parsed_t
                        st.rerun()

    # Native keyboard-accessible selectors providing the exact same detail as clicking a cell.
    col_sel1, col_sel2, col_btn = st.columns([1.2, 1.2, 1.0], vertical_alignment="bottom")
    with col_sel1:
        chosen_burst = st.selectbox(
            "Consecutive losses (variable total loss)",
            options=list(DEFAULT_SWEEP_BURST_LENGTHS),
            key="tol_burst_select",
        )
    with col_sel2:
        timeout_ints = [int(t) for t in DEFAULT_SWEEP_TIMEOUTS_MS]
        chosen_timeout = st.selectbox(
            "Receiver timeout (ms)",
            options=timeout_ints,
            key="tol_timeout_select",
        )
    with col_btn:
        if st.button(
            "Replay this case",
            key="tol_replay_case_btn",
            type="primary",
            width="stretch",
            icon=":material/play_arrow:",
        ):
            open_variable_loss_case(burst_length=chosen_burst, timeout_ms=chosen_timeout)
            st.rerun()

    st.session_state["tol_selected_burst"] = chosen_burst
    st.session_state["tol_selected_timeout"] = chosen_timeout
    selected = cell_map[(chosen_burst, chosen_timeout)]

    with st.card(
        f"Boundary check \u00b7 {selected.burst_length} consecutive drops, "
        f"{int(selected.timeout_ms)} ms timeout",
        icon=":material/calculate:",
        caption="Closed-form interior-burst equation verified against the event simulator",
    ):
        m1, m2, m3, m4 = st.columns(4)
        with m1:
            st.metric(
                "Simulated HOLD",
                f"{int(selected.simulated_hold_ms)} ms",
                border=True,
                height="stretch",
            )
        with m2:
            st.metric(
                "Max consecutive losses tolerated",
                f"{selected.tolerable_losses}",
                border=True,
                height="stretch",
            )
        with m3:
            st.metric(
                "Travel on last update before HOLD",
                f"{int(selected.travel_before_hold_mm) / 1_000:.2f} m",
                border=True,
                height="stretch",
            )
        with m4:
            st.metric(
                "Formula agreement",
                "189 / 189" if all_match else "Mismatch",
                border=True,
                height="stretch",
            )

        st.markdown(
            "**Formula check (interior burst at #90):** "
            f"`gap = ({selected.burst_length} + 1) \u00d7 50 = "
            f"{int(selected.expected_gap_ms)} ms`, "
            f"`HOLD = max(0, {int(selected.expected_gap_ms)} \u2212 {int(selected.timeout_ms)}) = "
            f"{int(selected.expected_hold_ms)} ms`, "
            f"`tolerable = floor({int(selected.timeout_ms)} / 50) \u2212 1 = "
            f"{selected.tolerable_losses}` "
            f"(loss rate: `{selected.burst_length}/200 = {selected.loss_pct:.1f}%`, "
            "variable total loss)."
        )
        survival_ms = int(selected.timeout_ms) - 50
        st.caption(
            f"Trade-off: raising timeout to 500 ms cuts a 10-loss burst to 50 ms HOLD, but lets "
            f"the robot travel 0.50 m without a fresh command (this model omits braking, "
            f"obstacles, and independent safety stops). Under fixed 10 ms delay, survival time "
            f"after the first missed arrival is {survival_ms} ms (terminology context from "
            "3GPP TS 22.104; no conformance claimed)."
        )

    tol_table_exp = st.expander(
        "Accessible Tolerance table (key timeout trade-offs and all 189 cells)",
        icon=":material/table_chart:",
        on_change="rerun",
    )
    if tol_table_exp.open:
        with tol_table_exp:
            ref_rows = []
            for t_val in (100, 150, 250, 500):
                c10 = cell_map[(10, t_val)]
                ref_rows.append(
                    {
                        "Timeout": f"{t_val} ms",
                        "Consecutive losses tolerated": c10.tolerable_losses,
                        "Travel before HOLD": f"{int(c10.travel_before_hold_mm) / 1_000:.2f} m",
                        "HOLD after 10 losses": f"{int(c10.simulated_hold_ms)} ms",
                    }
                )
            st.dataframe(
                pd.DataFrame(ref_rows),
                width="stretch",
                hide_index=True,
                alt="Timeout trade-off summary at 100, 150, 250, and 500 ms",
            )
            pivot = sweep_df.pivot(
                index="timeout_ms",
                columns="burst_length",
                values="simulated_hold_ms",
            ).sort_index(ascending=False)
            st.dataframe(
                pivot,
                width="stretch",
                alt="189-cell Tolerance table of HOLD ms by timeout and burst length",
            )

    # --- Experiment B: Precomputed 40,000-trial random-loss study ---
    st.divider(gap="small")
    st.subheader(
        "Experiment B \u00b7 How often does motion pause? (40,000 seeded trials)",
        icon=":material/bar_chart:",
    )
    study = _cached_study_summary(ENGINE_VERSION)
    if study is None:
        st.warning(
            "Precomputed study summary (`data/study-summary.json`) was not found. "
            "Generate it locally with `uv run --locked python run_suite.py --study "
            "--seed 387 --runs 10000 --out data/study-summary.json`."
        )
        return

    st.caption(
        f"Precomputed read-only summary (`data/study-summary.json`) \u00b7 "
        f"seed = `{study.seed}`, `{study.runs_per_model:,}` trials/model, "
        f"target loss `L = {study.target_loss_prob:.2f}`, timeout `{int(study.timeout_ms)} ms`, "
        f"generator `{study.generator}`, Python `{study.python_version}`, "
        f"engine `{study.engine_version}`. Exact independent "
        f"P(HOLD \u2265 1) = `{study.exact_independent_hold_prob * 100:.4f}%`."
    )

    study_df = pd.DataFrame(
        [
            {
                "Model": m.label,
                "Observed loss (%)": round(m.observed_loss_rate * 100.0, 3),
                "Runs with HOLD (%)": round(m.pct_runs_with_hold, 2),
                "Mean HOLD, all runs (ms)": round(m.mean_hold_all_ms, 2),
                "Mean HOLD, affected runs (ms)": round(m.mean_hold_affected_ms, 2),
                "Max HOLD (ms)": int(m.max_hold_ms),
            }
            for m in study.models
        ]
    )

    c_chart, c_tbl = st.columns([1.2, 1.3], gap="medium")
    with c_chart:
        bar_base = alt.Chart(study_df).encode(
            x=alt.X(
                "Model:N",
                sort=[m.label for m in study.models],
                title=None,
                axis=alt.Axis(labelAngle=0),
            ),
            y=alt.Y("Mean HOLD, all runs (ms):Q", title="Mean HOLD across all runs (ms)"),
            tooltip=[
                "Model:N",
                "Observed loss (%):Q",
                "Runs with HOLD (%):Q",
                "Mean HOLD, all runs (ms):Q",
                "Mean HOLD, affected runs (ms):Q",
            ],
        )
        bars = bar_base.mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(
            color=alt.Color("Model:N", legend=None),
        )
        bar_labels = bar_base.mark_text(
            dy=-8,
            fontSize=11,
            fontWeight="bold",
            font="monospace",
            color="#E6EDF3" if dark_mode else "#17212B",
        ).encode(
            text=alt.Text("Mean HOLD, all runs (ms):Q", format=".0f"),
        )
        bar_chart = alt.layer(bars, bar_labels).properties(height=265)
        st.altair_chart(
            bar_chart,
            alt=(
                "Mean HOLD duration rises sharply from 1 ms under independent loss to "
                "368 ms under mean burst length 8 despite identical 5 percent loss"
            ),
        )
    with c_tbl:
        st.dataframe(
            study_df,
            width="stretch",
            hide_index=True,
            alt="Stochastic 40,000-trial summary comparing independent and bursty 5 percent loss",
        )
        st.caption(
            "Longer bursts (mean burst 8) hit fewer runs than mean burst 4, yet cost more "
            "total HOLD time overall and far longer interruptions when a burst strikes."
        )

    # Replay one saved example trial from any of the four stochastic models.
    replayable = [m for m in study.models if m.example_trial_index is not None]
    if replayable:
        c_ex1, c_ex2 = st.columns([2, 1], vertical_alignment="bottom")
        with c_ex1:
            ex_idx = st.selectbox(
                "Replayable stochastic example trial",
                options=list(range(len(replayable))),
                format_func=lambda i: (
                    f"{replayable[i].label} \u00b7 trial #{replayable[i].example_trial_index} "
                    f"({len(replayable[i].example_dropped_seqs)} drops, "
                    f"HOLD {int(replayable[i].example_hold_ms)} ms)"
                ),
                key="study_example_select",
            )
        with c_ex2:
            if st.button(
                "Replay example trial",
                key="study_replay_example_btn",
                width="stretch",
                icon=":material/play_arrow:",
            ):
                chosen_ex = replayable[ex_idx]
                open_random_trial_case(
                    model_label=chosen_ex.label,
                    dropped_seqs=chosen_ex.example_dropped_seqs,
                    timeout_ms=int(study.timeout_ms),
                )
                st.rerun()
