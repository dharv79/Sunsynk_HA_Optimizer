# Phase 148: Retire the weighted forecast correction

Status: Done, merged (583c71a7602b37b465413483b3bc373050a70a00, PR #286), released in 2.3.24

## Why

Open-Meteo now drives the overnight plan (`forecast_source: open_meteo`), so a recency-weighted correction of Forecast.Solar (phase 20, shadow only, factor 0.657 against the live 0.74) no longer informs any decision. In winter it cannot lift a low-solar day out of its band (`min(raw, corrected)`), so the benefit was small. The Open-Meteo scorecard row now carries the forecast comparison.

## Change

- Removed `planning.weighted_forecast_correction` and its two plan fields `forecast_correction_weighted` / `_basis` (plan log and `_IMPORT_PLAN_FIELDS`).
- Removed the `weighted_correction` row of `shadow_scorecard`; the shared error-ratio helper stays for `weather_bins` and `newsvendor_target`.
- `tools/backtest.py forecast_error` reports the live correction only.
- Kept: the live correction, `_ratio_samples` and the recency constants (used by `quantile_correction`). Old JSONL records keep the fields; nothing reads them.

## Tests

Removed the weighted-correction unit and scorecard tests; updated `test_kpis`, `test_open_meteo_live` and `planning_names.txt`.
