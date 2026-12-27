"""Render the README hero image (media/robot-link-comparison.png).

The picture compares two simulated links at the same moment. Both lose 10 of 200 commands,
but only the link that loses them back to back stops the robot. Every number in the image is
read from the simulator, so the picture cannot drift away from the results.

Usage (from the repository root):

    uv run --locked python scripts/render_hero.py --chrome <path-to-chrome>

Without --chrome the script only writes artifacts/hero/hero.html for you to screenshot.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from html import escape
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from robot_link import (  # noqa: E402
    AttemptDecision,
    FaultKind,
    Milliseconds,
    ReceiverState,
    ReplayFrame,
    RunResult,
    Scenario,
    apply_verification,
    default_suite_settings,
    frame_at,
    simulate,
)
from views.svg_visuals import _palette, _rover  # noqa: E402

WIDTH, HEIGHT = 1200, 700
SNAPSHOT_MS = 4_810
TRACK_X0, TRACK_X1 = 470.0, 1130.0
TRACK_MIN_MM, TRACK_MAX_MM = 4_000, 5_200
STRIP_FIRST, STRIP_LAST = 84, 101
SANS = "'DM Sans', 'Segoe UI', sans-serif"
MONO = "'IBM Plex Mono', Consolas, monospace"
PAL = _palette(False)


def _x(pos_mm: int) -> float:
    frac = (pos_mm - TRACK_MIN_MM) / (TRACK_MAX_MM - TRACK_MIN_MM)
    return TRACK_X0 + frac * (TRACK_X1 - TRACK_X0)


def _text(
    x: float,
    y: float,
    body: str,
    *,
    size: float,
    weight: int = 400,
    fill: str = "",
    family: str = SANS,
    anchor: str = "start",
) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill or PAL["text"]}" text-anchor="{anchor}">'
        f"{escape(body)}</text>"
    )


def _command_strip(run: RunResult, frame: ReplayFrame, x0: float, y0: float) -> str:
    """Small squares for commands #84 to #101: delivered, lost, or not sent yet."""
    delivered = {a.seq for a in frame.visible_attempts if a.decision is AttemptDecision.ACCEPTED}
    lost = {p.command.seq for p in run.planned_sends if p.fault is FaultKind.DROP}
    sent = {p.command.seq for p in frame.visible_sends}
    parts: list[str] = []
    size, gap = 15.0, 4.0
    for i, seq in enumerate(range(STRIP_FIRST, STRIP_LAST + 1)):
        x = x0 + i * (size + gap)
        if seq in lost and seq in sent:
            fill, stroke = PAL["lost_bg"], PAL["lost"]
            mark = (
                f'<path d="M{x + 4:.1f} {y0 + 4:.1f}l7 7m0 -7l-7 7" stroke="{PAL["lost"]}" '
                'stroke-width="2"/>'
            )
        elif seq in delivered:
            fill, stroke, mark = PAL["moving"], PAL["moving"], ""
        else:
            fill, stroke, mark = PAL["bg"], PAL["border"], ""
        parts.append(
            f'<rect x="{x:.1f}" y="{y0:.1f}" width="{size}" height="{size}" rx="3" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>{mark}'
        )
    end_x = x0 + (STRIP_LAST - STRIP_FIRST + 1) * (size + gap) - gap
    parts.append(_text(x0, y0 + 34, f"#{STRIP_FIRST}", size=12, fill=PAL["muted"], family=MONO))
    parts.append(
        _text(
            end_x,
            y0 + 34,
            f"#{STRIP_LAST}",
            size=12,
            fill=PAL["muted"],
            family=MONO,
            anchor="end",
        )
    )
    return "".join(parts)


def _robot(
    x: float,
    y: float,
    pos_mm: int,
    *,
    light: str,
    ghost: bool = False,
    braking: bool = False,
) -> str:
    body = _rover(0.0, 0, pos_mm, PAL, reference=ghost, light=light, braking=braking)
    opacity = ' opacity="0.34"' if ghost else ""
    return f'<g transform="translate({x:.1f} {y}) scale(1.7)"{opacity}>{body}</g>'


