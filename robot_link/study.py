from __future__ import annotations

import json
import random
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from robot_link.engine import simulate
from robot_link.models import (
    ENGINE_VERSION,
    FIXED_SPEED_MM_S,
    LossPlan,
    Millimetres,
    Milliseconds,
    Scenario,
    Settings,
    require_int,
    require_positive_int,
)

DEFAULT_DURATION_MS: Final[Milliseconds] = Milliseconds(10_000)
DEFAULT_INTERVAL_MS: Final[Milliseconds] = Milliseconds(50)
DEFAULT_DELAY_MS: Final[Milliseconds] = Milliseconds(10)
DEFAULT_MAX_AGE_MS: Final[Milliseconds] = Milliseconds(100)
DEFAULT_TIMEOUT_MS: Final[Milliseconds] = Milliseconds(150)

DEFAULT_SWEEP_BURST_START: Final[int] = 90
DEFAULT_SWEEP_BURST_LENGTHS: Final[tuple[int, ...]] = tuple(range(0, 21))
DEFAULT_SWEEP_TIMEOUTS_MS: Final[tuple[Milliseconds, ...]] = tuple(
    Milliseconds(t) for t in range(100, 501, 50)
)

DEFAULT_STUDY_SEED: Final[int] = 387
DEFAULT_STUDY_RUNS: Final[int] = 10_000
DEFAULT_TARGET_LOSS_PROB: Final[float] = 0.05
STUDY_DRAW_ORDER: Final[str] = (
    "One initial state draw per trial, then emit current outcome before "
    "one transition draw after every command including the last."
)


@dataclass(frozen=True, slots=True)
class ToleranceCell:
    burst_length: int
    timeout_ms: Milliseconds
    command_count: int
    loss_pct: float
    simulated_gap_ms: Milliseconds
    simulated_hold_ms: Milliseconds
    expected_gap_ms: Milliseconds
    expected_hold_ms: Milliseconds
    tolerable_losses: int
    travel_before_hold_mm: Millimetres
    final_position_mm: Millimetres
    formula_matches: bool


@dataclass(frozen=True, slots=True)
class RandomModelSpec:
    model_id: str
    label: str
    mean_burst_length: float


STUDY_MODELS: Final[tuple[RandomModelSpec, ...]] = (
    RandomModelSpec("independent", "Independent", 1.0),
    RandomModelSpec("burst_mean_2", "Mean burst of 2", 2.0),
    RandomModelSpec("burst_mean_4", "Mean burst of 4", 4.0),
    RandomModelSpec("burst_mean_8", "Mean burst of 8", 8.0),
)


@dataclass(frozen=True, slots=True)
class RandomModelSummary:
    model_id: str
    label: str
    mean_burst_length: float
    trials: int
    observed_loss_rate: float
    runs_with_hold: int
    pct_runs_with_hold: float
    mean_hold_all_ms: float
    mean_hold_affected_ms: float
    max_hold_ms: Milliseconds
    example_trial_index: int | None
    example_dropped_seqs: tuple[int, ...]
    example_hold_ms: Milliseconds


