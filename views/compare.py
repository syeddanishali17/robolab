from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import cast

import pandas as pd
import streamlit as st

from robot_link import (
    AttemptDecision,
    Milliseconds,
    ReceiverState,
    RunResult,
    Scenario,
    TransitionReason,
    build_evidence_zip_bytes,
    clustered_label,
    distance_behind_mm,
    focused_window_ms,
    save_suite,
)
from views.replay import render_replay_panel
from views.state import (
    MAX_PUBLIC_SAVED_SUITES,
    REPO_ROOT,
    SCENARIO_ORDER,
    AppMode,
    apply_setting_change,
    apply_tour_step,
    back_to_comparison,
    current_suite_runs,
    current_suite_tuple,
    edit_copy_from_archive,
    exit_guided_tour,
    get_db_path,
    reset_to_default_example,
    set_cursor_ms,
)

MEDIA_DIR: Path = REPO_ROOT / "media"
DEMO_MP4_PATH: Path = MEDIA_DIR / "robot-link-demo-12s.mp4"
DEMO_VTT_PATH: Path = MEDIA_DIR / "robot-link-demo-12s.vtt"
DEMO_STILL_PATH: Path = MEDIA_DIR / "robot-link-comparison.png"


def _scenario_display_name(
    scenario: Scenario,
    k_losses: int,
    *,
    variable_loss_mode: bool = False,
    burst_drop_count: int | None = None,
) -> str:
    if scenario is Scenario.CLEAN:
        return "Clean"
    if scenario is Scenario.SCATTERED:
        return "Scattered"
    if scenario is Scenario.BURST:
        if variable_loss_mode and burst_drop_count is not None:
            return f"Variable burst ({burst_drop_count} drops)"
        label, _ = clustered_label(k_losses)
        return label
    return "Delay stall"


def _derive_headline(
    runs: dict[Scenario, RunResult],
    k_losses: int,
    timeout_ms: int,
    *,
    variable_loss_mode: bool = False,
) -> str:
    burst = runs[Scenario.BURST]
    if variable_loss_mode:
        m = burst.metrics
        pct = (m.lost_commands / m.command_count) * 100.0
        return (
            f"**Variable total loss** ({m.lost_commands}/{m.command_count} drops, {pct:.1f}%): "
            f"HOLD is {int(m.hold_ms)} ms at {int(burst.settings.timeout_ms)} ms timeout "
            f"(Link: {burst.link_verdict.value}, Receiver: {burst.receiver_verdict.value})."
        )

    scattered = runs[Scenario.SCATTERED]
    stall = runs[Scenario.DELAY_STALL]

    if k_losses == 10 and timeout_ms == 150:
        return (
            "At 5% loss, scattered drops cause no pause. "
            f"Ten in a row stop motion for {int(burst.metrics.hold_ms)} ms "
            f"— and delaying commands produces the same {int(stall.metrics.hold_ms)} ms stop "
            "with zero packet loss."
        )
    if k_losses == 2 and timeout_ms == 150 and burst.metrics.hold_ms == Milliseconds(0):
        return (
            "With 2 consecutive drops (#90\u2013#91) and 8 isolated drops (5% total), "
            "#92 arrives right on the 4,610 ms deadline and wins the tie (0 ms HOLD)."
        )
    if k_losses == 3 and timeout_ms == 150 and burst.metrics.hold_ms == Milliseconds(50):
        return (
            "Moving one drop from #170 to #92 keeps total loss at 5% (10/200), "
            "but the fresh command at the deadline is gone and motion pauses for 50 ms."
        )
    if burst.metrics.hold_ms == Milliseconds(0):
        return (
            f"At {timeout_ms} ms timeout with k = {k_losses} consecutive losses (10/200 total), "
            "fresh commands arrive before the deadline (0 ms HOLD)."
        )
    return (
        f"At {timeout_ms} ms timeout: Scattered holds {int(scattered.metrics.hold_ms)} ms, "
        f"Clustered (k = {k_losses}) holds {int(burst.metrics.hold_ms)} ms, "
        f"and Delay stall holds {int(stall.metrics.hold_ms)} ms."
    )


