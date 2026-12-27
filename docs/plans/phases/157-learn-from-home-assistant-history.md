# Phase 157: Learn from Home Assistant's own hourly history

Status: Done, merged (1e73bf79ebc58947cd0b671ac1e5015e16af73dd, PR #303), released in 2.3.28. (User request 27/12/2026). Size: S, ~60k est.

## Goal

Read the hourly load, grid import, grid export and battery SOC that Home Assistant already keeps, so learning and savings estimates cover months, not weeks.

## Why (evidence, 26/12/2026)

- The debug stream holds only 13 near-complete days with hourly load, all Nov-Dec. Restarts lost the rest until phase 152. The phase 153 saving rests on those 13 days, and there is nothing for spring or summer.
- Home Assistant keeps hourly long-term statistics indefinitely. Phase 138 already read them for solar. (Corrected 27/12/2026: its 208 days were daily totals from our own log; it found only 2 days of hourly solar.)

## Design

- **First check:** confirm statistics exist for the SolarSynkV3 daily load, grid import, grid export and SOC entities, and how far back. Any that are missing are left out; if load is missing, go On hold.
- Reuse the phase 138 reader (`statistics_during_period`, `planning.stats_hourly_kwh`): `change` for the kWh counters, `mean` for SOC. Read-only, in the executor.
- Keep it as separate hourly history, not as invented `hourly_profile` records, so logged and rebuilt days are never mixed up. Missing hours stay `None`.
- One-off report: day and evening load by month, battery left at 19:00 by month, and the phase 153 saving for each month from the digital twin (phase 72).
- Also report two yearly checks: solar generation against the installer's estimate of 5,059 kWh a year (5.52 kWp of panels; logged Nov and Dec 2026 were just over half the monthly estimate, in line with the weather forecast), and battery discharge against the 32 MWh warranty limit.
- Then offer the longer history to the load profile (phase 71), behind its existing shadow gate. Leave out away days.

## Unlocks

- A year-round figure for phase 153, including whether it should run outside winter.
- Seasonal load patterns, and a tariff comparison that covers summer as well as winter.

## Acceptance

- Tests: missing entity, counter reset, daylight-saving days, partial history.
- Rebuilt days agree with logged days where both exist.

## As built

- `planning/history.py` and `async_run_load_history` (`opt_shadow.py`): runs 240 s after startup when the last read is 30 or more days old, or from the **Read home history** button. Read-only.
- One statistics query for load, solar, grid import, grid export and SOC, up to 400 days back. Only whole days are used, so clock-change days drop out. Away days and free-event days are skipped where they are logged.
- Three strategies per day at today's prices (`day_strategies`): today's rules, selling before 19:00, and holding all day then selling. Each gets its best overnight target. The house load is known in advance, so the savings are ceilings.
- Output: one `load_history` debug line, one `load_history_month` line per month, one message, and a `load_history` log record. `actual_gbp` against `model_gbp` shows how far to trust it.
- Check on 12 logged winter days: £0.91 a month for selling alone, £7.00 for holding and selling, 12.1 kWh a day out of the battery (11.8 measured). With wear counted, holding gains more because it cycles the battery less.
- `peak_load_check` compares three ways of predicting the peak load. **Not built:** feeding the longer history to the live load profile (phase 71). Do that only if a longer window beats the last 14 days.
- It uses its own day model, not the phase 72 twin, which replays snapshot segments and has no peak export.
- Comparing solar with the installer's estimate and battery discharge with the warranty limit is done by reading the output; neither figure is in the code.
- Also in this change (user request): the payback tracker takes the system cost from a new option, `system_cost_gbp`. It was a fixed £9,000 in the code. Blank means no percentage or date.

## First live run (27/12/2026)

- Home Assistant held hourly statistics from 22/12/2026 only: 5 days for every sensor, 3 usable. Savings on those days: £3.04 a month for selling alone, £4.56 for holding and selling. Too few to decide phase 153; phase 159 adds our own log as a second source.