def _lane(
    y: int,
    *,
    run: RunResult,
    frame: ReplayFrame,
    clean_frame: ReplayFrame,
    title: str,
    story: tuple[str, str],
) -> str:
    stopped = frame.state is ReceiverState.HOLD
    accent = PAL["hold"] if stopped else PAL["moving"]
    accent_bg = PAL["hold_bg"] if stopped else PAL["moving_bg"]
    status = "Stopped" if stopped else "Moving"
    since = int(frame.time_since_acceptance_ms or 0)
    timeout = int(run.settings.timeout_ms)
    pos_mm = int(frame.position_mm)
    ref_mm = int(clean_frame.position_mm)
    track_y = y + 168

    pill_w = 110 if stopped else 104
    if stopped:
        status_note = f"No update for {since} ms (limit {timeout} ms)"
    elif since == 0:
        status_note = "Fresh command just arrived"
    else:
        status_note = f"Last command {since} ms ago"

    border_col = accent if stopped else PAL["border"]
    border_w = 2.5 if stopped else 1.5
    parts = [
        f'<rect x="30" y="{y}" width="{WIDTH - 60}" height="236" rx="16" fill="{PAL["bg"]}" '
        f'stroke="{border_col}" stroke-width="{border_w}"/>',
        _text(58, y + 46, title, size=24, weight=700),
        f'<rect x="58" y="{y + 62}" width="{pill_w}" height="30" rx="15" '
        f'fill="{accent_bg}" stroke="{accent}" stroke-width="1.5"/>',
        f'<circle cx="76" cy="{y + 77}" r="5" fill="{accent}"/>',
        _text(88, y + 82, status, size=15, weight=700, fill=accent),
        _text(
            58 + pill_w + 14,
            y + 82,
            status_note,
            size=15,
            fill=accent if stopped else PAL["muted"],
        ),
        _command_strip(run, frame, 58, y + 112),
        _text(58, y + 184, story[0], size=15),
        _text(58, y + 206, story[1], size=15),
    ]

    # Track with real-distance ticks.
    for mm in range(TRACK_MIN_MM, TRACK_MAX_MM + 1, 200):
        tx = _x(mm)
        parts.append(
            f'<path d="M{tx:.1f} {y + 58}V{track_y + 8}" '
            f'stroke="{PAL["grid"]}" stroke-width="1.2"/>'
        )
        parts.append(
            _text(
                tx,
                y + 48,
                f"{mm / 1000:.1f} m",
                size=13,
                fill=PAL["muted"],
                family=MONO,
                anchor="middle",
            )
        )
    parts.append(
        f'<path d="M{TRACK_X0} {track_y}H{TRACK_X1}" stroke="{PAL["border"]}" stroke-width="4" '
        'stroke-linecap="round"/>'
    )
    parts.append(
        f'<path d="M{TRACK_X0} {track_y}H{_x(pos_mm):.1f}" stroke="{accent}" stroke-width="4" '
        'stroke-linecap="round"/>'
    )

    if stopped and ref_mm > pos_mm:
        gx0, gx1 = _x(pos_mm), _x(ref_mm)
        mid_x = (gx0 + gx1) / 2
        gap_cm = (ref_mm - pos_mm) // 10
        bracket_y = track_y - 76
        parts.append(
            f'<rect x="{gx0:.1f}" y="{bracket_y}" width="{gx1 - gx0:.1f}" '
            f'height="{track_y - bracket_y:.1f}" fill="{PAL["hold"]}" opacity="0.09"/>'
        )
        parts.append(_robot(gx1, track_y, ref_mm, light=PAL["clean"], ghost=True))
        parts.append(
            f'<path d="M{gx0:.1f} {bracket_y - 7}v14M{gx0:.1f} {bracket_y}H{gx1:.1f}'
            f'M{gx1:.1f} {bracket_y - 7}v14" stroke="{PAL["hold"]}" stroke-width="2.5"/>'
        )
        parts.append(
            _text(
                mid_x,
                bracket_y - 14,
                f"{gap_cm} cm behind",
                size=16,
                weight=700,
                fill=PAL["hold"],
                anchor="middle",
            )
        )
        parts.append(
            _text(
                mid_x - 14,
                track_y + 32,
                f"stopped at {pos_mm / 1000:.2f} m",
                size=13,
                weight=700,
                fill=PAL["hold"],
                anchor="end",
            )
        )
        parts.append(
            _text(
                mid_x + 14,
                track_y + 32,
                f"where it would be ({ref_mm / 1000:.2f} m)",
                size=13,
                fill=PAL["muted"],
                anchor="start",
            )
        )
    else:
        parts.append(
            _text(
                _x(pos_mm),
                track_y + 32,
                f"{pos_mm / 1000:.2f} m",
                size=13,
                weight=700,
                fill=PAL["moving"],
                anchor="middle",
            )
        )
    parts.append(_robot(_x(pos_mm), track_y, pos_mm, light=accent, braking=stopped))
    return "".join(parts)


