from __future__ import annotations

import csv
import re
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from robot_link import (
    LossPlan,
    Milliseconds,
    Scenario,
    Settings,
    frame_at,
    simulate,
)
from views.state import MAX_PUBLIC_SAVED_SUITES, get_app_mode
from views.svg_visuals import build_replay_svg, build_timeline_svg

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = REPO_ROOT / "app.py"


def test_r01_public_mode_default_isolation_and_no_sqlite_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """R01: Public mode is default, isolates two sessions, and never reads/writes SQLite."""
    monkeypatch.delenv("ROBOT_LINK_MODE", raising=False)
    assert get_app_mode() == "public"

    temp_db = tmp_path / "must-not-be-created.sqlite3"
    monkeypatch.setenv("ROBOT_LINK_DB_PATH", str(temp_db))

    with (
        patch("views.compare.save_suite", side_effect=AssertionError("No SQLite write in public")),
        patch("views.runs.list_suites", side_effect=AssertionError("No SQLite read in public")),
        patch("views.runs.load_suite", side_effect=AssertionError("No SQLite load in public")),
    ):
        # Session A starts clean from reviewed example (no simulate on startup).
        with patch(
            "views.state.simulate", side_effect=AssertionError("Example should load static")
        ):
            session_a = AppTest.from_file(str(APP_PATH), default_timeout=15)
            # Attempt URL query-param tampering to force local mode. This must have zero effect.
            session_a.query_params["ROBOT_LINK_MODE"] = "local"
            session_a.query_params["mode"] = "local"
            session_a.run()
        assert not session_a.exception
        assert session_a.session_state["k_losses"] == 10
        assert session_a.session_state["public_saved_suites"] == []

        # Session A changes k to 3 and saves for this session.
        session_a.button(key="compare_preset_k3").click().run()
        assert not session_a.exception
        assert session_a.session_state["k_losses"] == 3
        session_a.button(key="compare_save_run").click().run()
        assert not session_a.exception
        assert len(session_a.session_state["public_saved_suites"]) == 1

        # Session B starts independently: sees reviewed example only, NOT Session A's save!
        with patch(
            "views.state.simulate", side_effect=AssertionError("Example should load static")
        ):
            session_b = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
        assert not session_b.exception
        assert session_b.session_state["k_losses"] == 10
        assert session_b.session_state["public_saved_suites"] == []

        # Visit Saved runs in Session B -> only reviewed example exists (no SQLite read).
        session_b.segmented_control(key="nav_view_control").set_value("Saved runs").run()
        assert not session_b.exception
        assert any("public mode" in info.value.lower() for info in session_b.info)

    assert not temp_db.exists()


def test_r01_public_session_cap_never_silently_evicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Section 10: Public session saves cap at 10 and warn instead of silently evicting."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception

    for _ in range(MAX_PUBLIC_SAVED_SUITES):
        at.button(key="compare_save_run").click().run()
        assert not at.exception

    saved_before = list(at.session_state["public_saved_suites"])
    assert len(saved_before) == MAX_PUBLIC_SAVED_SUITES
    first_label = saved_before[0][0]

    # 11th save warns and keeps all 10 existing entries untouched.
    at.button(key="compare_save_run").click().run()
    assert not at.exception
    assert len(at.session_state["public_saved_suites"]) == MAX_PUBLIC_SAVED_SUITES
    assert at.session_state["public_saved_suites"][0][0] == first_label
    assert any("Session history is full" in w.value for w in at.warning)


