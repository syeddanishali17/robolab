from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Sequence
from pathlib import Path

from robot_link.metrics import classify_commands, distance_behind_mm
from robot_link.models import (
    SCHEMA_VERSION,
    AttemptDecision,
    ReceiverState,
    ReceiverVerdict,
    RunResult,
    Scenario,
    TransitionReason,
)

EVIDENCE_FILENAMES: tuple[str, ...] = (
    "report.md",
    "settings.json",
    "messages.csv",
    "delivery_attempts.csv",
    "state_changes.csv",
    "checks.csv",
)

_FIXED_ZIP_DATE: tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0)

_SCENARIO_TITLES: dict[Scenario, str] = {
    Scenario.CLEAN: "Clean",
    Scenario.SCATTERED: "Scattered loss",
    Scenario.BURST: "Burst loss",
    Scenario.DELAY_STALL: "Delay stall",
}


def _fmt_ms(value: int) -> str:
    return f"{value:,} ms"


def _fmt_m(position_mm: int) -> str:
    return f"{position_mm / 1_000:.2f} m"


def _receiver_summary_sentence(verdict: ReceiverVerdict) -> str:
    if verdict is ReceiverVerdict.PASSED:
        return "The receiver followed the timing rules."
    if verdict is ReceiverVerdict.FAILED:
        return "Independent verification detected a receiver timing mismatch."
    if verdict is ReceiverVerdict.NO_MOTION_TO_ASSESS:
        return "No motion occurred to assess receiver timing."
    return "Receiver behaviour has not yet been independently verified."


def render_opening_paragraph(
    result: RunResult,
    *,
    clean_reference: RunResult | None = None,
) -> str:
    """Render a plain-English opening summary matching Section 5's report style."""
    metrics = result.metrics
    receiver_line = _receiver_summary_sentence(result.receiver_verdict)

    if metrics.accepted_commands == 0:
        return f"No connection. The robot stayed in WAITING. {receiver_line}"

    hold_intervals = [iv for iv in result.intervals if iv.state is ReceiverState.HOLD]
    behind_sentence = ""
    if clean_reference is not None and clean_reference.run_id != result.run_id:
        behind_mm = int(distance_behind_mm(clean_reference, result))
        behind_sentence = (
            f" The robot finished {_fmt_m(behind_mm)} behind the clean run."
            if behind_mm
            else " The robot finished level with the clean run."
        )

    if not hold_intervals:
        return (
            f"The robot moved without a pause for "
            f"{_fmt_ms(int(metrics.moving_ms))} and reached "
            f"{_fmt_m(int(metrics.final_position_mm))}."
            f"{behind_sentence} {receiver_line}"
        )

    first_hold = hold_intervals[0]
    accepted_before = [
        att
        for att in result.attempts
        if att.decision is AttemptDecision.ACCEPTED and att.arrival_ms < first_hold.start_ms
    ]
    last_before = accepted_before[-1] if accepted_before else None

    if len(hold_intervals) == 1:
        lead = f"The robot stopped for {_fmt_ms(int(metrics.hold_ms))}."
    else:
        lead = (
            f"The robot stopped {len(hold_intervals)} times for a total of "
            f"{_fmt_ms(int(metrics.hold_ms))}."
        )

    if last_before is not None:
        cause = (
            f" Command #{last_before.seq} arrived at {_fmt_ms(int(last_before.arrival_ms))}."
            f" With no further update, the timer expired at {_fmt_ms(int(first_hold.start_ms))}."
        )
    else:
        cause = f" The receiver entered HOLD at {_fmt_ms(int(first_hold.start_ms))}."

    if first_hold.open_at_end:
        recovery = " The robot was still stopped when the run ended."
    else:
        recovery_tr = next(
            (
                tr
                for tr in result.transitions
                if tr.reason is TransitionReason.RECOVERED and tr.at_ms == first_hold.end_ms
            ),
            None,
        )
        if recovery_tr is not None and recovery_tr.trigger_seq is not None:
            recovery = (
                f" Command #{recovery_tr.trigger_seq} got the robot moving again at "
                f"{_fmt_ms(int(recovery_tr.at_ms))}."
            )
        else:
            recovery = f" Motion resumed at {_fmt_ms(int(first_hold.end_ms))}."

    return f"{lead}{cause}{recovery}{behind_sentence} {receiver_line}"


