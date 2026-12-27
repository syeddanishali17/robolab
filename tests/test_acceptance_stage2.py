from __future__ import annotations

import csv
import io
import json
import sqlite3
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import NoReturn

import pytest

import robot_link.engine as engine_module
import robot_link.network as network_module
import robot_link.receiver as receiver_module
from robot_link import (
    EVIDENCE_FILENAMES,
    AttemptDecision,
    AttemptReason,
    FaultKind,
    LossPlan,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    ReceiverVerdict,
    RunResult,
    Scenario,
    Settings,
    StateInterval,
    Transition,
    apply_verification,
    build_evidence_files,
    build_evidence_zip_bytes,
    build_send_plan,
    compare_against_golden,
    default_suite_settings,
    export_evidence_bundle,
    load_run,
    load_suite,
    load_suite_or_run,
    normalize_run,
    render_opening_paragraph,
    run_simulation,
    save_run,
    save_suite,
    simulate,
    validate_evidence_zip,
    verify,
)
from robot_link.storage import connect, init_schema

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN_PATH = REPO_ROOT / "tests" / "fixtures" / "standard_suite_golden.json"


def _verified_standard_suite(
    suite_id: str,
    created_at_utc: str = "2026-12-27T15:30:00+00:00",
    run_prefix: str | None = None,
) -> tuple[RunResult, ...]:
    prefix = run_prefix if run_prefix is not None else suite_id
    runs: list[RunResult] = []
    for settings in default_suite_settings():
        raw = simulate(
            settings,
            run_id=f"{prefix}-{settings.scenario.value}",
            suite_id=suite_id,
            created_at_utc=created_at_utc,
        )
        runs.append(apply_verification(raw))
    return tuple(runs)


def test_e12_shifted_hold_fails_independent_verification(tmp_path: Path) -> None:
    """E12: Shift a saved HOLD by 50 ms without changing duration -> verifier flags both ends."""
    burst = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.FIXED_TEN,
            burst_start=90,
            burst_length=10,
        ),
        run_id="e12-burst",
        created_at_utc="2026-12-27T15:30:00+00:00",
    )
    valid_check = verify(burst)
    assert valid_check.passed is True
    assert valid_check.receiver_verdict is ReceiverVerdict.PASSED
    # Verify original RunResult was not mutated.
    assert burst.receiver_verdict is ReceiverVerdict.UNCHECKED
    assert burst.checks == ()

    # Construct a trace whose HOLD is shifted +50 ms ([4,660, 5,060)) while keeping 400 ms total.
    shifted_transitions = (
        burst.transitions[0],
        Transition(
            event_index=1,
            at_ms=Milliseconds(4_660),
            old_state=ReceiverState.MOVING,
            new_state=ReceiverState.HOLD,
            trigger_seq=None,
            trigger_attempt_no=None,
            position_mm=Millimetres(4_650),
            reason=burst.transitions[1].reason,
        ),
        Transition(
            event_index=2,
            at_ms=Milliseconds(5_060),
            old_state=ReceiverState.HOLD,
            new_state=ReceiverState.MOVING,
            trigger_seq=100,
            trigger_attempt_no=1,
            position_mm=Millimetres(4_650),
            reason=burst.transitions[2].reason,
        ),
    )
    shifted_intervals = (
        burst.intervals[0],
        StateInterval(
            state=ReceiverState.MOVING,
            start_ms=Milliseconds(10),
            end_ms=Milliseconds(4_660),
            start_position_mm=Millimetres(0),
            end_position_mm=Millimetres(4_650),
            open_at_end=False,
        ),
        StateInterval(
            state=ReceiverState.HOLD,
            start_ms=Milliseconds(4_660),
            end_ms=Milliseconds(5_060),
            start_position_mm=Millimetres(4_650),
            end_position_mm=Millimetres(4_650),
            open_at_end=False,
        ),
        StateInterval(
            state=ReceiverState.MOVING,
            start_ms=Milliseconds(5_060),
            end_ms=Milliseconds(10_000),
            start_position_mm=Millimetres(4_650),
            end_position_mm=Millimetres(9_590),
            open_at_end=False,
        ),
    )
    shifted_burst = replace(
        burst,
        transitions=shifted_transitions,
        intervals=shifted_intervals,
    )
    assert shifted_burst.metrics.hold_ms == Milliseconds(400)
    assert shifted_burst.metrics.moving_ms == Milliseconds(9_590)
    assert shifted_burst.metrics.final_position_mm == Millimetres(9_590)

    # Save and reload the shifted trace through SQLite so E12 exercises saved state too.
    db_path = tmp_path / "e12.sqlite3"
    save_run(shifted_burst, db_path=db_path)
    reloaded_shifted = load_run(shifted_burst.run_id, db_path=db_path)

    failed_check = verify(reloaded_shifted)
    assert failed_check.passed is False
    assert failed_check.receiver_verdict is ReceiverVerdict.FAILED

    hold_check = next(c for c in failed_check.checks if c.requirement_id == "hold_intervals")
    assert hold_check.status == "Failed"
    assert "4610" in hold_check.explanation
    assert "4660" in hold_check.explanation
    assert "5010" in hold_check.explanation
    assert "5060" in hold_check.explanation

    intervals_check = next(c for c in failed_check.checks if c.requirement_id == "state_intervals")
    assert intervals_check.status == "Failed"
    transitions_check = next(c for c in failed_check.checks if c.requirement_id == "transitions")
    assert transitions_check.status == "Failed"


