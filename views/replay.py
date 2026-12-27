from __future__ import annotations

import time
from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import Literal, cast

import streamlit as st

from robot_link import (
    AttemptDecision,
    Milliseconds,
    ReceiverState,
    RunResult,
    Scenario,
    TransitionReason,
    advance_playback_cursor,
    default_pause_cursor_ms,
    focused_window_ms,
    frame_at,
    next_event_ms,
    prev_event_ms,
    step_cursor_ms,
    teaching_event_timestamps,
)
from views.state import request_widget_sync, set_cursor_ms
from views.svg_visuals import build_replay_svg, build_timeline_svg

SPEED_OPTIONS: tuple[float, ...] = (0.25, 0.5, 1.0)


def _is_dark_theme() -> bool:
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def _on_cursor_slider_change() -> None:
    # The slider is hidden during playback, but the browser can still send its last value
    # along with the Pause click. That value is stale, so ignore it instead of rewinding.
    if bool(st.session_state["playing"]):
        return
    slider_val = int(st.session_state["replay_cursor_slider"])
    if slider_val != int(st.session_state["cursor_ms"]):
        set_cursor_ms(slider_val, pause=True, sync_now=True)


def _on_speed_change() -> None:
    chosen = st.session_state.get("replay_speed_control")
    if chosen is not None:
        st.session_state["playback_speed"] = float(chosen)
        st.session_state["play_anchor_ms"] = int(st.session_state["cursor_ms"])
        if bool(st.session_state["playing"]):
            st.session_state["play_start_ns"] = time.monotonic_ns()


def _on_step_mode_change() -> None:
    st.session_state["step_mode"] = bool(st.session_state["replay_step_mode_toggle"])


def _key_moments_for_run(run: RunResult, hold_idx: int) -> list[tuple[str, int]]:
    """Build concise, deterministic key-moment jump targets for the selected run."""
    hold_ivs = [iv for iv in run.intervals if iv.state is ReceiverState.HOLD]
    accepted = [att for att in run.attempts if att.decision is AttemptDecision.ACCEPTED]
    moments: list[tuple[str, int]] = []

    if hold_ivs:
        idx = min(max(0, hold_idx), len(hold_ivs) - 1)
        iv = hold_ivs[idx]
        before = [att for att in accepted if att.arrival_ms < iv.start_ms]
        if before:
            last_ok = before[-1]
            moments.append(
                (
                    f"Last update #{last_ok.seq} ({int(last_ok.arrival_ms) / 1_000:.2f} s)",
                    int(last_ok.arrival_ms),
                )
            )
        moments.append((f"Timeout ({int(iv.start_ms) / 1_000:.2f} s)", int(iv.start_ms)))
        if int(iv.duration_ms) >= 200:
            mid_t = int(iv.start_ms) + int(iv.duration_ms) // 2
            moments.append((f"Mid-pause ({mid_t / 1_000:.2f} s)", mid_t))
        if not iv.open_at_end:
            rec_tr = next(
                (
                    tr
                    for tr in run.transitions
                    if tr.reason is TransitionReason.RECOVERED and tr.at_ms == iv.end_ms
                ),
                None,
            )
            rec_tag = f"#{rec_tr.trigger_seq} " if rec_tr and rec_tr.trigger_seq is not None else ""
            moments.append((f"Recovery {rec_tag}({int(iv.end_ms) / 1_000:.2f} s)", int(iv.end_ms)))
    elif len(accepted) >= 2:
        # Highlight the longest gap (for example k = 2 exact tie at 4,610 ms or Scattered 100 ms).
        best_idx = max(
            range(len(accepted) - 1),
            key=lambda i: int(accepted[i + 1].arrival_ms) - int(accepted[i].arrival_ms),
        )
        a_prev = accepted[best_idx]
        a_next = accepted[best_idx + 1]
        gap = int(a_next.arrival_ms) - int(a_prev.arrival_ms)
        moments.append(
            (
                f"Before gap #{a_prev.seq} ({int(a_prev.arrival_ms) / 1_000:.2f} s)",
                int(a_prev.arrival_ms),
            )
        )
        end_lbl = "On time" if gap == int(run.settings.timeout_ms) else "Gap ends"
        moments.append(
            (
                f"{end_lbl} #{a_next.seq} ({int(a_next.arrival_ms) / 1_000:.2f} s)",
                int(a_next.arrival_ms),
            )
        )
    elif accepted:
        moments.append(
            (
                f"First update #{accepted[0].seq} ({int(accepted[0].arrival_ms) / 1_000:.2f} s)",
                int(accepted[0].arrival_ms),
            )
        )

    return moments


