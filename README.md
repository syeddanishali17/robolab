# Robot Link Lab

**Two links each lost ten commands. One kept the robot moving. The other stopped it for 400 ms.**

Robot Link Lab is an interactive Python and Streamlit test bench that shows how wireless packet loss and network delays affect a moving robot—and how to verify that the robot's safety timer stops and restarts motion on schedule.

![Four-scenario comparison preview showing Clean and Scattered 5% loss finishing at 9.99 m with 0 ms HOLD, while Burst 5% loss and Delay stall 0% loss both enter ON HOLD at 4.610 s for 400 ms and finish 0.40 m behind at 9.59 m](media/robot-link-comparison.png)

- **12-second captioned animation:** [Watch the MP4 clip](media/robot-link-demo-12s.mp4) ([WebVTT captions](media/robot-link-demo-12s.vtt)) — also playable inside the app via **Watch 12 s**.
- **Sample audit report & logs:** [report.md](reports/example/report.md) · [settings.json](reports/example/settings.json) · [messages.csv](reports/example/messages.csv) · [delivery_attempts.csv](reports/example/delivery_attempts.csv) · [state_changes.csv](reports/example/state_changes.csv) · [checks.csv](reports/example/checks.csv)
- **Automated verification:** `111` tests in [tests/](tests/) · [GitHub Actions CI](.github/workflows/test.yml)

---

## Why this project exists

Warehouse and factory robots rely on a steady stream of wireless movement commands. If the network goes quiet for too long, the robot cannot safely keep rolling on an outdated instruction—its **watchdog timer** must pause motion (**ON HOLD**) until a fresh command arrives.

A single headline number like **"5% packet loss"** hides what really matters: **how long the robot goes without a usable command.** Robot Link Lab makes that visible, measurable, and repeatable:

- **Isolated drops** rarely cause a stop because the next message arrives before the timer runs out.
- **Clustered drops** (several missing commands in a row) let the timer expire and stop the robot.
- **Delayed commands** can cause the exact same stop with **0% packet loss** if messages sit in transit too long and arrive stale.

---

## The core experiment (in 30 seconds)

A simulated robot travels along a straight track for **10 seconds** (`10,000 ms`) at **1.00 m/s**:

- **Command rate:** 200 commands sent once every **50 ms** (20 Hz), with **10 ms** normal delivery time.
- **Freshness rule:** Any command older than **100 ms** when it arrives is rejected as stale.
- **Safety timer (timeout):** If **150 ms** pass without a fresh, valid command, the robot switches to **ON HOLD** and stops until a fresh command restores motion.

### Four side-by-side scenarios

| Scenario | What happens on the link | Lost | Rejected | Accepted | Longest gap | HOLD pause | Final distance | Link verdict | Receiver check |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| **Clean** | Normal delivery | 0 | 0 | 200 | 50 ms | 0 ms | 9.99 m | Met | Passed |
| **Scattered loss (5%)** | 10 isolated drops (`#10, #30, …, #190`) | 10 | 0 | 190 | 100 ms | 0 ms | 9.99 m | Met | Passed |
| **Burst loss (5%)** | 10 consecutive drops (`#90–#99`) | 10 | 0 | 190 | 550 ms | **400 ms** | 9.59 m | Missed | Passed |
| **Delay stall (0%)** | `#90–#99` held in transit, released at `5,010 ms` | 0 | 9 | 191 | 550 ms | **400 ms** | 9.59 m | Missed | Passed |

> **Why are there two verdicts?**
> - **Link verdict (`Met` / `Missed`)** asks: *Did the wireless link keep the robot moving without interruption?*
> - **Receiver check (`Passed` / `Failed`)** asks: *Did the robot's safety timer stop and restart at the exact right milliseconds?* Even when the link fails (`Missed`), a trustworthy receiver must still pass its safety check (`Passed`).

<details>
<summary><strong>Step-by-step plain-text walkthrough (for skipping the video)</strong></summary>