@st.dialog("Recorded example (12 s)", width="large")
def _show_recorded_example_dialog() -> None:
    st.caption(
        "Recorded example generated directly from the verified reference traces "
        "(silent, captioned — 4 s each for Scattered loss, Burst loss, and Delay stall)."
    )
    if DEMO_MP4_PATH.exists():
        subtitles_arg = str(DEMO_VTT_PATH) if DEMO_VTT_PATH.exists() else None
        st.video(
            str(DEMO_MP4_PATH),
            subtitles=subtitles_arg,
            autoplay=False,
            alt=(
                "12-second recorded example showing Scattered 5 percent loss continuing smoothly, "
                "Burst 5 percent loss pausing for 400 ms, and Delay stall pausing for 400 ms "
                "with zero packet loss"
            ),
        )
    elif DEMO_STILL_PATH.exists():
        st.image(
            str(DEMO_STILL_PATH),
            width="stretch",
            alt=(
                "Four-scenario comparison preview showing 0 ms HOLD on Scattered vs "
                "400 ms on Burst and Delay stall"
            ),
        )
    else:
        st.info("Recorded example media is not bundled in this checkout.")

    st.markdown(
        "- **0\u20134 s · Scattered loss (5%):** Ten isolated drops (`#10, #30, \u2026, #190`). "
        "Every gap stays at `100 ms < 150 ms` timeout, so motion never stops (`0 ms HOLD`).\n"
        "- **4\u20138 s · Burst loss (5%):** Ten consecutive drops (`#90\u2013#99`). "
        "Three losses trigger `HOLD` at `4.610 s`; `#100` restores motion at `5.010 s` "
        "(`400 ms HOLD`, `0.40 m` lag).\n"
        "- **8\u201312 s · Delay stall (0% loss):** `#90\u2013#99` stack in transit and arrive "
        "together at `5.010 s`. Nine are stale (`>100 ms`, rejected); `#99` (`60 ms`) resumes "
        "motion (`400 ms HOLD`, `0.40 m` lag)."
    )


def _render_guided_tour_banner() -> None:
    if not bool(st.session_state["tour_active"]):
        return
    step = int(st.session_state["tour_step"])
    titles = {
        1: "Step 1 of 3 · Same loss (5% scattered vs 5% burst)",
        2: "Step 2 of 3 · Zero loss (Delay stall release at 5,010 ms)",
        3: "Step 3 of 3 · Move one loss (#170 \u2192 #92)",
    }
    captions = {
        1: (
            "Both links lose ten commands. The scattered link gets a fresh update before the "
            "timer expires, while the burst stops at 4,610 ms."
        ),
        2: (
            "All 200 commands arrive. At 5,010 ms, #98 is 110 ms old (too old) and #99 is "
            "60 ms old (fresh enough), so the robot moves again."
        ),
        3: (
            "At k = 2 (#90\u2013#91 dropped), #92 arrives right on the deadline. Move one loss "
            "from #170 to #92: the next update comes 50 ms after the deadline, while loss stays 5%."
        ),
    }

    with st.card(
        f"Guided tour · {titles[step]}",
        icon=":material/school:",
        caption="Step mode is on — the playhead pauses automatically at key events.",
    ):
        st.write(captions[step])
        with st.container(horizontal=True, vertical_alignment="center"):
            if (
                step == 3
                and int(st.session_state["k_losses"]) == 2
                and st.button(
                    "Move loss #170 \u2192 #92 (k = 3)",
                    key="tour_step3_move_loss",
                    type="primary",
                    icon=":material/swap_horiz:",
                )
            ):
                apply_setting_change(3, 150)
                st.rerun()

            if step < 3 and st.button(
                "Next", key="tour_next", type="primary", icon=":material/arrow_forward:"
            ):
                apply_tour_step(step + 1)
                st.rerun()

            if st.button("Replay step", key="tour_replay_step", icon=":material/replay:"):
                apply_tour_step(step)
                st.rerun()

            if st.button("Try it yourself", key="tour_try_it", icon=":material/tune:"):
                exit_guided_tour(restore=False)
                st.rerun()

            if st.button("Exit", key="tour_exit", icon=":material/close:"):
                exit_guided_tour(restore=True)
                st.rerun()


