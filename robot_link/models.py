from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, NewType

ENGINE_VERSION: Final[str] = "0.1.0"
SCHEMA_VERSION: Final[int] = 1
FIXED_SPEED_MM_S: Final[int] = 1_000

Milliseconds = NewType("Milliseconds", int)
Millimetres = NewType("Millimetres", int)

_REQUIRED_SETTINGS_KEYS: Final[frozenset[str]] = frozenset(
    {
        "scenario",
        "loss_plan",
        "duration_ms",
        "interval_ms",
        "delay_ms",
        "max_age_ms",
        "timeout_ms",
        "speed_mm_s",
        "burst_start",
        "burst_length",
        "seed",
    }
)
_OPTIONAL_SETTINGS_KEYS: Final[frozenset[str]] = frozenset({"stall_release_ms"})


class Scenario(StrEnum):
    CLEAN = "clean"
    SCATTERED = "scattered"
    BURST = "burst"
    DELAY_STALL = "delay_stall"


class LossPlan(StrEnum):
    NONE = "none"
    FIXED_TEN = "fixed_ten"
    SINGLE_BURST = "single_burst"


class FaultKind(StrEnum):
    NONE = "none"
    DROP = "drop"
    DELAY_STALL = "delay_stall"
    DELAY = "delay"
    DUPLICATE = "duplicate"


class ReceiverState(StrEnum):
    WAITING = "WAITING"
    MOVING = "MOVING"
    HOLD = "HOLD"


