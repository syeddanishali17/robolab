from __future__ import annotations

import csv
import json
import os
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Literal, cast

import streamlit as st

from robot_link import (
    DEFAULT_DB_PATH,
    ENGINE_VERSION,
    AttemptDecision,
    AttemptReason,
    CheckRecord,
    Command,
    DeliveryAttempt,
    FaultKind,
    LinkVerdict,
    LossPlan,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    ReceiverVerdict,
    RunDiagnostics,
    RunResult,
    Scenario,
    Settings,
    StateInterval,
    Transition,
    TransitionReason,
    apply_verification,
    build_send_plan,
    compute_metrics,
    default_pause_cursor_ms,
    default_suite_settings,
    fixed_loss_plan,
    run_simulation,
    simulate,
)

AppMode = Literal["local", "public"]

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
EXAMPLE_DIR: Path = REPO_ROOT / "reports" / "example"
MAX_PUBLIC_SAVED_SUITES: int = 10

SCENARIO_ORDER: tuple[Scenario, ...] = (
    Scenario.CLEAN,
    Scenario.SCATTERED,
    Scenario.BURST,
    Scenario.DELAY_STALL,
)


def get_app_mode() -> AppMode:
    """Read ROBOT_LINK_MODE server-side only; default to 'public' and reject unknown values."""
    raw = os.environ.get("ROBOT_LINK_MODE")
    if raw is None or raw == "":
        return "public"
    normalized = raw.strip().lower()
    if normalized == "local":
        return "local"
    if normalized == "public":
        return "public"
    raise ValueError(f"Invalid ROBOT_LINK_MODE={raw!r}. Allowed values are 'local' and 'public'.")


def get_db_path() -> Path:
    """Return local SQLite database path (honoring optional ROBOT_LINK_DB_PATH for tests)."""
    override = os.environ.get("ROBOT_LINK_DB_PATH")
    if override:
        return Path(override)
    return REPO_ROOT / DEFAULT_DB_PATH


