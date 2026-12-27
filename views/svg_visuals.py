from __future__ import annotations

from collections.abc import Sequence
from html import escape

from robot_link import (
    AttemptDecision,
    FaultKind,
    Milliseconds,
    ReceiverState,
    ReplayFrame,
    RunResult,
    Scenario,
    TransitionReason,
    clustered_label,
)


def _palette(dark: bool) -> dict[str, str]:
    if dark:
        return {
            "bg": "#111820",
            "panel": "#192330",
            "panel_alt": "#15202D",
            "border": "#2E3C4E",
            "grid": "#223041",
            "text": "#E6EDF3",
            "muted": "#B1BDCC",
            "playhead": "#86B5FF",
            "playhead_bg": "#1B2E4B",
            "moving": "#75DBBA",
            "moving_bg": "#103128",
            "lost": "#FF8A98",
            "lost_bg": "#3A1820",
            "rejected": "#C7A5FF",
            "rejected_bg": "#2B1E44",
            "hold": "#FFB452",
            "hold_bg": "#3A2711",
            "clean": "#B1BDCC",
            "robot": "#F5C542",
            "robot_dark": "#D49B1A",
            "robot_stroke": "#2B3B4E",
            "wheel": "#CBD5E1",
        }
    return {
        "bg": "#FFFFFF",
        "panel": "#F4F7FB",
        "panel_alt": "#EDF3FA",
        "border": "#D4DEE8",
        "grid": "#E6EDF5",
        "text": "#17212B",
        "muted": "#526175",
        "playhead": "#1F5FBF",
        "playhead_bg": "#EBF3FF",
        "moving": "#11634B",
        "moving_bg": "#E7F6F0",
        "lost": "#A3263A",
        "lost_bg": "#FCECEF",
        "rejected": "#6940A5",
        "rejected_bg": "#F3EEFA",
        "hold": "#924900",
        "hold_bg": "#FDF3E3",
        "clean": "#526175",
        "robot": "#F2B705",
        "robot_dark": "#C68F00",
        "robot_stroke": "#17212B",
        "wheel": "#334155",
    }


def _state_badge_text(state: ReceiverState) -> str:
    if state is ReceiverState.HOLD:
        return "ON HOLD"
    if state is ReceiverState.MOVING:
        return "MOVING"
    return "WAITING"


def _narrative_for_frame(
    clean_frame: ReplayFrame,
    selected_frame: ReplayFrame,
    selected_result: RunResult,
) -> str:
    """Return a plain-language one-line explanation derived strictly from <= cursor_ms events."""
    cursor_ms = int(selected_frame.cursor_ms)
    timeout_ms = int(selected_result.settings.timeout_ms)
    rem_ms = int(selected_frame.remaining_timer_ms)
    lag_m = max(0, clean_frame.position_mm - selected_frame.position_mm) / 1_000
    pos_m = selected_frame.position_mm / 1_000
    last = selected_frame.last_accepted_seq
    arrivals = [a for a in selected_frame.visible_attempts if a.arrival_ms == cursor_ms]
    rejected = [a for a in arrivals if a.decision is AttemptDecision.REJECTED]

    for tr in reversed(selected_frame.visible_transitions):
        if tr.at_ms != cursor_ms:
            break
        if tr.reason is TransitionReason.TIMEOUT:
            return f"No update for {timeout_ms} ms after #{last}. The robot stops at {pos_m:.2f} m."
        if tr.reason is TransitionReason.RECOVERED:
            if rejected:
                return (
                    f"The receiver rejects {len(rejected)} old commands. "
                    f"Command #{tr.trigger_seq} gets the robot moving again."
                )
            return f"#{tr.trigger_seq} gets the robot moving again. It stays {lag_m:.2f} m behind."
        if tr.reason is TransitionReason.FIRST_ACCEPTED:
            return f"#{tr.trigger_seq} reaches the receiver. The robot starts moving."

    if any(a.decision is AttemptDecision.ACCEPTED for a in arrivals):
        previous = next(
            (
                a
                for a in reversed(selected_frame.visible_attempts)
                if a.arrival_ms < cursor_ms and a.decision is AttemptDecision.ACCEPTED
            ),
            None,
        )
        if previous and cursor_ms - previous.arrival_ms == timeout_ms:
            return f"#{last} arrives exactly on the deadline. The robot keeps moving."
        return f"The receiver accepts #{last}. It has {timeout_ms} ms to get the next update."
    if rejected:
        return f"#{rejected[-1].seq} is rejected. The deadline stays the same."

    queued = len(selected_frame.in_flight_stalled_seqs)
    if selected_frame.state is ReceiverState.HOLD:
        if queued:
            return f"The robot is stopped at {pos_m:.2f} m. Commands still in transit: {queued}."
        return f"The robot stays at {pos_m:.2f} m while the reference pulls {lag_m:.2f} m ahead."
    if selected_frame.state is ReceiverState.WAITING:
        return "The robot waits for its first command."
    if queued:
        return f"Commands are delayed. The robot can follow #{last} for {rem_ms} ms more."
    drops = selected_frame.dropped_so_far_seqs
    if drops and last is not None and drops[-1] > last:
        return f"#{drops[-1]} is lost. The robot can follow #{last} for another {rem_ms} ms."
    if lag_m > 0:
        return f"Both robots are moving at the same speed. The gap stays at {lag_m:.2f} m."
    return f"Both robots are level. The receiver has {rem_ms} ms left to get a fresh command."


