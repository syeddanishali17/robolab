from __future__ import annotations

from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from robot_link import ENGINE_VERSION, Milliseconds
from robot_link.measurements import (
    EXPECTED_RATES_MBPS,
    EXPECTED_SITES,
    FixedDelayFollowupRun,
    MeasurementSummary,
    simulate_slow_link_followup,
    validate_and_aggregate_csv,
)
from views.state import REPO_ROOT

BUNDLED_CSV_PATH: Path = REPO_ROOT / "data" / "latency_trials_raw_210.csv"


@st.cache_data(max_entries=1)
def _cached_measurements(_engine_version: str = ENGINE_VERSION) -> MeasurementSummary:
    return validate_and_aggregate_csv(BUNDLED_CSV_PATH)


@st.cache_data(max_entries=1)
def _cached_slow_link_followup(
    _engine_version: str = ENGINE_VERSION,
) -> tuple[FixedDelayFollowupRun, FixedDelayFollowupRun]:
    summary = _cached_measurements(_engine_version)
    return simulate_slow_link_followup(summary, delivery_target_ms=Milliseconds(25))


def _is_dark_theme() -> bool:
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def _build_measured_heatmap(
    cells_df: pd.DataFrame,
    *,
    selected_site: str,
    selected_rate: int,
    dark: bool = False,
) -> alt.LayerChart | alt.FacetChart:
    cell_select = alt.selection_point(
        name="measured_cell",
        fields=["site", "target_mbps"],
        on="click",
        clear=False,
    )
    tile_stroke = "#111820" if dark else "#FFFFFF"
    ring_color = "#FFB452" if dark else "#1F5FBF"
    empty_text_color = "#E6EDF3" if dark else "#17212B"

    base = alt.Chart(cells_df).encode(
        x=alt.X(
            "target_mbps:O",
            sort=list(EXPECTED_RATES_MBPS),
            title="Target traffic rate (Mbps) [Measured campaign]",
            axis=alt.Axis(labelAngle=0),
        ),
        y=alt.Y(
            "site:O",
            sort=[f"Q{q}" for q in EXPECTED_SITES],
            title="Indoor site (Q1 to Q7)",
        ),
        tooltip=[
            alt.Tooltip("site:N", title="Site"),
            alt.Tooltip("target_mbps:Q", title="Target Mbps"),
            alt.Tooltip("valid_fraction:N", title="Valid trials"),
            alt.Tooltip("mean_display:N", title="Mean of valid trial means"),
            alt.Tooltip("max_peak_display:N", title="Highest valid peak"),
            alt.Tooltip("peaks_above_100:Q", title="Valid peaks > 100 ms"),
        ],
    )
    rects = base.mark_rect(stroke=tile_stroke, strokeWidth=1.5).encode(
        color=alt.Color(
            "mean_avg_ms:Q",
            title="Mean delay (ms)",
            scale=alt.Scale(scheme="blues", domain=[0, 40]),
        ),
        opacity=alt.condition(cell_select, alt.value(1.0), alt.value(0.88)),
    )
    labels = base.mark_text(fontSize=11, font="monospace").encode(
        text=alt.Text("cell_label:N"),
        color=alt.when(~alt.expr.isValid(alt.datum.mean_avg_ms))
        .then(alt.value(empty_text_color))
        .when(alt.datum.mean_avg_ms >= 22)
        .then(alt.value("#FFFFFF"))
        .otherwise(alt.value("#17212B")),
    )
    selected_df = cells_df[
        (cells_df["site"] == selected_site) & (cells_df["target_mbps"] == selected_rate)
    ]
    highlight = (
        alt.Chart(selected_df)
        .mark_rect(fill="none", stroke=ring_color, strokeWidth=3)
        .encode(
            x=alt.X("target_mbps:O", sort=list(EXPECTED_RATES_MBPS)),
            y=alt.Y("site:O", sort=[f"Q{q}" for q in EXPECTED_SITES]),
        )
    )
    return alt.layer(rects, labels, highlight).add_params(cell_select).properties(height=340)


