# Robot Link Lab

**Two links each lost ten commands. One kept the robot moving. The other stopped it for 400 ms.**

Robot Link Lab is a deterministic Python command-link test bench and interactive Streamlit replay for studying how packet loss clustering, stale-command delay, and receiver watchdog timeouts interrupt robot motion.

![Four-scenario comparison preview showing Clean and Scattered 5% loss finishing at 9.99 m with 0 ms HOLD, while Burst 5% loss and Delay stall 0% loss both enter ON HOLD at 4.610 s for 400 ms and finish 0.40 m behind at 9.59 m](media/robot-link-comparison.png)

- **12-second captioned replay:** [media/robot-link-demo-12s.mp4](media/robot-link-demo-12s.mp4) ([WebVTT captions](media/robot-link-demo-12s.vtt)) — 4 seconds each for Scattered loss (5%), Burst loss (5%), and zero-loss Delay stall (0%), also playable inside the app via **Watch 12 s**.
- **Reviewed evidence bundle:** [reports/example/report.md](reports/example/report.md) · [settings.json](reports/example/settings.json) · [messages.csv](reports/example/messages.csv) · [delivery_attempts.csv](reports/example/delivery_attempts.csv) · [state_changes.csv](reports/example/state_changes.csv) · [checks.csv](reports/example/checks.csv)
- **Automated checks:** [tests/](tests/) (acceptance IDs `E01`–`E12`, `S01`–`S03`, `U01`–`U05`, `A01`–`A02`, `D01`–`D02`, and `R01`) · [CI workflow](.github/workflows/test.yml)

<details>
<summary><strong>Plain-text summary (for skipping the clip)</strong></summary>

A simulated warehouse robot moves along a straight track at `1.00 m/s` on a `[0, 10,000)` ms window, receiving `200` commands at `20 Hz` (`50 ms` interval) with `10 ms` baseline one-way delay, a `100 ms` maximum command age, and a `150 ms` arrival-based watchdog timeout:

1. **Scattered loss (5% · 10 isolated drops):** Commands `#10, #30, …, #190` are dropped. The longest gap between accepted arrivals is `100 ms` (`< 150 ms` timeout), so the robot never pauses (`0 ms HOLD`, `9.99 m`, **Link: Met · Receiver: Passed**).
2. **Burst loss (5% · 10 consecutive drops):** Commands `#90–#99` are dropped. After `#89` arrives at `4,460 ms`, losing `#90`, `#91`, and `#92` triggers `HOLD` at `4,610 ms`; `#93–#99` prolong the stop until `#100` resumes motion at `5,010 ms` (`400 ms HOLD`, `9.59 m`, `0.40 m` behind clean, **Link: Missed · Receiver: Passed**).
3. **Delay stall (0% loss):** Commands `#90–#99` are held in transit and released together at `5,010 ms`. Because nothing fresh arrives by `4,610 ms`, the robot enters `HOLD`. At `5,010 ms`, `#90–#98` are `510–110 ms` old (`> 100 ms`) and rejected; `#99` (`60 ms` old) restarts motion and `#100` (`10 ms`) is accepted (`400 ms HOLD`, `9.59 m`, **Link: Missed · Receiver: Passed**).

</details>

---

## Four reference runs

| Scenario | Injected change | Lost | Rejected | Accepted | Longest gap | HOLD | Final position | Link | Receiver |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| Clean | None | 0 | 0 | 200 | 50 ms | 0 ms | 9.99 m | Met | Passed |
| Scattered loss | Drop `#10, #30, …, #190` | 10 | 0 | 190 | 100 ms | 0 ms | 9.99 m | Met | Passed |
| Burst loss | Drop `#90–#99` inclusive | 10 | 0 | 190 | 550 ms | 400 ms | 9.59 m | Missed | Passed |
| Delay stall | Release `#90–#99` together at `5,010 ms` | 0 | 9 | 191 | 550 ms | 400 ms | 9.59 m | Missed | Passed |

All four runs spend `10 ms` in initial `WAITING`, which is why Clean finishes at `9.99 m`. The standard suite exports exactly **800 command rows** and **780 delivery attempt rows** before headers.

### Try one change (`k = 2 → k = 3`)

In the **Compare** view, total loss stays fixed at **10 of 200 (5%)** while you move **Consecutive losses** (`k = 1..10`):

- At `k = 2` (`#90–#91` plus 8 isolated drops including `#170`), `#92` arrives at `4,610 ms` — exactly on the deadline — and **wins the tie** (`0 ms HOLD`).
- Moving that single drop from `#170` to `#92` (`k = 3`) keeps total loss at `5%`, removes the rescue command at `4,610 ms`, and creates a `50 ms HOLD` until `#93` arrives at `4,660 ms`.

---

## Analysis & measured data

