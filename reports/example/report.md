# Robot Link Lab — Evidence Report

Motion paused for 400 ms. Command #89 arrived at 4,460 ms. No fresh command arrived by 4,610 ms, so the receiver stopped. Command #100 restored motion at 5,010 ms. The robot finished 0.40 m behind the clean run. Link continuity was missed. The receiver followed its timer rule.

## Provenance

- **Suite ID**: `example-standard-v1`
- **Saved timestamp (UTC)**: `2026-12-27T15:30:00+00:00`
- **Source**: `simulation`
- **Engine version**: `0.1.0`
- **Schema version**: `1`
- **Runs included**: 4

## Comparison Summary

| Scenario | Run ID | Lost | Rejected | Accepted | Longest gap | HOLD | Final position | Behind clean | Link | Receiver |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| Clean | `example-clean` | 0 | 0 | 200 | 50 ms | 0 ms | 9.99 m | 0.00 m | Met | Passed |
| Scattered loss | `example-scattered` | 10 | 0 | 190 | 100 ms | 0 ms | 9.99 m | 0.00 m | Met | Passed |
| Burst loss | `example-burst` | 10 | 0 | 190 | 550 ms | 400 ms | 9.59 m | 0.40 m | Missed | Passed |
| Delay stall | `example-delay-stall` | 0 | 9 | 191 | 550 ms | 400 ms | 9.59 m | 0.40 m | Missed | Passed |

## Experiment Conditions & Assumptions

- Observation window: half-open `[0, 10,000)` ms
- Command interval: `50` ms (`200` commands)
- Baseline one-way delay: `10` ms
- Maximum command age: `100` ms
- Receiver timeout: `150` ms from last accepted arrival
- Fixed robot speed: `1,000` mm/s (instantaneous speed transitions)
- Tie-breaking: valid arrival at exact deadline prevents HOLD; rejected arrival does not.

## Pause & Verification Details

### Clean (`example-clean`)

- Saved timestamp (UTC): `2026-12-27T15:30:00+00:00`
- Summary: Motion did not pause after startup. The robot moved for 9,990 ms and reached 9.99 m. Link continuity was met. The receiver followed its timer rule.

| Check | Status | Expected | Observed | Explanation |
|---|---|---|---|---|
| `arrival_ledger` | Passed | `200 valid sorted attempts` | `200 valid sorted attempts` | All scheduled arrivals are present in (arrival_ms, seq, attempt_no) order. |
| `acceptance_decisions` | Passed | `200 accepted across 200 attempts` | `200 accepted across 200 attempts` | Every attempt age, decision, and reason matches the independent reference pass. |
| `hold_intervals` | Passed | `[]` | `[]` | Observed HOLD interval boundaries match the independently merged schedule. |
| `state_intervals` | Passed | `WAITING[0, 10), MOVING[10, 10000)` | `WAITING[0, 10), MOVING[10, 10000)` | All WAITING, MOVING, and HOLD interval endpoints match the independent calculation. |
| `transitions` | Passed | `1 transition(s) matching timestamps and triggers` | `1 transition(s) matching timestamps and triggers` | All transition timestamps, states, trigger sequences, and positions match. |
| `totals_and_position` | Passed | `waiting=10, moving=9990, hold=0, pos=9990, link=Met` | `waiting=10, moving=9990, hold=0, pos=9990, link=Met` | State durations, final position, and link continuity verdict match. |

### Scattered loss (`example-scattered`)

- Saved timestamp (UTC): `2026-12-27T15:30:00+00:00`
- Summary: Motion did not pause after startup. The robot moved for 9,990 ms and reached 9.99 m. The robot finished 0.00 m behind the clean run. Link continuity was met. The receiver followed its timer rule.