def test_verify_silent_run_and_all_edge_traces() -> None:
    """Section 1 & 4: Silent run gets No motion to assess + WAITING check; active runs pass."""
    silent = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=0,
            burst_length=200,
        ),
        run_id="silent-verify",
    )
    silent_check = verify(silent)
    assert silent_check.passed is True
    assert silent_check.receiver_verdict is ReceiverVerdict.NO_MOTION_TO_ASSESS
    motion_chk = next(c for c in silent_check.checks if c.requirement_id == "motion_intervals")
    waiting_chk = next(c for c in silent_check.checks if c.requirement_id == "silent_waiting")
    assert motion_chk.status == "No motion to assess"
    assert waiting_chk.status == "Passed"

    # Tampered silent run that claims MOVING must fail silent_waiting.
    tampered_silent = replace(
        silent,
        intervals=(
            StateInterval(
                state=ReceiverState.MOVING,
                start_ms=Milliseconds(0),
                end_ms=Milliseconds(10_000),
                start_position_mm=Millimetres(0),
                end_position_mm=Millimetres(0),
            ),
        ),
    )
    bad_silent_check = verify(tampered_silent)
    assert bad_silent_check.passed is False
    assert bad_silent_check.receiver_verdict is ReceiverVerdict.FAILED

    # Active scenarios including open HOLD, leading/trailing drops, and zero delay all pass.
    for cfg in (
        *default_suite_settings(),
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=90,
            burst_length=110,
        ),
        Settings(
            scenario=Scenario.BURST, loss_plan=LossPlan.SINGLE_BURST, burst_start=0, burst_length=3
        ),
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=197,
            burst_length=3,
        ),
        Settings(
            delay_ms=Milliseconds(0),
            scenario=Scenario.CLEAN,
            loss_plan=LossPlan.NONE,
            burst_start=0,
            burst_length=0,
        ),
    ):
        chk = verify(simulate(cfg))
        assert chk.passed is True
        assert chk.receiver_verdict is ReceiverVerdict.PASSED