def _event_badge(kind: str) -> str:
    if kind in ("accepted", "first_accepted", "recovered"):
        return ":green-badge[Accepted]"
    if kind == "rejected":
        return ":violet-badge[Rejected]"
    if kind == "drop":
        return ":red-badge[Lost]"
    if kind == "timeout":
        return ":orange-badge[Timeout -> HOLD]"
    if kind == "stalled_send":
        return ":orange-badge[Delayed]"
    return ":gray-badge[Sent]"


def _render_replay_body(
    clean_run: RunResult,
    selected_run: RunResult,
    scenario_title: str,
    *,
    is_playing_fragment: bool,
    timeline_slot: AbstractContextManager[object] | None = None,
    suite_runs_tuple: Sequence[RunResult] = (),
    selected_scenario: Scenario | None = None,
    window_start_ms: Milliseconds | None = None,
    window_end_ms: Milliseconds | None = None,
    clustered_k: int = 10,
    variable_loss_mode: bool = False,
    burst_drop_count: int | None = None,
    changed_seqs: tuple[int, ...] = (),
) -> None:
    duration_ms = selected_run.settings.duration_ms
    speed = float(st.session_state["playback_speed"])
    step_mode = bool(st.session_state["step_mode"])
    tour_active = bool(st.session_state["tour_active"])

    # If the user dragged the playhead slider while playing, callback paused playback:
    # perform a full rerun so the 0.1 s timer fragment cleanly swaps to the paused fragment.
    if is_playing_fragment and not bool(st.session_state["playing"]):
        request_widget_sync()
        st.rerun(scope="app")

    if is_playing_fragment and bool(st.session_state["playing"]):
        start_ns = cast(int | None, st.session_state["play_start_ns"])
        if start_ns is None:
            st.session_state["play_start_ns"] = time.monotonic_ns()
            st.session_state["play_anchor_ms"] = int(st.session_state["cursor_ms"])
        else:
            elapsed_ns = time.monotonic_ns() - start_ns
            anchor = Milliseconds(int(st.session_state["play_anchor_ms"]))
            stop_targets = (
                teaching_event_timestamps(selected_run) if (step_mode or tour_active) else ()
            )
            new_cursor, should_stop, hit_stop = advance_playback_cursor(
                anchor_ms=anchor,
                elapsed_ns=elapsed_ns,
                speed=speed,
                duration_ms=duration_ms,
                stop_targets=stop_targets,
            )
            st.session_state["cursor_ms"] = int(new_cursor)
            if should_stop:
                st.session_state["playing"] = False
                st.session_state["play_start_ns"] = None
                st.session_state["play_anchor_ms"] = int(new_cursor)
                st.session_state["paused_at_stop_ms"] = None if hit_stop is None else int(hit_stop)
                request_widget_sync()
                st.rerun(scope="app")

    cursor_ms = Milliseconds(int(st.session_state["cursor_ms"]))
    clean_frame = frame_at(clean_run, cursor_ms)
    selected_frame = frame_at(selected_run, cursor_ms)
    dark_mode = _is_dark_theme()

    svg_markup = build_replay_svg(
        clean_frame,
        selected_frame,
        selected_run,
        scenario_title=scenario_title,
        dark=dark_mode,
        animate=is_playing_fragment,
    )
    lag_m = max(0, int(clean_frame.position_mm) - int(selected_frame.position_mm)) / 1_000
    svg_alt = (
        f"Motion replay for {scenario_title} at {int(cursor_ms) / 1_000:.3f} seconds: "
        f"receiver {selected_frame.state.value}, clean position "
        f"{int(clean_frame.position_mm) / 1_000:.2f} m, tested position "
        f"{int(selected_frame.position_mm) / 1_000:.2f} m, lag {lag_m:.2f} m."
    )
    st.image(svg_markup, width="stretch", alt=svg_alt)
    # Keep the essentials legible even when the schematic is scaled to a phone.
    action = {
        ReceiverState.MOVING: "Moving",
        ReceiverState.WAITING: "Waiting",
        ReceiverState.HOLD: "Stopped",
    }[selected_frame.state]
    distance = f"{lag_m:.2f} m behind" if lag_m else "Level with the reference"
    st.markdown(
        f"**{cursor_ms / 1000:.3f} s** · {action} at "
        f"**{selected_frame.position_mm / 1000:.2f} m** · {distance}"
    )

    # Render the synchronized shared 4-row timeline playhead inside its dedicated outside slot
    # so both live 10 Hz playback and slider scrubbing move the shared playhead in lockstep.
    if (
        timeline_slot is not None
        and suite_runs_tuple
        and selected_scenario is not None
        and window_start_ms is not None
        and window_end_ms is not None
    ):
        timeline_svg = build_timeline_svg(
            suite_runs_tuple,
            cursor_ms=cursor_ms,
            selected_scenario=selected_scenario,
            window_start_ms=window_start_ms,
            window_end_ms=window_end_ms,
            clustered_k=clustered_k,
            variable_loss_mode=variable_loss_mode,
            burst_drop_count=burst_drop_count,
            changed_seqs=changed_seqs,
            dark=dark_mode,
        )
        with timeline_slot:
            st.image(
                timeline_svg,
                width="stretch",
                alt=(
                    f"Full-run comparison timeline with playhead at "
                    f"{int(cursor_ms) / 1_000:.3f} seconds."
                ),
            )

    paused_stop = cast(int | None, st.session_state.get("paused_at_stop_ms"))
    if paused_stop is not None:
        st.info(
            f"Paused at {paused_stop / 1000:.3f} s. {selected_frame.latest_event_summary}. "
            "Use Next event or Resume to continue.",
            icon=":material/pause_circle:",
        )

    # Helper to jump cursor cleanly without flashing the whole page when already paused.
    def _seek_and_refresh(target_ms: int) -> None:
        was_playing = bool(st.session_state["playing"])
        set_cursor_ms(target_ms, pause=True, sync_now=not was_playing)
        if was_playing:
            st.rerun(scope="app")
        else:
            st.rerun(scope="fragment")

    # Key-moment jump chips so first-time readers can step straight through the story.
    key_moments = _key_moments_for_run(selected_run, int(st.session_state["selected_hold_idx"]))
    if key_moments:
        with st.container(horizontal=True, vertical_alignment="center"):
            st.caption("Key moments:")
            for idx, (m_label, m_ms) in enumerate(key_moments):
                is_here = int(cursor_ms) == m_ms
                if st.button(
                    m_label,
                    key=f"replay_key_moment_{idx}",
                    size="small",
                    type="secondary",
                    icon=":material/my_location:" if is_here else None,
                ):
                    _seek_and_refresh(m_ms)

    # Primary transport controls.
    playing = bool(st.session_state["playing"])
    hold_ivs = [iv for iv in selected_run.intervals if iv.state is ReceiverState.HOLD]
    hold_idx = min(int(st.session_state["selected_hold_idx"]), len(hold_ivs) - 1)
    replay_stop = bool(hold_ivs) and cursor_ms == hold_ivs[hold_idx].start_ms
    if playing:
        play_label = "Pause"
    elif paused_stop is not None:
        play_label = "Resume"
    elif cursor_ms >= duration_ms:
        play_label = "Replay"
    elif replay_stop:
        play_label = "Replay the stop"
    else:
        play_label = "Play"
    play_icon = ":material/pause:" if playing else ":material/play_arrow:"

    with st.container(horizontal=True, vertical_alignment="bottom"):
        if st.button(
            play_label,
            key="replay_play_pause",
            type="primary",
            icon=play_icon,
        ):
            if playing:
                st.session_state["playing"] = False
                st.session_state["play_start_ns"] = None
                st.session_state["play_anchor_ms"] = int(st.session_state["cursor_ms"])
                request_widget_sync()
                st.rerun(scope="app")
            else:
                current_t = int(st.session_state["cursor_ms"])
                if current_t >= duration_ms or (paused_stop is None and replay_stop):
                    start_from = (
                        0
                        if current_t >= duration_ms
                        else int(focused_window_ms(selected_run, hold_index=hold_idx)[0])
                    )
                    st.session_state["cursor_ms"] = start_from
                    st.session_state["play_anchor_ms"] = start_from
                else:
                    st.session_state["play_anchor_ms"] = current_t
                st.session_state["paused_at_stop_ms"] = None
                st.session_state["playing"] = True
                st.session_state["play_start_ns"] = time.monotonic_ns()
                request_widget_sync()
                st.rerun(scope="app")

        if st.button("\u221250 ms", key="replay_step_back", icon=":material/replay_5:"):
            target = int(step_cursor_ms(cursor_ms, -50, duration_ms))
            _seek_and_refresh(target)

        if st.button("+50 ms", key="replay_step_fwd", icon=":material/forward_5:"):
            target = int(step_cursor_ms(cursor_ms, 50, duration_ms))
            _seek_and_refresh(target)

        if st.button("Prev event", key="replay_prev_event", icon=":material/skip_previous:"):
            target = int(prev_event_ms(selected_run, cursor_ms))
            _seek_and_refresh(target)

        if st.button(
            "Next event",
            key="replay_next_event",
            icon=":material/skip_next:",
            shortcut="Shift+N",
            help="Advance to the exact next send, arrival, or timeout (Shift+N).",
        ):
            target = int(next_event_ms(selected_run, cursor_ms))
            _seek_and_refresh(target)

    # Secondary row: speed, step mode, and Jump to pause / Inspect longest gap.
    with st.container(horizontal=True, vertical_alignment="center"):
        st.segmented_control(
            "Playback speed",
            options=list(SPEED_OPTIONS),
            required=True,
            format_func=lambda v: f"{v:g}\u00d7",
            key="replay_speed_control",
            on_change=_on_speed_change,
        )

        st.toggle(
            "Step mode (stop at key events)",
            key="replay_step_mode_toggle",
            on_change=_on_step_mode_change,
        )

        has_hold = selected_run.metrics.hold_ms > Milliseconds(0)
        if has_hold:
            if st.button("Jump to pause", key="replay_jump_pause", icon=":material/flag:"):
                _seek_and_refresh(int(hold_ivs[hold_idx].start_ms))
        elif st.button(
            "Inspect longest gap",
            key="replay_inspect_gap",
            icon=":material/search:",
            disabled=selected_run.metrics.longest_gap_ms is None,
        ):
            _seek_and_refresh(int(default_pause_cursor_ms(selected_run)))

    # Playhead seek bar: show race-free progress bar while playing at 10 Hz, interactive slider
    # when paused (avoids client-echoed slider state rewinding and self-pausing 10 Hz ticks).
    if playing:
        progress_frac = min(1.0, max(0.0, int(cursor_ms) / max(1, int(duration_ms))))
        st.progress(
            progress_frac,
            text=(
                f"Playhead: {int(cursor_ms) / 1_000:.3f} s / {int(duration_ms) / 1_000:.2f} s "
                f"({speed:g}\u00d7) · Pause to change the time"
            ),
        )
    else:
        if int(st.session_state.get("replay_cursor_slider", -1)) != int(cursor_ms):
            st.session_state["replay_cursor_slider"] = int(cursor_ms)
        st.slider(
            "Playhead time (ms)",
            min_value=0,
            max_value=int(duration_ms),
            step=1,
            key="replay_cursor_slider",
            on_change=_on_cursor_slider_change,
        )

    # Ordered list of events sharing the exact current timestamp (bounded scroll for batches).
    if not playing and selected_frame.events_at_cursor:
        event_count = len(selected_frame.events_at_cursor)
        label = (
            f"Ordered events at {int(cursor_ms):,} ms ({event_count} event"
            f"{'' if event_count == 1 else 's'} processed in sequence order)"
        )
        box_height: int | Literal["content"] = 132 if event_count > 3 else "content"
        with st.container(border=True, height=box_height):
            st.caption(label)
            lines = [
                f"{_event_badge(ev.kind)} `{ev.detail}`" for ev in selected_frame.events_at_cursor
            ]
            st.markdown("  \n".join(lines))