def render_report_markdown(
    results: Sequence[RunResult],
    *,
    clean_reference: RunResult | None = None,
) -> str:
    """Render a human-readable Markdown report using saved timestamps only."""
    if not results:
        raise ValueError("Cannot render a report for zero runs.")

    effective_clean = clean_reference or next(
        (r for r in results if r.settings.scenario is Scenario.CLEAN),
        None,
    )
    primary = (
        results[0]
        if len(results) == 1
        else next(
            (r for r in results if r.settings.scenario is Scenario.BURST),
            results[0],
        )
    )
    first = results[0]
    cfg = first.settings

    lines: list[str] = [
        "# Robot Link Lab | Run report",
        "",
        render_opening_paragraph(primary, clean_reference=effective_clean),
        "",
        "## Provenance",
        "",
        f"- **Suite ID**: `{first.suite_id or 'single-run'}`",
        f"- **Saved timestamp (UTC)**: `{first.created_at_utc}`",
        f"- **Source**: `{first.source}`",
        f"- **Engine version**: `{first.engine_version}`",
        f"- **Schema version**: `{SCHEMA_VERSION}`",
        f"- **Runs included**: {len(results)}",
        "",
        "## Comparison Summary",
        "",
        (
            "| Scenario | Run ID | Lost | Rejected | Accepted | Longest gap | HOLD | "
            "Final position | Behind clean | Link | Receiver |"
        ),
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]

    for run in results:
        m = run.metrics
        label = _SCENARIO_TITLES.get(run.settings.scenario, run.settings.scenario.value)
        gap_str = "N/A" if m.longest_gap_ms is None else f"{int(m.longest_gap_ms)} ms"
        if effective_clean is not None:
            behind_str = _fmt_m(int(distance_behind_mm(effective_clean, run)))
        else:
            behind_str = "N/A"
        lines.append(
            f"| {label} | `{run.run_id}` | {m.lost_commands} | {m.rejected_commands} | "
            f"{m.accepted_commands} | {gap_str} | {int(m.hold_ms)} ms | "
            f"{_fmt_m(int(m.final_position_mm))} | {behind_str} | "
            f"{run.link_verdict.value} | {run.receiver_verdict.value} |"
        )

    lines.extend(
        [
            "",
            "## Experiment Conditions & Assumptions",
            "",
            f"- Observation window: half-open `[0, {int(cfg.duration_ms):,})` ms",
            f"- Command interval: `{int(cfg.interval_ms)}` ms (`{cfg.command_count}` commands)",
            f"- Baseline one-way delay: `{int(cfg.delay_ms)}` ms",
            f"- Maximum command age: `{int(cfg.max_age_ms)}` ms",
            f"- Receiver timeout: `{int(cfg.timeout_ms)}` ms from last accepted arrival",
            f"- Fixed robot speed: `{cfg.speed_mm_s:,}` mm/s (instantaneous speed transitions)",
            (
                "- Tie-breaking: valid arrival at exact deadline prevents HOLD; "
                "rejected arrival does not."
            ),
            "",
            "## Pause & Verification Details",
            "",
        ]
    )

    for run in results:
        label = _SCENARIO_TITLES.get(run.settings.scenario, run.settings.scenario.value)
        lines.append(f"### {label} (`{run.run_id}`)")
        lines.append("")
        lines.append(f"- Saved timestamp (UTC): `{run.created_at_utc}`")
        lines.append(f"- Summary: {render_opening_paragraph(run, clean_reference=effective_clean)}")
        if run.diagnostics.foreign_run_arrivals or run.diagnostics.unknown_seq_arrivals:
            lines.append(
                f"- Diagnostics: foreign_run_arrivals={run.diagnostics.foreign_run_arrivals}, "
                f"unknown_seq_arrivals={run.diagnostics.unknown_seq_arrivals}"
            )
        if run.checks:
            lines.append("")
            lines.append("| Check | Status | Expected | Observed | Explanation |")
            lines.append("|---|---|---|---|---|")
            for chk in run.checks:
                lines.append(
                    f"| `{chk.requirement_id}` | {chk.status} | `{chk.expected}` | "
                    f"`{chk.observed}` | {chk.explanation} |"
                )
        else:
            lines.append("- Independent checks: none recorded (`Unchecked`).")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_settings_json(results: Sequence[RunResult]) -> str:
    """Serialize suite metadata, provenance, settings, and expanded drop plans as UTF-8 JSON."""
    if not results:
        raise ValueError("Cannot serialize settings for zero runs.")
    payload: dict[str, object] = {
        "suite_id": results[0].suite_id,
        "schema_version": SCHEMA_VERSION,
        "engine_version": results[0].engine_version,
        "runs": [
            {
                "run_id": run.run_id,
                "parent_run_id": run.parent_run_id,
                "created_at_utc": run.created_at_utc,
                "source": run.source,
                "scenario": run.settings.scenario.value,
                "settings": run.settings.to_dict(),
                "dropped_seqs": list(run.dropped_seqs),
                "link_verdict": run.link_verdict.value,
                "receiver_verdict": run.receiver_verdict.value,
                "diagnostics": {
                    "foreign_run_arrivals": run.diagnostics.foreign_run_arrivals,
                    "unknown_seq_arrivals": run.diagnostics.unknown_seq_arrivals,
                },
            }
            for run in results
        ],
    }
    return json.dumps(payload, indent=2) + "\n"