def test_s01_save_reload_and_export_with_simulation_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S01: Save, close, and reopen with simulation disabled reproduces exact data and report."""
    db_path = tmp_path / "s01.sqlite3"
    original_suite = _verified_standard_suite("suite-s01", "2026-12-27T15:35:00+00:00")
    original_files = build_evidence_files(original_suite)
    original_zip = build_evidence_zip_bytes(original_suite)

    burst_original = original_suite[2]
    clean_original = original_suite[0]
    assert render_opening_paragraph(burst_original, clean_reference=clean_original) == (
        "Motion paused for 400 ms. Command #89 arrived at 4,460 ms. "
        "No fresh command arrived by 4,610 ms, so the receiver stopped. "
        "Command #100 restored motion at 5,010 ms. "
        "The robot finished 0.40 m behind the clean run. "
        "Link continuity was missed. The receiver followed its timer rule."
    )

    save_suite(original_suite, db_path=db_path)

    # Disable all simulation entry points so any hidden recalculation fails immediately.
    def _forbidden(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("Simulation must not be called while reopening or exporting!")

    monkeypatch.setattr(engine_module, "simulate", _forbidden)
    monkeypatch.setattr(engine_module, "run_simulation", _forbidden)
    monkeypatch.setattr(network_module, "build_send_plan", _forbidden)
    monkeypatch.setattr(receiver_module, "ReceiverMachine", _forbidden)

    reloaded_suite = load_suite("suite-s01", db_path=db_path)
    assert reloaded_suite == original_suite

    reloaded_burst = load_run(burst_original.run_id, db_path=db_path)
    assert reloaded_burst == burst_original

    # Re-export without simulation and verify byte-for-byte identity (including saved timestamp).
    reloaded_files = build_evidence_files(reloaded_suite)
    assert reloaded_files == original_files
    assert build_evidence_zip_bytes(reloaded_suite) == original_zip

    # Reopen single burst run via load_suite_or_run and verify clean baseline is attached.
    single_runs, clean_ref = load_suite_or_run(burst_original.run_id, db_path=db_path)
    assert single_runs == (burst_original,)
    assert clean_ref == clean_original
    single_report = build_evidence_files(single_runs, clean_reference=clean_ref)["report.md"]
    assert "The robot finished 0.40 m behind the clean run." in single_report
    assert burst_original.created_at_utc in single_report


def test_s01_failed_writes_leave_no_partial_suite_and_enforce_foreign_keys(tmp_path: Path) -> None:
    """S01: Failed suite writes roll back atomically; SQLite enforces foreign keys."""
    db_path = tmp_path / "atomic.sqlite3"
    suite = _verified_standard_suite("suite-atomic")

    # Failure case 1: duplicate run_id on the 3rd run collides with the 1st run.
    bad_suite = (
        suite[0],
        suite[1],
        replace(suite[2], run_id=suite[0].run_id),
        suite[3],
    )
    with pytest.raises(sqlite3.IntegrityError):
        save_suite(bad_suite, db_path=db_path)

    conn = connect(db_path)
    try:
        for table in ("runs", "messages", "delivery_attempts", "state_changes", "checks"):
            count_row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            assert count_row is not None and int(count_row[0]) == 0

        # Foreign-key enforcement check: orphan delivery_attempt must be rejected.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO delivery_attempts (
                    run_id, seq, attempt_no, arrival_ms, age_ms, decision, reason
                ) VALUES ('missing-run', 0, 1, 10, 10, 'accepted', 'accepted')
                """
            )
    finally:
        conn.close()

    # Failure case 2: trigger aborts insert on the 3rd scenario; earlier 2 runs must roll back.
    db_path_trigger = tmp_path / "atomic_trigger.sqlite3"
    conn2 = connect(db_path_trigger)
    try:
        init_schema(conn2)
        conn2.execute(
            """
            CREATE TRIGGER fail_on_burst BEFORE INSERT ON runs
            WHEN NEW.scenario = 'burst'
            BEGIN
                SELECT RAISE(ABORT, 'simulated disk failure on burst');
            END;
            """
        )
    finally:
        conn2.close()

    with pytest.raises(sqlite3.IntegrityError, match="simulated disk failure"):
        save_suite(suite, db_path=db_path_trigger)

    conn3 = connect(db_path_trigger)
    try:
        for table in ("runs", "messages", "delivery_attempts", "state_changes", "checks"):
            count_row = conn3.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            assert count_row is not None and int(count_row[0]) == 0
    finally:
        conn3.close()


def test_s02_repeated_runs_agree_on_normalized_rows_and_metrics() -> None:
    """S02: Repeated runs agree on normalized rows/metrics, differing only in IDs/timestamps."""
    suite_a = _verified_standard_suite("suite-a", "2026-12-27T15:00:00+00:00", run_prefix="run-a")
    suite_b = _verified_standard_suite("suite-b", "2026-12-27T16:00:00+00:00", run_prefix="run-b")

    for run_a, run_b in zip(suite_a, suite_b, strict=True):
        assert run_a.run_id != run_b.run_id
        assert run_a.suite_id != run_b.suite_id
        assert run_a.created_at_utc != run_b.created_at_utc
        assert normalize_run(run_a) == normalize_run(run_b)