@st.fragment(run_every=0.1)
def _playing_replay_fragment(
    clean_run: RunResult,
    selected_run: RunResult,
    scenario_title: str,
    timeline_slot: AbstractContextManager[object] | None,
    suite_runs_tuple: Sequence[RunResult],
    selected_scenario: Scenario | None,
    window_start_ms: Milliseconds | None,
    window_end_ms: Milliseconds | None,
    clustered_k: int,
    variable_loss_mode: bool,
    burst_drop_count: int | None,
    changed_seqs: tuple[int, ...],
) -> None:
    _render_replay_body(
        clean_run,
        selected_run,
        scenario_title,
        is_playing_fragment=True,
        timeline_slot=timeline_slot,
        suite_runs_tuple=suite_runs_tuple,
        selected_scenario=selected_scenario,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        clustered_k=clustered_k,
        variable_loss_mode=variable_loss_mode,
        burst_drop_count=burst_drop_count,
        changed_seqs=changed_seqs,
    )


@st.fragment
def _paused_replay_fragment(
    clean_run: RunResult,
    selected_run: RunResult,
    scenario_title: str,
    timeline_slot: AbstractContextManager[object] | None,
    suite_runs_tuple: Sequence[RunResult],
    selected_scenario: Scenario | None,
    window_start_ms: Milliseconds | None,
    window_end_ms: Milliseconds | None,
    clustered_k: int,
    variable_loss_mode: bool,
    burst_drop_count: int | None,
    changed_seqs: tuple[int, ...],
) -> None:
    _render_replay_body(
        clean_run,
        selected_run,
        scenario_title,
        is_playing_fragment=False,
        timeline_slot=timeline_slot,
        suite_runs_tuple=suite_runs_tuple,
        selected_scenario=selected_scenario,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        clustered_k=clustered_k,
        variable_loss_mode=variable_loss_mode,
        burst_drop_count=burst_drop_count,
        changed_seqs=changed_seqs,
    )