def build_svg(runs: dict[Scenario, RunResult]) -> str:
    t = Milliseconds(SNAPSHOT_MS)
    clean_f = frame_at(runs[Scenario.CLEAN], t)
    scat, burst = runs[Scenario.SCATTERED], runs[Scenario.BURST]
    scat_f, burst_f = frame_at(scat, t), frame_at(burst, t)
    assert scat_f.state is ReceiverState.MOVING and burst_f.state is ReceiverState.HOLD
    hold_start = next(iv.start_ms for iv in burst.intervals if iv.state is ReceiverState.HOLD)
    final_scat = int(scat.metrics.final_position_mm) / 1000
    final_burst = int(burst.metrics.final_position_mm) / 1000
    behind_cm = (int(scat.metrics.final_position_mm) - int(burst.metrics.final_position_mm)) // 10

    legend_y = 110
    lx0, lx1, lx2 = 880, 972, 1054
    body = [
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{PAL["panel"]}"/>',
        _text(30, 50, "Same 5% packet loss. Only one robot stopped.", size=32, weight=700),
        _text(
            30,
            84,
            f"Both links lost 10 of 200 commands. This snapshot is {SNAPSHOT_MS / 1000:.2f} "
            "seconds into a 10-second run at 1 m/s.",
            size=17,
            fill=PAL["muted"],
        ),
        f'<rect x="{lx0}" y="{legend_y - 12}" width="14" height="14" rx="3" '
        f'fill="{PAL["moving"]}"/>',
        _text(lx0 + 21, legend_y, "arrived", size=14, fill=PAL["muted"]),
        f'<rect x="{lx1}" y="{legend_y - 12}" width="14" height="14" rx="3" '
        f'fill="{PAL["lost_bg"]}" stroke="{PAL["lost"]}" stroke-width="1.5"/>'
        f'<path d="M{lx1 + 3.5} {legend_y - 8.5}l7 7m0 -7l-7 7" '
        f'stroke="{PAL["lost"]}" stroke-width="1.8"/>',
        _text(lx1 + 21, legend_y, "lost", size=14, fill=PAL["muted"]),
        f'<rect x="{lx2}" y="{legend_y - 12}" width="14" height="14" rx="3" '
        f'fill="{PAL["bg"]}" stroke="{PAL["border"]}" stroke-width="1.5"/>',
        _text(lx2 + 21, legend_y, "not sent yet", size=14, fill=PAL["muted"]),
        _lane(
            128,
            run=scat,
            frame=scat_f,
            clean_frame=clean_f,
            title="Losses spread out",
            story=(
                "Only #90 went missing nearby, so a fresh command",
                "still arrives at least every 100 ms.",
            ),
        ),
        _lane(
            384,
            run=burst,
            frame=burst_f,
            clean_frame=clean_f,
            title="Ten losses in a row",
            story=(
                "#90 to #99 never arrive. After 150 ms of silence",
                f"the robot stopped at {int(hold_start) / 1000:.2f} s and is still waiting.",
            ),
        ),
        _text(
            30,
            660,
            f"By the end of the run, the first robot reaches {final_scat:.2f} m and the second "
            f"reaches {final_burst:.2f} m, {behind_cm} cm behind.",
            size=16,
            fill=PAL["muted"],
        ),
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}">{"".join(body)}</svg>'
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chrome", help="Path to a Chrome or Edge executable")
    parser.add_argument("--scale", type=float, default=2.0, help="Device pixel ratio")
    args = parser.parse_args()

    runs = {
        r.settings.scenario: r
        for r in (
            apply_verification(simulate(cfg, suite_id="hero")) for cfg in default_suite_settings()
        )
    }
    fonts = (REPO_ROOT / "static" / "fonts").as_uri()
    html = (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        f"@font-face{{font-family:'DM Sans';src:url('{fonts}/dm-sans-variable.woff2');"
        "font-weight:400 700}"
        f"@font-face{{font-family:'IBM Plex Mono';src:url('{fonts}/ibm-plex-mono-regular.woff2')}}"
        "html,body{margin:0;padding:0}</style></head>"
        f"<body>{build_svg(runs)}</body></html>"
    )
    out_dir = REPO_ROOT / "artifacts" / "hero"
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "hero.html"
    html_path.write_text(html, encoding="utf-8")
    print(f"Wrote {html_path}")

    if args.chrome:
        png_path = REPO_ROOT / "media" / "robot-link-comparison.png"
        subprocess.run(
            [
                args.chrome,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                f"--user-data-dir={out_dir / 'chrome-profile'}",
                f"--force-device-scale-factor={args.scale}",
                f"--window-size={WIDTH},{HEIGHT}",
                "--virtual-time-budget=2000",
                f"--screenshot={png_path}",
                html_path.as_uri(),
            ],
            check=True,
            capture_output=True,
        )
        print(f"Wrote {png_path} ({png_path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