def _rover(
    x: float,
    y: int,
    position_mm: int,
    pal: dict[str, str],
    *,
    reference: bool,
    light: str,
    braking: bool = False,
) -> str:
    """Draw both lanes at the same scale. Seek and pause never advance the wheels."""
    name = "reference" if reference else "tested"
    outline = pal["clean"] if reference else pal["robot_stroke"]
    body = pal["panel_alt"] if reference else pal["robot"]
    trim = pal["border"] if reference else pal["robot_dark"]
    angle = position_mm % 360
    wheels = "".join(
        f'<g transform="translate({axle} -7) rotate({angle})">'
        f'<circle r="7" fill="#24354B" stroke="{outline}" stroke-width="1.4"/>'
        '<circle r="4" fill="#AEBED1"/><circle r="1.8" fill="#233244"/>'
        '<path d="M0 -3V-6" stroke="white" stroke-width="1.8"/></g>'
        for axle in (-17, 17)
    )
    brake_lamp = (
        '<rect x="-35" y="-21" width="6" height="10" rx="2" fill="#E53935" opacity="0.30"/>'
        '<rect x="-31" y="-19" width="4" height="6" rx="1" fill="#E53935" class="brake-light"/>'
        if (braking and not reference)
        else ""
    )
    return (
        f'<g id="{name}-robot" transform="translate({x:.1f} {y})">'
        f'<path d="M-19 -22v-6h10v6" fill="{light}" stroke="{outline}" stroke-width="1.5"/>'
        f'<rect x="4" y="-30" width="15" height="9" rx="3" fill="#26354B" stroke="{outline}"/>'
        '<path d="M7 -27H17" stroke="#90E9FF" stroke-width="2"/>'
        f'<path d="M-29 -8v-11q0 -4 5 -4h42l10 7v8z" fill="{body}" stroke="{outline}" '
        'stroke-width="2"/>'
        f'<path d="M-27 -12h53v4h-53z" fill="{trim}"/>'
        '<path d="M-20 -19v5m5 -5v5m5 -5v5M3 -20l4 3-4 3m6 -6 4 3-4 3" fill="none" '
        f'stroke="{outline}" stroke-width="1.6"/>'
        f'<rect x="-31" y="-11" width="62" height="5" rx="2" fill="{outline}"/>'
        '<rect x="22" y="-16" width="5" height="4" rx="1" fill="white"/>'
        f"{brake_lamp}"
        f"{wheels}</g>"
    )