def test_s03_duplicate_89_survives_sqlite_and_csv_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S03: Standard suite has 800/780 rows; duplicate #89 suite has 800/781 and 400 ms HOLD."""
    db_path = tmp_path / "s03.sqlite3"

    suite_1 = _verified_standard_suite("suite-std-1", "2026-12-27T15:40:00+00:00")
    save_suite(suite_1, db_path=db_path)
    zip_1_path, counts_1 = export_evidence_bundle(suite_1, tmp_path / "export-1")
    assert counts_1["messages"] == 800
    assert counts_1["delivery_attempts"] == 780

    # Suite 2: identical except burst has a duplicate #89 arrival at 4,465 ms.
    suite_2_base = _verified_standard_suite("suite-dup-2", "2026-12-27T15:41:00+00:00")
    burst_cfg = suite_2_base[2].settings
    dup_run_id = "suite-dup-2-burst"
    base_plan = build_send_plan(burst_cfg, dup_run_id)
    dup_plan = tuple(
        PlannedSend(
            command=p.command,
            nominal_arrival_ms=p.nominal_arrival_ms,
            fault=FaultKind.DUPLICATE,
            scheduled_arrivals_ms=(Milliseconds(4_460), Milliseconds(4_465)),
        )
        if p.command.seq == 89
        else p
        for p in base_plan
    )
    burst_dup_raw = run_simulation(
        burst_cfg,
        dup_plan,
        run_id=dup_run_id,
        suite_id="suite-dup-2",
        created_at_utc="2026-12-27T15:41:00+00:00",
    )
    burst_dup_verified = apply_verification(burst_dup_raw)
    assert burst_dup_verified.receiver_verdict is ReceiverVerdict.PASSED
    assert burst_dup_verified.metrics.hold_ms == Milliseconds(400)

    suite_2 = (suite_2_base[0], suite_2_base[1], burst_dup_verified, suite_2_base[3])
    save_suite(suite_2, db_path=db_path)

    # Disable simulation before reloading both suites and exporting suite 2.
    def _forbidden(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("Simulation disabled during S03 reload!")

    monkeypatch.setattr(engine_module, "simulate", _forbidden)
    monkeypatch.setattr(engine_module, "run_simulation", _forbidden)

    reloaded_1 = load_suite("suite-std-1", db_path=db_path)
    reloaded_2 = load_suite("suite-dup-2", db_path=db_path)

    assert sum(len(r.planned_sends) for r in reloaded_1) == 800
    assert sum(len(r.attempts) for r in reloaded_1) == 780
    assert sum(len(r.planned_sends) for r in reloaded_2) == 800
    assert sum(len(r.attempts) for r in reloaded_2) == 781

    reloaded_burst_dup = reloaded_2[2]
    assert reloaded_burst_dup.metrics.hold_ms == Milliseconds(400)
    attempts_89 = [a for a in reloaded_burst_dup.attempts if a.seq == 89]
    assert [
        (a.attempt_no, int(a.arrival_ms), int(a.age_ms), a.decision, a.reason) for a in attempts_89
    ] == [
        (1, 4_460, 10, AttemptDecision.ACCEPTED, AttemptReason.ACCEPTED),
        (2, 4_465, 15, AttemptDecision.REJECTED, AttemptReason.DUPLICATE_SEQ),
    ]

    zip_2_path, counts_2 = export_evidence_bundle(reloaded_2, tmp_path / "export-2")
    assert counts_2["messages"] == 800
    assert counts_2["delivery_attempts"] == 781

    # Inspect exported ZIP 2 CSV rows directly.
    with zipfile.ZipFile(zip_2_path, "r") as zf:
        assert set(EVIDENCE_FILENAMES).issubset(zf.namelist())
        msg_rows = list(csv.DictReader(io.StringIO(zf.read("messages.csv").decode("utf-8"))))
        att_rows = list(
            csv.DictReader(io.StringIO(zf.read("delivery_attempts.csv").decode("utf-8")))
        )
    assert len(msg_rows) == 800
    assert len(att_rows) == 781

    csv_89_msg = [r for r in msg_rows if r["run_id"] == dup_run_id and r["seq"] == "89"]
    assert len(csv_89_msg) == 1
    assert csv_89_msg[0]["outcome"] == "accepted"
    assert csv_89_msg[0]["scheduled_arrivals_ms"] == "4460;4465"

    csv_89_atts = [r for r in att_rows if r["run_id"] == dup_run_id and r["seq"] == "89"]
    assert [
        (r["attempt_no"], r["arrival_ms"], r["age_ms"], r["decision"], r["reason"])
        for r in csv_89_atts
    ] == [
        ("1", "4460", "10", "accepted", "accepted"),
        ("2", "4465", "15", "rejected", "duplicate_seq"),
    ]
    assert validate_evidence_zip(zip_1_path, reloaded_1)["delivery_attempts"] == 780


def test_golden_fixture_matches_and_never_updates_on_mismatch(tmp_path: Path) -> None:
    """Golden check matches reviewed fixture and reports drift without mutating the fixture."""
    suite = _verified_standard_suite("suite-golden")
    assert compare_against_golden(suite, GOLDEN_PATH) == []

    # Copy the golden fixture with altered burst HOLD and verify mismatch without mutation.
    altered_golden = tmp_path / "altered_golden.json"
    data = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    data["runs"][2]["metrics"]["hold_ms"] = 350
    original_text = json.dumps(data, indent=2)
    altered_golden.write_text(original_text, encoding="utf-8")

    mismatches = compare_against_golden(suite, altered_golden)
    assert any("burst.metrics" in diff for diff in mismatches)
    assert altered_golden.read_text(encoding="utf-8") == original_text


def test_export_refuses_overwrite_and_reviewed_example(tmp_path: Path) -> None:
    """Export refuses to overwrite existing non-empty directories or reports/example/."""
    suite = _verified_standard_suite("suite-guard")
    out_dir = tmp_path / "bundle"
    export_evidence_bundle(suite, out_dir)

    with pytest.raises(FileExistsError):
        export_evidence_bundle(suite, out_dir)

    reviewed_dir = tmp_path / "reports" / "example"
    with pytest.raises(FileExistsError, match="reviewed example"):
        export_evidence_bundle(suite, reviewed_dir)


def test_cli_suite_verify_golden_and_reopen_in_fresh_process(tmp_path: Path) -> None:
    """Stage 2 exit check: run --suite standard --verify-golden, restart Python, and --reopen."""
    db_path = tmp_path / "cli.sqlite3"
    out_orig = tmp_path / "orig-export"
    out_reopen_suite = tmp_path / "reopen-suite"
    out_reopen_burst = tmp_path / "reopen-burst"

    proc_run = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "run_suite.py"),
            "--suite",
            "standard",
            "--verify-golden",
            "--db",
            str(db_path),
            "--out",
            str(out_orig),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_run.returncode == 0, proc_run.stderr
    assert "Golden check: PASSED" in proc_run.stdout

    suite_id = ""
    burst_run_id = ""
    for line in proc_run.stdout.splitlines():
        if line.startswith("Suite ID: "):
            suite_id = line.removeprefix("Suite ID: ").strip()
        elif line.strip().startswith("Run ID (Burst loss): "):
            burst_run_id = line.strip().removeprefix("Run ID (Burst loss): ").strip()
    assert suite_id
    assert burst_run_id

    # Restart Python in a fresh subprocess and reopen the full suite by suite_id.
    proc_reopen_suite = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "run_suite.py"),
            "--reopen",
            suite_id,
            "--db",
            str(db_path),
            "--out",
            str(out_reopen_suite),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_reopen_suite.returncode == 0, proc_reopen_suite.stderr
    assert "no simulation performed" in proc_reopen_suite.stdout
    for filename in EVIDENCE_FILENAMES:
        assert (out_reopen_suite / filename).read_text(encoding="utf-8") == (
            out_orig / filename
        ).read_text(encoding="utf-8")

    # Restart Python in another fresh subprocess and reopen the burst run alone by run_id.
    proc_reopen_burst = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "run_suite.py"),
            "--reopen",
            burst_run_id,
            "--db",
            str(db_path),
            "--out",
            str(out_reopen_burst),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_reopen_burst.returncode == 0, proc_reopen_burst.stderr
    burst_report = (out_reopen_burst / "report.md").read_text(encoding="utf-8")
    assert (
        "Motion paused for 400 ms. Command #89 arrived at 4,460 ms. "
        "No fresh command arrived by 4,610 ms, so the receiver stopped. "
        "Command #100 restored motion at 5,010 ms. "
        "The robot finished 0.40 m behind the clean run."
    ) in burst_report
