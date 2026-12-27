from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pandas as pd

from robot_link.engine import simulate
from robot_link.models import (
    AttemptDecision,
    LossPlan,
    Milliseconds,
    RunResult,
    Scenario,
    Settings,
)
from robot_link.verify import apply_verification

DEFAULT_DELIVERY_TARGET_MS: Final[Milliseconds] = Milliseconds(25)

REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    "qIdx",
    "target_Mbps",
    "trial",
    "valid_owd",
    "latency_avg_ms",
    "latency_max_ms",
    "loss_pct",
)

EXPECTED_SITES: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 6, 7)
EXPECTED_RATES_MBPS: Final[tuple[int, ...]] = (1, 10, 50, 100, 200, 500)
EXPECTED_TRIALS: Final[tuple[int, ...]] = (1, 2, 3, 4, 5)
EXPECTED_KEY_COUNT: Final[int] = (
    len(EXPECTED_SITES) * len(EXPECTED_RATES_MBPS) * len(EXPECTED_TRIALS)
)


class MeasurementValidationError(ValueError):
    """Raised when a published measurement CSV fails structural or type validation."""


@dataclass(frozen=True, slots=True)
class TrialRow:
    q_idx: int
    site: str
    target_mbps: int
    trial: int
    valid_owd: int
    latency_avg_ms: float
    latency_max_ms: float
    loss_pct: float


@dataclass(frozen=True, slots=True)
class ExcludedTrial:
    q_idx: int
    site: str
    target_mbps: int
    trial: int
    latency_avg_ms: float
    latency_max_ms: float
    loss_pct: float
    reason: str


@dataclass(frozen=True, slots=True)
class MeasurementCell:
    q_idx: int
    site: str
    target_mbps: int
    valid_count: int
    total_count: int
    mean_avg_ms: float | None
    max_peak_ms: float | None
    peaks_above_100_ms: int

    @property
    def display_mean(self) -> str:
        if self.mean_avg_ms is None:
            return "No valid readings"
        return f"{self.mean_avg_ms:.2f} ms ({self.valid_count}/{self.total_count})"


@dataclass(frozen=True, slots=True)
class MeasurementSummary:
    source_path: str
    sha256: str
    total_rows: int
    valid_trials: int
    excluded_trials: int
    peaks_above_100_ms_total: int
    mean_valid_loss_pct: float | None
    rows: tuple[TrialRow, ...]
    exclusions: tuple[ExcludedTrial, ...]
    cells: tuple[MeasurementCell, ...]

    def cell(self, q_idx: int, target_mbps: int) -> MeasurementCell:
        for item in self.cells:
            if item.q_idx == q_idx and item.target_mbps == target_mbps:
                return item
        raise KeyError(f"No cell found for Q{q_idx} at {target_mbps} Mbps.")

    def trials_for_cell(self, q_idx: int, target_mbps: int) -> tuple[TrialRow, ...]:
        return tuple(r for r in self.rows if r.q_idx == q_idx and r.target_mbps == target_mbps)


@dataclass(frozen=True, slots=True)
class FixedDelayFollowupRun:
    site: str
    target_mbps: int
    measured_mean_ms: float
    rounded_delay_ms: Milliseconds
    delivery_target_ms: Milliseconds
    commands_meeting_target: int
    commands_missing_target: int
    result: RunResult


def _parse_strict_int(value: object, *, field: str, row_num: int) -> int:
    if pd.isna(value) or isinstance(value, bool):
        raise MeasurementValidationError(
            f"Row {row_num}, field '{field}': missing or boolean integer value."
        )
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise MeasurementValidationError(
                f"Row {row_num}, field '{field}': expected integer, got {value!r}."
            )
        return int(value)
    try:
        parsed = float(str(value).strip())
    except ValueError as exc:
        raise MeasurementValidationError(
            f"Row {row_num}, field '{field}': expected integer, got {value!r}."
        ) from exc
    if not math.isfinite(parsed) or not parsed.is_integer():
        raise MeasurementValidationError(
            f"Row {row_num}, field '{field}': expected integer, got {value!r}."
        )
    return int(parsed)


