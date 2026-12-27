from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from robot_link.metrics import classify_commands, compute_metrics
from robot_link.models import (
    SCHEMA_VERSION,
    AttemptDecision,
    AttemptReason,
    CheckRecord,
    Command,
    DeliveryAttempt,
    FaultKind,
    LinkVerdict,
    Millimetres,
    Milliseconds,
    PlannedSend,
    ReceiverState,
    ReceiverVerdict,
    RunDiagnostics,
    RunResult,
    Settings,
    StateInterval,
    Transition,
    TransitionReason,
)

DEFAULT_DB_PATH: Path = Path(".local") / "robot-link.sqlite3"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY NOT NULL,
    suite_id TEXT,
    suite_order INTEGER NOT NULL DEFAULT 0,
    created_at_utc TEXT NOT NULL,
    mode TEXT NOT NULL,
    scenario TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    dropped_seqs_json TEXT NOT NULL,
    seed INTEGER,
    source TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    engine_version TEXT NOT NULL,
    waiting_ms INTEGER NOT NULL,
    moving_ms INTEGER NOT NULL,
    hold_ms INTEGER NOT NULL,
    final_position_mm INTEGER NOT NULL,
    foreign_run_arrivals INTEGER NOT NULL DEFAULT 0,
    unknown_seq_arrivals INTEGER NOT NULL DEFAULT 0,
    link_verdict TEXT NOT NULL,
    receiver_verdict TEXT NOT NULL,
    parent_run_id TEXT REFERENCES runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_runs_suite_id
    ON runs(suite_id, suite_order);

CREATE TABLE IF NOT EXISTS messages (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    seq INTEGER NOT NULL,
    sent_ms INTEGER NOT NULL,
    speed_mm_s INTEGER NOT NULL,
    nominal_arrival_ms INTEGER NOT NULL,
    fault TEXT NOT NULL,
    scheduled_arrivals_json TEXT NOT NULL,
    outcome TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_messages_run_sent
    ON messages(run_id, sent_ms);

CREATE TABLE IF NOT EXISTS delivery_attempts (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL,
    arrival_ms INTEGER NOT NULL,
    age_ms INTEGER NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, seq, attempt_no),
    FOREIGN KEY (run_id, seq) REFERENCES messages(run_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_attempts_run_arrival
    ON delivery_attempts(run_id, arrival_ms, seq, attempt_no);

CREATE TABLE IF NOT EXISTS state_changes (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    event_index INTEGER NOT NULL,
    at_ms INTEGER NOT NULL,
    old_state TEXT NOT NULL,
    new_state TEXT NOT NULL,
    position_mm INTEGER NOT NULL,
    trigger_seq INTEGER,
    trigger_attempt_no INTEGER,
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, event_index)
);

CREATE INDEX IF NOT EXISTS idx_state_changes_run_time
    ON state_changes(run_id, at_ms, event_index);

CREATE TABLE IF NOT EXISTS checks (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    check_index INTEGER NOT NULL,
    requirement_id TEXT NOT NULL,
    expected_value TEXT NOT NULL,
    observed_value TEXT NOT NULL,
    status TEXT NOT NULL,
    explanation TEXT NOT NULL,
    PRIMARY KEY (run_id, check_index)
);
"""


def connect(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys enabled and explicit transaction control."""
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Initialize the versioned SQLite schema if empty, or validate the schema version."""
    version_row = conn.execute("PRAGMA user_version;").fetchone()
    current_version = int(version_row[0]) if version_row is not None else 0
    if current_version == SCHEMA_VERSION:
        return
    if current_version != 0:
        raise ValueError(
            f"Unsupported SQLite schema version {current_version}; expected {SCHEMA_VERSION}."
        )
    conn.execute("BEGIN IMMEDIATE;")
    try:
        for statement in _SCHEMA_SQL.strip().split(";"):
            stmt = statement.strip()
            if stmt:
                conn.execute(stmt + ";")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise


def _insert_run_in_tx(
    conn: sqlite3.Connection,
    result: RunResult,
    *,
    mode: str,
    suite_order: int,
) -> None:
    """Insert one RunResult and all child rows inside an active transaction."""
    settings_json = json.dumps(result.settings.to_dict(), sort_keys=True)
    dropped_json = json.dumps(list(result.dropped_seqs))
    conn.execute(
        """
        INSERT INTO runs (
            run_id, suite_id, suite_order, created_at_utc, mode, scenario,
            settings_json, dropped_seqs_json, seed, source, schema_version,
            engine_version, waiting_ms, moving_ms, hold_ms, final_position_mm,
            foreign_run_arrivals, unknown_seq_arrivals, link_verdict,
            receiver_verdict, parent_run_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            result.run_id,
            result.suite_id,
            suite_order,
            result.created_at_utc,
            mode,
            result.settings.scenario.value,
            settings_json,
            dropped_json,
            result.settings.seed,
            result.source,
            SCHEMA_VERSION,
            result.engine_version,
            int(result.metrics.waiting_ms),
            int(result.metrics.moving_ms),
            int(result.metrics.hold_ms),
            int(result.metrics.final_position_mm),
            result.diagnostics.foreign_run_arrivals,
            result.diagnostics.unknown_seq_arrivals,
            result.link_verdict.value,
            result.receiver_verdict.value,
            result.parent_run_id,
        ),
    )

    outcomes = classify_commands(result.planned_sends, result.attempts)
    conn.executemany(
        """
        INSERT INTO messages (
            run_id, seq, sent_ms, speed_mm_s, nominal_arrival_ms,
            fault, scheduled_arrivals_json, outcome
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                planned.command.run_id,
                planned.command.seq,
                int(planned.command.sent_ms),
                planned.command.speed_mm_s,
                int(planned.nominal_arrival_ms),
                planned.fault.value,
                json.dumps([int(ts) for ts in planned.scheduled_arrivals_ms]),
                outcome.value,
            )
            for planned, outcome in zip(result.planned_sends, outcomes, strict=True)
        ],
    )

    conn.executemany(
        """
        INSERT INTO delivery_attempts (
            run_id, seq, attempt_no, arrival_ms, age_ms, decision, reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                att.run_id,
                att.seq,
                att.attempt_no,
                int(att.arrival_ms),
                int(att.age_ms),
                att.decision.value,
                att.reason.value,
            )
            for att in result.attempts
        ],
    )

    conn.executemany(
        """
        INSERT INTO state_changes (
            run_id, event_index, at_ms, old_state, new_state, position_mm,
            trigger_seq, trigger_attempt_no, reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                result.run_id,
                tr.event_index,
                int(tr.at_ms),
                tr.old_state.value,
                tr.new_state.value,
                int(tr.position_mm),
                tr.trigger_seq,
                tr.trigger_attempt_no,
                tr.reason.value,
            )
            for tr in result.transitions
        ],
    )

    conn.executemany(
        """
        INSERT INTO checks (
            run_id, check_index, requirement_id, expected_value,
            observed_value, status, explanation
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                result.run_id,
                chk.check_index,
                chk.requirement_id,
                chk.expected,
                chk.observed,
                chk.status,
                chk.explanation,
            )
            for chk in result.checks
        ],
    )