def render_replay_panel(
    clean_run: RunResult,
    selected_run: RunResult,
    scenario_title: str,
    *,
    timeline_slot: AbstractContextManager[object] | None = None,
    suite_runs_tuple: Sequence[RunResult] = (),
    selected_scenario: Scenario | None = None,
    window_start_ms: Milliseconds | None = None,
    window_end_ms: Milliseconds | None = None,
    clustered_k: int = 10,
    variable_loss_mode: bool = False,
    burst_drop_count: int | None = None,
    changed_seqs: tuple[int, ...] = (),
) -> None:
    """Render the isolated replay fragment, switching timer mode cleanly on play/pause."""
    if bool(st.session_state["playing"]):
        _playing_replay_fragment(
            clean_run,
            selected_run,
            scenario_title,
            timeline_slot,
            suite_runs_tuple,
            selected_scenario,
            window_start_ms,
            window_end_ms,
            clustered_k,
            variable_loss_mode,
            burst_drop_count,
            changed_seqs,
        )
    else:
        _paused_replay_fragment(
            clean_run,
            selected_run,
            scenario_title,
            timeline_slot,
            suite_runs_tuple,
            selected_scenario,
            window_start_ms,
            window_end_ms,
            clustered_k,
            variable_loss_mode,
            burst_drop_count,
            changed_seqs,
        )