def test_replay_svg_storytelling_states_and_reduced_motion() -> None:
    """Visual SVG renders stall queue, age gate, tie-won narrative, and prefers-reduced-motion."""
    clean = simulate(
        Settings(scenario=Scenario.CLEAN, loss_plan=LossPlan.NONE, burst_start=90, burst_length=0),
        run_id="vis-clean",
    )
    stall = simulate(
        Settings(
            scenario=Scenario.DELAY_STALL, loss_plan=LossPlan.NONE, burst_start=90, burst_length=10
        ),
        run_id="vis-stall",
    )
    k2 = simulate(
        Settings(
            scenario=Scenario.BURST, loss_plan=LossPlan.FIXED_TEN, burst_start=90, burst_length=2
        ),
        run_id="vis-k2",
    )

    # 1. Delay stall mid-hold (4,810 ms): stacked delay queue visible, release batch NOT leaked.
    svg_stall_hold = build_replay_svg(
        frame_at(clean, Milliseconds(4_810)),
        frame_at(stall, Milliseconds(4_810)),
        stall,
        scenario_title="Delay stall",
    )
    assert "NETWORK DELAY QUEUE" in svg_stall_hold
    assert "ON HOLD" in svg_stall_hold
    assert "prefers-reduced-motion" in svg_stall_hold
    assert "#100" not in svg_stall_hold

    # 2. Delay stall release (5,010 ms): age check gate separates 9 stale from 2 fresh.
    svg_stall_rel = build_replay_svg(
        frame_at(clean, Milliseconds(5_010)),
        frame_at(stall, Milliseconds(5_010)),
        stall,
        scenario_title="Delay stall",
    )
    assert "9 TOO OLD" in svg_stall_rel
    assert "2 FRESH ENOUGH" in svg_stall_rel
    assert "#99 restarts the robot" in svg_stall_rel
    assert "#99 (60 ms)" in svg_stall_rel
    assert "#100 (10 ms)" in svg_stall_rel

    # 3. k = 2 at exact deadline (4,610 ms): #92 wins tie, MOVING, zero HOLD.
    svg_k2_tie = build_replay_svg(
        frame_at(clean, Milliseconds(4_610)),
        frame_at(k2, Milliseconds(4_610)),
        k2,
        scenario_title="Clustered (k = 2)",
    )
    assert "MOVING" in svg_k2_tie
    assert "#92 arrives exactly on the deadline" in svg_k2_tie

    # 4. Timeline SVG renders legend, verdicts, and highlighted swapped drops.
    timeline = build_timeline_svg(
        (clean, k2, stall),
        cursor_ms=Milliseconds(4_610),
        selected_scenario=Scenario.BURST,
        window_start_ms=Milliseconds(0),
        window_end_ms=Milliseconds(10_000),
        clustered_k=2,
        changed_seqs=(92, 170),
        dark=True,
    )
    assert "FULL RUN" in timeline
    assert "4.610 s" in timeline
    assert "Met" in timeline
    assert "Missed" in timeline


def test_presets_key_moments_and_recorded_example_dialog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Quick presets, key-moment jump chips, and Watch 12 s dialog work without errors."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
    assert not at.exception

    # Click key moment chip #0 (Last OK #89 at 4,460 ms) without simulating.
    with patch("views.state.simulate", side_effect=AssertionError("Key jump must not simulate")):
        at.button(key="replay_key_moment_0").click().run()
    assert not at.exception
    assert at.session_state["cursor_ms"] == 4_460

    # Click quick presets k=2 -> k=3 -> k=10.
    at.button(key="compare_preset_k2").click().run()
    assert not at.exception
    assert at.session_state["k_losses"] == 2
    assert at.session_state["suite_runs"][Scenario.BURST].metrics.hold_ms == Milliseconds(0)

    at.button(key="compare_preset_k3").click().run()
    assert not at.exception
    assert at.session_state["k_losses"] == 3
    assert at.session_state["suite_runs"][Scenario.BURST].metrics.hold_ms == Milliseconds(50)

    at.button(key="compare_preset_k10").click().run()
    assert not at.exception
    assert at.session_state["k_losses"] == 10
    assert at.session_state["suite_runs"][Scenario.BURST].metrics.hold_ms == Milliseconds(400)

    # Open the "Watch 12 s" recorded example dialog cleanly.
    at.button(key="compare_watch_demo_btn").click().run()
    assert not at.exception


