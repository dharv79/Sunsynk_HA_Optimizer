# Phase 137: Use the Open-Meteo forecast live once it wins

Status: Done, merged (dbcd606cce71055fa165a6b68046ac789f882526, PR #279), released in 2.3.21

## Why

Phase 136 logs the Open-Meteo forecast in shadow. Once the scorecard's `open_meteo` row reads "ready" (its error at least 10% below the live forecast's), it should drive the decisions. It read "ready" on 7 live days on 05/12/2026.

## Decisions

User decision (27/11/2026): one "Open-Meteo forecast live" option; Forecast.Solar stays as the fallback and the low-solar rule keeps `min(raw, corrected)` (do-not-break 8). It feeds:

- the overnight target (daily kWh and the hourly bridge profile);
- peak cover (solar left before 16:00, from the hourly forecast);
- the full-charge day and the spare-solar prompt;
- the solar start time (replacing sunrise + offset).

Gate (decision 28/11/2026, phase 138): the phase 138 backtest row is shown separately and does not count; at least 7 live scored days are needed.

## What

- `CONF_OPEN_METEO_LIVE` (off by default), in the options after the slot-floor switch.
- `planning.select_solar_forecast`: Open-Meteo when live and learned, else Forecast.Solar; the low-solar value is the lower of raw Forecast.Solar and the one used.
- 01:55 plan: band, target, hourly bridge (no correction factor on Open-Meteo hours) and solar start (`om_solar_start`, else sunrise + offset). It logs `forecast_source` and `planning_forecast_kwh`. `solar_forecast_kwh` stays Forecast.Solar, so the correction and the scorecard still learn from it.
- Daytime: `_hourly_or_synthetic_forecast` returns Open-Meteo's hours when live (peak cover, trim defer, spare solar; spare solar without the Forecast.Solar factor).
- 18:00 full-charge move: Open-Meteo's forecast for tomorrow (`_async_om_predict`).
- Notification, plan explanation, morning notice, twin replay and the dashboard show the forecast that drove the plan.

## Verification

`tests/test_open_meteo_live.py`: each decision's input switch and fallback. Live: with the option on, the 01:55 plan shows `forecast_source: open_meteo`.