def build_replay_svg(
    clean_frame: ReplayFrame,
    selected_frame: ReplayFrame,
    selected_result: RunResult,
    *,
    scenario_title: str,
    dark: bool = False,
    animate: bool = True,
) -> str:
    """Build an accessible, animated Python-generated SVG for the live replay panel.

    Renders ONLY commands, arrivals, and transitions with timestamps <= cursor_ms
    so no future command ever leaks into the live drawing (U02).
    """
    pal = _palette(dark)
    cursor_ms = int(selected_frame.cursor_ms)
    duration_ms = int(selected_result.settings.duration_ms)
    timeout_ms = int(selected_result.settings.timeout_ms)
    interval_ms = int(selected_result.settings.interval_ms)
    max_age_ms = int(selected_result.settings.max_age_ms)
    rem_ms = int(selected_frame.remaining_timer_ms)

    clean_pos_mm = int(clean_frame.position_mm)
    tested_pos_mm = int(selected_frame.position_mm)
    lag_mm = max(0, clean_pos_mm - tested_pos_mm)
    max_pos_mm = max(1, duration_ms)

    is_hold = selected_frame.state is ReceiverState.HOLD
    is_moving = selected_frame.state is ReceiverState.MOVING
    is_low_timer = is_moving and rem_ms <= interval_ms

    state_color = pal["hold"] if is_hold else (pal["moving"] if is_moving else pal["muted"])
    badge_bg = pal["hold_bg"] if is_hold else (pal["moving_bg"] if is_moving else pal["panel"])
    timer_color = pal["hold"] if (is_hold or is_low_timer) else pal["moving"]

    font_sans = "'DM Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    font_mono = "'IBM Plex Mono', ui-monospace, 'SFMono-Regular', Consolas, monospace"

    # Build lookup of visible attempts (all <= cursor_ms).
    attempts_by_seq: dict[int, list[tuple[AttemptDecision, int]]] = {}
    for att in selected_frame.visible_attempts:
        attempts_by_seq.setdefault(att.seq, []).append((att.decision, int(att.age_ms)))

    # Check if there is a multi-arrival release batch right at cursor_ms (e.g. Delay stall 5,010ms).
    at_cursor_attempts = [
        att for att in selected_frame.visible_attempts if int(att.arrival_ms) == cursor_ms
    ]
    is_release_burst = len(at_cursor_attempts) >= 3

    # --- Link Stage (y: 56..164) ---
    link_elements: list[str] = []
    # Base link wire with animated directional signal dashes when moving or packets active.
    wire_class = "link-flow" if (animate and is_moving) else ""
    link_elements.append(
        f'  <line x1="154" y1="100" x2="606" y2="100" stroke="{pal["border"]}" stroke-width="2.5"/>'
    )
    if is_moving:
        link_elements.append(
            f'  <line x1="154" y1="100" x2="606" y2="100" stroke="{pal["playhead"]}" '
            f'stroke-width="2" stroke-dasharray="6 10" opacity="0.65" class="{wire_class}"/>'
        )
    # Directional arrowhead into Receiver.
    link_elements.append(f'  <polygon points="606,100 596,95 596,105" fill="{state_color}"/>')

    if is_release_burst:
        # Show the dramatic Delay Stall release batch & Age Check Gate right at the link!
        rejected_batch = [a for a in at_cursor_attempts if a.decision is AttemptDecision.REJECTED]
        accepted_batch = [a for a in at_cursor_attempts if a.decision is AttemptDecision.ACCEPTED]
        rej_range = (
            f"#{rejected_batch[0].seq}\u2013#{rejected_batch[-1].seq}"
            if len(rejected_batch) > 1
            else (f"#{rejected_batch[0].seq}" if rejected_batch else "None")
        )
        rej_ages = (
            f"{int(rejected_batch[0].age_ms)}\u2192{int(rejected_batch[-1].age_ms)} ms"
            if len(rejected_batch) > 1
            else (f"{int(rejected_batch[0].age_ms)} ms" if rejected_batch else "")
        )
        acc_text = ", ".join(f"#{a.seq} ({int(a.age_ms)} ms)" for a in accepted_batch[:2])
        restart_seq = next(
            (
                tr.trigger_seq
                for tr in selected_frame.visible_transitions
                if tr.at_ms == cursor_ms
                and tr.reason in (TransitionReason.RECOVERED, TransitionReason.FIRST_ACCEPTED)
            ),
            None,
        )

        # Rejected stale gate card (left-center)
        link_elements.append(
            f'  <rect x="174" y="64" width="210" height="72" rx="8" fill="{pal["rejected_bg"]}" '
            f'stroke="{pal["rejected"]}" stroke-width="1.6"/>'
            f'  <text x="279" y="83" text-anchor="middle" font-family="{font_sans}" '
            f'font-size="11" font-weight="700" fill="{pal["rejected"]}">'
            f"\u2715 {len(rejected_batch)} TOO OLD (OVER {max_age_ms} ms)</text>"
            f'  <text x="279" y="102" text-anchor="middle" font-family="{font_mono}" '
            f'font-size="12" font-weight="600" fill="{pal["text"]}">{escape(rej_range)}</text>'
            f'  <text x="279" y="121" text-anchor="middle" font-family="{font_mono}" '
            f'font-size="10.5" fill="{pal["muted"]}">ages {escape(rej_ages)}, ignored</text>'
        )
        # Accepted fresh gate card (right-center), guard zero-accepted batches cleanly.
        if accepted_batch:
            acc_cls = "pulse-ok" if animate else ""
            acc_bg = pal["moving_bg"]
            acc_fg = pal["moving"]
            acc_hdr = f"\u2713 {len(accepted_batch)} FRESH ENOUGH (\u2264{max_age_ms} ms)"
            acc_sub = (
                f"#{restart_seq} restarts the robot"
                if restart_seq is not None
                else f"Timer back to {timeout_ms} ms"
            )
            acc_body = acc_text
        else:
            acc_cls = "pulse-warn" if animate else ""
            acc_bg = pal["hold_bg"]
            acc_fg = pal["hold"]
            acc_hdr = f"0 FRESH ENOUGH (\u2264{max_age_ms} ms)"
            acc_sub = "Nothing usable, stays ON HOLD"
            acc_body = "None"

        link_elements.append(
            f'  <rect x="396" y="64" width="194" height="72" rx="8" fill="{acc_bg}" '
            f'stroke="{acc_fg}" stroke-width="1.8" class="{acc_cls}"/>'
            f'  <text x="493" y="83" text-anchor="middle" font-family="{font_sans}" '
            f'font-size="11" font-weight="700" fill="{acc_fg}">{escape(acc_hdr)}</text>'
            f'  <text x="493" y="103" text-anchor="middle" font-family="{font_mono}" '
            f'font-size="11.5" font-weight="600" fill="{pal["text"]}">{escape(acc_body)}</text>'
            f'  <text x="493" y="121" text-anchor="middle" font-family="{font_sans}" '
            f'font-size="10.5" font-weight="600" fill="{acc_fg}">{escape(acc_sub)}</text>'
        )
    elif selected_frame.in_flight_stalled_seqs:
        # Show the stacked Network Delay Queue visually!
        stalled = selected_frame.in_flight_stalled_seqs
        n_stalled = len(stalled)
        first_s = stalled[0]
        last_s = stalled[-1]
        range_lbl = f"#{first_s}" if first_s == last_s else f"#{first_s}\u2013#{last_s}"
        queue_cls = "pulse-warn" if animate else ""

        # Show last accepted chip on the right if available
        if selected_frame.last_accepted_seq is not None:
            link_elements.append(
                f'  <rect x="172" y="84" width="84" height="32" rx="6" fill="{pal["moving_bg"]}" '
                f'stroke="{pal["moving"]}" stroke-width="1.4"/>'
                f'  <text x="214" y="98" text-anchor="middle" font-family="{font_mono}" '
                f'font-size="11" font-weight="600" fill="{pal["moving"]}">'
                f"\u2713 #{selected_frame.last_accepted_seq}</text>"
                f'  <text x="214" y="111" text-anchor="middle" font-family="{font_sans}" '
                f'font-size="9.5" fill="{pal["muted"]}">last OK</text>'
            )

        # Draw stacked card effect for queued packets
        stack_depth = min(4, n_stalled)
        for layer in range(stack_depth - 1, 0, -1):
            offset = layer * 3.5
            link_elements.append(
                f'  <rect x="{292 + offset:.1f}" y="{66 - offset:.1f}" width="240" height="66" '
                f'rx="8" fill="{pal["panel"]}" stroke="{pal["hold"]}" stroke-width="1.2" '
                f'opacity="0.55"/>'
            )
        link_elements.append(
            f'  <rect x="292" y="66" width="240" height="66" rx="8" fill="{pal["hold_bg"]}" '
            f'stroke="{pal["hold"]}" stroke-width="1.8" class="{queue_cls}"/>'
            f'  <text x="412" y="85" text-anchor="middle" font-family="{font_sans}" '
            f'font-size="11" font-weight="700" fill="{pal["hold"]}">'
            f"NETWORK DELAY QUEUE \u00b7 0 DROPS</text>"
            f'  <text x="412" y="104" text-anchor="middle" font-family="{font_mono}" '
            f'font-size="12.5" font-weight="700" fill="{pal["text"]}">'
            f"{escape(range_lbl)} ({n_stalled} stacked)</text>"
            f'  <text x="412" y="121" text-anchor="middle" font-family="{font_sans}" '
            f'font-size="10" fill="{pal["muted"]}">'
            f"Waiting in the network</text>"
        )
    else:
        # Standard recent sends stream (up to 5 latest sends with sent_ms <= cursor_ms).
        recent_sends = selected_frame.visible_sends[-5:]
        if recent_sends:
            slot_x0 = 168.0
            slot_x1 = 592.0
            step = (slot_x1 - slot_x0) / max(1, len(recent_sends))
            for idx, planned in enumerate(recent_sends):
                cx = slot_x0 + step * (idx + 0.5)
                seq = planned.command.seq
                att_list = attempts_by_seq.get(seq, [])
                decs = [d for d, _ in att_list]
                if planned.fault is FaultKind.DROP and not decs:
                    bg_c = pal["lost_bg"]
                    fg_c = pal["lost"]
                    top_lbl = f"\u00d7 #{seq}"
                    sub_lbl = "LOST"
                elif AttemptDecision.ACCEPTED in decs:
                    age_v = next(age for d, age in att_list if d == AttemptDecision.ACCEPTED)
                    bg_c = pal["moving_bg"]
                    fg_c = pal["moving"]
                    top_lbl = f"\u2713 #{seq}"
                    sub_lbl = f"{age_v} ms old"
                elif AttemptDecision.REJECTED in decs:
                    bg_c = pal["rejected_bg"]
                    fg_c = pal["rejected"]
                    top_lbl = f"\u2715 #{seq}"
                    sub_lbl = "ignored"
                else:
                    bg_c = pal["playhead_bg"]
                    fg_c = pal["playhead"]
                    top_lbl = f"\u2192 #{seq}"
                    sub_lbl = "in flight"

                is_latest_chip = idx == len(recent_sends) - 1
                chip_w = 72.0
                stroke_w = "2" if is_latest_chip else "1.4"
                link_elements.append(
                    f'  <rect x="{cx - chip_w / 2:.1f}" y="78" width="{chip_w:.1f}" height="44" '
                    f'rx="7" fill="{bg_c}" stroke="{fg_c}" stroke-width="{stroke_w}"/>'
                    f'  <text x="{cx:.1f}" y="97" text-anchor="middle" font-family="{font_mono}" '
                    f'font-size="12" font-weight="700" fill="{fg_c}">{escape(top_lbl)}</text>'
                    f'  <text x="{cx:.1f}" y="113" text-anchor="middle" font-family="{font_mono}" '
                    f'font-size="9.5" fill="{pal["muted"]}">{escape(sub_lbl)}</text>'
                )
        else:
            link_elements.append(
                f'  <text x="380" y="95" text-anchor="middle" font-family="{font_sans}" '
                f'font-size="11.5" fill="{pal["muted"]}">'
                f"No commands sent yet at {cursor_ms:,} ms</text>"
            )

    # --- Watchdog Timer Bar with 50 ms Cadence Ticks (y: 148..190) ---
    bar_x = 398.0
    bar_y = 158.0
    bar_w = 340.0
    bar_h = 18.0
    timer_ratio = min(1.0, max(0.0, rem_ms / max(1, timeout_ms)))
    timer_fill_w = bar_w * timer_ratio

    tick_lines: list[str] = []
    if interval_ms > 0:
        t_mark = interval_ms
        while t_mark < timeout_ms:
            tx = bar_x + (t_mark / timeout_ms) * bar_w
            tick_lines.append(
                f'  <line x1="{tx:.1f}" y1="{bar_y:.1f}" x2="{tx:.1f}" '
                f'y2="{bar_y + bar_h:.1f}" stroke="{pal["bg"]}" stroke-width="1.5" '
                f'opacity="0.85"/>'
            )
            t_mark += interval_ms

    last_acc_text = (
        f"Last accepted: #{selected_frame.last_accepted_seq}"
        if selected_frame.last_accepted_seq is not None
        else "Last accepted: none yet"
    )
    since_text = (
        f"{int(selected_frame.time_since_acceptance_ms)} ms elapsed"
        if selected_frame.time_since_acceptance_ms is not None
        else "Waiting for first arrival"
    )
    if is_hold:
        timer_caption = f"Watchdog timer: 0 / {timeout_ms} ms (expired)"
    elif selected_frame.state is ReceiverState.WAITING:
        timer_caption = f"Watchdog timer: waiting for first fresh command ({timeout_ms} ms budget)"
    else:
        timer_caption = f"Watchdog timer: {rem_ms} / {timeout_ms} ms remaining"

    # Keep the camera still around the default loss zone. Elsewhere pan continuously
    # with the tested robot so a moving reference cannot drag a stopped robot backward.
    track_x0, track_x1 = 128.0, 632.0
    track_w = track_x1 - track_x0
    # The 2.4 m view fits the largest pause in the tolerance grid (950 ms).
    # If an unusually long gap needs more room, widen around the tested robot.
    base_span = min(max_pos_mm, 2400)
    pan = min(tested_pos_mm * 0.875, 3600) + max(0, tested_pos_mm - 4900) * 0.98
    pan = min(max_pos_mm - base_span, pan)
    fraction = (tested_pos_mm - pan) / base_span
    cam_span = min(max_pos_mm, max(base_span, lag_mm / max(0.001, 1 - fraction)))
    cam_min_mm = max(0.0, min(max_pos_mm - cam_span, tested_pos_mm - fraction * cam_span))
    cam_max_mm = cam_min_mm + cam_span
    cam_span_f = float(cam_span)

    def track_x_of(pos_mm: int) -> float:
        return track_x0 + ((pos_mm - cam_min_mm) / cam_span_f) * track_w

    clean_x = track_x_of(clean_pos_mm)
    tested_x = track_x_of(tested_pos_mm)

    # Compact 0..10 m minimap showing camera viewport & robot position along the full track.
    mini_x0 = 266.0
    mini_w = 210.0
    mini_cam_x = mini_x0 + (cam_min_mm / max_pos_mm) * mini_w
    mini_cam_w = max(8.0, ((cam_max_mm - cam_min_mm) / max_pos_mm) * mini_w)
    mini_rob_x = mini_x0 + (tested_pos_mm / max_pos_mm) * mini_w
    cam_label = f"Track camera: {cam_min_mm / 1_000:.2f}\u2013{cam_max_mm / 1_000:.2f} m"
    lag_text = f"Distance behind: {lag_mm / 1_000:.2f} m"
    lag_color = pal["hold"] if lag_mm > 0 else pal["muted"]

    minimap_svg = (
        f'  <text x="18" y="206" font-family="{font_sans}" font-size="10.5" font-weight="600" '
        f'fill="{pal["muted"]}">{escape(cam_label)}</text>'
        f'  <text x="{mini_x0 - 6:.1f}" y="206" text-anchor="end" font-family="{font_mono}" '
        f'font-size="9.5" fill="{pal["muted"]}">0m</text>'
        f'  <rect x="{mini_x0:.1f}" y="199" width="{mini_w:.1f}" height="7" rx="3.5" '
        f'fill="{pal["panel_alt"]}" stroke="{pal["border"]}" stroke-width="1"/>'
        f'  <rect x="{mini_cam_x:.1f}" y="199" width="{mini_cam_w:.1f}" height="7" rx="3.5" '
        f'fill="{pal["playhead_bg"]}" stroke="{pal["playhead"]}" stroke-width="1.2"/>'
        f'  <circle cx="{mini_rob_x:.1f}" cy="202.5" r="3" fill="{state_color}"/>'
        f'  <text x="{mini_x0 + mini_w + 6:.1f}" y="206" font-family="{font_mono}" '
        f'font-size="9.5" fill="{pal["muted"]}">{max_pos_mm / 1_000:.0f}m</text>'
        f'  <text x="742" y="206" text-anchor="end" font-family="{font_mono}" '
        f'font-size="12" font-weight="700" fill="{lag_color}">{escape(lag_text)}</text>'
    )

    # Anchor ticks to real distances, independent of the camera position.
    ruler_svg: list[str] = []
    tick_step = 500 if cam_span <= 4000 else 1000
    for t_mm in range(0, max_pos_mm + 1, tick_step):
        if not cam_min_mm <= t_mm <= cam_max_mm:
            continue
        rx = track_x_of(t_mm)
        ruler_svg.append(
            f'<path d="M{rx:.1f} 231V359" stroke="{pal["grid"]}"/>'
            f'<text x="{rx:.1f}" y="226" text-anchor="middle" font-family="{font_mono}" '
            f'font-size="11" fill="{pal["muted"]}">{t_mm / 1_000:.1f} m</text>'
        )

    hold_pins_svg: list[str] = []
    drawn_pin_xs: list[float] = []
    for tr in selected_frame.visible_transitions:
        if tr.reason is TransitionReason.TIMEOUT:
            pos_val = int(tr.position_mm)
            if not (cam_min_mm <= pos_val <= cam_max_mm):
                continue
            hx = track_x_of(pos_val)
            if any(abs(hx - prev_x) < 76.0 for prev_x in drawn_pin_xs):
                continue
            drawn_pin_xs.append(hx)
            lbl_hx = max(track_x0 + 44.0, min(track_x1 - 44.0, hx))
            hold_pins_svg.append(
                f'  <line x1="{hx:.1f}" y1="354" x2="{hx:.1f}" y2="369" '
                f'stroke="{pal["hold"]}" stroke-width="1.5" stroke-dasharray="2,2"/>'
                f'  <polygon points="{hx:.1f},366 {hx - 4:.1f},372 {hx + 4:.1f},372" '
                f'fill="{pal["hold"]}"/>'
                f'  <text x="{lbl_hx:.1f}" y="384" text-anchor="middle" font-family="{font_mono}" '
                f'font-size="9.5" font-weight="600" fill="{pal["hold"]}">'
                f"Stop at {pos_val / 1_000:.2f} m</text>"
            )

    gap = clean_x - tested_x
    lag_bracket_svg = ""
    if gap > 1:
        lag_bracket_svg = (
            f'<rect x="{tested_x:.1f}" y="272" width="{gap:.1f}" height="80" '
            f'fill="{pal["hold"]}" opacity="0.11"/>'
            f'<path d="M{tested_x:.1f} 292v12m0 -6h{gap:.1f}m0 -6v12" '
            f'stroke="{pal["hold"]}" stroke-width="2"/>'
        )
    beacon_cls = "pulse-warn" if animate and is_hold else ""
    antenna_wave = ""
    if animate and cursor_ms > 0:
        antenna_wave = (
            f'  <circle cx="86" cy="59" r="6" fill="none" stroke="{pal["playhead"]}" '
            f'stroke-width="1.3" opacity="0.55" class="ping-ring"/>'
        )

    narrative = _narrative_for_frame(clean_frame, selected_frame, selected_result)

    title_safe = escape(
        f"{scenario_title} at {cursor_ms / 1_000:.3f} s: "
        f"{_state_badge_text(selected_frame.state)}, "
        f"clean {clean_pos_mm / 1_000:.2f} m, tested {tested_pos_mm / 1_000:.2f} m"
    )

    svg_style = """  <style>
    @keyframes linkFlow { from { stroke-dashoffset: 32; } to { stroke-dashoffset: 0; } }
    @keyframes pulseWarn { 0%, 100% { opacity: 1; } 50% { opacity: 0.52; } }
    @keyframes pulseOk { 0%, 100% { opacity: 1; } 50% { opacity: 0.78; } }
    @keyframes pingRing { 0% { r: 4; opacity: 0.75; } 100% { r: 13; opacity: 0; } }
    .link-flow { animation: linkFlow 0.9s linear infinite; }
    .pulse-warn { animation: pulseWarn 1.1s ease-in-out infinite; }
    .pulse-ok { animation: pulseOk 1.4s ease-in-out infinite; }
    .ping-ring { animation: pingRing 1.2s ease-out infinite; }
    @media (prefers-reduced-motion: reduce) {
      .link-flow, .pulse-warn, .pulse-ok, .ping-ring { animation: none !important; }
    }
  </style>"""

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 760 434" '
        f'role="img" aria-label="{title_safe}">',
        f"  <title>{title_safe}</title>",
        svg_style,
        "  <defs>",
        '    <pattern id="replay-hold-hatch" width="6" height="6" '
        'patternUnits="userSpaceOnUse" patternTransform="rotate(45)">',
        f'      <rect width="6" height="6" fill="{pal["hold_bg"]}"/>',
        f'      <line x1="0" y1="0" x2="0" y2="6" stroke="{pal["hold"]}" stroke-width="2"/>',
        "    </pattern>",
        "  </defs>",
        # Card frame
        f'  <rect x="1" y="1" width="758" height="432" rx="10" fill="{pal["bg"]}" '
        f'stroke="{pal["border"]}" stroke-width="1.5"/>',
        # Header band: Clock + Playhead label + State pill
        f'  <rect x="2" y="2" width="756" height="44" rx="9" fill="{pal["panel"]}"/>',
        f'  <line x1="2" y1="46" x2="758" y2="46" stroke="{pal["border"]}" stroke-width="1"/>',
        f'  <text x="18" y="31" font-family="{font_mono}" font-size="20" font-weight="700" '
        f'fill="{pal["text"]}">{cursor_ms / 1_000:.3f} s</text>',
        f'  <rect x="120" y="14" width="78" height="20" rx="4" fill="{pal["playhead_bg"]}" '
        f'stroke="{pal["playhead"]}" stroke-width="1"/>',
        f'  <text x="159" y="27.5" text-anchor="middle" font-family="{font_sans}" '
        f'font-size="10.5" font-weight="700" fill="{pal["playhead"]}">REPLAY</text>',
        f'  <text x="208" y="28.5" font-family="{font_sans}" font-size="13" font-weight="600" '
        f'fill="{pal["muted"]}">{escape(scenario_title)}</text>',
        f'  <rect x="614" y="11" width="128" height="26" rx="6" fill="{badge_bg}" '
        f'stroke="{state_color}" stroke-width="1.6" class="{beacon_cls}"/>',
        f'  <circle cx="631" cy="24" r="4.5" fill="{state_color}"/>',
        f'  <text x="684" y="28.5" text-anchor="middle" font-family="{font_mono}" '
        f'font-size="12" font-weight="700" fill="{state_color}">'
        f"{_state_badge_text(selected_frame.state)}</text>",
        # Controller box
        f'  <rect x="18" y="72" width="136" height="56" rx="8" fill="{pal["panel"]}" '
        f'stroke="{pal["border"]}" stroke-width="1.5"/>',
        f'  <line x1="86" y1="72" x2="86" y2="61" stroke="{pal["muted"]}" stroke-width="2"/>',
        f'  <circle cx="86" cy="59" r="3.5" fill="{pal["playhead"]}"/>',
        antenna_wave,
        f'  <text x="86" y="96" text-anchor="middle" font-family="{font_sans}" '
        f'font-size="12.5" font-weight="700" fill="{pal["text"]}">Controller</text>',
        f'  <text x="86" y="114" text-anchor="middle" font-family="{font_mono}" '
        f'font-size="10.5" fill="{pal["muted"]}">20 Hz ({interval_ms} ms)</text>',
        # Command Link contents (stream / delay queue / release batch)
        *link_elements,
        # Receiver box
        f'  <rect x="606" y="72" width="136" height="56" rx="8" fill="{badge_bg}" '
        f'stroke="{state_color}" stroke-width="1.8"/>',
        f'  <text x="674" y="96" text-anchor="middle" font-family="{font_sans}" '
        f'font-size="12.5" font-weight="700" fill="{pal["text"]}">Receiver</text>',
        f'  <text x="674" y="114" text-anchor="middle" font-family="{font_mono}" '
        f'font-size="10.5" font-weight="600" fill="{state_color}">'
        f"Age \u2264 {max_age_ms} ms</text>",
        # Watchdog Timer Strip (y: 142..192)
        f'  <rect x="18" y="142" width="724" height="46" rx="8" fill="{pal["panel_alt"]}" '
        f'stroke="{pal["border"]}" stroke-width="1"/>',
        f'  <text x="30" y="162" font-family="{font_mono}" font-size="12" font-weight="600" '
        f'fill="{pal["text"]}">{escape(last_acc_text)}</text>',
        f'  <text x="30" y="179" font-family="{font_sans}" font-size="11" '
        f'fill="{pal["muted"]}">{escape(since_text)} \u00b7 each tick = {interval_ms} ms</text>',
        f'  <text x="{bar_x:.1f}" y="153" font-family="{font_sans}" font-size="10.5" '
        f'font-weight="600" fill="{timer_color}">{escape(timer_caption)}</text>',
        f'  <rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" '
        f'rx="5" fill="{"url(#replay-hold-hatch)" if is_hold else pal["bg"]}" '
        f'stroke="{pal["hold"] if is_hold else pal["border"]}" stroke-width="1.2"/>',
        (
            f'  <rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{timer_fill_w:.1f}" '
            f'height="{bar_h:.1f}" rx="5" fill="{timer_color}"/>'
            if timer_fill_w > 0.5
            else ""
        ),
        *tick_lines,
        # Minimap, ruler gridlines, & physical motion tracks
        minimap_svg,
        *ruler_svg,
        lag_bracket_svg,
        f'<text x="18" y="258" font-family="{font_sans}" font-size="14" '
        f'font-weight="600" fill="{pal["clean"]}">Reference</text>',
        f'<text x="18" y="274" font-family="{font_sans}" font-size="11" '
        f'fill="{pal["muted"]}">Clean link</text>',
        f'<path d="M{track_x0} 272H{track_x1}" stroke="{pal["border"]}" stroke-width="2"/>',
        f'<path d="M{track_x0} 272H{clean_x:.1f}" stroke="{pal["clean"]}" '
        'stroke-width="2.5" stroke-dasharray="6 3"/>',
        _rover(clean_x, 272, clean_pos_mm, pal, reference=True, light=pal["clean"]),
        f'<text x="742" y="266" text-anchor="end" font-family="{font_mono}" '
        'font-size="15" font-weight="600" '
        f'fill="{pal["clean"]}">{clean_pos_mm / 1_000:.2f} m</text>',
        f'<text x="18" y="338" font-family="{font_sans}" font-size="14" '
        f'font-weight="700" fill="{pal["text"]}">Test robot</text>',
        f'<text x="18" y="354" font-family="{font_mono}" font-size="11" '
        'font-weight="600" '
        f'fill="{state_color}">{_state_badge_text(selected_frame.state)}</text>',
        f'<path d="M{track_x0} 352H{track_x1}" stroke="{pal["border"]}" stroke-width="3"/>',
        f'<path d="M{track_x0} 352H{tested_x:.1f}" stroke="{state_color}" stroke-width="3"/>',
        *hold_pins_svg,
        _rover(
            tested_x,
            352,
            tested_pos_mm,
            pal,
            reference=False,
            light=state_color,
            braking=is_hold,
        ),
        f'<text x="742" y="346" text-anchor="end" font-family="{font_mono}" '
        'font-size="15" font-weight="700" '
        f'fill="{pal["text"]}">{tested_pos_mm / 1_000:.2f} m</text>',
        # Bottom plain-language narrative band
        f'  <rect x="14" y="394" width="732" height="28" rx="6" fill="{badge_bg}" '
        f'stroke="{pal["border"]}" stroke-width="1"/>',
        f'  <text x="24" y="413" font-family="{font_sans}" font-size="13" font-weight="500" '
        f'fill="{pal["text"]}">{escape(narrative)}</text>',
        "</svg>",
    ]
    return "\n".join(line for line in parts if line)


