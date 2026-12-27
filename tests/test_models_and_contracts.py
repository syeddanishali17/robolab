from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

import run_suite
from robot_link import (
    Command,
    DeliveryAttempt,
    LossPlan,
    Millimetres,
    Milliseconds,
    PlannedSend,
    Scenario,
    Settings,
    Transition,
    fixed_loss_plan,
    load_settings_json,
    remaining_ms,
    simulate,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PURE_ENGINE_MODULES = frozenset(
    {
        "models.py",
        "network.py",
        "receiver.py",
        "engine.py",
        "metrics.py",
        "frames.py",
        "verify.py",
        "report.py",
        "study.py",
    }
)


def _valid_settings_dict() -> dict[str, object]:
    return {
        "scenario": "burst",
        "loss_plan": "fixed_ten",
        "duration_ms": 10_000,
        "interval_ms": 50,
        "delay_ms": 10,
        "max_age_ms": 100,
        "timeout_ms": 150,
        "speed_mm_s": 1_000,
        "burst_start": 90,
        "burst_length": 10,
        "seed": None,
    }


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("duration_ms", 0),
        ("duration_ms", -100),
        ("duration_ms", True),
        ("duration_ms", 10_000.0),
        ("interval_ms", 0),
        ("interval_ms", -50),
        ("interval_ms", False),
        ("interval_ms", 50.5),
        ("delay_ms", -1),
        ("delay_ms", True),
        ("delay_ms", 10.0),
        ("max_age_ms", -1),
        ("max_age_ms", False),
        ("max_age_ms", 100.5),
        ("timeout_ms", 0),
        ("timeout_ms", -150),
        ("timeout_ms", True),
        ("timeout_ms", 150.0),
        ("speed_mm_s", 500),
        ("speed_mm_s", 2_000),
        ("speed_mm_s", True),
        ("speed_mm_s", 1_000.0),
        ("burst_start", -1),
        ("burst_start", 200),
        ("burst_start", 89),  # fixed_ten requires burst_start == 90
        ("burst_start", False),
        ("burst_length", 0),  # fixed_ten requires 1..10
        ("burst_length", 11),
        ("burst_length", True),
        ("seed", True),
        ("seed", 3.14),
        ("scenario", "unknown"),
        ("loss_plan", "random"),
    ],
)
def test_settings_from_dict_rejects_invalid_inputs(field: str, bad_value: object) -> None:
    payload = _valid_settings_dict()
    payload[field] = bad_value
    with pytest.raises(ValueError, match=field):
        Settings.from_dict(payload)


def test_settings_rejects_missing_and_unknown_keys() -> None:
    missing_payload = _valid_settings_dict()
    del missing_payload["timeout_ms"]
    with pytest.raises(ValueError, match="timeout_ms"):
        Settings.from_dict(missing_payload)

    unknown_payload = _valid_settings_dict()
    unknown_payload["extra_knob"] = 42
    with pytest.raises(ValueError, match="extra_knob"):
        Settings.from_dict(unknown_payload)


def test_settings_rejects_burst_outside_sequence_range() -> None:
    with pytest.raises(ValueError, match="exceeds command count"):
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=195,
            burst_length=6,
        )


def test_fixed_loss_plan_rejects_invalid_k() -> None:
    for bad in (0, 11, -1, True, False, 3.0):
        bad_any: Any = bad
        with pytest.raises(ValueError):
            fixed_loss_plan(bad_any)


def test_remaining_ms_floors_at_zero() -> None:
    assert remaining_ms(Milliseconds(4_610), Milliseconds(4_460)) == Milliseconds(150)
    assert remaining_ms(Milliseconds(4_610), Milliseconds(4_610)) == Milliseconds(0)
    assert remaining_ms(Milliseconds(4_610), Milliseconds(4_700)) == Milliseconds(0)