def test_release_assets_fonts_media_ci_and_readme_links() -> None:
    """Release integrity: fonts, OFL licenses, media, example bundle, CI, LICENSE, README links."""
    # 1. Streamlit config static fonts exist with valid WOFF2 headers and OFL licenses.
    config_path = REPO_ROOT / ".streamlit" / "config.toml"
    cfg = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert cfg["server"]["enableStaticServing"] is True

    font_faces = cfg["theme"]["fontFaces"]
    assert len(font_faces) >= 3
    for face in font_faces:
        url = str(face["url"])
        assert url.startswith("app/static/")
        rel_path = url.removeprefix("app/")
        font_file = REPO_ROOT / rel_path
        assert font_file.exists(), f"Missing self-hosted font: {font_file}"
        assert font_file.read_bytes()[:4] == b"wOF2", f"Invalid WOFF2 magic in {font_file}"

    assert (REPO_ROOT / "static" / "fonts" / "OFL-DM-Sans.txt").exists()
    assert (REPO_ROOT / "static" / "fonts" / "OFL-IBM-Plex-Mono.txt").exists()

    # 2. Media demo assets exist with valid binary/text signatures.
    mp4 = REPO_ROOT / "media" / "robot-link-demo-12s.mp4"
    vtt = REPO_ROOT / "media" / "robot-link-demo-12s.vtt"
    png = REPO_ROOT / "media" / "robot-link-comparison.png"
    assert mp4.exists() and b"ftyp" in mp4.read_bytes()[:32]
    assert vtt.exists() and vtt.read_text(encoding="utf-8").startswith("WEBVTT")
    assert png.exists() and png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # 3. Reviewed example bundle has exact 800 commands & 780 delivery attempts.
    ex_dir = REPO_ROOT / "reports" / "example"
    for fname in (
        "report.md",
        "settings.json",
        "messages.csv",
        "delivery_attempts.csv",
        "state_changes.csv",
        "checks.csv",
    ):
        assert (ex_dir / fname).exists(), f"Missing example file: {fname}"
    with (ex_dir / "messages.csv").open(encoding="utf-8", newline="") as f:
        assert sum(1 for _ in csv.DictReader(f)) == 800
    with (ex_dir / "delivery_attempts.csv").open(encoding="utf-8", newline="") as f:
        assert sum(1 for _ in csv.DictReader(f)) == 780

    # 4. CI workflow, LICENSE, and README relative links are valid.
    ci_path = REPO_ROOT / ".github" / "workflows" / "test.yml"
    ci_text = ci_path.read_text(encoding="utf-8")
    assert "3d3c42e5aac5ba805825da76410c181273ba90b1" in ci_text
    assert "1db35dd8eee11c5894872e0b383ae6c406cf738d" in ci_text
    assert "--verify-golden" in ci_text
    assert "--validate-data data/latency_trials_raw_210.csv" in ci_text

    assert (REPO_ROOT / "LICENSE").exists()

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Two links each lost ten commands" in readme_text
    # Check every local markdown link/image target resolves inside the repository.
    for target in re.findall(r"\]\(([^)]+)\)", readme_text):
        if target.startswith(("http://", "https://", "#")):
            continue
        resolved = (REPO_ROOT / target).resolve()
        assert resolved.exists(), f"Broken relative README link: {target}"


def test_guided_tour_and_archive_transitions_from_variable_loss_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: launching Guided tour or opening an archive from Variable loss mode never crashes
    or leaks variable_loss_mode / step_mode."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")

    # 1. Set k=3 -> Tolerance 15-drop variable case -> launch Guided tour -> steps 1..3 -> Exit.
    at = AppTest.from_file(str(APP_PATH), default_timeout=20).run()
    assert not at.exception
    assert bool(at.session_state["step_mode"]) is False

    at.slider(key="compare_k_slider").set_value(3).run()
    at.segmented_control(key="nav_view_control").set_value("Tolerance").run()
    at.selectbox(key="tol_burst_select").select(15).run()
    at.button(key="tol_replay_case_btn").click().run()
    assert not at.exception
    assert bool(at.session_state["variable_loss_mode"]) is True
    assert len(at.session_state["suite_runs"]) == 2

    # Launching Guided tour must cleanly exit variable mode & load all 4 scenarios without KeyError.
    at.button(key="top_guided_tour_btn").click().run()
    assert not at.exception
    assert bool(at.session_state["tour_active"]) is True
    assert bool(at.session_state["variable_loss_mode"]) is False
    assert bool(at.session_state["step_mode"]) is True
    assert len(at.session_state["suite_runs"]) == 4

    # Advance to Step 2 (Delay stall) and Step 3 (k = 2).
    at.button(key="tour_next").click().run()
    assert not at.exception
    assert at.session_state["selected_scenario"] is Scenario.DELAY_STALL
    assert at.session_state["cursor_ms"] == 5_010

    at.button(key="tour_next").click().run()
    assert not at.exception
    assert at.session_state["k_losses"] == 2

    # Exiting tour restores variable_loss_mode=True and step_mode=False!
    at.button(key="tour_exit").click().run()
    assert not at.exception
    assert bool(at.session_state["tour_active"]) is False
    assert bool(at.session_state["step_mode"]) is False
    assert bool(at.session_state["variable_loss_mode"]) is True
    assert len(at.session_state["suite_runs"]) == 2

    # 2. Navigating from Variable total loss to Saved runs -> Open read-only clears variable mode.
    at.segmented_control(key="nav_view_control").set_value("Saved runs").run()
    at.button(key="runs_open_0").click().run()
    assert not at.exception
    assert bool(at.session_state["archive_mode"]) is True
    assert bool(at.session_state["variable_loss_mode"]) is False
    assert len(at.session_state["suite_runs"]) == 4