1. **Scattered loss (5% · 10 drops):** Dropping every 20th command leaves at most a `100 ms` gap between fresh arrivals—well under the `150 ms` timer. The robot never pauses (`0 ms HOLD`, `9.99 m`, same as Clean).
2. **Burst loss (5% · 10 consecutive drops):** Command `#89` arrives at `4,460 ms`, setting the timer deadline to `4,610 ms`. Losing the first three commands (`#90`, `#91`, `#92`) causes the robot to stop at `4,610 ms`. The remaining seven drops (`#93–#99`) keep it stopped until `#100` resumes motion at `5,010 ms`—a `400 ms` stop that leaves the robot `0.40 m` behind Clean.
3. **Delay stall (0% loss):** No commands are lost, yet `#90–#99` pile up in the network until `5,010 ms`. Because nothing fresh arrives by `4,610 ms`, the robot stops on schedule. When the batch finally arrives at `5,010 ms`, `#90–#98` are `510–110 ms` old (too stale, rejected), while `#99` is `60 ms` old (fresh enough) and restarts motion—producing the exact same `400 ms` pause with zero packet loss.

</details>

### Try one simple change (`k = 2 → k = 3`)

Inside the **Compare** view, total loss stays locked at **10 of 200 (5%)** while you slide how many drops happen in a row (`k = 1` to `10`):

- At **`k = 2`** (`#90–#91` dropped plus 8 isolated drops including `#170`), `#92` arrives at `4,610 ms`—right on the deadline—and keeps the robot moving (**0 ms HOLD**).
- Move just **one** drop from `#170` to `#92` (**`k = 3`**): total loss is still **5%**, but `#92` is gone, so the robot stops for **50 ms** until `#93` arrives at `4,660 ms`.

---

## What you can explore in the app

1. **Compare & Replay**
   - Watch an animated, zoomed track replay alongside a synchronized 4-scenario timeline, step forward/backward by `±50 ms` or exact events (`Shift+N`), inspect every stop down to individual command ages, follow the built-in 3-step **Guided tour**, or open **Watch 12 s**.
2. **Tolerance & Random Loss**
   - Click any cell in the **189-cell heatmap** (`0–20` consecutive drops × `100–500 ms` timeouts) to inspect the trade-off between fewer pauses and longer uncommanded travel (`0.15 m` at `150 ms` vs `0.50 m` at `500 ms`), then click **Replay this case**.
   - Review **40,000 precomputed random trials** (`data/study-summary.json`, seed `387`) showing why bursty 5% loss pauses robots far more often (`~72–77%` of runs) than independent 5% loss (`2.31%` exact, `2.46%` simulated).
3. **Measured 5G Delay**
   - Inspect **210 real indoor private 5G trials** from TU Wien ([data/latency_trials_raw_210.csv](data/latency_trials_raw_210.csv), [PROVENANCE.md](data/PROVENANCE.md)) on a 7 × 6 heatmap across sites `Q1–Q7` and rates `1–500 Mbps`.
   - See all **3 author-flagged invalid trials** (`valid_owd == 0` at `Q1 @ 50 Mbps`) transparently separated and explained rather than silently hidden or replaced, plus a simulated fixed-delay comparison (`15 ms` vs `36 ms`) against a `25 ms` delivery target.
4. **Saved Runs & Evidence Bundles**
   - Save comparisons (to local SQLite in `local` mode, or per-visitor session history in `public` mode), reopen any snapshot read-only without re-running the simulator, diff changed inputs and outputs side by side, and download a complete 6-file **ZIP evidence bundle**.

---

## Quick start (run locally)