- **Tolerance boundary (189 simulated cells):** Sweeps an isolated burst at `#90` (`0–20` drops) across `100–500 ms` timeouts (`50 ms` steps). Every cell matches the closed-form interior-burst rule `HOLD = max(0, (k + 1) × 50 − timeout)` (`tolerable_losses = floor(timeout / 50) − 1`), highlighting the safety trade-off between pause reduction and uncommanded travel distance (`0.15 m` at `150 ms` vs `0.50 m` at `500 ms`).
- **40,000-trial stochastic study (`data/study-summary.json`):** Precomputed with `random.Random(387)` at target loss `L = 0.05` and `150 ms` timeout across four loss models (`10,000` trials each). Independent loss matches the exact analytical probability `2.3132%` (`~1 ms` mean HOLD), whereas two-state bursty loss rises to `~72–77%` of runs hit and `~120–370 ms` mean HOLD across all runs.
- **Measured indoor 5G latency (`data/latency_trials_raw_210.csv`, [PROVENANCE.md](data/PROVENANCE.md)):** Validates all `210` unique `(Q1–Q7 × {1, 10, 50, 100, 200, 500} Mbps × trials 1–5)` rows, transparently excludes the `3` author-flagged invalid rows (`valid_owd == 0` at `Q1 @ 50 Mbps` trials 3–5 due to clock offset/wraparound) without replacing them, and reports `207` valid trials (`169` with at least one peak `> 100 ms`, mean valid loss `~0.0923%`). Includes the simulated fixed-delay follow-up comparing `Q5` at `200 Mbps` (`15 ms`) vs `500 Mbps` (`36 ms`) against a `25 ms` delivery target.

---

## Key engineering invariants

1. **Exact-deadline tie rule:** Simultaneous arrivals at `t` are processed in ascending `(seq, attempt_no)` order before a deadline at `t` expires. A fresh command arriving right at `deadline` resets the timer and prevents `HOLD`; a rejected arrival at `deadline` cannot rescue the link (`E05`).
2. **Immutable trace replay:** `simulate()` produces a frozen `RunResult`. `frame_at(result, t_ms)` reads strictly from stored events with timestamps `<= t_ms` — seeking, replaying, inspecting, or reopening an archive never regenerates faults or reveals future commands (`U02`, `U03`, `S01`).
3. **Independent verification:** `verify()` builds an independent reference acceptance pass and merges `[a, min(a + timeout, end))` movement intervals so both boundary endpoints, transitions, and verdicts are checked without trusting the receiver's own summary (`E12`).
4. **Transparent data exclusions:** All `210` published rows are kept verbatim; `valid_owd == 0` rows are separated prior to delay aggregation and displayed explicitly rather than dropped silently or imputed (`D01`, `D02`).
5. **Local vs public isolation:** `ROBOT_LINK_MODE` is read server-side only (default `public`). Public mode stores temporary snapshots in per-visitor `st.session_state` (capped at 10 without silent eviction) and never reads or writes local SQLite (`R01`).

---

## Reproduce locally

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/). After `uv sync --locked`, all checks and batch commands run fully offline.

```powershell
# Install locked dependencies
uv sync --locked

# Static checks and full test suite
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --strict robot_link run_suite.py
uv run --locked mypy app.py views
uv run --locked python -m pytest -q

# CLI verification and data validation
uv run --locked python run_suite.py --suite standard --verify-golden
uv run --locked python run_suite.py --validate-data data/latency_trials_raw_210.csv

# Launch the interactive Streamlit interface (public session mode by default)
uv run --locked streamlit run app.py

# Or launch with local SQLite persistence enabled
$env:ROBOT_LINK_MODE = 'local'
uv run --locked streamlit run app.py
```

Additional CLI commands:

- `uv run --locked python run_suite.py --reopen SUITE_ID --out PATH` — reopen a saved SQLite comparison and export its ZIP without simulating.
- `uv run --locked python run_suite.py --study --seed 387 --runs 10000` — regenerate the 40,000-trial stochastic summary into an unused `artifacts/` directory.

---

## Assumptions, limits, and attribution

- **Simulation limits:** Straight-line `1.00 m/s` kinematics with instantaneous speed changes, integer millisecond clock (`[0, 10,000)` ms), and no braking dynamics, obstacle sensing, RF propagation model, or independent safety controller. Survival-time terminology references 3GPP TS 22.104 for vocabulary only and claims no standard conformance.
- **Measured dataset attribution:** Osman Bodur, Sami Çağlayan, Neslihan Demir, Günther Poszvek, and Friedrich Bleicher (2026), *Measurement dataset and analysis code, version 1.0.1* ([DOI: 10.48436/nw34t-zt678](https://doi.org/10.48436/nw34t-zt678)), associated article in *Network* 6(3), 78 ([DOI: 10.3390/network6030078](https://doi.org/10.3390/network6030078)). Data licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); see [data/PROVENANCE.md](data/PROVENANCE.md) for checksum and exact transformations.
- **Self-hosted typography:** `DM Sans` ([static/fonts/OFL-DM-Sans.txt](static/fonts/OFL-DM-Sans.txt)) and `IBM Plex Mono` ([static/fonts/OFL-IBM-Plex-Mono.txt](static/fonts/OFL-IBM-Plex-Mono.txt)) licensed under the SIL Open Font License 1.1.
- **Code license:** [MIT License](LICENSE).