def test_core_dataclasses_are_frozen_and_use_tuples() -> None:
    settings = load_settings_json(REPO_ROOT / "scenarios" / "default.json")
    result = simulate(settings, run_id="contract-check")

    assert isinstance(result.dropped_seqs, tuple)
    assert isinstance(result.planned_sends, tuple)
    assert isinstance(result.attempts, tuple)
    assert isinstance(result.transitions, tuple)
    assert isinstance(result.intervals, tuple)
    assert isinstance(result.checks, tuple)
    assert isinstance(result.planned_sends[0].scheduled_arrivals_ms, tuple)

    cmd: Command = result.planned_sends[0].command
    planned: PlannedSend = result.planned_sends[0]
    attempt: DeliveryAttempt = result.attempts[0]
    transition: Transition = result.transitions[0]

    for obj, attr, value in (
        (settings, "timeout_ms", Milliseconds(200)),
        (cmd, "seq", 999),
        (planned, "scheduled_arrivals_ms", ()),
        (attempt, "attempt_no", 2),
        (transition, "position_mm", Millimetres(0)),
        (result, "run_id", "mutated"),
    ):
        obj_any: Any = obj
        with pytest.raises(FrozenInstanceError):
            setattr(obj_any, attr, value)


def test_robot_link_package_has_zero_forbidden_imports() -> None:
    """Contract: zero streamlit in robot_link; pandas in measurements; sqlite3 in storage."""
    package_dir = REPO_ROOT / "robot_link"
    py_files = sorted(package_dir.rglob("*.py"))
    assert len(py_files) >= 10

    found_forbidden: list[tuple[str, str]] = []
    for py_file in py_files:
        if py_file.name in PURE_ENGINE_MODULES:
            forbidden = frozenset({"streamlit", "pandas", "sqlite3"})
        elif py_file.name == "storage.py":
            forbidden = frozenset({"streamlit", "pandas"})
        elif py_file.name == "measurements.py":
            forbidden = frozenset({"streamlit", "sqlite3"})
        else:
            forbidden = frozenset({"streamlit", "pandas"})
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_module = alias.name.split(".")[0]
                    if top_module in forbidden:
                        found_forbidden.append((py_file.name, top_module))
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                top_module = node.module.split(".")[0]
                if top_module in forbidden:
                    found_forbidden.append((py_file.name, top_module))

    assert found_forbidden == []


def test_run_suite_cli_standard_and_stage_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "cli.sqlite3"
    out_dir = tmp_path / "suite-out"
    exit_code = run_suite.main(
        [
            "--suite",
            "standard",
            "--verify-golden",
            "--db",
            str(db_path),
            "--out",
            str(out_dir),
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    for expected_fragment in (
        "Clean",
        "Scattered loss",
        "Burst loss",
        "Delay stall",
        "400 ms",
        "9.99 m",
        "9.59 m",
        "Passed",
        "Golden check: PASSED",
    ):
        assert expected_fragment in captured.out

    # Stage 4 CLI actions succeed cleanly.
    val_rc = run_suite.main(
        ["--validate-data", str(REPO_ROOT / "data" / "latency_trials_raw_210.csv")]
    )
    val_out = capsys.readouterr().out
    assert val_rc == 0
    assert "Reference cell check: PASSED" in val_out

    study_out_json = tmp_path / "study.json"
    study_rc = run_suite.main(
        ["--study", "--seed", "387", "--runs", "200", "--out", str(study_out_json)]
    )
    study_out = capsys.readouterr().out
    assert study_rc == 0
    assert "2.3132%" in study_out
    assert study_out_json.exists()

    # Invalid arguments and missing reopen IDs exit non-zero.
    for invalid_argv in (
        ["--study", "--verify-golden"],
        ["--reopen", "missing-suite-id", "--db", str(db_path), "--out", str(tmp_path / "missing")],
        ["--validate-data", str(tmp_path / "does-not-exist.csv")],
    ):
        assert run_suite.main(invalid_argv) != 0