@dataclass(frozen=True, slots=True)
class StudySummary:
    seed: int
    runs_per_model: int
    target_loss_prob: float
    duration_ms: Milliseconds
    interval_ms: Milliseconds
    delay_ms: Milliseconds
    max_age_ms: Milliseconds
    timeout_ms: Milliseconds
    command_count: int
    generator: str
    draw_order: str
    python_version: str
    engine_version: str
    exact_independent_hold_prob: float
    models: tuple[RandomModelSummary, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "seed": self.seed,
            "runs_per_model": self.runs_per_model,
            "target_loss_prob": self.target_loss_prob,
            "duration_ms": int(self.duration_ms),
            "interval_ms": int(self.interval_ms),
            "delay_ms": int(self.delay_ms),
            "max_age_ms": int(self.max_age_ms),
            "timeout_ms": int(self.timeout_ms),
            "command_count": self.command_count,
            "generator": self.generator,
            "draw_order": self.draw_order,
            "python_version": self.python_version,
            "engine_version": self.engine_version,
            "exact_independent_hold_prob": self.exact_independent_hold_prob,
            "models": [
                {
                    "model_id": m.model_id,
                    "label": m.label,
                    "mean_burst_length": m.mean_burst_length,
                    "trials": m.trials,
                    "observed_loss_rate": m.observed_loss_rate,
                    "runs_with_hold": m.runs_with_hold,
                    "pct_runs_with_hold": m.pct_runs_with_hold,
                    "mean_hold_all_ms": m.mean_hold_all_ms,
                    "mean_hold_affected_ms": m.mean_hold_affected_ms,
                    "max_hold_ms": int(m.max_hold_ms),
                    "example_trial_index": m.example_trial_index,
                    "example_dropped_seqs": list(m.example_dropped_seqs),
                    "example_hold_ms": int(m.example_hold_ms),
                }
                for m in self.models
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> StudySummary:
        raw_models = data.get("models")
        if not isinstance(raw_models, list):
            raise ValueError("Study summary JSON 'models' must be a list.")
        models_list: list[RandomModelSummary] = []
        for item in raw_models:
            if not isinstance(item, dict):
                raise ValueError("Model entry in study summary must be an object.")
            raw_drops = item.get("example_dropped_seqs", [])
            if not isinstance(raw_drops, list):
                raise ValueError("example_dropped_seqs must be a list.")
            ex_idx = item.get("example_trial_index")
            models_list.append(
                RandomModelSummary(
                    model_id=str(item["model_id"]),
                    label=str(item["label"]),
                    mean_burst_length=float(str(item["mean_burst_length"])),
                    trials=int(str(item["trials"])),
                    observed_loss_rate=float(str(item["observed_loss_rate"])),
                    runs_with_hold=int(str(item["runs_with_hold"])),
                    pct_runs_with_hold=float(str(item["pct_runs_with_hold"])),
                    mean_hold_all_ms=float(str(item["mean_hold_all_ms"])),
                    mean_hold_affected_ms=float(str(item["mean_hold_affected_ms"])),
                    max_hold_ms=Milliseconds(int(str(item["max_hold_ms"]))),
                    example_trial_index=None if ex_idx is None else int(str(ex_idx)),
                    example_dropped_seqs=tuple(int(str(x)) for x in raw_drops),
                    example_hold_ms=Milliseconds(int(str(item["example_hold_ms"]))),
                )
            )
        return cls(
            seed=int(str(data["seed"])),
            runs_per_model=int(str(data["runs_per_model"])),
            target_loss_prob=float(str(data["target_loss_prob"])),
            duration_ms=Milliseconds(int(str(data["duration_ms"]))),
            interval_ms=Milliseconds(int(str(data["interval_ms"]))),
            delay_ms=Milliseconds(int(str(data["delay_ms"]))),
            max_age_ms=Milliseconds(int(str(data["max_age_ms"]))),
            timeout_ms=Milliseconds(int(str(data["timeout_ms"]))),
            command_count=int(str(data["command_count"])),
            generator=str(data["generator"]),
            draw_order=str(data["draw_order"]),
            python_version=str(data["python_version"]),
            engine_version=str(data["engine_version"]),
            exact_independent_hold_prob=float(str(data["exact_independent_hold_prob"])),
            models=tuple(models_list),
        )


def interior_burst_expected(
    *,
    consecutive_losses: int,
    timeout_ms: Milliseconds,
    interval_ms: Milliseconds = DEFAULT_INTERVAL_MS,
) -> tuple[Milliseconds, Milliseconds, int]:
    """Closed-form Section 8 expectation for an interior burst under fixed delay.

    Returns `(gap_ms, hold_ms, tolerable_losses)`.
    """
    if isinstance(consecutive_losses, bool) or not isinstance(consecutive_losses, int):
        raise ValueError("consecutive_losses must be an integer.")
    if consecutive_losses < 0:
        raise ValueError("consecutive_losses must be non-negative.")
    gap = (consecutive_losses + 1) * int(interval_ms)
    hold = max(0, gap - int(timeout_ms))
    tolerable = (int(timeout_ms) // int(interval_ms)) - 1
    return (Milliseconds(gap), Milliseconds(hold), tolerable)


def run_tolerance_sweep(
    *,
    burst_lengths: Iterable[int] = DEFAULT_SWEEP_BURST_LENGTHS,
    timeouts_ms: Iterable[Milliseconds] = DEFAULT_SWEEP_TIMEOUTS_MS,
    burst_start: int = DEFAULT_SWEEP_BURST_START,
    duration_ms: Milliseconds = DEFAULT_DURATION_MS,
    interval_ms: Milliseconds = DEFAULT_INTERVAL_MS,
    delay_ms: Milliseconds = DEFAULT_DELAY_MS,
    max_age_ms: Milliseconds = DEFAULT_MAX_AGE_MS,
) -> tuple[ToleranceCell, ...]:
    """Simulate all (burst_length, timeout_ms) cells and compare against the closed-form rule."""
    cells: list[ToleranceCell] = []
    lengths_tuple = tuple(burst_lengths)
    timeouts_tuple = tuple(timeouts_ms)

    for timeout in timeouts_tuple:
        travel_mm = Millimetres((int(timeout) * FIXED_SPEED_MM_S) // 1_000)
        for burst_len in lengths_tuple:
            cfg = Settings(
                duration_ms=duration_ms,
                interval_ms=interval_ms,
                delay_ms=delay_ms,
                max_age_ms=max_age_ms,
                timeout_ms=timeout,
                speed_mm_s=FIXED_SPEED_MM_S,
                scenario=Scenario.BURST,
                loss_plan=LossPlan.SINGLE_BURST,
                burst_start=burst_start,
                burst_length=burst_len,
            )
            result = simulate(cfg, run_id=f"sweep-b{burst_len}-t{int(timeout)}")
            exp_gap, exp_hold, tolerable = interior_burst_expected(
                consecutive_losses=burst_len,
                timeout_ms=timeout,
                interval_ms=interval_ms,
            )
            sim_gap = (
                result.metrics.longest_gap_ms
                if result.metrics.longest_gap_ms is not None
                else Milliseconds(0)
            )
            sim_hold = result.metrics.hold_ms
            matches = sim_gap == exp_gap and sim_hold == exp_hold
            cells.append(
                ToleranceCell(
                    burst_length=burst_len,
                    timeout_ms=timeout,
                    command_count=cfg.command_count,
                    loss_pct=(burst_len / cfg.command_count) * 100.0,
                    simulated_gap_ms=sim_gap,
                    simulated_hold_ms=sim_hold,
                    expected_gap_ms=exp_gap,
                    expected_hold_ms=exp_hold,
                    tolerable_losses=tolerable,
                    travel_before_hold_mm=travel_mm,
                    final_position_mm=result.metrics.final_position_mm,
                    formula_matches=matches,
                )
            )
    return tuple(cells)


def exact_independent_hold_probability(
    *,
    loss_prob: float = DEFAULT_TARGET_LOSS_PROB,
    command_count: int = 200,
) -> float:
    """Compute exact probability of >=1 HOLD for independent loss at 50 ms cadence / 150 ms timeout.

    Tracks `(w, a, b, c)` = still waiting, or active with 0, 1, or 2 consecutive drops since
    the latest accepted command (Section 8). For p=0.05 and 200 commands this is 2.3132%.
    """
    w, a, b, c = 1.0, 0.0, 0.0, 0.0
    p = loss_prob
    q = 1.0 - p
    for _ in range(command_count):
        w, a, b, c = p * w, q * (w + a + b + c), p * a, p * b
    return 1.0 - (w + a + b + c)


def evaluate_drop_pattern_hold_ms(
    dropped_seqs: frozenset[int] | set[int],
    *,
    command_count: int = 200,
    duration_ms: int = 10_000,
    interval_ms: int = 50,
    delay_ms: int = 10,
    timeout_ms: int = 150,
) -> Milliseconds:
    """Compute exact total HOLD ms for a fixed-delay drop pattern (delay_ms <= max_age_ms).

    Matches `run_simulation()` identically while executing 40,000 trials in under a second.
    """
    prev_deadline: int | None = None
    hold_ms = 0
    for seq in range(command_count):
        if seq in dropped_seqs:
            continue
        arrival = seq * interval_ms + delay_ms
        if arrival >= duration_ms:
            break
        if prev_deadline is not None and arrival > prev_deadline:
            hold_ms += arrival - prev_deadline
        prev_deadline = arrival + timeout_ms

    if prev_deadline is not None and prev_deadline < duration_ms:
        hold_ms += duration_ms - prev_deadline
    return Milliseconds(hold_ms)


def draw_trial_drops(
    rng: random.Random,
    *,
    model: RandomModelSpec,
    target_loss_prob: float = DEFAULT_TARGET_LOSS_PROB,
    command_count: int = 200,
) -> tuple[int, ...]:
    """Draw one trial's dropped sequence IDs following Section 8's exact draw order."""
    in_bad = rng.random() < target_loss_prob
    is_independent = model.model_id == "independent"
    p_leave_bad = 1.0 / model.mean_burst_length
    p_enter_bad = target_loss_prob / (model.mean_burst_length * (1.0 - target_loss_prob))

    dropped: list[int] = []
    for seq in range(command_count):
        if in_bad:
            dropped.append(seq)
        u = rng.random()
        if is_independent:
            in_bad = u < target_loss_prob
        elif in_bad:
            in_bad = not (u < p_leave_bad)
        else:
            in_bad = u < p_enter_bad
    return tuple(dropped)


def run_random_model(
    model: RandomModelSpec,
    *,
    seed: int = DEFAULT_STUDY_SEED,
    runs: int = DEFAULT_STUDY_RUNS,
    target_loss_prob: float = DEFAULT_TARGET_LOSS_PROB,
    duration_ms: Milliseconds = DEFAULT_DURATION_MS,
    interval_ms: Milliseconds = DEFAULT_INTERVAL_MS,
    delay_ms: Milliseconds = DEFAULT_DELAY_MS,
    timeout_ms: Milliseconds = DEFAULT_TIMEOUT_MS,
) -> RandomModelSummary:
    """Run `runs` ten-second trials for one stochastic loss model starting a fresh Random(seed)."""
    require_int("seed", seed)
    require_positive_int("runs", runs)
    if not 0.0 < target_loss_prob < 1.0:
        raise ValueError(f"target_loss_prob must be in (0, 1), got {target_loss_prob}.")

    command_count = (int(duration_ms) - 1) // int(interval_ms) + 1
    rng = random.Random(seed)

    total_dropped = 0
    runs_with_hold = 0
    total_hold_ms = 0
    max_hold_ms = 0
    example_trial_index: int | None = None
    example_dropped: tuple[int, ...] = ()
    example_hold_ms = 0

    for trial_idx in range(runs):
        dropped = draw_trial_drops(
            rng,
            model=model,
            target_loss_prob=target_loss_prob,
            command_count=command_count,
        )
        total_dropped += len(dropped)
        hold = int(
            evaluate_drop_pattern_hold_ms(
                set(dropped),
                command_count=command_count,
                duration_ms=int(duration_ms),
                interval_ms=int(interval_ms),
                delay_ms=int(delay_ms),
                timeout_ms=int(timeout_ms),
            )
        )
        if hold > 0:
            runs_with_hold += 1
            total_hold_ms += hold
            if hold > max_hold_ms:
                max_hold_ms = hold
            if example_trial_index is None:
                example_trial_index = trial_idx
                example_dropped = dropped
                example_hold_ms = hold

    observed_loss_rate = total_dropped / (runs * command_count)
    pct_runs_with_hold = (runs_with_hold / runs) * 100.0
    mean_hold_all_ms = total_hold_ms / runs
    mean_hold_affected_ms = (total_hold_ms / runs_with_hold) if runs_with_hold > 0 else 0.0

    return RandomModelSummary(
        model_id=model.model_id,
        label=model.label,
        mean_burst_length=model.mean_burst_length,
        trials=runs,
        observed_loss_rate=observed_loss_rate,
        runs_with_hold=runs_with_hold,
        pct_runs_with_hold=pct_runs_with_hold,
        mean_hold_all_ms=mean_hold_all_ms,
        mean_hold_affected_ms=mean_hold_affected_ms,
        max_hold_ms=Milliseconds(max_hold_ms),
        example_trial_index=example_trial_index,
        example_dropped_seqs=example_dropped,
        example_hold_ms=Milliseconds(example_hold_ms),
    )


def run_stochastic_study(
    *,
    seed: int = DEFAULT_STUDY_SEED,
    runs: int = DEFAULT_STUDY_RUNS,
    target_loss_prob: float = DEFAULT_TARGET_LOSS_PROB,
    duration_ms: Milliseconds = DEFAULT_DURATION_MS,
    interval_ms: Milliseconds = DEFAULT_INTERVAL_MS,
    delay_ms: Milliseconds = DEFAULT_DELAY_MS,
    max_age_ms: Milliseconds = DEFAULT_MAX_AGE_MS,
    timeout_ms: Milliseconds = DEFAULT_TIMEOUT_MS,
) -> StudySummary:
    """Run all four Section 8 stochastic loss models using a fresh Random(seed) per model."""
    command_count = (int(duration_ms) - 1) // int(interval_ms) + 1
    summaries = tuple(
        run_random_model(
            spec,
            seed=seed,
            runs=runs,
            target_loss_prob=target_loss_prob,
            duration_ms=duration_ms,
            interval_ms=interval_ms,
            delay_ms=delay_ms,
            timeout_ms=timeout_ms,
        )
        for spec in STUDY_MODELS
    )
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    return StudySummary(
        seed=seed,
        runs_per_model=runs,
        target_loss_prob=target_loss_prob,
        duration_ms=duration_ms,
        interval_ms=interval_ms,
        delay_ms=delay_ms,
        max_age_ms=max_age_ms,
        timeout_ms=timeout_ms,
        command_count=command_count,
        generator="random.Random",
        draw_order=STUDY_DRAW_ORDER,
        python_version=py_ver,
        engine_version=ENGINE_VERSION,
        exact_independent_hold_prob=exact_independent_hold_probability(
            loss_prob=target_loss_prob,
            command_count=command_count,
        ),
        models=summaries,
    )


def save_study_summary(summary: StudySummary, path: Path) -> Path:
    """Write StudySummary to UTF-8 JSON with provenance."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def load_study_summary(path: Path) -> StudySummary:
    """Load a precomputed StudySummary JSON file."""
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Study summary JSON must be an object: {path}")
    return StudySummary.from_dict(raw)