def _parse_finite_float(value: object, *, field: str, row_num: int) -> float:
    if pd.isna(value) or isinstance(value, bool):
        raise MeasurementValidationError(
            f"Row {row_num}, field '{field}': missing or invalid numeric value."
        )
    try:
        parsed = float(str(value).strip()) if isinstance(value, str) else float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise MeasurementValidationError(
            f"Row {row_num}, field '{field}': expected numeric value, got {value!r}."
        ) from exc
    if not math.isfinite(parsed):
        raise MeasurementValidationError(
            f"Row {row_num}, field '{field}': non-finite value {value!r}."
        )
    return parsed


def validate_and_aggregate_csv(csv_path: Path) -> MeasurementSummary:
    """Validate a TU Wien 5G latency trials CSV with pandas and aggregate all 42 cells."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Measurement CSV not found: {csv_path}")

    raw_bytes = csv_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest().upper()

    df = pd.read_csv(csv_path)

    # 1. Required fields check (exact user-facing message for missing fields).
    for col in REQUIRED_COLUMNS:
        if col not in df.columns:
            raise MeasurementValidationError(f"The file is missing {col}. No rows were imported.")

    # 2. Row-by-row type, missingness, finite, flag, and key validation.
    parsed_rows: list[TrialRow] = []
    seen_keys: set[tuple[int, int, int]] = set()
    duplicate_keys: list[tuple[int, int, int]] = []

    for idx, record in enumerate(df.to_dict(orient="records"), start=1):
        q_idx = _parse_strict_int(record["qIdx"], field="qIdx", row_num=idx)
        target_mbps = _parse_strict_int(record["target_Mbps"], field="target_Mbps", row_num=idx)
        trial = _parse_strict_int(record["trial"], field="trial", row_num=idx)
        valid_owd = _parse_strict_int(record["valid_owd"], field="valid_owd", row_num=idx)
        avg_ms = _parse_finite_float(record["latency_avg_ms"], field="latency_avg_ms", row_num=idx)
        max_ms = _parse_finite_float(record["latency_max_ms"], field="latency_max_ms", row_num=idx)
        loss_pct = _parse_finite_float(record["loss_pct"], field="loss_pct", row_num=idx)

        if valid_owd not in (0, 1):
            raise MeasurementValidationError(
                f"Row {idx}, field 'valid_owd': must be 0 or 1, got {valid_owd}."
            )
        if q_idx not in EXPECTED_SITES:
            raise MeasurementValidationError(
                f"Row {idx}, field 'qIdx': must be in 1..7, got {q_idx}."
            )
        if target_mbps not in EXPECTED_RATES_MBPS:
            raise MeasurementValidationError(
                f"Row {idx}, field 'target_Mbps': unexpected rate {target_mbps}."
            )
        if trial not in EXPECTED_TRIALS:
            raise MeasurementValidationError(
                f"Row {idx}, field 'trial': must be in 1..5, got {trial}."
            )

        key = (q_idx, target_mbps, trial)
        if key in seen_keys:
            duplicate_keys.append(key)
        seen_keys.add(key)

        # Separate valid_owd == 0 BEFORE physical plausibility checks on valid delay readings.
        if valid_owd == 1:
            if avg_ms < 0.0:
                raise MeasurementValidationError(
                    f"Row {idx}, field 'latency_avg_ms': negative valid delay {avg_ms}."
                )
            if max_ms < 0.0:
                raise MeasurementValidationError(
                    f"Row {idx}, field 'latency_max_ms': negative valid peak {max_ms}."
                )
            if max_ms < avg_ms:
                raise MeasurementValidationError(
                    f"Row {idx}: valid latency_max_ms ({max_ms}) < latency_avg_ms ({avg_ms})."
                )
            if not 0.0 <= loss_pct <= 100.0:
                raise MeasurementValidationError(
                    f"Row {idx}, field 'loss_pct': out of [0, 100] range ({loss_pct})."
                )

        parsed_rows.append(
            TrialRow(
                q_idx=q_idx,
                site=f"Q{q_idx}",
                target_mbps=target_mbps,
                trial=trial,
                valid_owd=valid_owd,
                latency_avg_ms=avg_ms,
                latency_max_ms=max_ms,
                loss_pct=loss_pct,
            )
        )

    # 3. Uniqueness AND completeness of the 210 Cartesian keys.
    if duplicate_keys:
        sample = ", ".join(f"(Q{q}, {r} Mbps, trial {t})" for q, r, t in duplicate_keys[:5])
        raise MeasurementValidationError(
            f"Duplicate (qIdx, target_Mbps, trial) key(s) found: {sample}. No rows were imported."
        )

    expected_keys = {
        (q, r, t) for q in EXPECTED_SITES for r in EXPECTED_RATES_MBPS for t in EXPECTED_TRIALS
    }
    missing_keys = sorted(expected_keys - seen_keys)
    if missing_keys:
        sample = ", ".join(f"(Q{q}, {r} Mbps, trial {t})" for q, r, t in missing_keys[:5])
        raise MeasurementValidationError(
            f"Missing {len(missing_keys)} Cartesian combination(s) (e.g. {sample}). "
            "No rows were imported."
        )

    # 4. Separate exclusions and aggregate all 42 (site, rate) cells.
    exclusions: list[ExcludedTrial] = []
    valid_rows: list[TrialRow] = []
    for row in parsed_rows:
        if row.valid_owd == 0:
            exclusions.append(
                ExcludedTrial(
                    q_idx=row.q_idx,
                    site=row.site,
                    target_mbps=row.target_mbps,
                    trial=row.trial,
                    latency_avg_ms=row.latency_avg_ms,
                    latency_max_ms=row.latency_max_ms,
                    loss_pct=row.loss_pct,
                    reason="valid_owd == 0 (authors' clock-offset / wraparound exclusion flag)",
                )
            )
        else:
            valid_rows.append(row)

    cells: list[MeasurementCell] = []
    for q_idx in EXPECTED_SITES:
        for rate in EXPECTED_RATES_MBPS:
            cell_all = [r for r in parsed_rows if r.q_idx == q_idx and r.target_mbps == rate]
            cell_valid = [r for r in cell_all if r.valid_owd == 1]
            if not cell_valid:
                cells.append(
                    MeasurementCell(
                        q_idx=q_idx,
                        site=f"Q{q_idx}",
                        target_mbps=rate,
                        valid_count=0,
                        total_count=len(cell_all),
                        mean_avg_ms=None,
                        max_peak_ms=None,
                        peaks_above_100_ms=0,
                    )
                )
            else:
                mean_avg = sum(r.latency_avg_ms for r in cell_valid) / len(cell_valid)
                max_peak = max(r.latency_max_ms for r in cell_valid)
                peaks_over_100 = sum(1 for r in cell_valid if r.latency_max_ms > 100.0)
                cells.append(
                    MeasurementCell(
                        q_idx=q_idx,
                        site=f"Q{q_idx}",
                        target_mbps=rate,
                        valid_count=len(cell_valid),
                        total_count=len(cell_all),
                        mean_avg_ms=mean_avg,
                        max_peak_ms=max_peak,
                        peaks_above_100_ms=peaks_over_100,
                    )
                )

    peaks_total = sum(1 for r in valid_rows if r.latency_max_ms > 100.0)
    mean_loss = sum(r.loss_pct for r in valid_rows) / len(valid_rows) if valid_rows else None

    return MeasurementSummary(
        source_path=str(csv_path),
        sha256=sha256,
        total_rows=len(parsed_rows),
        valid_trials=len(valid_rows),
        excluded_trials=len(exclusions),
        peaks_above_100_ms_total=peaks_total,
        mean_valid_loss_pct=mean_loss,
        rows=tuple(parsed_rows),
        exclusions=tuple(exclusions),
        cells=tuple(cells),
    )


def verify_reference_cells(summary: MeasurementSummary) -> list[str]:
    """Verify the Section 9 published reference values and counts, returning any mismatches."""
    issues: list[str] = []
    if summary.total_rows != 210:
        issues.append(f"total_rows expected 210 != observed {summary.total_rows}")
    if summary.valid_trials != 207:
        issues.append(f"valid_trials expected 207 != observed {summary.valid_trials}")
    if summary.excluded_trials != 3:
        issues.append(f"excluded_trials expected 3 != observed {summary.excluded_trials}")
    if summary.peaks_above_100_ms_total != 169:
        issues.append(
            f"peaks_above_100_ms_total expected 169 != observed {summary.peaks_above_100_ms_total}"
        )

    expected_cells = (
        (1, 50, 2, 14.2395, None, None),
        (5, 200, 5, 15.2628, 4, 502.663),
        (5, 500, 5, 35.6446, 5, 413.467),
    )
    for q_idx, rate, exp_valid, exp_mean, exp_peaks, exp_max in expected_cells:
        c = summary.cell(q_idx, rate)
        if c.valid_count != exp_valid:
            issues.append(
                f"Q{q_idx} {rate} Mbps valid_count expected {exp_valid} != {c.valid_count}"
            )
        if c.mean_avg_ms is None or not math.isclose(c.mean_avg_ms, exp_mean, abs_tol=1e-4):
            issues.append(f"Q{q_idx} {rate} Mbps mean expected {exp_mean} != {c.mean_avg_ms}")
        if exp_peaks is not None and c.peaks_above_100_ms != exp_peaks:
            issues.append(
                f"Q{q_idx} {rate} Mbps peaks>100ms expected {exp_peaks} != {c.peaks_above_100_ms}"
            )
        if exp_max is not None and (
            c.max_peak_ms is None or not math.isclose(c.max_peak_ms, exp_max, abs_tol=1e-3)
        ):
            issues.append(f"Q{q_idx} {rate} Mbps max_peak expected {exp_max} != {c.max_peak_ms}")
    return issues


def simulate_slow_link_followup(
    summary: MeasurementSummary,
    *,
    delivery_target_ms: Milliseconds = DEFAULT_DELIVERY_TARGET_MS,
) -> tuple[FixedDelayFollowupRun, FixedDelayFollowupRun]:
    """Run Section 9's optional Q5 200 Mbps (15 ms) vs 500 Mbps (36 ms) fixed-delay comparison."""
    runs: list[FixedDelayFollowupRun] = []
    for rate in (200, 500):
        cell = summary.cell(5, rate)
        if cell.mean_avg_ms is None:
            raise ValueError(f"Q5 at {rate} Mbps has no valid readings.")
        rounded_ms = Milliseconds(round(cell.mean_avg_ms))
        cfg = Settings(
            delay_ms=rounded_ms,
            scenario=Scenario.CLEAN,
            loss_plan=LossPlan.NONE,
            burst_start=90,
            burst_length=0,
        )
        result = apply_verification(simulate(cfg, run_id=f"measured-q5-{rate}mbps"))
        meeting = sum(
            1
            for att in result.attempts
            if att.decision is AttemptDecision.ACCEPTED and att.age_ms <= delivery_target_ms
        )
        missing = sum(
            1
            for att in result.attempts
            if att.decision is AttemptDecision.ACCEPTED and att.age_ms > delivery_target_ms
        )
        runs.append(
            FixedDelayFollowupRun(
                site="Q5",
                target_mbps=rate,
                measured_mean_ms=cell.mean_avg_ms,
                rounded_delay_ms=rounded_ms,
                delivery_target_ms=delivery_target_ms,
                commands_meeting_target=meeting,
                commands_missing_target=missing,
                result=result,
            )
        )
    return (runs[0], runs[1])