def _write_csv(headers: Sequence[str], rows: Sequence[Sequence[str | int]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue()


def render_messages_csv(results: Sequence[RunResult]) -> str:
    headers = (
        "run_id",
        "scenario",
        "seq",
        "sent_ms",
        "speed_mm_s",
        "nominal_arrival_ms",
        "fault",
        "scheduled_arrivals_ms",
        "outcome",
    )
    rows: list[tuple[str | int, ...]] = []
    for run in results:
        outcomes = classify_commands(run.planned_sends, run.attempts)
        for planned, outcome in zip(run.planned_sends, outcomes, strict=True):
            arr_str = ";".join(str(int(ts)) for ts in planned.scheduled_arrivals_ms)
            rows.append(
                (
                    run.run_id,
                    run.settings.scenario.value,
                    planned.command.seq,
                    int(planned.command.sent_ms),
                    planned.command.speed_mm_s,
                    int(planned.nominal_arrival_ms),
                    planned.fault.value,
                    arr_str,
                    outcome.value,
                )
            )
    return _write_csv(headers, rows)


def render_delivery_attempts_csv(results: Sequence[RunResult]) -> str:
    headers = (
        "run_id",
        "scenario",
        "seq",
        "attempt_no",
        "arrival_ms",
        "age_ms",
        "decision",
        "reason",
    )
    rows: list[tuple[str | int, ...]] = []
    for run in results:
        for att in run.attempts:
            rows.append(
                (
                    att.run_id,
                    run.settings.scenario.value,
                    att.seq,
                    att.attempt_no,
                    int(att.arrival_ms),
                    int(att.age_ms),
                    att.decision.value,
                    att.reason.value,
                )
            )
    return _write_csv(headers, rows)


def render_state_changes_csv(results: Sequence[RunResult]) -> str:
    headers = (
        "run_id",
        "scenario",
        "event_index",
        "at_ms",
        "old_state",
        "new_state",
        "position_mm",
        "trigger_seq",
        "trigger_attempt_no",
        "reason",
    )
    rows: list[tuple[str | int, ...]] = []
    for run in results:
        for tr in run.transitions:
            rows.append(
                (
                    run.run_id,
                    run.settings.scenario.value,
                    tr.event_index,
                    int(tr.at_ms),
                    tr.old_state.value,
                    tr.new_state.value,
                    int(tr.position_mm),
                    "" if tr.trigger_seq is None else tr.trigger_seq,
                    "" if tr.trigger_attempt_no is None else tr.trigger_attempt_no,
                    tr.reason.value,
                )
            )
    return _write_csv(headers, rows)


def render_checks_csv(results: Sequence[RunResult]) -> str:
    headers = (
        "run_id",
        "scenario",
        "check_index",
        "requirement_id",
        "expected_value",
        "observed_value",
        "status",
        "explanation",
    )
    rows: list[tuple[str | int, ...]] = []
    for run in results:
        for chk in run.checks:
            rows.append(
                (
                    run.run_id,
                    run.settings.scenario.value,
                    chk.check_index,
                    chk.requirement_id,
                    chk.expected,
                    chk.observed,
                    chk.status,
                    chk.explanation,
                )
            )
    return _write_csv(headers, rows)


def build_evidence_files(
    results: Sequence[RunResult],
    *,
    clean_reference: RunResult | None = None,
) -> dict[str, str]:
    """Generate all six UTF-8 evidence files in memory without mutating or simulating."""
    if not results:
        raise ValueError("Cannot build evidence files for zero runs.")
    return {
        "report.md": render_report_markdown(results, clean_reference=clean_reference),
        "settings.json": render_settings_json(results),
        "messages.csv": render_messages_csv(results),
        "delivery_attempts.csv": render_delivery_attempts_csv(results),
        "state_changes.csv": render_state_changes_csv(results),
        "checks.csv": render_checks_csv(results),
    }


def build_evidence_zip_bytes(
    results: Sequence[RunResult],
    *,
    clean_reference: RunResult | None = None,
) -> bytes:
    """Build a deterministic in-memory ZIP containing all six Section 5 evidence files."""
    files = build_evidence_files(results, clean_reference=clean_reference)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in EVIDENCE_FILENAMES:
            info = zipfile.ZipInfo(filename=name, date_time=_FIXED_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[name].encode("utf-8"))
    return buf.getvalue()


def _count_csv_rows(content: str) -> int:
    reader = csv.reader(io.StringIO(content))
    header = next(reader, None)
    if header is None:
        raise RuntimeError("CSV file in evidence ZIP is empty (missing header).")
    return sum(1 for _row in reader)


def validate_evidence_zip(
    zip_source: Path | bytes,
    results: Sequence[RunResult],
) -> dict[str, int]:
    """Read back an exported ZIP archive and validate all required files and exact row counts."""
    expected_messages = sum(len(r.planned_sends) for r in results)
    expected_attempts = sum(len(r.attempts) for r in results)
    expected_changes = sum(len(r.transitions) for r in results)
    expected_checks = sum(len(r.checks) for r in results)

    source_arg: Path | io.BytesIO = (
        io.BytesIO(zip_source) if isinstance(zip_source, bytes) else zip_source
    )
    with zipfile.ZipFile(source_arg, mode="r") as zf:
        names = set(zf.namelist())
        missing = [name for name in EVIDENCE_FILENAMES if name not in names]
        if missing:
            raise RuntimeError(f"Incomplete evidence ZIP; missing: {', '.join(missing)}.")

        report_text = zf.read("report.md").decode("utf-8")
        if not report_text.strip():
            raise RuntimeError("Evidence ZIP report.md is empty.")
        for run in results:
            if run.created_at_utc not in report_text:
                raise RuntimeError(
                    f"Evidence report.md is missing saved timestamp {run.created_at_utc!r}."
                )

        settings_obj: object = json.loads(zf.read("settings.json").decode("utf-8"))
        if not isinstance(settings_obj, dict) or not isinstance(settings_obj.get("runs"), list):
            raise RuntimeError("Evidence ZIP settings.json is malformed.")
        if len(settings_obj["runs"]) != len(results):
            raise RuntimeError("Evidence ZIP settings.json run count mismatch.")

        msg_count = _count_csv_rows(zf.read("messages.csv").decode("utf-8"))
        att_count = _count_csv_rows(zf.read("delivery_attempts.csv").decode("utf-8"))
        chg_count = _count_csv_rows(zf.read("state_changes.csv").decode("utf-8"))
        chk_count = _count_csv_rows(zf.read("checks.csv").decode("utf-8"))

    if msg_count != expected_messages:
        raise RuntimeError(f"messages.csv row count {msg_count} != expected {expected_messages}.")
    if att_count != expected_attempts:
        raise RuntimeError(
            f"delivery_attempts.csv row count {att_count} != expected {expected_attempts}."
        )
    if chg_count != expected_changes:
        raise RuntimeError(
            f"state_changes.csv row count {chg_count} != expected {expected_changes}."
        )
    if chk_count != expected_checks:
        raise RuntimeError(f"checks.csv row count {chk_count} != expected {expected_checks}.")

    return {
        "messages": msg_count,
        "delivery_attempts": att_count,
        "state_changes": chg_count,
        "checks": chk_count,
    }


def _is_reviewed_example_path(path: Path) -> bool:
    parts = [part.lower() for part in path.resolve().parts]
    return len(parts) >= 2 and parts[-2:] == ["reports", "example"]


def export_evidence_bundle(
    results: Sequence[RunResult],
    out_dir: Path,
    *,
    clean_reference: RunResult | None = None,
    extract_files: bool = True,
    allow_reviewed_dir: bool = False,
) -> tuple[Path, dict[str, int]]:
    """Write an evidence ZIP (and optional extracted files) into a fresh unused directory."""
    if not allow_reviewed_dir and _is_reviewed_example_path(out_dir):
        raise FileExistsError(
            f"Refusing to overwrite reviewed example evidence directory: {out_dir}"
        )
    if out_dir.exists():
        if out_dir.is_file() or any(out_dir.iterdir()):
            raise FileExistsError(f"Refusing to overwrite non-empty destination: {out_dir}")
    else:
        out_dir.mkdir(parents=True, exist_ok=False)

    zip_bytes = build_evidence_zip_bytes(results, clean_reference=clean_reference)
    zip_path = out_dir / "evidence.zip"
    zip_path.write_bytes(zip_bytes)

    counts = validate_evidence_zip(zip_path, results)

    if extract_files:
        files = build_evidence_files(results, clean_reference=clean_reference)
        for name in EVIDENCE_FILENAMES:
            (out_dir / name).write_text(files[name], encoding="utf-8", newline="\n")

    return (zip_path, counts)


def normalize_run(result: RunResult) -> dict[str, object]:
    """Normalize a RunResult by stripping ephemeral IDs and timestamps for S02 reproducibility."""
    outcomes = classify_commands(result.planned_sends, result.attempts)
    m = result.metrics
    return {
        "engine_version": result.engine_version,
        "source": result.source,
        "settings": result.settings.to_dict(),
        "dropped_seqs": list(result.dropped_seqs),
        "link_verdict": result.link_verdict.value,
        "receiver_verdict": result.receiver_verdict.value,
        "diagnostics": {
            "foreign_run_arrivals": result.diagnostics.foreign_run_arrivals,
            "unknown_seq_arrivals": result.diagnostics.unknown_seq_arrivals,
        },
        "metrics": {
            "command_count": m.command_count,
            "accepted_commands": m.accepted_commands,
            "rejected_commands": m.rejected_commands,
            "lost_commands": m.lost_commands,
            "outside_window_commands": m.outside_window_commands,
            "total_attempts": m.total_attempts,
            "accepted_attempts": m.accepted_attempts,
            "rejected_attempts": m.rejected_attempts,
            "outside_window_attempts": m.outside_window_attempts,
            "waiting_ms": int(m.waiting_ms),
            "moving_ms": int(m.moving_ms),
            "hold_ms": int(m.hold_ms),
            "final_position_mm": int(m.final_position_mm),
            "longest_gap_ms": None if m.longest_gap_ms is None else int(m.longest_gap_ms),
            "startup_wait_ms": int(m.startup_wait_ms),
            "trailing_silence_ms": (
                None if m.trailing_silence_ms is None else int(m.trailing_silence_ms)
            ),
            "open_hold_at_end": m.open_hold_at_end,
            "hold_count": m.hold_count,
            "loss_period_lengths": list(m.loss_period_lengths),
            "loss_distances": list(m.loss_distances),
        },
        "messages": [
            {
                "seq": p.command.seq,
                "sent_ms": int(p.command.sent_ms),
                "speed_mm_s": p.command.speed_mm_s,
                "nominal_arrival_ms": int(p.nominal_arrival_ms),
                "fault": p.fault.value,
                "scheduled_arrivals_ms": [int(ts) for ts in p.scheduled_arrivals_ms],
                "outcome": outcome.value,
            }
            for p, outcome in zip(result.planned_sends, outcomes, strict=True)
        ],
        "attempts": [
            {
                "seq": a.seq,
                "attempt_no": a.attempt_no,
                "arrival_ms": int(a.arrival_ms),
                "age_ms": int(a.age_ms),
                "decision": a.decision.value,
                "reason": a.reason.value,
            }
            for a in result.attempts
        ],
        "transitions": [
            {
                "event_index": tr.event_index,
                "at_ms": int(tr.at_ms),
                "old_state": tr.old_state.value,
                "new_state": tr.new_state.value,
                "trigger_seq": tr.trigger_seq,
                "trigger_attempt_no": tr.trigger_attempt_no,
                "position_mm": int(tr.position_mm),
                "reason": tr.reason.value,
            }
            for tr in result.transitions
        ],
        "intervals": [
            {
                "state": iv.state.value,
                "start_ms": int(iv.start_ms),
                "end_ms": int(iv.end_ms),
                "start_position_mm": int(iv.start_position_mm),
                "end_position_mm": int(iv.end_position_mm),
                "open_at_end": iv.open_at_end,
            }
            for iv in result.intervals
        ],
        "checks": [
            {
                "check_index": chk.check_index,
                "requirement_id": chk.requirement_id,
                "expected": chk.expected,
                "observed": chk.observed,
                "status": chk.status,
            }
            for chk in result.checks
        ],
    }


def extract_golden_snapshot(results: Sequence[RunResult]) -> dict[str, object]:
    """Build the compact normalized snapshot compared against the hand-reviewed golden fixture."""
    runs_snapshot: list[dict[str, object]] = []
    for run in results:
        full = normalize_run(run)
        raw_attempts = full["attempts"]
        assert isinstance(raw_attempts, list)
        window_attempts = [
            att
            for att in raw_attempts
            if isinstance(att, dict) and isinstance(att.get("seq"), int) and 89 <= att["seq"] <= 100
        ]
        runs_snapshot.append(
            {
                "scenario": run.settings.scenario.value,
                "settings": full["settings"],
                "dropped_seqs": full["dropped_seqs"],
                "message_count": len(run.planned_sends),
                "attempt_count": len(run.attempts),
                "link_verdict": full["link_verdict"],
                "receiver_verdict": full["receiver_verdict"],
                "metrics": full["metrics"],
                "transitions": full["transitions"],
                "intervals": full["intervals"],
                "check_statuses": [
                    {"requirement_id": chk.requirement_id, "status": chk.status}
                    for chk in run.checks
                ],
                "window_89_100_attempts": window_attempts,
            }
        )
    return {
        "total_messages": sum(len(r.planned_sends) for r in results),
        "total_attempts": sum(len(r.attempts) for r in results),
        "runs": runs_snapshot,
    }


def compare_against_golden(
    results: Sequence[RunResult],
    golden_path: Path,
) -> list[str]:
    """Compare verified suite results against a reviewed golden fixture without modifying it."""
    if not golden_path.exists():
        return [f"Golden fixture file not found: {golden_path}"]

    expected_obj: object = json.loads(golden_path.read_text(encoding="utf-8"))
    if not isinstance(expected_obj, dict):
        return [f"Golden fixture must be a JSON object: {golden_path}"]

    actual = extract_golden_snapshot(results)
    mismatches: list[str] = []

    for top_key in ("total_messages", "total_attempts"):
        if actual.get(top_key) != expected_obj.get(top_key):
            mismatches.append(
                f"suite.{top_key}: expected {expected_obj.get(top_key)!r}, "
                f"observed {actual.get(top_key)!r}"
            )

    exp_runs = expected_obj.get("runs")
    act_runs = actual.get("runs")
    if not isinstance(exp_runs, list) or not isinstance(act_runs, list):
        return [*mismatches, "Golden fixture 'runs' must be a list."]
    if len(exp_runs) != len(act_runs):
        mismatches.append(f"suite.runs length: expected {len(exp_runs)}, observed {len(act_runs)}")

    for exp_run, act_run in zip(exp_runs, act_runs, strict=False):
        if not isinstance(exp_run, dict) or not isinstance(act_run, dict):
            mismatches.append("Run entry in golden fixture must be an object.")
            continue
        label = str(exp_run.get("scenario", "unknown"))
        for key, exp_val in exp_run.items():
            act_val = act_run.get(key)
            if act_val != exp_val:
                mismatches.append(f"{label}.{key}: expected {exp_val!r}, observed {act_val!r}")

    return mismatches