def build_timeline_svg(
    results: Sequence[RunResult],
    *,
    cursor_ms: Milliseconds,
    selected_scenario: Scenario,
    window_start_ms: Milliseconds,
    window_end_ms: Milliseconds,
    clustered_k: int,
    variable_loss_mode: bool = False,
    burst_drop_count: int | None = None,
    changed_seqs: tuple[int, ...] = (),
    dark: bool = False,
) -> str:
    """Build the 4-row shared timeline SVG showing full-run command outcomes & receiver states."""
    pal = _palette(dark)
    w_start = int(window_start_ms)
    w_end = max(w_start + 1, int(window_end_ms))
    span = float(w_end - w_start)

    font_sans = "'DM Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    font_mono = "'IBM Plex Mono', ui-monospace, 'SFMono-Regular', Consolas, monospace"

    plot_x0 = 205.0
    plot_x1 = 602.0
    plot_w = plot_x1 - plot_x0
    row_h = 48
    top_y = 58
    svg_h = top_y + len(results) * row_h + 34

    def x_of(t_ms: int) -> float:
        return plot_x0 + ((t_ms - w_start) / span) * plot_w

    # Vertical gridlines for readability.
    grid_svg: list[str] = []
    ticks_svg: list[str] = []
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        t_val = round(w_start + frac * span)
        tx = x_of(t_val)
        grid_svg.append(
            f'  <line x1="{tx:.1f}" y1="{top_y - 4}" x2="{tx:.1f}" '
            f'y2="{svg_h - 24}" stroke="{pal["grid"]}" stroke-width="1"/>'
        )
        ticks_svg.append(
            f'  <text x="{tx:.1f}" y="{svg_h - 9}" text-anchor="middle" '
            f'font-family="{font_mono}" font-size="10.5" fill="{pal["muted"]}">'
            f"{t_val / 1_000:.2f} s</text>"
        )

    rows_svg: list[str] = []
    changed_set = set(changed_seqs)

    for idx, run in enumerate(results):
        ry = top_y + idx * row_h
        is_selected = run.settings.scenario is selected_scenario
        if run.settings.scenario is Scenario.BURST:
            if variable_loss_mode:
                drops_n = (
                    burst_drop_count if burst_drop_count is not None else run.metrics.lost_commands
                )
                short_label = f"Variable burst ({drops_n} drops)"
            else:
                short_label, _ = clustered_label(clustered_k)
                if len(short_label) > 22:
                    short_label = f"Clustered (k = {clustered_k})"
        elif run.settings.scenario is Scenario.SCATTERED:
            short_label = "Scattered"
        elif run.settings.scenario is Scenario.DELAY_STALL:
            short_label = "Delay stall"
        else:
            short_label = "Clean"

        row_bg = pal["panel"] if is_selected else pal["bg"]
        border_col = pal["playhead"] if is_selected else pal["border"]
        border_w = "1.8" if is_selected else "1"
        font_w = "700" if is_selected else "600"

        loss_pct = (run.metrics.lost_commands / run.metrics.command_count) * 100.0
        loss_str = f"{loss_pct:.0f}%" if loss_pct == int(loss_pct) else f"{loss_pct:.1f}%"
        hold_ms_i = int(run.metrics.hold_ms)
        verdict_txt = run.link_verdict.value
        if verdict_txt == "Met":
            verdict_col = pal["moving"]
            verdict_bg = pal["moving_bg"]
        elif verdict_txt == "No connection":
            verdict_col = pal["lost"]
            verdict_bg = pal["lost_bg"]
        else:
            verdict_col = pal["hold"]
            verdict_bg = pal["hold_bg"]

        rows_svg.append(
            f'  <rect x="8" y="{ry}" width="744" height="{row_h - 5}" rx="6" '
            f'fill="{row_bg}" stroke="{border_col}" stroke-width="{border_w}"/>'
        )
        if is_selected:
            rows_svg.append(
                f'  <rect x="8" y="{ry}" width="4" height="{row_h - 5}" rx="2" '
                f'fill="{pal["playhead"]}"/>'
            )
        rows_svg.append(
            f'  <text x="20" y="{ry + 19}" font-family="{font_sans}" font-size="12.5" '
            f'font-weight="{font_w}" fill="{pal["text"]}">{escape(short_label)}</text>'
        )
        rows_svg.append(
            f'  <text x="20" y="{ry + 35}" font-family="{font_mono}" font-size="10.5" '
            f'fill="{pal["muted"]}">Loss {loss_str} \u00b7 '
            f"{int(run.metrics.final_position_mm) / 1_000:.2f} m</text>"
        )

        att_by_seq: dict[int, list[AttemptDecision]] = {}
        for att in run.attempts:
            att_by_seq.setdefault(att.seq, []).append(att.decision)

        # A single path per row keeps the moving timeline light even at 800 commands.
        accepted_ticks: list[str] = []
        send_y = ry + 13
        for planned in run.planned_sends:
            st_ms = int(planned.command.sent_ms)
            if st_ms < w_start or st_ms > w_end:
                continue
            sx = x_of(st_ms)
            decs = att_by_seq.get(planned.command.seq, [])
            if planned.fault is FaultKind.DROP and not decs:
                rows_svg.append(
                    f'  <line x1="{sx - 2.3:.1f}" y1="{send_y - 3.2}" '
                    f'x2="{sx + 2.3:.1f}" y2="{send_y + 3.2}" '
                    f'stroke="{pal["lost"]}" stroke-width="1.7"/>'
                    f'<line x1="{sx + 2.3:.1f}" y1="{send_y - 3.2}" '
                    f'x2="{sx - 2.3:.1f}" y2="{send_y + 3.2}" '
                    f'stroke="{pal["lost"]}" stroke-width="1.7"/>'
                )
            elif AttemptDecision.ACCEPTED in decs:
                accepted_ticks.append(f"M{sx:.1f} {send_y - 3}v6")
            elif AttemptDecision.REJECTED in decs:
                rows_svg.append(
                    f'  <line x1="{sx - 2.2:.1f}" y1="{send_y + 3.5}" '
                    f'x2="{sx + 2.2:.1f}" y2="{send_y - 3.5}" '
                    f'stroke="{pal["rejected"]}" stroke-width="1.7"/>'
                )

            if run.settings.scenario is Scenario.BURST and planned.command.seq in changed_set:
                rows_svg.append(
                    f'  <circle cx="{sx:.1f}" cy="{send_y}" r="6" fill="none" '
                    f'stroke="{pal["playhead"]}" stroke-width="1.8"/>'
                )

        if accepted_ticks:
            rows_svg.append(
                f'<path d="{"".join(accepted_ticks)}" stroke="{pal["moving"]}" stroke-width="1.2"/>'
            )
        bar_y = ry + 24
        bar_h = 12
        for iv in run.intervals:
            iv_s = max(w_start, int(iv.start_ms))
            iv_e = min(w_end, int(iv.end_ms))
            if iv_e <= iv_s:
                continue
            bx = x_of(iv_s)
            bw = max(1.8, x_of(iv_e) - bx)
            if iv.state is ReceiverState.MOVING:
                fill = pal["moving"]
            elif iv.state is ReceiverState.HOLD:
                fill = "url(#hold-hatch)"
            else:
                fill = pal["border"]
            iv_stroke = pal["hold"] if iv.state is ReceiverState.HOLD else "none"
            rows_svg.append(
                f'  <rect x="{bx:.1f}" y="{bar_y}" width="{bw:.1f}" height="{bar_h}" '
                f'rx="2" fill="{fill}" stroke="{iv_stroke}" stroke-width="1"/>'
            )

        # Right-side HOLD + Link verdict pill (wide enough for "No connection" without overflow).
        pill_font_size = "9" if len(verdict_txt) > 8 else "10.5"
        rows_svg.append(
            f'  <text x="664" y="{ry + 25}" text-anchor="end" font-family="{font_mono}" '
            f'font-size="11.5" font-weight="700" '
            f'fill="{pal["hold"] if hold_ms_i > 0 else pal["text"]}">{hold_ms_i} ms</text>'
        )
        rows_svg.append(
            f'  <rect x="672" y="{ry + 11}" width="74" height="20" rx="5" fill="{verdict_bg}" '
            f'stroke="{verdict_col}" stroke-width="1.1"/>'
            f'  <text x="709" y="{ry + 24.5}" text-anchor="middle" font-family="{font_sans}" '
            f'font-size="{pill_font_size}" font-weight="700" fill="{verdict_col}">'
            f"{escape(verdict_txt)}</text>"
        )

    cursor_i = int(cursor_ms)
    playhead_svg = ""
    if w_start <= cursor_i <= w_end:
        px = x_of(cursor_i)
        label_x = min(plot_x1 - 28, max(plot_x0 + 28, px))
        playhead_fg = "#111820" if dark else "#FFFFFF"
        playhead_svg = (
            f'  <line x1="{px:.1f}" y1="48" x2="{px:.1f}" y2="{svg_h - 24}" '
            f'stroke="{pal["playhead"]}" stroke-width="2.2"/>'
            f'  <rect x="{label_x - 28:.1f}" y="31" width="56" height="17" rx="4" '
            f'fill="{pal["playhead"]}"/>'
            f'  <text x="{label_x:.1f}" y="42.5" text-anchor="middle" font-family="{font_mono}" '
            f'font-size="10.5" font-weight="700" fill="{playhead_fg}">'
            f"{cursor_i / 1_000:.3f} s</text>"
            f'  <polygon points="{px - 4.5:.1f},48 {px + 4.5:.1f},48 {px:.1f},54" '
            f'fill="{pal["playhead"]}"/>'
        )

    alt_text = escape(
        f"Full-run 4-scenario timeline from {w_start / 1_000:.2f} s to {w_end / 1_000:.2f} s "
        f"with shared playhead at {cursor_ms / 1_000:.3f} s"
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 760 {svg_h}" '
        f'role="img" aria-label="{alt_text}">',
        f"  <title>{alt_text}</title>",
        "  <defs>",
        '    <pattern id="hold-hatch" width="6" height="6" '
        'patternUnits="userSpaceOnUse" patternTransform="rotate(45)">',
        f'      <rect width="6" height="6" fill="{pal["hold_bg"]}"/>',
        f'      <line x1="0" y1="0" x2="0" y2="6" stroke="{pal["hold"]}" stroke-width="2.5"/>',
        "    </pattern>",
        "  </defs>",
        f'  <rect x="1" y="1" width="758" height="{svg_h - 2}" rx="10" fill="{pal["bg"]}" '
        f'stroke="{pal["border"]}" stroke-width="1.2"/>',
        # Header legend bar (Full run + explicit shape/color symbols)
        f'  <rect x="12" y="9" width="62" height="18" rx="4" fill="{pal["panel"]}" '
        f'stroke="{pal["border"]}" stroke-width="1"/>',
        f'  <text x="43" y="21.5" text-anchor="middle" font-family="{font_sans}" '
        f'font-size="10" font-weight="700" fill="{pal["text"]}">FULL RUN</text>',
        f'  <text x="84" y="21.5" font-family="{font_sans}" font-size="10.5" '
        f'fill="{pal["muted"]}">'
        f'<tspan fill="{pal["moving"]}" font-weight="700">|</tspan> Accepted  '
        f'<tspan fill="{pal["lost"]}" font-weight="700">\u00d7</tspan> Lost  '
        f'<tspan fill="{pal["rejected"]}" font-weight="700">/</tspan> Rejected  '
        f'<tspan fill="{pal["moving"]}" font-weight="700">\u25ac</tspan> Moving  '
        f'<tspan fill="{pal["hold"]}" font-weight="700">\u25a4</tspan> On hold'
        f"</text>",
        f'  <text x="664" y="21.5" text-anchor="end" font-family="{font_sans}" font-size="10.5" '
        f'font-weight="600" fill="{pal["muted"]}">HOLD</text>',
        f'  <text x="709" y="21.5" text-anchor="middle" font-family="{font_sans}" font-size="10.5" '
        f'font-weight="600" fill="{pal["muted"]}">Link</text>',
        *grid_svg,
        *rows_svg,
        playhead_svg,
        *ticks_svg,
        "</svg>",
    ]
    return "\n".join(line for line in parts if line)
