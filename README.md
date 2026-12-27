# Robot Link Lab

**Two links each lost ten commands. Only one of them stopped the robot.**

"5% packet loss" sounds like a complete answer, but it hides the thing a moving robot actually cares about: how long it goes without hearing from its controller. I built Robot Link Lab to make that visible. It's a small Python simulator with a Streamlit app that lets you replay a robot's run millisecond by millisecond and watch what each lost or late command does to it.

In the default example, two links each drop 10 of 200 commands. When the losses are spread out, the robot never notices. When all ten happen back to back, it stops for **400 ms** and finishes **40 cm behind**.

[Watch the 12-second replay](media/robot-link-demo-12s.mp4) · [Read the captions](media/robot-link-demo-12s.vtt) · [See a sample report](reports/example/report.md)

![Comparison at 4.81 seconds showing two links with 5% packet loss: scattered losses keep the robot moving at 4.80 m, while ten losses in a row leave it stopped at 4.60 m, 20 cm behind.](media/robot-link-comparison.png)

*Halfway through the burst stop, the second robot is already 20 cm behind. By the time it moves again at 5.01 s, the gap has doubled to 40 cm.*

## How the robot decides to stop

The controller sends a fresh command every 50 ms, and each one normally takes 10 ms to arrive. The robot's receiver follows two simple rules:

1. **Ignore stale commands.** Anything older than 100 ms when it arrives gets thrown away.
2. **Stop when things go quiet.** If 150 ms pass without a usable command, the robot stops and waits.

The first rule judges each message on its own. The second one watches the clock. A bad link can trip either rule, and the app shows you which one it was.

| Default run | Lost | Rejected | Longest wait for an update | Time stopped | Final position |
|---|---:|---:|---:|---:|---:|
| Clean | 0 | 0 | 50 ms | 0 ms | 9.99 m |
| Scattered | 10 | 0 | 100 ms | 0 ms | 9.99 m |
| Clustered, ten in a row | 10 | 0 | 550 ms | 400 ms | 9.59 m |
| Delay stall | 0 | 9 | 550 ms | 400 ms | 9.59 m |

The last two rows end up in exactly the same place for different reasons. In the clustered run, `#89` arrives at 4.460 s and then nothing gets through, so the timer runs out at 4.610 s. In the delay stall, nothing is lost at all. The commands are simply stuck in the network. Either way, the next usable command lands at 5.010 s. The robot keeps rolling for the first 150 ms of that 550 ms wait and sits still for the other 400 ms.

## Things to try in the app

Open **Compare** and pick the **2 in a row** preset. Command `#92` arrives at 4.610 s, the exact moment the timer would run out. It still counts, so the robot keeps going.

Now pick **3 in a row**. All this does is move one loss from `#170` to `#92`. The total is still 10 out of 200, but the next command to arrive is now `#93`, 50 ms too late, and the robot stops for those 50 ms.

Then switch to **Delay stall**. Nothing is lost here, and the robot still stops. At 5.010 s, eleven commands show up at once: the ten that were held up, plus `#100` right on schedule. Nine of them are too old and get rejected. `#99` is only 60 ms old, so the receiver takes it and the robot starts moving again. Click the **Recovery** shortcut to jump straight to that moment.

In these runs you'll see **Link: Missed** and **Receiver: Passed** side by side. That isn't a contradiction. The link let the robot down, but the receiver did its job by stopping and restarting at exactly the right times. A separate [verifier](robot_link/verify.py) rebuilds the expected timeline from the delivery log and checks every pause against it, so the receiver never gets to grade its own homework.

## Run it yourself

You'll need Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/syeddanishali17/robolab.git
cd robolab
uv sync --locked
uv run --locked streamlit run app.py
```

Saved runs only last for your browser session by default, so download the ZIP if you want to keep one. If you'd rather keep a history on disk (in `.local/robot-link.sqlite3`), start the app in local mode:

```powershell
# PowerShell (Windows)
$env:ROBOT_LINK_MODE = 'local'
uv run --locked streamlit run app.py
```

```bash
# bash / zsh (macOS & Linux)
ROBOT_LINK_MODE=local uv run --locked streamlit run app.py
```

## More experiments

- **Tolerance.** Change the timeout and the length of a single burst, and see where the robot starts stopping. A longer timeout hides more losses, but it also lets the robot keep driving on an old instruction. At 1 m/s, a 500 ms timeout means up to half a metre.
- **Random loss.** [40,000 simulated runs](data/study-summary.json) across four loss models, all set to the same 5% average. With independent losses, only 2.46% of runs had a stop. When losses came in bursts averaging four commands, 76.62% did.
- **Measured delay.** [210 real indoor 5G trials from TU Wien](data/PROVENANCE.md). The authors flagged three as invalid, and the app shows those three instead of quietly dropping them. Keep in mind that these are per-trial summaries, so they can't tell us whether slow packets came one after another.
- **Saved runs.** Reopen an earlier comparison exactly as it was, without running the simulation again. The [example archive](reports/example/evidence.zip) holds the report, the settings, every [sent command](reports/example/messages.csv), every [delivery attempt](reports/example/delivery_attempts.csv), the robot's [state changes](reports/example/state_changes.csv) and the [verification checks](reports/example/checks.csv).

## What this doesn't model

This is a teaching tool, not a safety analysis. The robot drives in a straight line at a steady 1 m/s and can stop or start instantly. There's no braking distance, no obstacle detection and no radio physics. (The clean run finishes at 9.99 m instead of 10 m because the first command only arrives 10 ms in.) Please don't use these numbers to choose a timeout for a real robot.

## Checking the results

The [simulation](robot_link/engine.py) works in whole milliseconds and millimetres, so every result is exact and repeatable. The [app](views/) only replays stored events and never quietly recalculates them. From the repository root, these commands run the tests, reproduce the four reference runs and validate the measured data:

```bash
uv run --locked python -m pytest -q
uv run --locked python run_suite.py --suite standard --verify-golden
uv run --locked python run_suite.py --validate-data data/latency_trials_raw_210.csv
```

<details>
<summary>Rebuild the random study, reopen a saved run, or run the code checks</summary>

```bash
uv run --locked python run_suite.py --study --seed 387 --runs 10000

# Replace SUITE_OR_RUN_ID with an ID printed by the standard run.
uv run --locked python run_suite.py --reopen SUITE_OR_RUN_ID --out artifacts/reopen-check

uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --strict robot_link run_suite.py
uv run --locked mypy app.py views
```

The same checks run automatically on every push and pull request through [GitHub Actions](.github/workflows/test.yml).

</details>

## Credits and licenses

- **Code:** [MIT License](LICENSE)
- **Measured 5G dataset:** Osman Bodur, Sami Çağlayan, Neslihan Demir, Günther Poszvek and Friedrich Bleicher (2026), *Measurement dataset and analysis code, version 1.0.1* ([DOI: 10.48436/nw34t-zt678](https://doi.org/10.48436/nw34t-zt678)), with the associated article in *Network* 6(3), 78 ([DOI: 10.3390/network6030078](https://doi.org/10.3390/network6030078)). Licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). See [data/PROVENANCE.md](data/PROVENANCE.md) for the checksum and the exact transformations applied.
- **Typography:** `DM Sans` ([OFL-DM-Sans.txt](static/fonts/OFL-DM-Sans.txt)) and `IBM Plex Mono` ([OFL-IBM-Plex-Mono.txt](static/fonts/OFL-IBM-Plex-Mono.txt)) under the SIL Open Font License 1.1.