def _render_pause_inspector(
    clean_run: RunResult,
    selected_run: RunResult,
    scenario_title: str,
) -> None:
    st.subheader(f"Pause inspector · {scenario_title}", icon=":material/troubleshoot:")

    hold_intervals = [iv for iv in selected_run.intervals if iv.state is ReceiverState.HOLD]
    m = selected_run.metrics
    behind_mm = int(distance_behind_mm(clean_run, selected_run))

    # Both verdicts explicitly displayed side-by-side with icon + text (never color alone).
    col_v1, col_v2, col_v3 = st.columns(3)
    with col_v1:
        st.metric(
            "Link continuity (full run)",
            selected_run.link_verdict.value,
            border=True,
            height="stretch",
            help="At least one accepted command and zero positive-duration HOLD after startup.",
        )
    with col_v2:
        st.metric(
            "Receiver behaviour (verified)",
            selected_run.receiver_verdict.value,
            border=True,
            height="stretch",
            help="Independent interval check comparing expected vs observed boundaries.",
        )
    with col_v3:
        st.metric(
            "Distance behind clean",
            f"{behind_mm / 1_000:.2f} m",
            border=True,
            height="stretch",
            help="Clean final position minus selected run final position.",
        )

    if m.accepted_commands == 0:
        st.warning("No connection. The robot stayed in WAITING.")
    elif not hold_intervals:
        st.success(
            f"No HOLD occurred after startup (longest gap: "
            f"{int(m.longest_gap_ms) if m.longest_gap_ms is not None else 0} ms).",
            icon=":material/check_circle:",
        )
    else:
        hold_idx = 0
        if len(hold_intervals) > 1:
            options = list(range(len(hold_intervals)))
            hold_idx = st.selectbox(
                "Select HOLD interval",
                options=options,
                index=min(int(st.session_state["selected_hold_idx"]), len(options) - 1),
                format_func=lambda i: (
                    f"Pause #{i + 1}: {int(hold_intervals[i].start_ms):,}\u2013"
                    f"{int(hold_intervals[i].end_ms):,} ms "
                    f"({int(hold_intervals[i].duration_ms)} ms)"
                ),
                key="inspector_hold_select",
            )
            st.session_state["selected_hold_idx"] = hold_idx

        target_hold = hold_intervals[hold_idx]
        accepted_before = [
            att
            for att in selected_run.attempts
            if att.decision is AttemptDecision.ACCEPTED and att.arrival_ms < target_hold.start_ms
        ]
        last_acc = accepted_before[-1] if accepted_before else None
        recovery_tr = next(
            (
                tr
                for tr in selected_run.transitions
                if tr.reason is TransitionReason.RECOVERED and tr.at_ms == target_hold.end_ms
            ),
            None,
        )

        # Keyboard-accessible jump buttons for Last accepted, Timeout, and Recovery.
        with st.container(horizontal=True, vertical_alignment="center"):
            if last_acc is not None and st.button(
                f"Last accepted · #{last_acc.seq} at {int(last_acc.arrival_ms):,} ms",
                key="inspector_jump_last_acc",
                icon=":material/check_circle:",
            ):
                set_cursor_ms(int(last_acc.arrival_ms), pause=True)
                st.rerun()

            if st.button(
                f"Timeout · {int(target_hold.start_ms):,} ms",
                key="inspector_jump_timeout",
                icon=":material/timer_off:",
            ):
                set_cursor_ms(int(target_hold.start_ms), pause=True)
                st.rerun()

            if target_hold.open_at_end:
                st.button(
                    f"End · {int(target_hold.end_ms):,} ms (No recovery observed)",
                    key="inspector_jump_end",
                    disabled=True,
                )
            elif recovery_tr is not None and st.button(
                f"Recovery · #{recovery_tr.trigger_seq} at {int(recovery_tr.at_ms):,} ms",
                key="inspector_jump_recovery",
                icon=":material/play_circle:",
            ):
                set_cursor_ms(int(recovery_tr.at_ms), pause=True)
                st.rerun()

        if target_hold.open_at_end:
            st.warning("Still on hold when the run ended. No recovery was observed.")

        # Delay stall age boundary callout (#98 rejected vs #99 accepted at 5,010 ms).
        if selected_run.settings.scenario is Scenario.DELAY_STALL:
            att_98 = next((a for a in selected_run.attempts if a.seq == 98), None)
            att_99 = next((a for a in selected_run.attempts if a.seq == 99), None)
            if att_98 is not None and att_99 is not None:
                s98 = selected_run.planned_sends[98].command.sent_ms
                s99 = selected_run.planned_sends[99].command.sent_ms
                c1, c2 = st.columns(2)
                with c1:
                    st.info(
                        f"**#98 · {int(att_98.arrival_ms):,} \u2212 {int(s98):,} = "
                        f"{int(att_98.age_ms)} ms · {att_98.decision.value}** "
                        f"({att_98.reason.value})",
                        title="Rejected (stale > 100 ms)",
                        icon=":material/block:",
                    )
                with c2:
                    st.success(
                        f"**#99 · {int(att_99.arrival_ms):,} \u2212 {int(s99):,} = "
                        f"{int(att_99.age_ms)} ms · {att_99.decision.value}** "
                        "(restarts motion)",
                        title="Accepted (fresh \u2264 100 ms)",
                        icon=":material/check_circle:",
                    )

        # Affected sequences & rejection reason breakdown.
        reason_counts = Counter(
            att.reason.value
            for att in selected_run.attempts
            if att.decision is AttemptDecision.REJECTED
        )
        dropped_text = (
            ", ".join(f"#{seq}" for seq in selected_run.dropped_seqs)
            if selected_run.dropped_seqs
            else "None"
        )
        reason_text = (
            ", ".join(f"{reason}: {count}" for reason, count in sorted(reason_counts.items()))
            if reason_counts
            else "None"
        )
        st.caption(
            f"Pause duration: {int(target_hold.duration_ms)} ms · "
            f"Dropped sequences: {dropped_text} · Rejection reasons: {reason_text}"
        )

    # Single-run evidence download.
    single_zip = build_evidence_zip_bytes((selected_run,), clean_reference=clean_run)
    st.download_button(
        f"Download {scenario_title} evidence ZIP",
        data=single_zip,
        file_name=f"robot-link-{selected_run.settings.scenario.value}.zip",
        mime="application/zip",
        key="inspector_download_single_zip",
        icon=":material/download:",
    )

    # Dynamic expander for full event log & verification checks (only computes when opened).
    event_exp = st.expander(
        "Event log and independent verification checks",
        icon=":material/receipt_long:",
        on_change="rerun",
    )
    if event_exp.open:
        with event_exp:
            if selected_run.checks:
                checks_df = pd.DataFrame(
                    [
                        {
                            "Check": c.requirement_id,
                            "Status": c.status,
                            "Expected": c.expected,
                            "Observed": c.observed,
                            "Explanation": c.explanation,
                        }
                        for c in selected_run.checks
                    ]
                )
                st.dataframe(
                    checks_df,
                    width="stretch",
                    hide_index=True,
                    alt=f"Independent verification checks for {scenario_title}",
                )

            sent_by_seq = {
                p.command.seq: int(p.command.sent_ms) for p in selected_run.planned_sends
            }
            attempts_df = pd.DataFrame(
                [
                    {
                        "Seq": f"#{att.seq}",
                        "Attempt": att.attempt_no,
                        "Sent (ms)": sent_by_seq.get(att.seq, 0),
                        "Arrived (ms)": int(att.arrival_ms),
                        "Age (ms)": int(att.age_ms),
                        "Decision": att.decision.value,
                        "Reason": att.reason.value,
                    }
                    for att in selected_run.attempts
                ]
            )
            st.dataframe(
                attempts_df,
                width="stretch",
                hide_index=True,
                alt=f"Delivery attempts log for {scenario_title}",
            )


