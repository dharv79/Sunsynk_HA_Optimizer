# Phase 155: Gas against weather report

Status: Planned, not built (data review 26/12/2026). Size: S, ~30-45k est.

## Goal

Show whether a day's gas use was normal for the weather, and flag days that were not.

## Why (evidence, 26/12/2026)

- Gas was £120.73 of £286.65 net energy cost over 40 logged days (Nov-Dec), 42%. Nothing in the integration looks at it beyond logging the cost.
- Gas cost only loosely follows the outside temperature (r = -0.35 over 30 days), so something else drives part of it: heating schedule, hot water or occupancy.
- The saving is unknown. A 10% cut would be about £9 a month in winter.

## Design

- Reuse the phase 105 fit (`fit_load_temp`, `load_vs_expected`) with gas kWh. Take kWh from cost, less the standing charge, over `gas_unit_pence`; without both gas options the report stays in £. Home days only.
- Price changes: use the rate in force on each date. From 01/01/2027 the unit rate is 10.893p and standing 28.717p.
- `daily_cost` gas settles a day or more late, so judge a day only once it has settled (rule 12: never overwrite or misdate).
- Weekly digest line: gas used, expected for the weather, and the days furthest above. Alert only after 3 high days in a row.
- Report weekday against weekend, and the base use on warm days (hot water), as pointers to the cause.
- Read-only. No heating control.

## Data that would help

- The Octopus Energy integration's gas consumption sensor. Only gas cost is read today. If it carries half-hourly kWh like the electricity one, it shows when gas is burnt, which separates heating from hot water. Check this first; it replaces the cost-to-kWh sum above.
- A thermostat (the user confirmed on 27/12/2026 that theirs is in Home Assistant; add an optional climate entity option): gas per degree of heating, and heating left on while away.

## Acceptance

- Tests: fit with few days gives `None`, late settlement, price change, away days left out.
- First output reviewed with the user before adding the alert.