| Check | Status | Expected | Observed | Explanation |
|---|---|---|---|---|
| `arrival_ledger` | Passed | `190 valid sorted attempts` | `190 valid sorted attempts` | All scheduled arrivals are present in (arrival_ms, seq, attempt_no) order. |
| `acceptance_decisions` | Passed | `190 accepted across 190 attempts` | `190 accepted across 190 attempts` | Every attempt age, decision, and reason matches the independent reference pass. |
| `hold_intervals` | Passed | `[]` | `[]` | Observed HOLD interval boundaries match the independently merged schedule. |
| `state_intervals` | Passed | `WAITING[0, 10), MOVING[10, 10000)` | `WAITING[0, 10), MOVING[10, 10000)` | All WAITING, MOVING, and HOLD interval endpoints match the independent calculation. |
| `transitions` | Passed | `1 transition(s) matching timestamps and triggers` | `1 transition(s) matching timestamps and triggers` | All transition timestamps, states, trigger sequences, and positions match. |
| `totals_and_position` | Passed | `waiting=10, moving=9990, hold=0, pos=9990, link=Met` | `waiting=10, moving=9990, hold=0, pos=9990, link=Met` | State durations, final position, and link continuity verdict match. |

### Burst loss (`example-burst`)

- Saved timestamp (UTC): `2026-12-27T15:30:00+00:00`
- Summary: Motion paused for 400 ms. Command #89 arrived at 4,460 ms. No fresh command arrived by 4,610 ms, so the receiver stopped. Command #100 restored motion at 5,010 ms. The robot finished 0.40 m behind the clean run. Link continuity was missed. The receiver followed its timer rule.

| Check | Status | Expected | Observed | Explanation |
|---|---|---|---|---|
| `arrival_ledger` | Passed | `190 valid sorted attempts` | `190 valid sorted attempts` | All scheduled arrivals are present in (arrival_ms, seq, attempt_no) order. |
| `acceptance_decisions` | Passed | `190 accepted across 190 attempts` | `190 accepted across 190 attempts` | Every attempt age, decision, and reason matches the independent reference pass. |
| `hold_intervals` | Passed | `[[4610, 5010)]` | `[[4610, 5010)]` | Observed HOLD interval boundaries match the independently merged schedule. |
| `state_intervals` | Passed | `WAITING[0, 10), MOVING[10, 4610), HOLD[4610, 5010), MOVING[5010, 10000)` | `WAITING[0, 10), MOVING[10, 4610), HOLD[4610, 5010), MOVING[5010, 10000)` | All WAITING, MOVING, and HOLD interval endpoints match the independent calculation. |
| `transitions` | Passed | `3 transition(s) matching timestamps and triggers` | `3 transition(s) matching timestamps and triggers` | All transition timestamps, states, trigger sequences, and positions match. |
| `totals_and_position` | Passed | `waiting=10, moving=9590, hold=400, pos=9590, link=Missed` | `waiting=10, moving=9590, hold=400, pos=9590, link=Missed` | State durations, final position, and link continuity verdict match. |

### Delay stall (`example-delay-stall`)

- Saved timestamp (UTC): `2026-12-27T15:30:00+00:00`
- Summary: Motion paused for 400 ms. Command #89 arrived at 4,460 ms. No fresh command arrived by 4,610 ms, so the receiver stopped. Command #99 restored motion at 5,010 ms. The robot finished 0.40 m behind the clean run. Link continuity was missed. The receiver followed its timer rule.

| Check | Status | Expected | Observed | Explanation |
|---|---|---|---|---|
| `arrival_ledger` | Passed | `200 valid sorted attempts` | `200 valid sorted attempts` | All scheduled arrivals are present in (arrival_ms, seq, attempt_no) order. |
| `acceptance_decisions` | Passed | `191 accepted across 200 attempts` | `191 accepted across 200 attempts` | Every attempt age, decision, and reason matches the independent reference pass. |
| `hold_intervals` | Passed | `[[4610, 5010)]` | `[[4610, 5010)]` | Observed HOLD interval boundaries match the independently merged schedule. |
| `state_intervals` | Passed | `WAITING[0, 10), MOVING[10, 4610), HOLD[4610, 5010), MOVING[5010, 10000)` | `WAITING[0, 10), MOVING[10, 4610), HOLD[4610, 5010), MOVING[5010, 10000)` | All WAITING, MOVING, and HOLD interval endpoints match the independent calculation. |
| `transitions` | Passed | `3 transition(s) matching timestamps and triggers` | `3 transition(s) matching timestamps and triggers` | All transition timestamps, states, trigger sequences, and positions match. |
| `totals_and_position` | Passed | `waiting=10, moving=9590, hold=400, pos=9590, link=Missed` | `waiting=10, moving=9590, hold=400, pos=9590, link=Missed` | State durations, final position, and link continuity verdict match. |
