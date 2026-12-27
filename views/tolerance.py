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
        "How many commands can the robot miss before it stops? Pick a burst length and a "
        "timeout below. Further down, see how often the robot stops across 40,000 random runs "
        "(four loss models, 10,000 runs each)."
    )

    # --- Experiment A: 189-cell Tolerance sweep ---
    st.subheader(
        "How long can the robot keep moving?",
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
            "Losses in a row (starting at #90)",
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
        caption="A simple formula predicts the stop, and the full simulation agrees.",
    ):
        m1, m2, m3, m4 = st.columns(4)
        with m1:
            st.metric(
                "Time stopped",
                f"{int(selected.simulated_hold_ms)} ms",
                border=True,
                height="stretch",
            )
        with m2:
            st.metric(
                "Losses in a row it can absorb",
                f"{selected.tolerable_losses}",
                border=True,
                height="stretch",
            )
        with m3:
            st.metric(
                "Distance driven on an old command",
                f"{int(selected.travel_before_hold_mm) / 1_000:.2f} m",
                border=True,
                height="stretch",
            )
        with m4:
            st.metric(
                "Formula matches simulation",
                "189 of 189 cases" if all_match else "Mismatch",
                border=True,
                height="stretch",
            )

        st.markdown(
            "**The math (burst starting at #90):** "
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
            "The trade-off: a 500 ms timeout shrinks the ten-loss stop to 50 ms, but the robot "
            "can then drive 0.50 m on an old command. This model has no braking, obstacles or "
            "separate safety stops. With a fixed 10 ms delay, the robot can keep going for "
            f"{survival_ms} ms after the first missed command. (The term 'survival time' comes "
            "from 3GPP TS 22.104. This app doesn't claim to conform to it.)"
        )

    tol_table_exp = st.expander(
        "Table view: timeout trade-offs and all 189 cases",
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
        "How often does the robot stop with random losses?",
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
        f"Each model ran {study.runs_per_model:,} times with a target loss rate of "
        f"{study.target_loss_prob:.0%} and a {study.timeout_ms} ms timeout. "
        f"For independent losses, the exact probability of at least one stop is "
        f"{study.exact_independent_hold_prob:.2%}."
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
                "368 ms with a mean burst of 8. Both models target 5 percent loss."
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
            "When the average burst grew from four losses to eight, fewer runs had a stop. "
            "But those stops lasted longer, so total time stopped increased."
        )

    # Replay one saved example trial from any of the four stochastic models.
    replayable = [m for m in study.models if m.example_trial_index is not None]
    if replayable:
        c_ex1, c_ex2 = st.columns([2, 1], vertical_alignment="bottom")
        with c_ex1:
            ex_idx = st.selectbox(
                "Choose a recorded trial",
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