def save_suite(
    results: Sequence[RunResult],
    db_path: Path = DEFAULT_DB_PATH,
    *,
    mode: str = "local",
) -> str:
    """Save an entire comparison suite inside a single atomic SQLite transaction."""
    if not results:
        raise ValueError("Cannot save an empty suite.")
    suite_ids = {r.suite_id for r in results}
    if len(suite_ids) != 1 or None in suite_ids:
        raise ValueError("All runs in a suite must share one non-null suite_id.")
    suite_id = results[0].suite_id
    if suite_id is None or not suite_id:
        raise ValueError("suite_id must be a non-empty string.")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        init_schema(conn)
        conn.execute("BEGIN IMMEDIATE;")
        try:
            for order, result in enumerate(results):
                _insert_run_in_tx(conn, result, mode=mode, suite_order=order)
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()
    return suite_id


def save_run(
    result: RunResult,
    db_path: Path = DEFAULT_DB_PATH,
    *,
    mode: str = "local",
) -> str:
    """Save a single run (for example a Tolerance run) inside one atomic SQLite transaction."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        init_schema(conn)
        conn.execute("BEGIN IMMEDIATE;")
        try:
            _insert_run_in_tx(conn, result, mode=mode, suite_order=0)
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()
    return result.run_id


def _reconstruct_intervals(
    transitions: tuple[Transition, ...],
    duration_ms: Milliseconds,
    final_position_mm: Millimetres,
) -> tuple[StateInterval, ...]:
    """Reconstruct half-open StateIntervals purely from stored state transitions."""
    if not transitions:
        return (
            StateInterval(
                state=ReceiverState.WAITING,
                start_ms=Milliseconds(0),
                end_ms=duration_ms,
                start_position_mm=Millimetres(0),
                end_position_mm=final_position_mm,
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
        intervals.append(
            StateInterval(
                state=current_state,
                start_ms=cursor_ms,
                end_ms=duration_ms,
                start_position_mm=cursor_pos,
                end_position_mm=final_position_mm,
                open_at_end=current_state is ReceiverState.HOLD,
            )
        )
    return tuple(intervals)


def _load_run_from_conn(conn: sqlite3.Connection, run_id: str) -> RunResult:
    row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(f"Run not found in database: {run_id}")

    raw_settings: object = json.loads(str(row["settings_json"]))
    if not isinstance(raw_settings, dict):
        raise ValueError(f"Stored settings_json for run {run_id!r} is not an object.")
    settings = Settings.from_dict(raw_settings)

    raw_dropped: object = json.loads(str(row["dropped_seqs_json"]))
    if not isinstance(raw_dropped, list) or not all(
        isinstance(x, int) and not isinstance(x, bool) for x in raw_dropped
    ):
        raise ValueError(f"Stored dropped_seqs_json for run {run_id!r} is invalid.")
    dropped_seqs = tuple(raw_dropped)

    msg_rows = conn.execute(
        "SELECT * FROM messages WHERE run_id = ? ORDER BY seq ASC",
        (run_id,),
    ).fetchall()
    planned_sends_list: list[PlannedSend] = []
    for m_row in msg_rows:
        raw_arrs: object = json.loads(str(m_row["scheduled_arrivals_json"]))
        if not isinstance(raw_arrs, list) or not all(
            isinstance(x, int) and not isinstance(x, bool) for x in raw_arrs
        ):
            raise ValueError(f"Invalid scheduled_arrivals_json for run {run_id!r}.")
        cmd = Command(
            run_id=str(m_row["run_id"]),
            seq=int(m_row["seq"]),
            sent_ms=Milliseconds(int(m_row["sent_ms"])),
            speed_mm_s=int(m_row["speed_mm_s"]),
        )
        planned_sends_list.append(
            PlannedSend(
                command=cmd,
                nominal_arrival_ms=Milliseconds(int(m_row["nominal_arrival_ms"])),
                fault=FaultKind(str(m_row["fault"])),
                scheduled_arrivals_ms=tuple(Milliseconds(x) for x in raw_arrs),
            )
        )
    planned_sends = tuple(planned_sends_list)

    att_rows = conn.execute(
        """
        SELECT * FROM delivery_attempts
        WHERE run_id = ?
        ORDER BY arrival_ms ASC, seq ASC, attempt_no ASC
        """,
        (run_id,),
    ).fetchall()
    attempts = tuple(
        DeliveryAttempt(
            run_id=str(a_row["run_id"]),
            seq=int(a_row["seq"]),
            attempt_no=int(a_row["attempt_no"]),
            arrival_ms=Milliseconds(int(a_row["arrival_ms"])),
            age_ms=Milliseconds(int(a_row["age_ms"])),
            decision=AttemptDecision(str(a_row["decision"])),
            reason=AttemptReason(str(a_row["reason"])),
        )
        for a_row in att_rows
    )

    tr_rows = conn.execute(
        "SELECT * FROM state_changes WHERE run_id = ? ORDER BY event_index ASC",
        (run_id,),
    ).fetchall()
    transitions = tuple(
        Transition(
            event_index=int(t_row["event_index"]),
            at_ms=Milliseconds(int(t_row["at_ms"])),
            old_state=ReceiverState(str(t_row["old_state"])),
            new_state=ReceiverState(str(t_row["new_state"])),
            trigger_seq=None if t_row["trigger_seq"] is None else int(t_row["trigger_seq"]),
            trigger_attempt_no=(
                None if t_row["trigger_attempt_no"] is None else int(t_row["trigger_attempt_no"])
            ),
            position_mm=Millimetres(int(t_row["position_mm"])),
            reason=TransitionReason(str(t_row["reason"])),
        )
        for t_row in tr_rows
    )

    chk_rows = conn.execute(
        "SELECT * FROM checks WHERE run_id = ? ORDER BY check_index ASC",
        (run_id,),
    ).fetchall()
    checks = tuple(
        CheckRecord(
            check_index=int(c_row["check_index"]),
            requirement_id=str(c_row["requirement_id"]),
            expected=str(c_row["expected_value"]),
            observed=str(c_row["observed_value"]),
            status=str(c_row["status"]),
            explanation=str(c_row["explanation"]),
        )
        for c_row in chk_rows
    )

    stored_final_pos = Millimetres(int(row["final_position_mm"]))
    intervals = _reconstruct_intervals(transitions, settings.duration_ms, stored_final_pos)
    metrics = compute_metrics(
        settings=settings,
        planned_sends=planned_sends,
        attempts=attempts,
        intervals=intervals,
        dropped_seqs=dropped_seqs,
    )

    if (
        int(metrics.waiting_ms) != int(row["waiting_ms"])
        or int(metrics.moving_ms) != int(row["moving_ms"])
        or int(metrics.hold_ms) != int(row["hold_ms"])
        or int(metrics.final_position_mm) != int(row["final_position_mm"])
    ):
        raise ValueError(
            f"Stored totals for run {run_id!r} do not match reconstructed state intervals."
        )

    diagnostics = RunDiagnostics(
        foreign_run_arrivals=int(row["foreign_run_arrivals"]),
        unknown_seq_arrivals=int(row["unknown_seq_arrivals"]),
    )

    return RunResult(
        run_id=str(row["run_id"]),
        suite_id=None if row["suite_id"] is None else str(row["suite_id"]),
        settings=settings,
        dropped_seqs=dropped_seqs,
        planned_sends=planned_sends,
        attempts=attempts,
        transitions=transitions,
        intervals=intervals,
        metrics=metrics,
        diagnostics=diagnostics,
        link_verdict=LinkVerdict(str(row["link_verdict"])),
        receiver_verdict=ReceiverVerdict(str(row["receiver_verdict"])),
        checks=checks,
        created_at_utc=str(row["created_at_utc"]),
        source=str(row["source"]),
        engine_version=str(row["engine_version"]),
        parent_run_id=None if row["parent_run_id"] is None else str(row["parent_run_id"]),
    )


def load_run(run_id: str, db_path: Path = DEFAULT_DB_PATH) -> RunResult:
    """Reload one saved RunResult from SQLite without executing any simulation."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    conn = connect(db_path)
    try:
        return _load_run_from_conn(conn, run_id)
    finally:
        conn.close()


