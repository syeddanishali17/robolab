from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

from robot_link import (
    DEFAULT_DB_PATH,
    DEFAULT_STUDY_RUNS,
    DEFAULT_STUDY_SEED,
    ENGINE_VERSION,
    SCHEMA_VERSION,
    ReceiverVerdict,
    RunResult,
    Scenario,
    apply_verification,
    compare_against_golden,
    default_suite_settings,
    export_evidence_bundle,
    load_suite_or_run,
    run_stochastic_study,
    save_study_summary,
    save_suite,
    simulate,
    verify,
)
from robot_link.measurements import (
    MeasurementValidationError,
    validate_and_aggregate_csv,
    verify_reference_cells,
)

REPO_ROOT: Path = Path(__file__).resolve().parent
DEFAULT_GOLDEN_PATH: Path = REPO_ROOT / "tests" / "fixtures" / "standard_suite_golden.json"
DEFAULT_ARTIFACTS_DIR: Path = Path("artifacts")

_SCENARIO_LABELS: dict[Scenario, str] = {
    Scenario.CLEAN: "Clean",
    Scenario.SCATTERED: "Scattered loss",
    Scenario.BURST: "Burst loss",
    Scenario.DELAY_STALL: "Delay stall",
}


def run_standard_suite(suite_id: str | None = None) -> tuple[RunResult, ...]:
    """Run and independently verify the four Section 1 reference scenarios."""
    effective_suite_id = suite_id if suite_id is not None else uuid.uuid4().hex
    verified_runs: list[RunResult] = []
    for settings in default_suite_settings():
        raw = simulate(settings, suite_id=effective_suite_id)
        check_result = verify(raw)
        verified_runs.append(apply_verification(raw, check_result))
    return tuple(verified_runs)


def _format_gap(longest_gap_ms: int | None) -> str:
    return "N/A" if longest_gap_ms is None else f"{longest_gap_ms} ms"


def format_suite_table(results: tuple[RunResult, ...]) -> str:
    """Format a terminal comparison table for one or more completed runs."""
    headers = (
        "Scenario",
        "Lost",
        "Rejected",
        "Accepted",
        "Longest gap",
        "HOLD",
        "Final position",
        "Link",
        "Receiver",
    )
    rows: list[tuple[str, ...]] = []
    for result in results:
        metrics = result.metrics
        rows.append(
            (
                _SCENARIO_LABELS.get(result.settings.scenario, result.settings.scenario.value),
                str(metrics.lost_commands),
                str(metrics.rejected_commands),
                str(metrics.accepted_commands),
                _format_gap(metrics.longest_gap_ms),
                f"{int(metrics.hold_ms)} ms",
                f"{int(metrics.final_position_mm) / 1_000:.2f} m",
                result.link_verdict.value,
                result.receiver_verdict.value,
            )
        )

    widths = [
        max(len(headers[col]), *(len(row[col]) for row in rows)) for col in range(len(headers))
    ]
    right_aligned = {1, 2, 3, 4, 5, 6}

    def format_row(values: tuple[str, ...]) -> str:
        cells = [
            value.rjust(widths[idx]) if idx in right_aligned else value.ljust(widths[idx])
            for idx, value in enumerate(values)
        ]
        return " | ".join(cells)

    separator = "-+-".join("-" * width for width in widths)
    lines = [format_row(headers), separator, *(format_row(row) for row in rows)]
    return "\n".join(lines)


def _unused_artifact_dir(prefix: str, identifier: str) -> Path:
    base = DEFAULT_ARTIFACTS_DIR / f"{prefix}-{identifier}"
    if not base.exists():
        return base
    counter = 2
    while True:
        candidate = DEFAULT_ARTIFACTS_DIR / f"{prefix}-{identifier}-{counter}"
        if not candidate.exists():
            return candidate
        counter += 1


