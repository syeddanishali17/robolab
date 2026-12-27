from __future__ import annotations

import itertools
import math

from robot_link.models import (
    AttemptDecision,
    FaultKind,
    FrameEvent,
    Millimetres,
    Milliseconds,
    ReceiverState,
    ReplayFrame,
    RunResult,
    TransitionReason,
)
from robot_link.receiver import remaining_ms


def clamp_cursor_ms(t_ms: Milliseconds, duration_ms: Milliseconds) -> Milliseconds:
    """Clamp a replay cursor into the inclusive display range [0, duration_ms]."""
    raw = int(t_ms)
    if raw < 0:
        return Milliseconds(0)
    if raw > int(duration_ms):
        return duration_ms
    return Milliseconds(raw)


def _state_and_position_at(
    result: RunResult,
    cursor_ms: Milliseconds,
) -> tuple[ReceiverState, Millimetres]:
    """Read state and integrated position from stored intervals at cursor_ms."""
    duration_ms = result.settings.duration_ms
    speed_mm_s = result.settings.speed_mm_s

    if cursor_ms == duration_ms:
        last_iv = result.intervals[-1]
        return (last_iv.state, last_iv.end_position_mm)

    for iv in result.intervals:
        if iv.start_ms <= cursor_ms < iv.end_ms:
            if iv.state is ReceiverState.MOVING:
                elapsed = int(cursor_ms) - int(iv.start_ms)
                pos = Millimetres(int(iv.start_position_mm) + (elapsed * speed_mm_s) // 1_000)
                return (iv.state, pos)
            return (iv.state, iv.start_position_mm)

    # Fallback (unreachable for valid contiguous intervals).
    last_iv = result.intervals[-1]
    return (last_iv.state, last_iv.end_position_mm)


def frame_at(result: RunResult, t_ms: Milliseconds) -> ReplayFrame:
    """Compute an immutable ReplayFrame at cursor `t_ms` strictly from stored events.

    Applies every event with timestamp `<= cursor_ms` (and in-window `< duration_ms`
    for arrivals) so no future sends, arrivals, or transitions leak into the frame.
    """
    duration_ms = result.settings.duration_ms
    cursor_ms = clamp_cursor_ms(t_ms, duration_ms)

    state, position_mm = _state_and_position_at(result, cursor_ms)

    visible_sends = tuple(p for p in result.planned_sends if p.command.sent_ms <= cursor_ms)
    visible_attempts = tuple(
        att
        for att in result.attempts
        if att.arrival_ms <= cursor_ms and att.decision is not AttemptDecision.OUTSIDE_WINDOW
    )
    visible_transitions = tuple(tr for tr in result.transitions if tr.at_ms <= cursor_ms)

    accepted_so_far = [att for att in visible_attempts if att.decision is AttemptDecision.ACCEPTED]
    if accepted_so_far:
        last_acc = accepted_so_far[-1]
        last_accepted_seq: int | None = last_acc.seq
        last_accepted_ms: Milliseconds | None = last_acc.arrival_ms
        time_since_acceptance_ms: Milliseconds | None = Milliseconds(
            int(cursor_ms) - int(last_acc.arrival_ms)
        )
    else:
        last_accepted_seq = None
        last_accepted_ms = None
        time_since_acceptance_ms = None

    if state is ReceiverState.MOVING and last_accepted_ms is not None:
        deadline = Milliseconds(int(last_accepted_ms) + int(result.settings.timeout_ms))
        rem_timer = remaining_ms(deadline, cursor_ms)
    else:
        rem_timer = Milliseconds(0)

    dropped_so_far_seqs = tuple(
        p.command.seq
        for p in visible_sends
        if p.fault is FaultKind.DROP and len(p.scheduled_arrivals_ms) == 0
    )
    in_flight_stalled_seqs = tuple(
        p.command.seq
        for p in visible_sends
        if p.fault is FaultKind.DELAY_STALL
        and p.scheduled_arrivals_ms
        and p.scheduled_arrivals_ms[0] > cursor_ms
    )

    events_at_cursor: list[FrameEvent] = []
    for p in visible_sends:
        if p.command.sent_ms == cursor_ms:
            if p.fault is FaultKind.DROP:
                events_at_cursor.append(
                    FrameEvent(
                        at_ms=cursor_ms,
                        kind="drop",
                        seq=p.command.seq,
                        attempt_no=None,
                        detail=f"#{p.command.seq} dropped at send ({int(cursor_ms):,} ms)",
                    )
                )
            elif p.fault is FaultKind.DELAY_STALL:
                events_at_cursor.append(
                    FrameEvent(
                        at_ms=cursor_ms,
                        kind="stalled_send",
                        seq=p.command.seq,
                        attempt_no=None,
                        detail=f"#{p.command.seq} delayed in transit",
                    )
                )
            else:
                events_at_cursor.append(
                    FrameEvent(
                        at_ms=cursor_ms,
                        kind="send",
                        seq=p.command.seq,
                        attempt_no=None,
                        detail=f"#{p.command.seq} sent",
                    )
                )

    for att in visible_attempts:
        if att.arrival_ms == cursor_ms:
            events_at_cursor.append(
                FrameEvent(
                    at_ms=cursor_ms,
                    kind=att.decision.value,
                    seq=att.seq,
                    attempt_no=att.attempt_no,
                    detail=(
                        f"#{att.seq} age {int(att.age_ms)} ms -> "
                        f"{att.decision.value} ({att.reason.value})"
                    ),
                )
            )

    for tr in visible_transitions:
        if tr.at_ms == cursor_ms:
            if tr.reason is TransitionReason.TIMEOUT:
                detail = f"Deadline expired at {int(cursor_ms):,} ms -> enter HOLD"
            elif tr.reason is TransitionReason.RECOVERED:
                detail = f"#{tr.trigger_seq} accepted at {int(cursor_ms):,} ms -> resume MOVING"
            else:
                detail = f"#{tr.trigger_seq} accepted at {int(cursor_ms):,} ms -> start MOVING"
            events_at_cursor.append(
                FrameEvent(
                    at_ms=cursor_ms,
                    kind=tr.reason.value,
                    seq=tr.trigger_seq,
                    attempt_no=tr.trigger_attempt_no,
                    detail=detail,
                )
            )

    latest_event_summary = _summarize_frame(
        cursor_ms=cursor_ms,
        state=state,
        events_at_cursor=events_at_cursor,
        dropped_so_far_seqs=dropped_so_far_seqs,
        last_accepted_seq=last_accepted_seq,
        visible_sends=visible_sends,
    )

    return ReplayFrame(
        cursor_ms=cursor_ms,
        state=state,
        last_accepted_seq=last_accepted_seq,
        last_accepted_ms=last_accepted_ms,
        time_since_acceptance_ms=time_since_acceptance_ms,
        remaining_timer_ms=rem_timer,
        position_mm=position_mm,
        visible_sends=visible_sends,
        visible_attempts=visible_attempts,
        visible_transitions=visible_transitions,
        events_at_cursor=tuple(events_at_cursor),
        dropped_so_far_seqs=dropped_so_far_seqs,
        in_flight_stalled_seqs=in_flight_stalled_seqs,
        latest_event_summary=latest_event_summary,
    )


def _summarize_frame(
    *,
    cursor_ms: Milliseconds,
    state: ReceiverState,
    events_at_cursor: list[FrameEvent],
    dropped_so_far_seqs: tuple[int, ...],
    last_accepted_seq: int | None,
    visible_sends: tuple[object, ...],
) -> str:
    # Prioritize state transitions at cursor, then arrivals, then drops.
    for ev in reversed(events_at_cursor):
        if ev.kind in ("timeout", "recovered", "first_accepted"):
            return ev.detail
    at_cursor_accepted = [ev for ev in events_at_cursor if ev.kind == "accepted"]
    if at_cursor_accepted:
        return f"#{at_cursor_accepted[-1].seq} accepted"
    at_cursor_rejected = [ev for ev in events_at_cursor if ev.kind == "rejected"]
    if at_cursor_rejected:
        return at_cursor_rejected[-1].detail
    at_cursor_drops = [ev for ev in events_at_cursor if ev.kind == "drop"]
    if at_cursor_drops:
        return f"#{at_cursor_drops[-1].seq} dropped"

    if state is ReceiverState.HOLD:
        return "HOLD continues"
    if state is ReceiverState.WAITING:
        return "Waiting for first fresh command"
    if (
        dropped_so_far_seqs
        and last_accepted_seq is not None
        and dropped_so_far_seqs[-1] > last_accepted_seq
    ):
        return f"#{dropped_so_far_seqs[-1]} already dropped; waiting on timer"
    if not visible_sends:
        return "Start of run"
    return f"Moving (last accepted #{last_accepted_seq})"


def key_event_timestamps(result: RunResult) -> tuple[Milliseconds, ...]:
    """Return sorted distinct event timestamps (sends, in-window arrivals, transitions, end)."""
    points: set[int] = {0, int(result.settings.duration_ms)}
    for p in result.planned_sends:
        points.add(int(p.command.sent_ms))
    for att in result.attempts:
        if att.decision is not AttemptDecision.OUTSIDE_WINDOW and int(att.arrival_ms) >= 0:
            points.add(int(att.arrival_ms))
    for tr in result.transitions:
        points.add(int(tr.at_ms))
    return tuple(Milliseconds(t) for t in sorted(points))


def next_event_ms(result: RunResult, cursor_ms: Milliseconds) -> Milliseconds:
    """Advance cursor to the exact next send, arrival, or transition timestamp."""
    for ts in key_event_timestamps(result):
        if ts > cursor_ms:
            return ts
    return result.settings.duration_ms


def prev_event_ms(result: RunResult, cursor_ms: Milliseconds) -> Milliseconds:
    """Move cursor backward to the exact previous send, arrival, or transition timestamp."""
    timestamps = key_event_timestamps(result)
    for ts in reversed(timestamps):
        if ts < cursor_ms:
            return ts
    return Milliseconds(0)


def step_cursor_ms(
    cursor_ms: Milliseconds,
    delta_ms: int,
    duration_ms: Milliseconds,
) -> Milliseconds:
    """Step cursor by delta_ms, clamped to [0, duration_ms] while preserving grid offset."""
    return clamp_cursor_ms(Milliseconds(int(cursor_ms) + delta_ms), duration_ms)


def teaching_event_timestamps(result: RunResult) -> tuple[Milliseconds, ...]:
    """Return ordered teaching stop timestamps (last accepted, timeout expiry, recovery)."""
    stops: set[int] = set()
    accepted_times = [
        att.arrival_ms for att in result.attempts if att.decision is AttemptDecision.ACCEPTED
    ]
    hold_intervals = [iv for iv in result.intervals if iv.state is ReceiverState.HOLD]

    if hold_intervals:
        for hold_iv in hold_intervals:
            before = [t for t in accepted_times if t < hold_iv.start_ms]
            if before:
                stops.add(int(before[-1]))
            stops.add(int(hold_iv.start_ms))
            if not hold_iv.open_at_end:
                stops.add(int(hold_iv.end_ms))
    elif len(accepted_times) >= 2:
        best_pair = max(
            itertools.pairwise(accepted_times),
            key=lambda pair: int(pair[1]) - int(pair[0]),
        )
        stops.add(int(best_pair[0]))
        stops.add(int(best_pair[1]))
    elif accepted_times:
        stops.add(int(accepted_times[0]))

    return tuple(Milliseconds(t) for t in sorted(stops))


def advance_playback_cursor(
    *,
    anchor_ms: Milliseconds,
    elapsed_ns: int,
    speed: float,
    duration_ms: Milliseconds,
    stop_targets: tuple[Milliseconds, ...] = (),
) -> tuple[Milliseconds, bool, Milliseconds | None]:
    """Compute the next playback cursor from monotonic elapsed nanoseconds.

    Formula (Section 7): `cursor_ms = anchor_ms + floor(elapsed_ns * speed / 1_000_000)`.
    In guided/step playback (`stop_targets` non-empty), if the proposed cursor crosses
    any teaching stop `t` in `(anchor_ms, proposed]`, stops exactly at the first crossed
    stop and returns `(stop_ms, True, stop_ms)` so short pauses (e.g. 50 ms) are never skipped.
    """
    safe_elapsed = max(0, elapsed_ns)
    delta_ms = math.floor((safe_elapsed * speed) / 1_000_000)
    proposed = clamp_cursor_ms(Milliseconds(int(anchor_ms) + delta_ms), duration_ms)

    if stop_targets:
        crossed = [t for t in stop_targets if anchor_ms < t <= proposed]
        if crossed:
            first_stop = min(crossed)
            return (first_stop, True, first_stop)

    reached_end = proposed >= duration_ms
    return (proposed, reached_end, None)


def focused_window_ms(
    result: RunResult,
    *,
    hold_index: int = 0,
    pad_ms: int = 250,
) -> tuple[Milliseconds, Milliseconds]:
    """Compute the Section 7 focused window around the selected HOLD or longest gap."""
    duration_ms = result.settings.duration_ms
    accepted_times = [
        att.arrival_ms for att in result.attempts if att.decision is AttemptDecision.ACCEPTED
    ]
    if not accepted_times:
        return (Milliseconds(0), duration_ms)

    hold_intervals = [iv for iv in result.intervals if iv.state is ReceiverState.HOLD]
    if hold_intervals:
        idx = min(max(0, hold_index), len(hold_intervals) - 1)
        target_hold = hold_intervals[idx]
        before = [t for t in accepted_times if t < target_hold.start_ms]
        start_ref = int(before[-1]) if before else int(target_hold.start_ms)
        win_start = max(0, start_ref - pad_ms)
        win_end = (
            int(duration_ms)
            if target_hold.open_at_end
            else min(int(duration_ms), int(target_hold.end_ms) + pad_ms)
        )
        return (Milliseconds(win_start), Milliseconds(win_end))

    if len(accepted_times) >= 2:
        gap_start, gap_end = max(
            itertools.pairwise(accepted_times),
            key=lambda pair: int(pair[1]) - int(pair[0]),
        )
        return (
            Milliseconds(max(0, int(gap_start) - pad_ms)),
            Milliseconds(min(int(duration_ms), int(gap_end) + pad_ms)),
        )

    return (Milliseconds(0), duration_ms)


def default_pause_cursor_ms(result: RunResult) -> Milliseconds:
    """Choose the default initial cursor: first missed deadline if any, else end of longest gap."""
    for iv in result.intervals:
        if iv.state is ReceiverState.HOLD:
            return iv.start_ms
    accepted_times = [
        att.arrival_ms for att in result.attempts if att.decision is AttemptDecision.ACCEPTED
    ]
    if len(accepted_times) >= 2:
        _start, end = max(
            itertools.pairwise(accepted_times),
            key=lambda pair: int(pair[1]) - int(pair[0]),
        )
        return end
    return Milliseconds(0)


def clustered_label(k: int) -> tuple[str, str]:
    """Return (display_label, accessible_description) for Clustered (k = N) under fixed-ten."""
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 10:
        raise ValueError("k must be an integer between 1 and 10.")
    isolated = 10 - k
    drop_word = "drop" if k == 1 else "drops"
    iso_word = "drop" if isolated == 1 else "drops"
    base_accessible = f"{k} consecutive {drop_word}, {isolated} isolated {iso_word}, 5% total"
    if k == 1:
        return (
            "Clustered (k = 1) · Same pattern as Scattered",
            f"{base_accessible} — same pattern as Scattered",
        )
    if k == 10:
        return (
            "Clustered (k = 10) · Full burst",
            f"{base_accessible} — full burst",
        )
    return (f"Clustered (k = {k})", base_accessible)