Requires **Python 3.13** and **[uv](https://docs.astral.sh/uv/)**. After installing locked dependencies, the app, tests, and CLI work completely offline.

```bash
git clone https://github.com/syeddanishali17/robolab.git
cd robolab
uv sync --locked

# Launch the interactive Streamlit app (public session mode by default)
uv run --locked streamlit run app.py
```

To enable local SQLite run history (`.local/robot-link.sqlite3`):

```powershell
# PowerShell (Windows)
$env:ROBOT_LINK_MODE = 'local'
uv run --locked streamlit run app.py
```

```bash
# bash / zsh (macOS & Linux)
ROBOT_LINK_MODE=local uv run --locked streamlit run app.py
```

---

## Running tests & CLI checks

```bash
# Linting, formatting, strict typing, and all 111 automated tests
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --strict robot_link run_suite.py
uv run --locked mypy app.py views
uv run --locked python -m pytest -q

# Reproduce the 4 reference runs, verify against golden fixtures, and export a ZIP
uv run --locked python run_suite.py --suite standard --verify-golden

# Reopen a saved SQLite comparison by ID and export its report without simulating
uv run --locked python run_suite.py --reopen SUITE_OR_RUN_ID --out artifacts/reopen-check

# Validate the 210-trial TU Wien 5G CSV and verify all reference cells
uv run --locked python run_suite.py --validate-data data/latency_trials_raw_210.csv

# Regenerate the 40,000-trial stochastic summary with full provenance
uv run --locked python run_suite.py --study --seed 387 --runs 10000
```

---

## Project layout

```text
robolab/
├── app.py                        Streamlit entry point and navigation
├── run_suite.py                  CLI batch runner, verifier, SQLite loader, and exporter
├── robot_link/                   Pure simulation engine, independent verifier, metrics, SQLite & CSV validator
├── views/                        Streamlit views (Compare, Replay, Tolerance, Measured delay, Saved runs, SVG visuals)
├── scenarios/default.json        Default 10-loss burst configuration
├── data/                         Versioned TU Wien 5G CSV, provenance notes, and precomputed 40k-trial summary
├── reports/example/              Reviewed sample evidence bundle (report.md, settings.json, 4 CSVs, ZIP)
├── media/                        12-second captioned MP4 replay, WebVTT captions, and still preview
├── static/fonts/                 Self-hosted DM Sans & IBM Plex Mono fonts and OFL licenses
├── tests/                        111 unit, integration, invariant, SQLite, golden-fixture, and AppTest checks
└── .github/workflows/test.yml    Automated Linux CI checks on every push and pull request
```

---

## Design principles & boundaries

- **Deterministic & auditable:** Integer millisecond clock (`[0, 10,000)` ms), frozen immutable event traces, strict arrival tie-breaking (valid arrival at exact deadline prevents `HOLD`; rejected arrival does not), and independent interval verification (`verify.py`) so the receiver never grades its own work.
- **No silent recalculation:** Replaying, seeking, inspecting pauses, or reopening a saved archive always reads stored traces verbatim and preserves original UTC timestamps.
- **Honest scope limits:** The robot model uses straight-line `1.00 m/s` kinematics with instantaneous speed changes and omits physical braking, obstacle sensing, RF channel physics, and functional safety certification.

---

## Credits & licenses

- **Code:** [MIT License](LICENSE)
- **Measured 5G dataset:** Osman Bodur, Sami Çağlayan, Neslihan Demir, Günther Poszvek, and Friedrich Bleicher (2026), *Measurement dataset and analysis code, version 1.0.1* ([DOI: 10.48436/nw34t-zt678](https://doi.org/10.48436/nw34t-zt678)), associated article in *Network* 6(3), 78 ([DOI: 10.3390/network6030078](https://doi.org/10.3390/network6030078)), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). See [data/PROVENANCE.md](data/PROVENANCE.md) for checksum and exact transformations.
- **Typography:** `DM Sans` ([OFL-DM-Sans.txt](static/fonts/OFL-DM-Sans.txt)) and `IBM Plex Mono` ([OFL-IBM-Plex-Mono.txt](static/fonts/OFL-IBM-Plex-Mono.txt)) under the SIL Open Font License 1.1.