def _print_suite_summary(results: tuple[RunResult, ...]) -> None:
    first = results[0]
    cfg = first.settings
    print(f"Suite ID: {first.suite_id or 'single-run'}")
    for run in results:
        label = _SCENARIO_LABELS.get(run.settings.scenario, run.settings.scenario.value)
        print(f"  Run ID ({label}): {run.run_id}")
    print(
        f"Engine: {first.engine_version} | Schema: {SCHEMA_VERSION} | "
        f"duration={int(cfg.duration_ms)} ms, interval={int(cfg.interval_ms)} ms, "
        f"delay={int(cfg.delay_ms)} ms, max_age={int(cfg.max_age_ms)} ms, "
        f"timeout={int(cfg.timeout_ms)} ms, speed={cfg.speed_mm_s} mm/s"
    )
    print()
    print(format_suite_table(results))
    print()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_suite.py",
        description="Robot Link Lab batch runner, verifier, SQLite loader, and exporter.",
    )
    action_group = parser.add_mutually_exclusive_group()
    action_group.add_argument(
        "--suite",
        choices=("standard",),
        help="Run and verify the four standard Section 1 reference scenarios.",
    )
    action_group.add_argument(
        "--reopen",
        metavar="SUITE_OR_RUN_ID",
        help="Reopen a saved suite or run from SQLite and export it without simulating.",
    )
    action_group.add_argument(
        "--study",
        action="store_true",
        help="Run stochastic trials (Stage 4).",
    )
    action_group.add_argument(
        "--validate-data",
        metavar="CSV_PATH",
        help="Validate a published measurement CSV (Stage 4).",
    )
    parser.add_argument(
        "--verify-golden",
        action="store_true",
        help="Compare normalized traces and metrics against the reviewed golden fixture.",
    )
    parser.add_argument(
        "--golden",
        type=Path,
        default=DEFAULT_GOLDEN_PATH,
        help="Path to the reviewed golden fixture JSON.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Unused destination directory for evidence export (defaults under artifacts/).",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (defaults to .local/robot-link.sqlite3).",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Skip SQLite persistence when running --suite standard.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_STUDY_SEED,
        help="Random seed for stochastic study (default: 387).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_STUDY_RUNS,
        help="Number of stochastic runs per model (default: 10000).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2

    if args.study:
        if args.verify_golden:
            print("Error: --verify-golden can only be used with --suite standard.", file=sys.stderr)
            return 2
        try:
            summary = run_stochastic_study(seed=args.seed, runs=args.runs)
        except ValueError as exc:
            print(f"Error: invalid study parameters: {exc}", file=sys.stderr)
            return 2

        out_path: Path
        if args.out is not None:
            out_path = args.out if args.out.suffix == ".json" else args.out / "study-summary.json"
        else:
            out_dir = _unused_artifact_dir("study", f"seed{args.seed}-runs{args.runs}")
            out_path = out_dir / "study-summary.json"

        if out_path.exists():
            print(
                f"Error: refusing to overwrite existing study output: {out_path}", file=sys.stderr
            )
            return 1

        save_study_summary(summary, out_path)
        print(
            f"Stochastic study complete | seed={summary.seed}, "
            f"runs={summary.runs_per_model}/model, "
            f"L={summary.target_loss_prob:.2f}, timeout={int(summary.timeout_ms)} ms, "
            f"Python={summary.python_version}, engine={summary.engine_version}"
        )
        print(f"Exact independent P(HOLD >= 1): {summary.exact_independent_hold_prob * 100:.4f}%")
        print()
        print(
            "Model           | Obs loss | Runs w/ HOLD | Mean HOLD (all) | "
            "Mean HOLD (hit) | Max HOLD"
        )
        print(
            "----------------+----------+--------------+-----------------+-"
            "----------------+---------"
        )
        for m in summary.models:
            print(
                f"{m.label:<15} | {m.observed_loss_rate * 100:7.3f}% | "
                f"{m.pct_runs_with_hold:11.2f}% | {m.mean_hold_all_ms:12.2f} ms | "
                f"{m.mean_hold_affected_ms:12.2f} ms | {int(m.max_hold_ms):5d} ms"
            )
        print()
        print(f"Saved study summary: {out_path}")
        return 0

    if args.validate_data is not None:
        if args.verify_golden:
            print("Error: --verify-golden can only be used with --suite standard.", file=sys.stderr)
            return 2
        csv_path = Path(args.validate_data)
        try:
            meas = validate_and_aggregate_csv(csv_path)
        except (FileNotFoundError, MeasurementValidationError, ValueError) as exc:
            print(f"Error: data validation failed: {exc}", file=sys.stderr)
            return 1

        ref_issues = verify_reference_cells(meas)
        print(f"Validated dataset: {meas.source_path}")
        print(f"SHA-256: {meas.sha256}")
        mean_loss_text = (
            "N/A" if meas.mean_valid_loss_pct is None else f"{meas.mean_valid_loss_pct:.4f}%"
        )
        print(
            f"Rows: {meas.total_rows} | Valid: {meas.valid_trials} | "
            f"Excluded: {meas.excluded_trials} | Peaks > 100 ms: {meas.peaks_above_100_ms_total} | "
            f"Mean valid loss: {mean_loss_text}"
        )
        print()
        print("Excluded trials (valid_owd == 0):")
        for ex in meas.exclusions:
            print(
                f"  - {ex.site} @ {ex.target_mbps} Mbps, trial {ex.trial}: "
                f"avg={ex.latency_avg_ms:.3f} ms, max={ex.latency_max_ms:.3f} ms ({ex.reason})"
            )
        print()
        print("Section 9 reference cells:")
        for q_idx, rate in ((1, 50), (5, 200), (5, 500)):
            cell = meas.cell(q_idx, rate)
            mean_s = (
                "No valid readings" if cell.mean_avg_ms is None else f"{cell.mean_avg_ms:.4f} ms"
            )
            max_s = "N/A" if cell.max_peak_ms is None else f"{cell.max_peak_ms:.3f} ms"
            print(
                f"  - {cell.site} @ {cell.target_mbps} Mbps: {cell.valid_count}/{cell.total_count} "
                f"valid, mean={mean_s}, peaks>100ms={cell.peaks_above_100_ms}/{cell.valid_count}, "
                f"highest={max_s}"
            )
        if ref_issues:
            print("Error: reference cell mismatch:", file=sys.stderr)
            for issue in ref_issues:
                print(f"  - {issue}", file=sys.stderr)
            return 1
        print("Reference cell check: PASSED")
        return 0

    if args.reopen is not None:
        if args.verify_golden:
            print("Error: --verify-golden can only be used with --suite standard.", file=sys.stderr)
            return 2
        reopen_id = str(args.reopen)
        try:
            loaded_runs, clean_ref = load_suite_or_run(reopen_id, db_path=args.db)
        except (FileNotFoundError, KeyError, ValueError) as exc:
            print(f"Error: could not reopen {reopen_id!r}: {exc}", file=sys.stderr)
            return 1

        out_dir = args.out if args.out is not None else _unused_artifact_dir("reopen", reopen_id)
        try:
            zip_path, counts = export_evidence_bundle(
                loaded_runs,
                out_dir,
                clean_reference=clean_ref,
            )
        except (FileExistsError, RuntimeError, OSError) as exc:
            print(f"Error: export failed: {exc}", file=sys.stderr)
            return 1

        _print_suite_summary(loaded_runs)
        print(f"Reopened from: {args.db} (no simulation performed)")
        print(
            f"Exported: {zip_path} "
            f"(messages={counts['messages']}, delivery_attempts={counts['delivery_attempts']}, "
            f"state_changes={counts['state_changes']}, checks={counts['checks']})"
        )
        return 0

    # Default or explicit --suite standard path.
    results = run_standard_suite()
    failed_runs = [r for r in results if r.receiver_verdict is not ReceiverVerdict.PASSED]

    _print_suite_summary(results)

    if failed_runs:
        for run in failed_runs:
            print(
                f"Error: independent verification failed for {run.settings.scenario.value} "
                f"({run.receiver_verdict.value}).",
                file=sys.stderr,
            )
        return 1
    print(f"Verification: PASSED (all {len(results)} runs verified independently)")

    if args.verify_golden:
        mismatches = compare_against_golden(results, args.golden)
        if mismatches:
            print("Error: golden fixture mismatch detected:", file=sys.stderr)
            for diff in mismatches:
                print(f"  - {diff}", file=sys.stderr)
            return 1
        print(f"Golden check: PASSED ({args.golden})")

    suite_id = results[0].suite_id or uuid.uuid4().hex
    if not args.no_save:
        try:
            save_suite(results, db_path=args.db, mode="local")
        except Exception as exc:
            print(f"Error: failed to save suite to {args.db}: {exc}", file=sys.stderr)
            return 1
        print(f"Database: {args.db}")

    out_dir = args.out if args.out is not None else _unused_artifact_dir("suite", suite_id)
    try:
        zip_path, counts = export_evidence_bundle(results, out_dir)
    except (FileExistsError, RuntimeError, OSError) as exc:
        print(f"Error: export failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Exported: {zip_path} "
        f"(messages={counts['messages']}, delivery_attempts={counts['delivery_attempts']}, "
        f"state_changes={counts['state_changes']}, checks={counts['checks']})"
    )
    print(f"Engine version: {ENGINE_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
