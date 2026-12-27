from __future__ import annotations

import json
from pathlib import Path

from robot_link.models import (
    Command,
    FaultKind,
    LossPlan,
    Milliseconds,
    PlannedSend,
    Scenario,
    Settings,
)


def fixed_loss_plan(k: int) -> tuple[int, ...]:
    """Move ten dropped commands into a progressively longer cluster starting at #90."""
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 10:
        raise ValueError("Choose between 1 and 10 consecutive losses.")
    isolated = (10, 30, 50, 70, 110, 130, 150, 170, 190)
    cluster = tuple(range(90, 90 + k))
    return tuple(sorted(cluster + isolated[: 10 - k]))


def build_schedule(settings: Settings, run_id: str) -> tuple[Command, ...]:
    """Build the immutable command send schedule within the half-open window [0, duration_ms)."""
    commands: list[Command] = []
    seq = 0
    sent = 0
    while sent < settings.duration_ms:
        commands.append(
            Command(
                run_id=run_id,
                seq=seq,
                sent_ms=Milliseconds(sent),
                speed_mm_s=settings.speed_mm_s,
            )
        )
        seq += 1
        sent = seq * settings.interval_ms
    return tuple(commands)


def resolve_dropped_seqs(settings: Settings) -> tuple[int, ...]:
    """Expand configured drop settings into a sorted immutable tuple of dropped sequence IDs."""
    if settings.loss_plan is LossPlan.NONE:
        return ()
    if settings.loss_plan is LossPlan.FIXED_TEN:
        return fixed_loss_plan(settings.burst_length)
    return tuple(range(settings.burst_start, settings.burst_start + settings.burst_length))


def resolve_stall_release_ms(settings: Settings) -> Milliseconds:
    """Return the simultaneous release timestamp for a delay_stall scenario."""
    if settings.stall_release_ms is not None:
        return settings.stall_release_ms
    next_seq = settings.burst_start + settings.burst_length
    return Milliseconds(next_seq * settings.interval_ms + settings.delay_ms)


def build_send_plan(settings: Settings, run_id: str) -> tuple[PlannedSend, ...]:
    """Generate one PlannedSend per command, preserving injected drops and stalls."""
    commands = build_schedule(settings, run_id)
    dropped_set = frozenset(resolve_dropped_seqs(settings))

    if settings.scenario is Scenario.DELAY_STALL:
        stalled_set = frozenset(
            range(settings.burst_start, settings.burst_start + settings.burst_length)
        )
        release_ms = resolve_stall_release_ms(settings)
    else:
        stalled_set = frozenset()
        release_ms = Milliseconds(0)

    planned: list[PlannedSend] = []
    for cmd in commands:
        nominal = Milliseconds(cmd.sent_ms + settings.delay_ms)
        if cmd.seq in dropped_set:
            planned.append(
                PlannedSend(
                    command=cmd,
                    nominal_arrival_ms=nominal,
                    fault=FaultKind.DROP,
                    scheduled_arrivals_ms=(),
                )
            )
        elif cmd.seq in stalled_set:
            planned.append(
                PlannedSend(
                    command=cmd,
                    nominal_arrival_ms=nominal,
                    fault=FaultKind.DELAY_STALL,
                    scheduled_arrivals_ms=(release_ms,),
                )
            )
        else:
            planned.append(
                PlannedSend(
                    command=cmd,
                    nominal_arrival_ms=nominal,
                    fault=FaultKind.NONE,
                    scheduled_arrivals_ms=(nominal,),
                )
            )
    return tuple(planned)


def default_suite_settings() -> tuple[Settings, ...]:
    """Return the four Section 1 reference configurations in canonical comparison order."""
    return (
        Settings(
            scenario=Scenario.CLEAN,
            loss_plan=LossPlan.NONE,
            burst_start=90,
            burst_length=0,
        ),
        Settings(
            scenario=Scenario.SCATTERED,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=1,
        ),
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=10,
        ),
        Settings(
            scenario=Scenario.DELAY_STALL,
            loss_plan=LossPlan.NONE,
            burst_start=90,
            burst_length=10,
        ),
    )


def load_settings_json(path: Path) -> Settings:
    """Load and validate a Settings object from a UTF-8 JSON file."""
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Settings JSON must be an object, got {type(raw).__name__}.")
    return Settings.from_dict(raw)