def _reconstruct_intervals_from_transitions(
    transitions: tuple[Transition, ...],
    duration_ms: Milliseconds,
    speed_mm_s: int,
) -> tuple[StateInterval, ...]:
    if not transitions:
        return (
            StateInterval(
                state=ReceiverState.WAITING,
                start_ms=Milliseconds(0),
                end_ms=duration_ms,
                start_position_mm=Millimetres(0),
                end_position_mm=Millimetres(0),
                open_at_end=False,
            ),
        )

    intervals: list[StateInterval] = []
    cursor_ms = Milliseconds(0)
    cursor_pos = Millimetres(0)
    current_state = transitions[0].old_state

    for tr in transitions:
        if tr.at_ms > cursor_ms:
            intervals.append(
                StateInterval(
                    state=tr.old_state,
                    start_ms=cursor_ms,
                    end_ms=tr.at_ms,
                    start_position_mm=cursor_pos,
                    end_position_mm=tr.position_mm,
                    open_at_end=False,
                )
            )
        cursor_ms = tr.at_ms
        cursor_pos = tr.position_mm
        current_state = tr.new_state

    if duration_ms > cursor_ms:
        elapsed = int(duration_ms) - int(cursor_ms)
        end_pos = (
            Millimetres(int(cursor_pos) + (elapsed * speed_mm_s) // 1_000)
            if current_state is ReceiverState.MOVING
            else cursor_pos
        )
        intervals.append(
            StateInterval(
                state=current_state,
                start_ms=cursor_ms,
                end_ms=duration_ms,
                start_position_mm=cursor_pos,
                end_position_mm=end_pos,
                open_at_end=current_state is ReceiverState.HOLD,
            )
        )
    return tuple(intervals)


def load_example_bundle_from_dir(example_dir: Path) -> tuple[RunResult, ...]:
    """Load the reviewed example bundle from reports/example/ without simulating."""
    settings_path = example_dir / "settings.json"
    raw_meta: object = json.loads(settings_path.read_text(encoding="utf-8"))
    if not isinstance(raw_meta, dict) or not isinstance(raw_meta.get("runs"), list):
        raise ValueError(f"Malformed reviewed settings.json at {settings_path}")

    suite_id = raw_meta.get("suite_id")
    suite_id_str = None if suite_id is None else str(suite_id)
    engine_version = str(raw_meta.get("engine_version", ENGINE_VERSION))

    msgs_by_run: dict[str, list[PlannedSend]] = {}
    with (example_dir / "messages.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rid = row["run_id"]
            arr_text = row["scheduled_arrivals_ms"].strip()
            arrivals = tuple(Milliseconds(int(x)) for x in arr_text.split(";")) if arr_text else ()
            cmd = Command(
                run_id=rid,
                seq=int(row["seq"]),
                sent_ms=Milliseconds(int(row["sent_ms"])),
                speed_mm_s=int(row["speed_mm_s"]),
            )
            msgs_by_run.setdefault(rid, []).append(
                PlannedSend(
                    command=cmd,
                    nominal_arrival_ms=Milliseconds(int(row["nominal_arrival_ms"])),
                    fault=FaultKind(row["fault"]),
                    scheduled_arrivals_ms=arrivals,
                )
            )

    atts_by_run: dict[str, list[DeliveryAttempt]] = {}
    with (example_dir / "delivery_attempts.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rid = row["run_id"]
            atts_by_run.setdefault(rid, []).append(
                DeliveryAttempt(
                    run_id=rid,
                    seq=int(row["seq"]),
                    attempt_no=int(row["attempt_no"]),
                    arrival_ms=Milliseconds(int(row["arrival_ms"])),
                    age_ms=Milliseconds(int(row["age_ms"])),
                    decision=AttemptDecision(row["decision"]),
                    reason=AttemptReason(row["reason"]),
                )
            )

    tr_by_run: dict[str, list[Transition]] = {}
    with (example_dir / "state_changes.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rid = row["run_id"]
            tr_by_run.setdefault(rid, []).append(
                Transition(
                    event_index=int(row["event_index"]),
                    at_ms=Milliseconds(int(row["at_ms"])),
                    old_state=ReceiverState(row["old_state"]),
                    new_state=ReceiverState(row["new_state"]),
                    trigger_seq=None if row["trigger_seq"] == "" else int(row["trigger_seq"]),
                    trigger_attempt_no=(
                        None if row["trigger_attempt_no"] == "" else int(row["trigger_attempt_no"])
                    ),
                    position_mm=Millimetres(int(row["position_mm"])),
                    reason=TransitionReason(row["reason"]),
                )
            )

    chk_by_run: dict[str, list[CheckRecord]] = {}
    with (example_dir / "checks.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rid = row["run_id"]
            chk_by_run.setdefault(rid, []).append(
                CheckRecord(
                    check_index=int(row["check_index"]),
                    requirement_id=row["requirement_id"],
                    expected=row["expected_value"],
                    observed=row["observed_value"],
                    status=row["status"],
                    explanation=row["explanation"],
                )
            )

    results: list[RunResult] = []
    for run_meta in raw_meta["runs"]:
        if not isinstance(run_meta, dict):
            continue
        rid = str(run_meta["run_id"])
        settings_obj = run_meta["settings"]
        if not isinstance(settings_obj, dict):
            raise ValueError(f"Malformed settings for example run {rid!r}")
        settings = Settings.from_dict(settings_obj)
        dropped_raw = run_meta.get("dropped_seqs", [])
        dropped_seqs = tuple(int(x) for x in dropped_raw) if isinstance(dropped_raw, list) else ()
        planned = tuple(msgs_by_run.get(rid, []))
        attempts = tuple(atts_by_run.get(rid, []))
        transitions = tuple(tr_by_run.get(rid, []))
        checks = tuple(chk_by_run.get(rid, []))
        intervals = _reconstruct_intervals_from_transitions(
            transitions, settings.duration_ms, settings.speed_mm_s
        )
        metrics = compute_metrics(
            settings=settings,
            planned_sends=planned,
            attempts=attempts,
            intervals=intervals,
            dropped_seqs=dropped_seqs,
        )
        diag_raw = run_meta.get("diagnostics", {})
        diagnostics = RunDiagnostics(
            foreign_run_arrivals=int(diag_raw.get("foreign_run_arrivals", 0))
            if isinstance(diag_raw, dict)
            else 0,
            unknown_seq_arrivals=int(diag_raw.get("unknown_seq_arrivals", 0))
            if isinstance(diag_raw, dict)
            else 0,
        )
        parent_raw = run_meta.get("parent_run_id")
        results.append(
            RunResult(
                run_id=rid,
                suite_id=suite_id_str,
                settings=settings,
                dropped_seqs=dropped_seqs,
                planned_sends=planned,
                attempts=attempts,
                transitions=transitions,
                intervals=intervals,
                metrics=metrics,
                diagnostics=diagnostics,
                link_verdict=LinkVerdict(str(run_meta["link_verdict"])),
                receiver_verdict=ReceiverVerdict(str(run_meta["receiver_verdict"])),
                checks=checks,
                created_at_utc=str(run_meta["created_at_utc"]),
                source=str(run_meta.get("source", "example")),
                engine_version=engine_version,
                parent_run_id=None if parent_raw is None else str(parent_raw),
            )
        )
    return tuple(results)


@st.cache_data(max_entries=2)
def get_reviewed_example_suite(_engine_version: str = ENGINE_VERSION) -> tuple[RunResult, ...]:
    """Load the reviewed read-only example suite once per engine version."""
    if (EXAMPLE_DIR / "settings.json").exists():
        return load_example_bundle_from_dir(EXAMPLE_DIR)
    suite_id = "example-standard-v1"
    return tuple(
        apply_verification(simulate(cfg, suite_id=suite_id)) for cfg in default_suite_settings()
    )


def build_verified_suite(k_losses: int, timeout_ms: int) -> dict[Scenario, RunResult]:
    """Simulate and independently verify all four Compare scenarios for (k, timeout_ms)."""
    suite_id = uuid.uuid4().hex
    timeout = Milliseconds(timeout_ms)
    configs = (
        Settings(
            timeout_ms=timeout,
            scenario=Scenario.CLEAN,
            loss_plan=LossPlan.NONE,
            burst_start=90,
            burst_length=0,
        ),
        Settings(
            timeout_ms=timeout,
            scenario=Scenario.SCATTERED,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=1,
        ),
        Settings(
            timeout_ms=timeout,
            scenario=Scenario.BURST,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=k_losses,
        ),
        Settings(
            timeout_ms=timeout,
            scenario=Scenario.DELAY_STALL,
            loss_plan=LossPlan.NONE,
            burst_start=90,
            burst_length=10,
        ),
    )
    return {cfg.scenario: apply_verification(simulate(cfg, suite_id=suite_id)) for cfg in configs}


def _recompute_clustered_only(
    existing: dict[Scenario, RunResult],
    k_losses: int,
    timeout_ms: int,
) -> dict[Scenario, RunResult]:
    """Recompute only the Clustered (burst) row when k changes, keeping the other three."""
    if not all(s in existing for s in SCENARIO_ORDER):
        return build_verified_suite(k_losses, timeout_ms)
    new_suite_id = uuid.uuid4().hex
    updated: dict[Scenario, RunResult] = {}
    for scenario in SCENARIO_ORDER:
        if scenario is Scenario.BURST:
            cfg = Settings(
                timeout_ms=Milliseconds(timeout_ms),
                scenario=Scenario.BURST,
                loss_plan=LossPlan.FIXED_TEN,
                burst_start=90,
                burst_length=k_losses,
            )
            updated[scenario] = apply_verification(simulate(cfg, suite_id=new_suite_id))
        else:
            # Stamp shared suite_id on shallow immutable copies without re-simulating.
            updated[scenario] = replace(
                existing[scenario],
                run_id=uuid.uuid4().hex,
                suite_id=new_suite_id,
            )
    return updated


def request_widget_sync() -> None:
    """Schedule widget-key synchronization at the start of the next rerun before widgets mount."""
    st.session_state["_sync_widgets"] = True


def apply_pending_widget_sync() -> None:
    """Sync widget-bound session state keys from canonical state BEFORE any widget renders."""
    if not st.session_state.pop("_sync_widgets", False):
        return
    st.session_state["compare_k_slider"] = int(st.session_state["k_losses"])
    st.session_state["compare_timeout_slider"] = int(st.session_state["timeout_ms"])
    st.session_state["compare_scenario_select"] = st.session_state["selected_scenario"]
    st.session_state["replay_cursor_slider"] = int(st.session_state["cursor_ms"])
    st.session_state["replay_speed_control"] = float(st.session_state["playback_speed"])
    st.session_state["replay_step_mode_toggle"] = bool(st.session_state["step_mode"])
    st.session_state["timeline_zoom_control"] = str(st.session_state["timeline_zoom"])
    st.session_state["nav_view_control"] = str(st.session_state["nav_view"])


def set_cursor_ms(new_cursor_ms: int, *, pause: bool = True, sync_now: bool = False) -> None:
    """Update the shared playhead cursor and schedule widget sync cleanly."""
    st.session_state["cursor_ms"] = new_cursor_ms
    if sync_now:
        st.session_state["replay_cursor_slider"] = new_cursor_ms
    else:
        request_widget_sync()
    if pause:
        st.session_state["playing"] = False
        st.session_state["play_start_ns"] = None
        st.session_state["paused_at_stop_ms"] = None
        st.session_state["play_anchor_ms"] = new_cursor_ms


def init_session_state() -> None:
    """Initialize all application session state keys in one deterministic place."""
    if "suite_runs" not in st.session_state:
        example_runs = get_reviewed_example_suite(ENGINE_VERSION)
        runs_map = {run.settings.scenario: run for run in example_runs}
        st.session_state["suite_runs"] = runs_map
        st.session_state["suite_key"] = (10, 150)
        st.session_state["k_losses"] = 10
        st.session_state["prev_k_losses"] = 10
        st.session_state["timeout_ms"] = 150
        st.session_state["selected_scenario"] = Scenario.BURST
        st.session_state["selected_hold_idx"] = 0
        st.session_state["cursor_ms"] = int(default_pause_cursor_ms(runs_map[Scenario.BURST]))
        st.session_state["playing"] = False
        st.session_state["playback_speed"] = 0.25
        st.session_state["step_mode"] = False
        st.session_state["play_anchor_ms"] = int(st.session_state["cursor_ms"])
        st.session_state["play_start_ns"] = None
        st.session_state["paused_at_stop_ms"] = None
        st.session_state["timeline_zoom"] = "Full run"
        st.session_state["nav_view"] = "Compare"
        st.session_state["archive_mode"] = False
        st.session_state["archive_label"] = None
        st.session_state["tour_active"] = False
        st.session_state["tour_step"] = 1
        st.session_state["tour_saved_state"] = None
        st.session_state["changed_seqs"] = ()
        st.session_state["last_change_note"] = ""
        st.session_state["public_saved_suites"] = []
        st.session_state["variable_loss_mode"] = False
        st.session_state["variable_loss_label"] = ""
        st.session_state["variable_saved_comparison"] = None
        st.session_state["_sync_widgets"] = True
    apply_pending_widget_sync()


def current_suite_runs() -> dict[Scenario, RunResult]:
    return cast(dict[Scenario, RunResult], st.session_state["suite_runs"])


def current_suite_tuple() -> tuple[RunResult, ...]:
    runs = current_suite_runs()
    return tuple(runs[s] for s in SCENARIO_ORDER if s in runs)


def apply_setting_change(new_k: int, new_timeout_ms: int) -> None:
    """Recalculate affected traces only when k or timeout_ms actually changes."""
    old_k, old_timeout = cast(tuple[int, int], st.session_state["suite_key"])
    if new_k == old_k and new_timeout_ms == old_timeout:
        return

    existing = current_suite_runs()
    if new_timeout_ms != old_timeout:
        updated = build_verified_suite(new_k, new_timeout_ms)
        st.session_state["changed_seqs"] = ()
        st.session_state["last_change_note"] = (
            f"Timeout changed from {old_timeout} ms to {new_timeout_ms} ms. Updated all four runs."
        )
    else:
        updated = _recompute_clustered_only(existing, new_k, new_timeout_ms)
        old_drops = set(fixed_loss_plan(old_k))
        new_drops = set(fixed_loss_plan(new_k))
        removed = sorted(old_drops - new_drops)
        added = sorted(new_drops - old_drops)
        st.session_state["changed_seqs"] = tuple(sorted((*removed, *added)))
        if len(removed) == 1 and len(added) == 1:
            st.session_state["last_change_note"] = (
                f"Moved one loss from #{removed[0]} to #{added[0]} (total still 10/200, 5%)."
            )
        else:
            st.session_state["last_change_note"] = (
                f"Clustered losses updated from k = {old_k} to k = {new_k} "
                "(total still 10/200, 5%)."
            )

    st.session_state["suite_runs"] = updated
    st.session_state["suite_key"] = (new_k, new_timeout_ms)
    st.session_state["prev_k_losses"] = old_k
    st.session_state["k_losses"] = new_k
    st.session_state["timeout_ms"] = new_timeout_ms
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    st.session_state["selected_hold_idx"] = 0

    selected = cast(Scenario, st.session_state["selected_scenario"])
    if new_k != old_k and new_timeout_ms == old_timeout:
        selected = Scenario.BURST
        st.session_state["selected_scenario"] = selected
    focus_ms = int(default_pause_cursor_ms(updated[selected]))
    st.session_state["cursor_ms"] = focus_ms
    st.session_state["play_anchor_ms"] = focus_ms
    request_widget_sync()


def select_loss_preset(k: int) -> None:
    """Focus the clustered run even when the preset matches the current settings."""
    apply_setting_change(k, 150)
    st.session_state["selected_scenario"] = Scenario.BURST
    st.session_state["selected_hold_idx"] = 0
    set_cursor_ms(int(default_pause_cursor_ms(current_suite_runs()[Scenario.BURST])))


def reset_to_default_example() -> None:
    """Reset Compare controls to the default k = 10, timeout = 150 ms example."""
    example_runs = get_reviewed_example_suite(ENGINE_VERSION)
    runs_map = {run.settings.scenario: run for run in example_runs}
    st.session_state["suite_runs"] = runs_map
    st.session_state["suite_key"] = (10, 150)
    st.session_state["k_losses"] = 10
    st.session_state["prev_k_losses"] = 10
    st.session_state["timeout_ms"] = 150
    st.session_state["selected_scenario"] = Scenario.BURST
    st.session_state["selected_hold_idx"] = 0
    focus_ms = int(default_pause_cursor_ms(runs_map[Scenario.BURST]))
    st.session_state["cursor_ms"] = focus_ms
    st.session_state["play_anchor_ms"] = focus_ms
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    st.session_state["archive_mode"] = False
    st.session_state["archive_label"] = None
    st.session_state["changed_seqs"] = ()
    st.session_state["last_change_note"] = ""
    request_widget_sync()


def open_archive_readonly(runs: tuple[RunResult, ...], label: str) -> None:
    """Open a saved suite read-only in Compare without simulating."""
    runs_map = {run.settings.scenario: run for run in runs}
    burst_run = runs_map.get(Scenario.BURST, runs[0])
    k_val = (
        burst_run.settings.burst_length
        if burst_run.settings.loss_plan is LossPlan.FIXED_TEN
        else 10
    )
    timeout_val = int(burst_run.settings.timeout_ms)
    st.session_state["suite_runs"] = runs_map
    st.session_state["suite_key"] = (k_val, timeout_val)
    st.session_state["k_losses"] = k_val
    st.session_state["prev_k_losses"] = k_val
    st.session_state["timeout_ms"] = timeout_val
    st.session_state["selected_scenario"] = burst_run.settings.scenario
    st.session_state["selected_hold_idx"] = 0
    focus_ms = int(default_pause_cursor_ms(burst_run))
    st.session_state["cursor_ms"] = focus_ms
    st.session_state["play_anchor_ms"] = focus_ms
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    st.session_state["variable_loss_mode"] = False
    st.session_state["variable_loss_label"] = ""
    st.session_state["variable_saved_comparison"] = None
    st.session_state["tour_active"] = False
    st.session_state["tour_saved_state"] = None
    st.session_state["archive_mode"] = True
    st.session_state["archive_label"] = label
    st.session_state["nav_view"] = "Compare"
    request_widget_sync()


def edit_copy_from_archive() -> None:
    """Leave read-only archive mode with new IDs referencing original parent_run_id."""
    existing = current_suite_runs()
    new_suite_id = uuid.uuid4().hex
    copied: dict[Scenario, RunResult] = {}
    for scenario, run in existing.items():
        copied[scenario] = replace(
            run,
            run_id=uuid.uuid4().hex,
            suite_id=new_suite_id,
            parent_run_id=run.run_id,
        )
    st.session_state["suite_runs"] = copied
    st.session_state["archive_mode"] = False
    st.session_state["archive_label"] = None
    st.session_state["last_change_note"] = "Editing a copy of the archived comparison."


def start_guided_tour() -> None:
    """Save current visitor state and start Step 1 of the three-step guided tour."""
    if not st.session_state["tour_active"]:
        st.session_state["tour_saved_state"] = {
            "suite_runs": dict(current_suite_runs()),
            "suite_key": st.session_state["suite_key"],
            "k_losses": st.session_state["k_losses"],
            "timeout_ms": st.session_state["timeout_ms"],
            "selected_scenario": st.session_state["selected_scenario"],
            "cursor_ms": st.session_state["cursor_ms"],
            "step_mode": st.session_state["step_mode"],
            "playback_speed": st.session_state["playback_speed"],
            "timeline_zoom": st.session_state["timeline_zoom"],
            "archive_mode": st.session_state["archive_mode"],
            "archive_label": st.session_state["archive_label"],
            "variable_loss_mode": st.session_state.get("variable_loss_mode", False),
            "variable_loss_label": st.session_state.get("variable_loss_label", ""),
            "variable_saved_comparison": st.session_state.get("variable_saved_comparison"),
        }
    st.session_state["tour_active"] = True
    st.session_state["nav_view"] = "Compare"
    st.session_state["archive_mode"] = False
    st.session_state["archive_label"] = None
    st.session_state["variable_loss_mode"] = False
    st.session_state["variable_loss_label"] = ""
    st.session_state["step_mode"] = True
    # Ensure all four standard scenarios exist (e.g. if launched from Variable total loss mode).
    if not all(s in current_suite_runs() for s in SCENARIO_ORDER):
        example_runs = get_reviewed_example_suite(ENGINE_VERSION)
        st.session_state["suite_runs"] = {run.settings.scenario: run for run in example_runs}
        st.session_state["suite_key"] = (10, 150)
        st.session_state["k_losses"] = 10
        st.session_state["prev_k_losses"] = 10
        st.session_state["timeout_ms"] = 150
    apply_tour_step(1)


def apply_tour_step(step: int) -> None:
    """Configure Compare for guided tour step 1, 2, or 3."""
    st.session_state["tour_step"] = step
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None

    if step == 1:
        apply_setting_change(10, 150)
        st.session_state["selected_scenario"] = Scenario.BURST
        st.session_state["cursor_ms"] = 4_610
        st.session_state["play_anchor_ms"] = 4_610
    elif step == 2:
        apply_setting_change(10, 150)
        st.session_state["selected_scenario"] = Scenario.DELAY_STALL
        st.session_state["cursor_ms"] = 5_010
        st.session_state["play_anchor_ms"] = 5_010
    elif step == 3:
        apply_setting_change(2, 150)
        st.session_state["selected_scenario"] = Scenario.BURST
        st.session_state["cursor_ms"] = 4_610
        st.session_state["play_anchor_ms"] = 4_610
    request_widget_sync()


def exit_guided_tour(*, restore: bool) -> None:
    """Exit guided tour, restoring saved visitor settings when restore=True (Exit vs Try it)."""
    saved = cast(dict[str, object] | None, st.session_state.get("tour_saved_state"))
    st.session_state["tour_active"] = False
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    if restore and saved is not None:
        st.session_state["suite_runs"] = saved["suite_runs"]
        st.session_state["suite_key"] = saved["suite_key"]
        st.session_state["k_losses"] = saved["k_losses"]
        st.session_state["prev_k_losses"] = saved["k_losses"]
        st.session_state["timeout_ms"] = saved["timeout_ms"]
        st.session_state["selected_scenario"] = saved["selected_scenario"]
        st.session_state["cursor_ms"] = saved["cursor_ms"]
        st.session_state["play_anchor_ms"] = saved["cursor_ms"]
        st.session_state["step_mode"] = saved.get("step_mode", False)
        st.session_state["playback_speed"] = saved.get("playback_speed", 0.25)
        st.session_state["timeline_zoom"] = saved.get("timeline_zoom", "Full run")
        st.session_state["archive_mode"] = saved["archive_mode"]
        st.session_state["archive_label"] = saved["archive_label"]
        st.session_state["variable_loss_mode"] = saved.get("variable_loss_mode", False)
        st.session_state["variable_loss_label"] = saved.get("variable_loss_label", "")
        st.session_state["variable_saved_comparison"] = saved.get("variable_saved_comparison")
        st.session_state["changed_seqs"] = ()
        st.session_state["last_change_note"] = ""
    st.session_state["tour_saved_state"] = None
    request_widget_sync()


def open_variable_loss_case(
    *,
    burst_length: int,
    timeout_ms: int,
    burst_start: int = 90,
) -> None:
    """Open a Tolerance single_burst case alongside Clean with the Variable total loss label."""
    if not bool(st.session_state.get("variable_loss_mode", False)):
        st.session_state["variable_saved_comparison"] = {
            "suite_runs": dict(current_suite_runs()),
            "suite_key": st.session_state["suite_key"],
            "k_losses": st.session_state["k_losses"],
            "timeout_ms": st.session_state["timeout_ms"],
            "selected_scenario": st.session_state["selected_scenario"],
            "cursor_ms": st.session_state["cursor_ms"],
            "archive_mode": st.session_state["archive_mode"],
            "archive_label": st.session_state["archive_label"],
        }

    suite_id = uuid.uuid4().hex
    timeout = Milliseconds(timeout_ms)
    clean_cfg = Settings(
        timeout_ms=timeout,
        scenario=Scenario.CLEAN,
        loss_plan=LossPlan.NONE,
        burst_start=burst_start,
        burst_length=0,
    )
    burst_cfg = Settings(
        timeout_ms=timeout,
        scenario=Scenario.BURST,
        loss_plan=LossPlan.SINGLE_BURST,
        burst_start=burst_start,
        burst_length=burst_length,
    )
    clean_run = apply_verification(simulate(clean_cfg, suite_id=suite_id))
    burst_run = apply_verification(simulate(burst_cfg, suite_id=suite_id))

    pct = (burst_length / burst_cfg.command_count) * 100.0
    st.session_state["suite_runs"] = {
        Scenario.CLEAN: clean_run,
        Scenario.BURST: burst_run,
    }
    st.session_state["variable_loss_mode"] = True
    st.session_state["variable_loss_label"] = (
        f"Variable total loss · single_burst ({burst_length}/{burst_cfg.command_count} drops, "
        f"{pct:.1f}% total, timeout {timeout_ms} ms)"
    )
    st.session_state["archive_mode"] = False
    st.session_state["archive_label"] = None
    st.session_state["tour_active"] = False
    st.session_state["selected_scenario"] = Scenario.BURST
    st.session_state["selected_hold_idx"] = 0
    focus_ms = int(default_pause_cursor_ms(burst_run))
    st.session_state["cursor_ms"] = focus_ms
    st.session_state["play_anchor_ms"] = focus_ms
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    st.session_state["nav_view"] = "Compare"
    request_widget_sync()


def open_random_trial_case(
    *,
    model_label: str,
    dropped_seqs: tuple[int, ...],
    timeout_ms: int = 150,
) -> None:
    """Open a replayable stochastic study example trial alongside Clean in Compare."""
    if not bool(st.session_state.get("variable_loss_mode", False)):
        st.session_state["variable_saved_comparison"] = {
            "suite_runs": dict(current_suite_runs()),
            "suite_key": st.session_state["suite_key"],
            "k_losses": st.session_state["k_losses"],
            "timeout_ms": st.session_state["timeout_ms"],
            "selected_scenario": st.session_state["selected_scenario"],
            "cursor_ms": st.session_state["cursor_ms"],
            "archive_mode": st.session_state["archive_mode"],
            "archive_label": st.session_state["archive_label"],
        }

    suite_id = uuid.uuid4().hex
    timeout = Milliseconds(timeout_ms)
    clean_cfg = Settings(
        timeout_ms=timeout,
        scenario=Scenario.CLEAN,
        loss_plan=LossPlan.NONE,
        burst_start=90,
        burst_length=0,
    )
    clean_run = apply_verification(simulate(clean_cfg, suite_id=suite_id))

    trial_run_id = uuid.uuid4().hex
    trial_cfg = Settings(
        timeout_ms=timeout,
        scenario=Scenario.BURST,
        loss_plan=LossPlan.SINGLE_BURST,
        burst_start=0,
        burst_length=0,
    )
    drop_set = frozenset(dropped_seqs)
    base_plan = build_send_plan(trial_cfg, trial_run_id)
    custom_plan = tuple(
        PlannedSend(
            command=p.command,
            nominal_arrival_ms=p.nominal_arrival_ms,
            fault=FaultKind.DROP,
            scheduled_arrivals_ms=(),
        )
        if p.command.seq in drop_set
        else p
        for p in base_plan
    )
    trial_run = apply_verification(
        run_simulation(trial_cfg, custom_plan, run_id=trial_run_id, suite_id=suite_id)
    )

    pct = (len(drop_set) / trial_cfg.command_count) * 100.0
    st.session_state["suite_runs"] = {
        Scenario.CLEAN: clean_run,
        Scenario.BURST: trial_run,
    }
    st.session_state["variable_loss_mode"] = True
    st.session_state["variable_loss_label"] = (
        f"Variable total loss · Random study example ({model_label}: "
        f"{len(drop_set)}/{trial_cfg.command_count} drops, {pct:.1f}% total)"
    )
    st.session_state["archive_mode"] = False
    st.session_state["archive_label"] = None
    st.session_state["tour_active"] = False
    st.session_state["selected_scenario"] = Scenario.BURST
    st.session_state["selected_hold_idx"] = 0
    focus_ms = int(default_pause_cursor_ms(trial_run))
    st.session_state["cursor_ms"] = focus_ms
    st.session_state["play_anchor_ms"] = focus_ms
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    st.session_state["nav_view"] = "Compare"
    request_widget_sync()


def back_to_comparison() -> None:
    """Exit Variable total loss replay and restore the saved fixed-ten comparison."""
    saved = cast(dict[str, object] | None, st.session_state.get("variable_saved_comparison"))
    st.session_state["variable_loss_mode"] = False
    st.session_state["variable_loss_label"] = ""
    st.session_state["playing"] = False
    st.session_state["play_start_ns"] = None
    st.session_state["paused_at_stop_ms"] = None
    if saved is not None:
        st.session_state["suite_runs"] = saved["suite_runs"]
        st.session_state["suite_key"] = saved["suite_key"]
        st.session_state["k_losses"] = saved["k_losses"]
        st.session_state["prev_k_losses"] = saved["k_losses"]
        st.session_state["timeout_ms"] = saved["timeout_ms"]
        st.session_state["selected_scenario"] = saved["selected_scenario"]
        st.session_state["cursor_ms"] = saved["cursor_ms"]
        st.session_state["play_anchor_ms"] = saved["cursor_ms"]
        st.session_state["archive_mode"] = saved["archive_mode"]
        st.session_state["archive_label"] = saved["archive_label"]
    st.session_state["variable_saved_comparison"] = None
    request_widget_sync()
