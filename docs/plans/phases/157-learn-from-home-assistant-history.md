# Phase 157: Learn from Home Assistant's own hourly history

Status: Planned, not built (data-sources question 26/12/2026). Size: S, ~40-50k est.

## Goal

Read the hourly load, grid import, grid export and battery SOC that Home Assistant already keeps, so learning and savings estimates cover months, not weeks.

## Why (evidence, 26/12/2026)

- The debug stream holds only 13 near-complete days with hourly load, all Nov-Dec. Restarts lost the rest until phase 152. The phase 153 saving rests on those 13 days, and there is nothing for spring or summer.
- Home Assistant keeps hourly long-term statistics indefinitely. Phase 138 already read them for solar, and its backtest covered 208 days.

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
