# Phase 146: Meter export by rate band, and an alert for export the inverter didn't see

Status: Done, merged (4ce302aab5d8a00be2bca9c220d268f9e4ebf2fc, PR #282), released in 2.3.22

## Why

User request (10/12/2026), from the Octopus bill for 08/11–07/12/2026:

| | Bill (meter) | Inverter |
|---|---|---|
| Import | 561.6 kWh | 580.1 kWh |
| Export | 85.9 kWh (0.3 night, 71.9 day at 10.70p, 13.7 peak) | 31.0 kWh |

The logged Octopus costs match the bill (import £128.69 over 29 days, export £11.52). About 23.5 kWh of the gap is solar spill on sunny days. The rest is on dark days: for example, on 02/12 the inverter logged 0.0 kWh export, yet Octopus paid £0.83. That energy most likely comes from the battery and is sold at 10.70p after it was bought at 15.56p or 25.78p. The bill also put the standing charge at 56.61p/day; the tariff comparison assumed 54.62p.

## Decisions

- **Visibility first:** a daily `meter_bands` debug line splits the meter's import and export into the bill's Flux bands, so the gap and its timing show up without waiting for the bill.
- **Alert:** 5 kWh or more of unseen export over the latest 7 reconciled days (at least 3 days) gives one notification a week. It's report only: no inverter change.
- **Standing default:** 56.61p/day for every tariff (`TARIFF_STANDING_P_PER_DAY`); still overridable per tariff.

## What

- `planning/reports.py`: `flux_band_name`, `meter_band_split`, `unseen_export_kwh`, `meter_bands_record`, `unseen_export_summary`, and the constants `FLUX_NIGHT_*_MINUTES`, `FLUX_BAND_NAMES` and `UNSEEN_EXPORT_*`. `TARIFF_STANDING_P_PER_DAY` = 56.61.
- `opt_capture._async_reconcile_meters` → `_async_report_meter_bands`.
- `OptimizerState.unseen_export_alerted` (persisted).

## Verification

- `tests/test_meter_bands.py`.
- Live: a `meter_bands` line per settled day in `#sunsynkdebug`. Its export `day` kWh should be non-zero on the dark days the inverter shows 0.0. Its bands should match the next bill's "Breakdown by rate".