def render_measured_view() -> None:
    """Render Stage 4 Measured delay view: TU Wien 5G 7x6 Altair heatmap, exclusions, follow-up."""
    st.title("Measured delay (TU Wien private 5G)")
    st.markdown(
        "How much did delay vary across seven indoor locations and six downlink rates? "
        "Explore 210 trials published by Bodur et al. (2026, v1.0.1, CC BY 4.0)."
    )

    # Three explicit provenance labels (Section 9).
    with st.container(border=True):
        c1, c2, c3 = st.columns(3)
        with c1:
            st.badge("Measured", icon=":material/sensors:", color="blue")
            st.caption("Trial summaries from the published TU Wien campaign.")
        with c2:
            st.badge("Simulated", icon=":material/memory:", color="green")
            st.caption("Receiver, clock, motion, and rounded fixed-delay assumptions.")
        with c3:
            st.badge("Injected", icon=":material/bolt:", color="orange")
            st.caption("Drops or release schedules deliberately applied by the experiment.")

    if not BUNDLED_CSV_PATH.exists():
        st.error(
            f"Bundled measurement file not found: `{BUNDLED_CSV_PATH}`. No rows were imported."
        )
        return

    summary = _cached_measurements(ENGINE_VERSION)

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.metric(
            "Valid trials [Measured]",
            f"{summary.valid_trials} / {summary.total_rows}",
            border=True,
            height="stretch",
        )
    with k2:
        st.metric(
            "Flagged invalid by authors",
            f"{summary.excluded_trials}",
            border=True,
            height="stretch",
        )
    with k3:
        st.metric(
            "Valid trials with peak > 100 ms",
            f"{summary.peaks_above_100_ms_total} / {summary.valid_trials}",
            border=True,
            height="stretch",
        )
    with k4:
        loss_val = (
            "N/A" if summary.mean_valid_loss_pct is None else f"{summary.mean_valid_loss_pct:.4f}%"
        )
        st.metric("Mean valid loss [Measured]", loss_val, border=True, height="stretch")

    st.caption(
        "In 169 of 207 valid trials, at least one delay exceeded 100 ms. The summaries "
        "cannot tell us how often that happened or whether slow packets arrived in a row. "
        "Compare uses 5% loss to stress the link. Average measured loss was about 0.0923%."
    )

    cells_df = pd.DataFrame(
        [
            {
                "q_idx": c.q_idx,
                "site": c.site,
                "target_mbps": c.target_mbps,
                "valid_count": c.valid_count,
                "total_count": c.total_count,
                "valid_fraction": f"{c.valid_count}/{c.total_count}",
                "mean_avg_ms": c.mean_avg_ms,
                "mean_display": (
                    "No valid readings" if c.mean_avg_ms is None else f"{c.mean_avg_ms:.4f} ms"
                ),
                "max_peak_display": ("N/A" if c.max_peak_ms is None else f"{c.max_peak_ms:.3f} ms"),
                "peaks_above_100": c.peaks_above_100_ms,
                "cell_label": (
                    "No valid"
                    if c.mean_avg_ms is None
                    else f"{c.mean_avg_ms:.2f} ({c.valid_count}/{c.total_count})"
                ),
            }
            for c in summary.cells
        ]
    )

    st.session_state.setdefault("measured_site_select", 1)
    st.session_state.setdefault("measured_rate_select", 50)
    cur_q = int(st.session_state["measured_site_select"])
    cur_rate = int(st.session_state["measured_rate_select"])

    chart = _build_measured_heatmap(
        cells_df,
        selected_site=f"Q{cur_q}",
        selected_rate=cur_rate,
        dark=_is_dark_theme(),
    )
    event = st.altair_chart(
        chart,
        on_select="rerun",
        key="measured_heatmap",
        alt=(
            "7 by 6 heatmap of TU Wien measured downlink delay across sites Q1 through Q7 "
            "and traffic rates 1 to 500 Mbps showing mean delay and valid trial counts"
        ),
    )

    if hasattr(event, "selection") and event.selection:
        clicked = event.selection.get("measured_cell")
        if isinstance(clicked, list) and clicked:
            hit = clicked[0]
            if isinstance(hit, dict):
                raw_site = hit.get("site")
                raw_rate = hit.get("target_mbps")
                parsed_q: int | None = None
                parsed_rate: int | None = None
                if isinstance(raw_site, str) and raw_site.startswith("Q"):
                    try:
                        q_val = int(raw_site[1:])
                        if q_val in EXPECTED_SITES:
                            parsed_q = q_val
                    except ValueError:
                        parsed_q = None
                try:
                    r_val = int(raw_rate) if raw_rate is not None else None
                    if r_val in EXPECTED_RATES_MBPS:
                        parsed_rate = r_val
                except (TypeError, ValueError):
                    parsed_rate = None

                if parsed_q is not None and parsed_rate is not None:
                    click_pair = (parsed_q, parsed_rate)
                    if st.session_state.get("_last_meas_chart_click") != click_pair:
                        st.session_state["_last_meas_chart_click"] = click_pair
                        st.session_state["measured_site_select"] = parsed_q
                        st.session_state["measured_rate_select"] = parsed_rate
                        st.session_state["measured_selected_q"] = parsed_q
                        st.session_state["measured_selected_rate"] = parsed_rate
                        st.rerun()

    # Keyboard-accessible selectors.
    c_site, c_rate = st.columns(2)
    with c_site:
        chosen_q = st.selectbox(
            "Site (Q1 to Q7)",
            options=list(EXPECTED_SITES),
            format_func=lambda q: f"Q{q}",
            key="measured_site_select",
        )
    with c_rate:
        chosen_rate = st.selectbox(
            "Target traffic rate (Mbps)",
            options=list(EXPECTED_RATES_MBPS),
            key="measured_rate_select",
        )
    st.session_state["measured_selected_q"] = chosen_q
    st.session_state["measured_selected_rate"] = chosen_rate

    selected_cell = summary.cell(chosen_q, chosen_rate)
    st.subheader(
        f"Cell detail [Measured] \u00b7 {selected_cell.site} at {selected_cell.target_mbps} Mbps"
    )

    if selected_cell.valid_count == 0:
        st.warning("No valid readings in this cell.")
    elif selected_cell.valid_count < selected_cell.total_count:
        st.warning(
            f"Only {selected_cell.valid_count} of {selected_cell.total_count} trials were valid. "
            "Treat this mean with caution."
        )

    d1, d2, d3, d4 = st.columns(4)
    with d1:
        st.metric(
            "Valid count",
            f"{selected_cell.valid_count} / {selected_cell.total_count}",
            border=True,
            height="stretch",
        )
    with d2:
        mean_lbl = (
            "No valid readings"
            if selected_cell.mean_avg_ms is None
            else f"{selected_cell.mean_avg_ms:.4f} ms"
        )
        st.metric("Mean of valid trial means", mean_lbl, border=True, height="stretch")
    with d3:
        peak_lbl = (
            "N/A" if selected_cell.max_peak_ms is None else f"{selected_cell.max_peak_ms:.3f} ms"
        )
        st.metric("Highest valid peak", peak_lbl, border=True, height="stretch")
    with d4:
        st.metric(
            "Valid peaks > 100 ms",
            f"{selected_cell.peaks_above_100_ms} / {selected_cell.valid_count}",
            border=True,
            height="stretch",
        )

    cell_trials = summary.trials_for_cell(chosen_q, chosen_rate)
    trials_df = pd.DataFrame(
        [
            {
                "Trial": t.trial,
                "Status": "Valid" if t.valid_owd == 1 else "Excluded (valid_owd = 0)",
                "Trial mean (ms)": t.latency_avg_ms,
                "Trial peak (ms)": t.latency_max_ms,
                "Loss (%)": t.loss_pct,
            }
            for t in cell_trials
        ]
    )
    st.dataframe(
        trials_df,
        width="stretch",
        hide_index=True,
        alt=f"All five source trials for {selected_cell.site} at {selected_cell.target_mbps} Mbps",
    )

    # Explicit exclusions story.
    st.subheader("Data exclusions (authors' validity flag)")
    ex_df = pd.DataFrame(
        [
            {
                "Site": ex.site,
                "Target (Mbps)": ex.target_mbps,
                "Trial": ex.trial,
                "Reported mean (ms)": f"{ex.latency_avg_ms:,.3f}",
                "Reported max (ms)": f"{ex.latency_max_ms:,.3f}",
                "Reason": "Authors flagged a clock offset or wraparound",
            }
            for ex in summary.exclusions
        ]
    )
    st.dataframe(
        ex_df,
        width="stretch",
        hide_index=True,
        alt="Three excluded trials at Q1 50 Mbps flagged invalid due to clock offset or wraparound",
    )
    st.caption(
        "Trial 3 reports an impossible 16 million ms average, so the flag is obvious there. "
        "Trials 4 and 5 (0.861 ms and 3.488 ms) look believable, but the authors flagged them "
        "for the same clock problem. The app keeps all 210 rows, leaves these three out of the "
        "averages and never fills in replacement values."
    )

    all_cells_exp = st.expander(
        "Table view: all 42 cells [Measured]",
        icon=":material/table_chart:",
        on_change="rerun",
    )
    if all_cells_exp.open:
        with all_cells_exp:
            st.dataframe(
                cells_df[
                    [
                        "site",
                        "target_mbps",
                        "valid_fraction",
                        "mean_display",
                        "max_peak_display",
                        "peaks_above_100",
                    ]
                ].rename(
                    columns={
                        "site": "Site",
                        "target_mbps": "Target (Mbps)",
                        "valid_fraction": "Valid",
                        "mean_display": "Mean of valid means",
                        "max_peak_display": "Highest peak",
                        "peaks_above_100": "Peaks > 100 ms",
                    }
                ),
                width="stretch",
                hide_index=True,
                alt="All 42 measured delay cells across sites Q1 to Q7 and 1 to 500 Mbps",
            )

    # Optional follow-up: A slow link that keeps moving (Q5 200 Mbps vs 500 Mbps).
    st.divider(gap="small")
    st.subheader(
        "Follow-up [Simulated from Measured means] \u00b7 A slow link that keeps moving",
        icon=":material/compare_arrows:",
    )
    st.markdown(
        "Rounding the `Q5` measured means (`15.2628 ms` \u2192 **15 ms** at 200 Mbps, "
        "`35.6446 ms` \u2192 **36 ms** at 500 Mbps) as fixed **Simulated** delays against a "
        "separate **25 ms** delivery target distinguishes startup latency, deadline misses, and "
        "interrupted motion."
    )
    run_200, run_500 = _cached_slow_link_followup(ENGINE_VERSION)
    followup_df = pd.DataFrame(
        [
            {
                "Case": f"{r.site} @ {r.target_mbps} Mbps",
                "Measured mean (ms)": f"{r.measured_mean_ms:.4f}",
                "Simulated fixed delay": f"{int(r.rounded_delay_ms)} ms",
                "Meet 25 ms target": f"{r.commands_meeting_target} / 200",
                "Miss 25 ms target": f"{r.commands_missing_target} / 200",
                "Longest gap": f"{int(r.result.metrics.longest_gap_ms or 0)} ms",
                "Rejected": r.result.metrics.rejected_commands,
                "HOLD": f"{int(r.result.metrics.hold_ms)} ms",
                "Startup wait": f"{int(r.result.metrics.waiting_ms)} ms",
                "Final position": f"{int(r.result.metrics.final_position_mm) / 1_000:.3f} m",
            }
            for r in (run_200, run_500)
        ]
    )
    st.dataframe(
        followup_df,
        width="stretch",
        hide_index=True,
        alt="Comparison of simulated 15 ms and 36 ms fixed-delay clean runs against a 25 ms target",
    )
    startup_diff = int(run_500.result.metrics.waiting_ms) - int(run_200.result.metrics.waiting_ms)
    st.caption(
        f"Both simulated clean runs keep 50 ms gaps, zero rejections, and zero HOLD, while the "
        f"slower run starts {startup_diff} ms later and misses every 25 ms delivery target."
    )