def render_compare_view(mode: AppMode) -> None:
    """Render the main Compare view: Replay, Settings, timeline, Table, and Inspector."""
    runs = current_suite_runs()
    k_losses = int(st.session_state["k_losses"])
    timeout_ms = int(st.session_state["timeout_ms"])
    archive_mode = bool(st.session_state["archive_mode"])
    variable_loss_mode = bool(st.session_state.get("variable_loss_mode", False))
    available_scenarios = tuple(s for s in SCENARIO_ORDER if s in runs)
    burst_drops = len(runs[Scenario.BURST].dropped_seqs) if Scenario.BURST in runs else k_losses

    # Header row with main question + quick "Watch 12 s" recorded example button.
    h_left, h_right = st.columns([3.2, 1.0], vertical_alignment="bottom")
    with h_left:
        st.title("When does the robot stop?")
        st.markdown(
            _derive_headline(
                runs,
                k_losses,
                timeout_ms,
                variable_loss_mode=variable_loss_mode,
            )
        )
    with h_right, st.container(horizontal_alignment="right"):
        st.button(
            "Watch 12 s",
            key="compare_watch_demo_btn",
            icon=":material/movie:",
            help="Open the 12-second captioned Recorded example (Scattered, Burst, Delay stall).",
            on_click=_show_recorded_example_dialog,
        )

    if variable_loss_mode:
        var_label = str(st.session_state.get("variable_loss_label") or "Variable total loss")
        with st.container(border=True):
            c_msg, c_btn = st.columns([3, 1], vertical_alignment="center")
            with c_msg:
                st.info(
                    f"**{var_label}** — Fixed-ten slider hidden while replaying a Tolerance "
                    "or random-study case alongside Clean.",
                    icon=":material/tune:",
                )
            with c_btn:
                if st.button(
                    "Back to comparison",
                    key="variable_back_to_compare",
                    type="primary",
                    width="stretch",
                ):
                    back_to_comparison()
                    st.rerun()

    if archive_mode:
        label = str(st.session_state.get("archive_label") or "Saved comparison")
        with st.container(border=True):
            c_msg, c_btn = st.columns([3, 1], vertical_alignment="center")
            with c_msg:
                st.info(
                    f"Viewing archived comparison read-only: **{label}**. "
                    "Controls are locked until you choose Edit a copy.",
                    icon=":material/lock:",
                )
            with c_btn:
                if st.button(
                    "Edit a copy",
                    key="archive_edit_copy",
                    type="primary",
                    width="stretch",
                ):
                    edit_copy_from_archive()
                    st.rerun()

    _render_guided_tour_banner()

    selected_scenario = cast(Scenario, st.session_state["selected_scenario"])
    if selected_scenario not in runs:
        selected_scenario = available_scenarios[-1]
        st.session_state["selected_scenario"] = selected_scenario
    selected_run = runs[selected_scenario]
    clean_run = runs[Scenario.CLEAN]
    scenario_title = _scenario_display_name(
        selected_scenario,
        k_losses,
        variable_loss_mode=variable_loss_mode,
        burst_drop_count=burst_drops,
    )

    # Reserve top two-column workspace AND shared timeline section in visual order so the
    # replay fragment can update BOTH Motion replay AND the 4-row shared timeline playhead
    # in lockstep on every 10 Hz tick and slider scrub (discontiguous outside container).
    top_row = st.container()
    col_replay, col_controls = top_row.columns([2.2, 1.0], gap="medium")

    timeline_section = st.container()
    with timeline_section:
        st.space("small")
        with st.container(horizontal=True, vertical_alignment="bottom"):
            selected_row = st.segmented_control(
                "Inspect scenario (preserves playhead time)",
                options=list(available_scenarios),
                required=True,
                wrap=True,
                format_func=lambda s: _scenario_display_name(
                    s,
                    k_losses,
                    variable_loss_mode=variable_loss_mode,
                    burst_drop_count=burst_drops,
                ),
                key="compare_scenario_select",
            )
            if selected_row is not None and selected_row is not selected_scenario:
                st.session_state["selected_scenario"] = selected_row
                st.session_state["selected_hold_idx"] = 0
                st.rerun()

            zoom_choice = st.segmented_control(
                "Timeline scale",
                options=["Full run", "Focused around pause"],
                required=True,
                wrap=True,
                key="timeline_zoom_control",
            )
            if zoom_choice is not None and zoom_choice != st.session_state["timeline_zoom"]:
                st.session_state["timeline_zoom"] = zoom_choice

        timeline_slot = st.container()

    if st.session_state["timeline_zoom"] == "Focused around pause":
        w_start, w_end = focused_window_ms(
            selected_run,
            hold_index=int(st.session_state["selected_hold_idx"]),
        )
    else:
        w_start = Milliseconds(0)
        w_end = selected_run.settings.duration_ms

    settings_caption = (
        "Replaying a variable-loss case alongside Clean"
        if variable_loss_mode
        else "Total loss fixed at 10 of 200 (5%) — move one drop to test the threshold"
    )
    with col_controls.card(
        "Test settings",
        icon=":material/tune:",
        caption=settings_caption,
    ):
        if variable_loss_mode:
            var_m = runs[Scenario.BURST].metrics
            pct = (var_m.lost_commands / var_m.command_count) * 100.0
            st.markdown("**Experiment:** Variable total loss")
            st.caption(
                f"Drops: {var_m.lost_commands}/{var_m.command_count} ({pct:.1f}%) · "
                f"Timeout: {int(runs[Scenario.BURST].settings.timeout_ms)} ms"
            )
            if st.button(
                "Back to comparison",
                key="variable_controls_back_btn",
                width="stretch",
                icon=":material/arrow_back:",
            ):
                back_to_comparison()
                st.rerun()
        else:
            new_k = st.slider(
                "Consecutive losses (fixed 10 of 200)",
                min_value=1,
                max_value=10,
                step=1,
                key="compare_k_slider",
                disabled=archive_mode,
            )
            cluster_display, cluster_accessible = clustered_label(new_k)
            st.caption(f"{cluster_display} — {cluster_accessible}")

            # One-click "Try one change" presets to highlight the k=2 -> k=3 threshold.
            st.caption("Try one change (150 ms timeout):")
            with st.container(horizontal=True):
                if st.button(
                    "k = 2 (tie)",
                    key="compare_preset_k2",
                    size="small",
                    disabled=archive_mode,
                    help=(
                        "2 consecutive + 8 isolated drops: #92 arrives on the deadline (0 ms HOLD)."
                    ),
                ):
                    apply_setting_change(2, 150)
                    st.rerun()
                if st.button(
                    "k = 3 (+50 ms)",
                    key="compare_preset_k3",
                    size="small",
                    disabled=archive_mode,
                    help="Move #170 to #92: loss stays 5%, robot pauses 50 ms.",
                ):
                    apply_setting_change(3, 150)
                    st.rerun()
                if st.button(
                    "k = 10 (burst)",
                    key="compare_preset_k10",
                    size="small",
                    disabled=archive_mode,
                    help="Full 10-command burst (#90-#99): 400 ms HOLD.",
                ):
                    apply_setting_change(10, 150)
                    st.rerun()

            new_timeout = st.slider(
                "Receiver timeout (ms)",
                min_value=100,
                max_value=500,
                step=50,
                key="compare_timeout_slider",
                disabled=archive_mode,
            )

            if not archive_mode and (new_k != k_losses or new_timeout != timeout_ms):
                apply_setting_change(new_k, new_timeout)
                st.rerun()

            change_note = str(st.session_state.get("last_change_note") or "")
            if change_note:
                st.info(change_note, icon=":material/swap_horiz:")

            with st.container(horizontal=True):
                if st.button(
                    "Reset example",
                    key="compare_reset_example",
                    disabled=archive_mode,
                    icon=":material/restart_alt:",
                ):
                    reset_to_default_example()
                    st.rerun()

                save_label = "Save run" if mode == "local" else "Save for this session"
                if st.button(save_label, key="compare_save_run", icon=":material/save:"):
                    suite_tuple = current_suite_tuple()
                    if mode == "local":
                        try:
                            saved_id = save_suite(suite_tuple, db_path=get_db_path(), mode="local")
                        except Exception:
                            st.error(
                                "Couldn't save this run. Download the evidence before closing."
                            )
                        else:
                            st.success(f"Saved suite `{saved_id[:12]}` to local SQLite.")
                    else:
                        saved_list = cast(
                            list[tuple[str, tuple[RunResult, ...]]],
                            st.session_state["public_saved_suites"],
                        )
                        if len(saved_list) >= MAX_PUBLIC_SAVED_SUITES:
                            st.warning(
                                f"Session history is full ({MAX_PUBLIC_SAVED_SUITES} saved "
                                "comparisons). Export or remove one in Saved runs before saving."
                            )
                        else:
                            snap_label = (
                                f"k = {k_losses}, timeout = {timeout_ms} ms "
                                f"(#{len(saved_list) + 1})"
                            )
                            saved_list.append((snap_label, suite_tuple))
                            st.success(
                                f"Saved **{snap_label}** for this session "
                                f"({len(saved_list)}/{MAX_PUBLIC_SAVED_SUITES}). "
                                "Reloading clears session history; download the ZIP for evidence."
                            )

        with st.container(border=True):
            sel_link_badge = (
                ":green-badge[Link: Met]"
                if selected_run.link_verdict.value == "Met"
                else ":orange-badge[Link: Missed]"
            )
            sel_recv_badge = (
                ":green-badge[Receiver: Passed]"
                if selected_run.receiver_verdict.value == "Passed"
                else f":red-badge[Receiver: {selected_run.receiver_verdict.value}]"
            )
            st.markdown(f"**Selected run verdicts**  \n{sel_link_badge} {sel_recv_badge}")
            cfg_s = selected_run.settings
            st.caption(
                f"Fixed rules: {cfg_s.command_count} cmds \u00b7 {int(cfg_s.interval_ms)} ms "
                f"cadence \u00b7 {int(cfg_s.delay_ms)} ms delay \u00b7 "
                f"{int(cfg_s.max_age_ms)} ms max age \u00b7 "
                f"{cfg_s.speed_mm_s / 1_000:.1f} m/s"
            )

        st.space("stretch")
        suite_zip_bytes = build_evidence_zip_bytes(current_suite_tuple())
        st.download_button(
            "Export comparison ZIP",
            data=suite_zip_bytes,
            file_name=(
                f"robot-link-variable-drops{burst_drops}.zip"
                if variable_loss_mode
                else f"robot-link-comparison-k{k_losses}-t{timeout_ms}.zip"
            ),
            mime="application/zip",
            key="compare_export_zip",
            width="stretch",
            icon=":material/archive:",
        )

    # Render Motion replay card + synchronized timeline playhead inside the isolated fragment.
    with col_replay.card(
        f"Motion replay · {scenario_title}",
        icon=":material/smart_toy:",
        caption="At playhead — shows only commands and arrivals up to the current cursor",
    ):
        render_replay_panel(
            clean_run,
            selected_run,
            scenario_title,
            timeline_slot=timeline_slot,
            suite_runs_tuple=current_suite_tuple(),
            selected_scenario=selected_scenario,
            window_start_ms=w_start,
            window_end_ms=w_end,
            clustered_k=k_losses,
            variable_loss_mode=variable_loss_mode,
            burst_drop_count=burst_drops,
            changed_seqs=cast(tuple[int, ...], st.session_state.get("changed_seqs", ())),
        )

    # Accessible comparison table (must stay first dataframe on Compare for U01/U04).
    summary_rows = []
    for scenario in available_scenarios:
        run = runs[scenario]
        m = run.metrics
        if scenario is Scenario.BURST and variable_loss_mode:
            pct = (m.lost_commands / m.command_count) * 100.0
            pattern_desc = f"Variable total loss: {m.lost_commands}/{m.command_count} ({pct:.1f}%)"
        elif scenario is Scenario.BURST:
            pattern_desc = clustered_label(k_losses)[1]
        elif scenario is Scenario.CLEAN:
            pattern_desc = "No drops"
        elif scenario is Scenario.SCATTERED:
            pattern_desc = "10 isolated drops (#10, #30, \u2026, #190), 5% total"
        else:
            pattern_desc = "0 drops; #90\u2013#99 released together at 5,010 ms"
        pct_str = f"{(m.lost_commands / m.command_count) * 100.0:.1f}%"
        summary_rows.append(
            {
                "Scenario": _scenario_display_name(
                    scenario,
                    k_losses,
                    variable_loss_mode=variable_loss_mode,
                    burst_drop_count=burst_drops,
                ),
                "Pattern": pattern_desc,
                "Lost": f"{m.lost_commands} ({pct_str})",
                "Rejected": m.rejected_commands,
                "Accepted": m.accepted_commands,
                "Longest gap": (
                    "N/A" if m.longest_gap_ms is None else f"{int(m.longest_gap_ms)} ms"
                ),
                "HOLD": f"{int(m.hold_ms)} ms",
                "Final position": f"{int(m.final_position_mm) / 1_000:.2f} m",
                "Link": run.link_verdict.value,
                "Receiver": run.receiver_verdict.value,
            }
        )
    st.dataframe(
        pd.DataFrame(summary_rows),
        width="stretch",
        hide_index=True,
        alt="Comparison table of Clean, Scattered, Clustered, and Delay stall outcomes",
    )

    st.divider(gap="small")
    _render_pause_inspector(clean_run, selected_run, scenario_title)