class AttemptDecision(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    OUTSIDE_WINDOW = "outside_window"


class AttemptReason(StrEnum):
    ACCEPTED = "accepted"
    CLOCK_ERROR = "clock_error"
    TOO_OLD = "too_old"
    DUPLICATE_SEQ = "duplicate_seq"
    OUT_OF_ORDER = "out_of_order"
    OUTSIDE_WINDOW = "outside_window"


class TransitionReason(StrEnum):
    FIRST_ACCEPTED = "first_accepted"
    TIMEOUT = "timeout"
    RECOVERED = "recovered"


class CommandOutcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    LOST = "lost"
    OUTSIDE_WINDOW = "outside_window"


class LinkVerdict(StrEnum):
    MET = "Met"
    MISSED = "Missed"
    NO_CONNECTION = "No connection"


class ReceiverVerdict(StrEnum):
    UNCHECKED = "Unchecked"
    PASSED = "Passed"
    FAILED = "Failed"
    NO_MOTION_TO_ASSESS = "No motion to assess"


def require_int(field_name: str, value: object) -> int:
    """Validate that a runtime input is a strict int (rejecting bool and float)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer, got {type(value).__name__}.")
    return value


def require_positive_int(field_name: str, value: object) -> int:
    int_value = require_int(field_name, value)
    if int_value <= 0:
        raise ValueError(f"{field_name} must be positive, got {int_value}.")
    return int_value


def require_non_negative_int(field_name: str, value: object) -> int:
    int_value = require_int(field_name, value)
    if int_value < 0:
        raise ValueError(f"{field_name} must be non-negative, got {int_value}.")
    return int_value


def _parse_enum[EnumT: StrEnum](field_name: str, value: object, enum_cls: type[EnumT]) -> EnumT:
    if isinstance(value, enum_cls):
        return value
    if not isinstance(value, str):
        raise ValueError(
            f"{field_name} must be a {enum_cls.__name__} string, got {type(value).__name__}."
        )
    try:
        return enum_cls(value)
    except ValueError as exc:
        allowed = ", ".join(member.value for member in enum_cls)
        raise ValueError(f"{field_name} must be one of ({allowed}), got {value!r}.") from exc


@dataclass(frozen=True, slots=True)
class Settings:
    duration_ms: Milliseconds = Milliseconds(10_000)
    interval_ms: Milliseconds = Milliseconds(50)
    delay_ms: Milliseconds = Milliseconds(10)
    max_age_ms: Milliseconds = Milliseconds(100)
    timeout_ms: Milliseconds = Milliseconds(150)
    speed_mm_s: int = FIXED_SPEED_MM_S
    scenario: Scenario = Scenario.BURST
    loss_plan: LossPlan = LossPlan.FIXED_TEN
    burst_start: int = 90
    burst_length: int = 10
    seed: int | None = None
    stall_release_ms: Milliseconds | None = None

    def __post_init__(self) -> None:
        duration = require_positive_int("duration_ms", self.duration_ms)
        interval = require_positive_int("interval_ms", self.interval_ms)
        require_non_negative_int("delay_ms", self.delay_ms)
        require_non_negative_int("max_age_ms", self.max_age_ms)
        require_positive_int("timeout_ms", self.timeout_ms)

        speed = require_int("speed_mm_s", self.speed_mm_s)
        if speed != FIXED_SPEED_MM_S:
            raise ValueError(
                f"speed_mm_s must be fixed at {FIXED_SPEED_MM_S} mm/s for this release, "
                f"got {speed}."
            )

        if not isinstance(self.scenario, Scenario):
            raise ValueError(
                f"scenario must be a Scenario enum member, got {type(self.scenario).__name__}."
            )
        if not isinstance(self.loss_plan, LossPlan):
            raise ValueError(
                f"loss_plan must be a LossPlan enum member, got {type(self.loss_plan).__name__}."
            )

        command_count = (duration - 1) // interval + 1
        burst_start = require_non_negative_int("burst_start", self.burst_start)
        burst_length = require_non_negative_int("burst_length", self.burst_length)

        if burst_start >= command_count:
            raise ValueError(
                f"burst_start must be within 0..{command_count - 1}, got {burst_start}."
            )
        if burst_start + burst_length > command_count:
            raise ValueError(
                f"burst range [{burst_start}, {burst_start + burst_length}) "
                f"exceeds command count {command_count}."
            )

        if self.seed is not None:
            require_int("seed", self.seed)

        if self.stall_release_ms is not None:
            require_non_negative_int("stall_release_ms", self.stall_release_ms)
            if self.scenario is not Scenario.DELAY_STALL:
                raise ValueError("stall_release_ms is only valid when scenario is 'delay_stall'.")

        if self.scenario is Scenario.CLEAN:
            if self.loss_plan is not LossPlan.NONE:
                raise ValueError(
                    f"loss_plan must be 'none' for clean scenario, got {self.loss_plan.value!r}."
                )
            if burst_length != 0:
                raise ValueError(f"burst_length must be 0 for clean scenario, got {burst_length}.")

        if self.scenario is Scenario.DELAY_STALL:
            if self.loss_plan is not LossPlan.NONE:
                raise ValueError(
                    "loss_plan must be 'none' for delay_stall scenario, "
                    f"got {self.loss_plan.value!r}."
                )
            if burst_length < 1:
                raise ValueError(
                    f"burst_length must be at least 1 for delay_stall scenario, got {burst_length}."
                )

        if self.loss_plan is LossPlan.FIXED_TEN:
            if self.scenario not in (Scenario.SCATTERED, Scenario.BURST):
                raise ValueError(
                    "loss_plan 'fixed_ten' is only valid for 'scattered' or 'burst' scenarios, "
                    f"got {self.scenario.value!r}."
                )
            if command_count != 200:
                raise ValueError(
                    "loss_plan 'fixed_ten' requires the 200-command reference schedule, "
                    f"got {command_count} commands."
                )
            if burst_start != 90:
                raise ValueError(
                    f"burst_start must be 90 for loss_plan 'fixed_ten', got {burst_start}."
                )
            if not 1 <= burst_length <= 10:
                raise ValueError(
                    f"burst_length must be between 1 and 10 for loss_plan 'fixed_ten', "
                    f"got {burst_length}."
                )

    @property
    def command_count(self) -> int:
        return (self.duration_ms - 1) // self.interval_ms + 1

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Settings:
        keys = set(data.keys())
        missing = sorted(_REQUIRED_SETTINGS_KEYS - keys)
        if missing:
            raise ValueError(f"Missing required settings field(s): {', '.join(missing)}.")
        unknown = sorted(keys - (_REQUIRED_SETTINGS_KEYS | _OPTIONAL_SETTINGS_KEYS))
        if unknown:
            raise ValueError(f"Unknown settings field(s): {', '.join(unknown)}.")

        scenario = _parse_enum("scenario", data["scenario"], Scenario)
        loss_plan = _parse_enum("loss_plan", data["loss_plan"], LossPlan)
        duration_ms = Milliseconds(require_positive_int("duration_ms", data["duration_ms"]))
        interval_ms = Milliseconds(require_positive_int("interval_ms", data["interval_ms"]))
        delay_ms = Milliseconds(require_non_negative_int("delay_ms", data["delay_ms"]))
        max_age_ms = Milliseconds(require_non_negative_int("max_age_ms", data["max_age_ms"]))
        timeout_ms = Milliseconds(require_positive_int("timeout_ms", data["timeout_ms"]))
        speed_mm_s = require_int("speed_mm_s", data["speed_mm_s"])
        burst_start = require_non_negative_int("burst_start", data["burst_start"])
        burst_length = require_non_negative_int("burst_length", data["burst_length"])

        raw_seed = data["seed"]
        seed: int | None = None if raw_seed is None else require_int("seed", raw_seed)

        raw_stall = data.get("stall_release_ms")
        stall_release_ms: Milliseconds | None = (
            None
            if raw_stall is None
            else Milliseconds(require_non_negative_int("stall_release_ms", raw_stall))
        )

        return cls(
            duration_ms=duration_ms,
            interval_ms=interval_ms,
            delay_ms=delay_ms,
            max_age_ms=max_age_ms,
            timeout_ms=timeout_ms,
            speed_mm_s=speed_mm_s,
            scenario=scenario,
            loss_plan=loss_plan,
            burst_start=burst_start,
            burst_length=burst_length,
            seed=seed,
            stall_release_ms=stall_release_ms,
        )

    def to_dict(self) -> dict[str, int | str | None]:
        result: dict[str, int | str | None] = {
            "scenario": self.scenario.value,
            "loss_plan": self.loss_plan.value,
            "duration_ms": int(self.duration_ms),
            "interval_ms": int(self.interval_ms),
            "delay_ms": int(self.delay_ms),
            "max_age_ms": int(self.max_age_ms),
            "timeout_ms": int(self.timeout_ms),
            "speed_mm_s": self.speed_mm_s,
            "burst_start": self.burst_start,
            "burst_length": self.burst_length,
            "seed": self.seed,
        }
        if self.stall_release_ms is not None:
            result["stall_release_ms"] = int(self.stall_release_ms)
        return result


@dataclass(frozen=True, slots=True)
class Command:
    run_id: str
    seq: int
    sent_ms: Milliseconds
    speed_mm_s: int

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id must be a non-empty string.")
        require_non_negative_int("seq", self.seq)
        require_non_negative_int("sent_ms", self.sent_ms)
        speed = require_int("speed_mm_s", self.speed_mm_s)
        if speed != FIXED_SPEED_MM_S:
            raise ValueError(f"speed_mm_s must be fixed at {FIXED_SPEED_MM_S} mm/s, got {speed}.")


@dataclass(frozen=True, slots=True)
class PlannedSend:
    command: Command
    nominal_arrival_ms: Milliseconds
    fault: FaultKind
    scheduled_arrivals_ms: tuple[Milliseconds, ...]

    def __post_init__(self) -> None:
        require_non_negative_int("nominal_arrival_ms", self.nominal_arrival_ms)
        if not isinstance(self.scheduled_arrivals_ms, tuple):
            raise ValueError("scheduled_arrivals_ms must be an immutable tuple.")
        for idx, arr_ms in enumerate(self.scheduled_arrivals_ms):
            require_int(f"scheduled_arrivals_ms[{idx}]", arr_ms)


@dataclass(frozen=True, slots=True)
class IncomingArrival:
    run_id: str
    seq: int
    arrival_ms: Milliseconds

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id must be a non-empty string.")
        require_int("seq", self.seq)
        require_int("arrival_ms", self.arrival_ms)


@dataclass(frozen=True, slots=True)
class DeliveryAttempt:
    run_id: str
    seq: int
    attempt_no: int
    arrival_ms: Milliseconds
    age_ms: Milliseconds
    decision: AttemptDecision
    reason: AttemptReason

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id must be a non-empty string.")
        require_non_negative_int("seq", self.seq)
        require_positive_int("attempt_no", self.attempt_no)
        require_int("arrival_ms", self.arrival_ms)
        require_int("age_ms", self.age_ms)


@dataclass(frozen=True, slots=True)
class Transition:
    event_index: int
    at_ms: Milliseconds
    old_state: ReceiverState
    new_state: ReceiverState
    trigger_seq: int | None
    trigger_attempt_no: int | None
    position_mm: Millimetres
    reason: TransitionReason

    def __post_init__(self) -> None:
        require_non_negative_int("event_index", self.event_index)
        require_non_negative_int("at_ms", self.at_ms)
        if self.trigger_seq is not None:
            require_non_negative_int("trigger_seq", self.trigger_seq)
        if self.trigger_attempt_no is not None:
            require_positive_int("trigger_attempt_no", self.trigger_attempt_no)
        require_non_negative_int("position_mm", self.position_mm)


@dataclass(frozen=True, slots=True)
class StateInterval:
    state: ReceiverState
    start_ms: Milliseconds
    end_ms: Milliseconds
    start_position_mm: Millimetres
    end_position_mm: Millimetres
    open_at_end: bool = False

    def __post_init__(self) -> None:
        start = require_non_negative_int("start_ms", self.start_ms)
        end = require_non_negative_int("end_ms", self.end_ms)
        if end <= start:
            raise ValueError(f"StateInterval must satisfy end_ms > start_ms, got [{start}, {end}).")
        start_pos = require_non_negative_int("start_position_mm", self.start_position_mm)
        end_pos = require_non_negative_int("end_position_mm", self.end_position_mm)
        if end_pos < start_pos:
            raise ValueError(
                f"Position cannot decrease across an interval: {start_pos} -> {end_pos}."
            )

    @property
    def duration_ms(self) -> Milliseconds:
        return Milliseconds(self.end_ms - self.start_ms)


@dataclass(frozen=True, slots=True)
class RunDiagnostics:
    foreign_run_arrivals: int = 0
    unknown_seq_arrivals: int = 0

    def __post_init__(self) -> None:
        require_non_negative_int("foreign_run_arrivals", self.foreign_run_arrivals)
        require_non_negative_int("unknown_seq_arrivals", self.unknown_seq_arrivals)


@dataclass(frozen=True, slots=True)
class RunMetrics:
    command_count: int
    accepted_commands: int
    rejected_commands: int
    lost_commands: int
    outside_window_commands: int
    total_attempts: int
    accepted_attempts: int
    rejected_attempts: int
    outside_window_attempts: int
    waiting_ms: Milliseconds
    moving_ms: Milliseconds
    hold_ms: Milliseconds
    final_position_mm: Millimetres
    longest_gap_ms: Milliseconds | None
    startup_wait_ms: Milliseconds
    trailing_silence_ms: Milliseconds | None
    open_hold_at_end: bool
    motion_share: float
    continuity_after_startup: float | None
    hold_count: int
    loss_period_lengths: tuple[int, ...]
    loss_distances: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class CheckRecord:
    check_index: int
    requirement_id: str
    expected: str
    observed: str
    status: str
    explanation: str


@dataclass(frozen=True, slots=True)
class CheckResult:
    run_id: str
    passed: bool
    receiver_verdict: ReceiverVerdict
    checks: tuple[CheckRecord, ...]
    expected_intervals: tuple[tuple[ReceiverState, Milliseconds, Milliseconds, bool], ...]
    expected_hold_intervals: tuple[tuple[Milliseconds, Milliseconds, bool], ...]


@dataclass(frozen=True, slots=True)
class FrameEvent:
    at_ms: Milliseconds
    kind: str
    seq: int | None
    attempt_no: int | None
    detail: str


@dataclass(frozen=True, slots=True)
class ReplayFrame:
    cursor_ms: Milliseconds
    state: ReceiverState
    last_accepted_seq: int | None
    last_accepted_ms: Milliseconds | None
    time_since_acceptance_ms: Milliseconds | None
    remaining_timer_ms: Milliseconds
    position_mm: Millimetres
    visible_sends: tuple[PlannedSend, ...]
    visible_attempts: tuple[DeliveryAttempt, ...]
    visible_transitions: tuple[Transition, ...]
    events_at_cursor: tuple[FrameEvent, ...]
    dropped_so_far_seqs: tuple[int, ...]
    in_flight_stalled_seqs: tuple[int, ...]
    latest_event_summary: str


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    suite_id: str | None
    settings: Settings
    dropped_seqs: tuple[int, ...]
    planned_sends: tuple[PlannedSend, ...]
    attempts: tuple[DeliveryAttempt, ...]
    transitions: tuple[Transition, ...]
    intervals: tuple[StateInterval, ...]
    metrics: RunMetrics
    diagnostics: RunDiagnostics
    link_verdict: LinkVerdict
    receiver_verdict: ReceiverVerdict
    checks: tuple[CheckRecord, ...]
    created_at_utc: str
    source: str
    engine_version: str = ENGINE_VERSION
    parent_run_id: str | None = None