def test_svg_edge_cases_variable_loss_labels_silent_pill_and_all_rejected_stall() -> None:
    """Regression: SVG timeline labels variable bursts accurately, fits No connection, and guards
    all-rejected stall release batches and WAITING timer copy."""
    clean = simulate(
        Settings(scenario=Scenario.CLEAN, loss_plan=LossPlan.NONE, burst_start=90, burst_length=0),
        run_id="edge-clean",
    )
    burst_15 = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=90,
            burst_length=15,
        ),
        run_id="edge-b15",
    )
    silent = simulate(
        Settings(
            scenario=Scenario.BURST,
            loss_plan=LossPlan.SINGLE_BURST,
            burst_start=0,
            burst_length=200,
        ),
        run_id="edge-silent",
    )
    stall_all_rej = simulate(
        Settings(
            scenario=Scenario.DELAY_STALL,
            loss_plan=LossPlan.NONE,
            burst_start=90,
            burst_length=10,
            max_age_ms=Milliseconds(5),
        ),
        run_id="edge-stall-rej",
    )

    # Variable burst 15 drops must NOT be labeled "Clustered (k = 10)".
    tl_var = build_timeline_svg(
        (clean, burst_15),
        cursor_ms=Milliseconds(4_610),
        selected_scenario=Scenario.BURST,
        window_start_ms=Milliseconds(0),
        window_end_ms=Milliseconds(10_000),
        clustered_k=10,
        variable_loss_mode=True,
        burst_drop_count=15,
    )
    assert "Variable burst (15 drops)" in tl_var
    assert "Loss 7.5%" in tl_var
    assert "Clustered (k = 10)" not in tl_var

    # Silent run renders "No connection" inside widened verdict pill (width="74").
    tl_sil = build_timeline_svg(
        (clean, silent),
        cursor_ms=Milliseconds(0),
        selected_scenario=Scenario.BURST,
        window_start_ms=Milliseconds(0),
        window_end_ms=Milliseconds(10_000),
        clustered_k=10,
        variable_loss_mode=True,
        burst_drop_count=200,
    )
    assert "No connection" in tl_sil
    assert 'width="74"' in tl_sil

    # All-rejected release batch must NOT claim "Motion resumes".
    svg_rej = build_replay_svg(
        frame_at(clean, Milliseconds(5_010)),
        frame_at(stall_all_rej, Milliseconds(5_010)),
        stall_all_rej,
        scenario_title="Delay stall",
    )
    assert "0 FRESH" in svg_rej
    assert "stays ON HOLD" in svg_rej
    assert "Motion resumes" not in svg_rej

    # WAITING state at t=0 shows waiting timer caption and zoomed camera minimap.
    svg_wait = build_replay_svg(
        frame_at(clean, Milliseconds(0)),
        frame_at(burst_15, Milliseconds(0)),
        burst_15,
        scenario_title="Variable burst (15 drops)",
    )
    assert "waiting for first fresh command" in svg_wait
    assert "Track camera:" in svg_wait


def test_saved_runs_diff_reports_all_changed_scenarios(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: Comparing two suites with different timeouts reports changes in both Clustered
    and Delay stall rows."""
    monkeypatch.setenv("ROBOT_LINK_MODE", "public")
    at = AppTest.from_file(str(APP_PATH), default_timeout=20).run()
    assert not at.exception

    # Change timeout to 500 ms (recalculates Clustered AND Delay stall from 400 ms -> 50 ms) & save.
    at.slider(key="compare_timeout_slider").set_value(500).run()
    at.button(key="compare_save_run").click().run()
    assert not at.exception

    at.segmented_control(key="nav_view_control").set_value("Saved runs").run()
    assert not at.exception
    # Second dataframe on Saved runs is the Changed outputs table (first is Changed inputs).
    assert len(at.dataframe) >= 2
    out_df = at.dataframe[1].value
    changed_scenarios = set(out_df["Scenario"].tolist())
    assert "Clustered" in changed_scenarios
    assert "Delay stall" in changed_scenarios