def load_suite(suite_id: str, db_path: Path = DEFAULT_DB_PATH) -> tuple[RunResult, ...]:
    """Reload every RunResult in a saved suite in canonical order without simulating."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    conn = connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT run_id FROM runs
            WHERE suite_id = ?
            ORDER BY suite_order ASC, created_at_utc ASC, run_id ASC
            """,
            (suite_id,),
        ).fetchall()
        if not rows:
            raise KeyError(f"Suite not found in database: {suite_id}")
        return tuple(_load_run_from_conn(conn, str(r["run_id"])) for r in rows)
    finally:
        conn.close()


def load_suite_or_run(
    identifier: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[tuple[RunResult, ...], RunResult | None]:
    """Load a full suite by suite_id, or a single run by run_id (plus its clean baseline if any)."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    conn = connect(db_path)
    try:
        suite_rows = conn.execute(
            """
            SELECT run_id FROM runs
            WHERE suite_id = ?
            ORDER BY suite_order ASC, created_at_utc ASC, run_id ASC
            """,
            (identifier,),
        ).fetchall()
        if suite_rows:
            runs = tuple(_load_run_from_conn(conn, str(r["run_id"])) for r in suite_rows)
            clean_ref = next((r for r in runs if r.settings.scenario.value == "clean"), None)
            return (runs, clean_ref)

        single = _load_run_from_conn(conn, identifier)
        clean_ref = None
        if single.suite_id is not None:
            clean_row = conn.execute(
                """
                SELECT run_id FROM runs
                WHERE suite_id = ? AND scenario = 'clean'
                ORDER BY suite_order ASC LIMIT 1
                """,
                (single.suite_id,),
            ).fetchone()
            if clean_row is not None:
                clean_ref = _load_run_from_conn(conn, str(clean_row["run_id"]))
        return ((single,), clean_ref)
    finally:
        conn.close()


def list_suites(db_path: Path = DEFAULT_DB_PATH) -> tuple[str, ...]:
    """Return distinct saved suite IDs ordered newest first."""
    if not db_path.exists():
        return ()
    conn = connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT suite_id, MAX(created_at_utc) AS latest
            FROM runs
            WHERE suite_id IS NOT NULL
            GROUP BY suite_id
            ORDER BY latest DESC, suite_id DESC
            """
        ).fetchall()
        return tuple(str(r["suite_id"]) for r in rows)
    finally:
        conn.close()
