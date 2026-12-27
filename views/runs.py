from __future__ import annotations

from datetime import datetime
from typing import cast

import pandas as pd
import streamlit as st

from robot_link import (
    ENGINE_VERSION,
    RunResult,
    Scenario,
    build_evidence_zip_bytes,
    list_suites,
    load_suite,
)
from views.state import (
    MAX_PUBLIC_SAVED_SUITES,
    AppMode,
    get_db_path,
    get_reviewed_example_suite,
    open_archive_readonly,
)


def _snapshot_burst(runs: tuple[RunResult, ...]) -> RunResult:
    return next((r for r in runs if r.settings.scenario is Scenario.BURST), runs[0])


def _friendly_utc(stamp: str) -> str:
    """Show a saved ISO timestamp as '27 Dec 2026, 15:30 UTC' (raw text if unparsable)."""
    try:
        return f"{datetime.fromisoformat(stamp):%d %b %Y, %H:%M} UTC"
    except ValueError:
        return stamp


def render_runs_view(mode: AppMode) -> None:
    """Render Saved runs: reopen snapshots read-only without simulating and compare diffs."""
    st.title("Saved runs")

    snapshots: list[tuple[str, tuple[RunResult, ...], bool]] = []
    example_runs = get_reviewed_example_suite(ENGINE_VERSION)
    snapshots.append(("Reviewed example (default k = 10, timeout = 150 ms)", example_runs, False))

    if mode == "public":
        st.info(
            "In **public mode**, you can save "
            f"up to {MAX_PUBLIC_SAVED_SUITES} comparisons in this browser session. "
            "Download a ZIP to keep a copy before you reload.",
            icon=":material/info:",
        )
        public_list = cast(
            list[tuple[str, tuple[RunResult, ...]]],
            st.session_state["public_saved_suites"],
        )
        for label, runs in public_list:
            snapshots.append((f"Session · {label}", runs, True))
    else:
        db_path = get_db_path()
        st.caption(f"Local SQLite history: `{db_path}`")
        suite_ids = list_suites(db_path)
        for sid in suite_ids:
            try:
                loaded = load_suite(sid, db_path=db_path)
            except Exception as exc:
                st.warning(f"Skipping unreadable suite `{sid}`: {exc}")
                continue
            burst = _snapshot_burst(loaded)
            snapshots.append(
                (
                    f"SQLite · {sid[:12]} (k = {burst.settings.burst_length}, "
                    f"timeout = {int(burst.settings.timeout_ms)} ms)",
                    loaded,
                    False,
                )
            )

    for idx, (label, runs, removable) in enumerate(snapshots):
        burst = _snapshot_burst(runs)
        with st.container(border=True):
            c_info, c_actions = st.columns([2.2, 1.3], vertical_alignment="center")
            with c_info:
                link_badge = (
                    ":green-badge[Link: Met]"
                    if burst.link_verdict.value == "Met"
                    else ":orange-badge[Link: Missed]"
                )
                recv_badge = (
                    ":green-badge[Receiver: Passed]"
                    if burst.receiver_verdict.value == "Passed"
                    else f":red-badge[Receiver: {burst.receiver_verdict.value}]"
                )
                st.markdown(f"**{label}**  {link_badge} {recv_badge}")
                hold_ms = int(burst.metrics.hold_ms)
                stop_text = (
                    f"Clustered run stopped for {hold_ms} ms"
                    if hold_ms
                    else "Clustered run never stopped"
                )
                st.caption(f"Saved {_friendly_utc(burst.created_at_utc)} \u00b7 {stop_text}")
            with c_actions, st.container(horizontal=True):
                if st.button(
                    "Open read-only",
                    key=f"runs_open_{idx}",
                    icon=":material/visibility:",
                ):
                    open_archive_readonly(runs, label)
                    st.rerun()

                st.download_button(
                    "ZIP",
                    data=build_evidence_zip_bytes(runs),
                    file_name=f"robot-link-{burst.suite_id or idx}.zip",
                    mime="application/zip",
                    key=f"runs_zip_{idx}",
                    icon=":material/download:",
                )

                if removable and st.button(
                    "Remove",
                    key=f"runs_remove_{idx}",
                    icon=":material/delete:",
                ):
                    public_list = cast(
                        list[tuple[str, tuple[RunResult, ...]]],
                        st.session_state["public_saved_suites"],
                    )
                    # Offset by 1 for the bundled reviewed example at index 0.
                    del public_list[idx - 1]
                    st.rerun()

    if len(snapshots) >= 2:
        st.divider(gap="small")
        st.subheader("Compare two snapshots", icon=":material/difference:")
        labels = [item[0] for item in snapshots]
        c_a, c_b = st.columns(2)
        with c_a:
            idx_a = st.selectbox(
                "Snapshot A",
                options=list(range(len(labels))),
                index=0,
                format_func=lambda i: labels[i],
                key="runs_diff_a",
            )
        with c_b:
            idx_b = st.selectbox(
                "Snapshot B",
                options=list(range(len(labels))),
                index=1,
                format_func=lambda i: labels[i],
                key="runs_diff_b",
            )

        burst_a = _snapshot_burst(snapshots[idx_a][1])
        burst_b = _snapshot_burst(snapshots[idx_b][1])

        # Show changed inputs before changed outputs (Section 6).
        st.markdown("**Changed inputs**")
        dict_a = burst_a.settings.to_dict()
        dict_b = burst_b.settings.to_dict()
        input_diffs = [
            {"Setting": key, "Snapshot A": str(dict_a[key]), "Snapshot B": str(dict_b[key])}
            for key in dict_a
            if dict_a[key] != dict_b[key]
        ]
        if input_diffs:
            st.dataframe(
                pd.DataFrame(input_diffs),
                width="stretch",
                hide_index=True,
                alt="Changed input settings between Snapshot A and Snapshot B",
            )
        else:
            st.caption("Inputs are identical.")

        st.markdown("**What changed in the results**")
        runs_a_map = {r.settings.scenario: r for r in snapshots[idx_a][1]}
        runs_b_map = {r.settings.scenario: r for r in snapshots[idx_b][1]}
        scenario_names = {
            Scenario.CLEAN: "Clean",
            Scenario.SCATTERED: "Scattered",
            Scenario.BURST: "Clustered",
            Scenario.DELAY_STALL: "Delay stall",
        }
        output_diffs: list[dict[str, str]] = []
        for scen in (Scenario.CLEAN, Scenario.SCATTERED, Scenario.BURST, Scenario.DELAY_STALL):
            ra = runs_a_map.get(scen)
            rb = runs_b_map.get(scen)
            if ra is None or rb is None:
                continue
            ma = ra.metrics
            mb = rb.metrics
            pairs = (
                ("Lost commands", str(ma.lost_commands), str(mb.lost_commands)),
                ("Rejected commands", str(ma.rejected_commands), str(mb.rejected_commands)),
                ("Longest gap (ms)", str(ma.longest_gap_ms), str(mb.longest_gap_ms)),
                ("HOLD (ms)", str(int(ma.hold_ms)), str(int(mb.hold_ms))),
                (
                    "Final position (mm)",
                    str(int(ma.final_position_mm)),
                    str(int(mb.final_position_mm)),
                ),
                ("Link verdict", ra.link_verdict.value, rb.link_verdict.value),
                ("Receiver verdict", ra.receiver_verdict.value, rb.receiver_verdict.value),
            )
            for name, val_a, val_b in pairs:
                if val_a != val_b:
                    output_diffs.append(
                        {
                            "Scenario": scenario_names[scen],
                            "Output": name,
                            "Snapshot A": val_a,
                            "Snapshot B": val_b,
                        }
                    )
        if output_diffs:
            st.dataframe(
                pd.DataFrame(output_diffs),
                width="stretch",
                hide_index=True,
                alt="Changed output metrics between Snapshot A and Snapshot B",
            )
        else:
            st.caption("Outputs are identical.")
