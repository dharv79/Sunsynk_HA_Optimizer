# Weekly reports

Sunday 18:00 weekly cost summary and optional AI Task insight; monthly reports (`_async_monthly_reports`) and bill check.

Moved verbatim from CLAUDE.md (26/09/2026). Read only when changing this area.

### AI Task weekly insight (v1.0.11 Part 4, optional, off by default)

The last guarded sub-call from the Sunday 18:00 listener (after full-charge-day selection, the weekly cost summary and the shadow scorecard), `_async_send_ai_weekly_insight`, gated by `CONF_ENABLE_AI_WEEKLY_INSIGHT` (default `False`). Graceful-degrade in two layers: the config toggle, then a runtime check (`hass.services.has_service("ai_task", "generate_data")` and `hass.states.async_entity_ids("ai_task")` non-empty) — an HA instance with no AI Task provider configured is a silent no-op, not an error. When both checks pass it builds a compact context string (the user's `charges` price bands, the same 7-day cost/load/solar sums as the weekly cost summary) and calls `ai_task.generate_data` with freeform `instructions` (no `structure` — the response is meant to be a short plain-English paragraph, not structured data) via `hass.services.async_call(..., blocking=True, return_response=True)`. No `entity_id` is passed, so HA routes it to the user's configured preferred AI Task entity. The generated insight is sent through `async_notify` with **no `target` override**, so it goes to the main `CONF_NOTIFY_TARGET` — deliberately separate from the JSON debug stream (`CONF_DATA_REPORT_TARGET`) the weekly cost summary and shadow-mode tally use, since a generated narrative doesn't belong alongside machine-readable lines.

## Weekly digest covers a full 7 days (26/09/2026, phase 8)

- **Symptom:** every weekly cost summary reported `days_in_period: 6`.
- **Root cause:** both weekly reports loaded `async_load_paired_days(days=7)`, which filters by `recorded_at`. At Sunday 18:00 the oldest day's 01:55 `import_plan` (~7 d 16 h old) fell outside the cutoff, and today's `day_actuals` isn't logged until 22:00, so only Mon–Sat paired.
- **Fix:** `planning.trailing_week(today)` returns the 7 complete days ending yesterday (Sun–Sat); both `_async_send_weekly_cost_summary` and `_async_send_ai_weekly_insight` load `WEEK_HISTORY_DAYS = 9` and filter with `planning.days_in_period`. The digest now carries `period_start` / `period_end`.
- **Verification:** `tests/test_planning.py` (window dates, filter, history depth). In production: next Sunday digest in `#sunsynkdebug` shows `days_in_period: 7` with the period dates.
- **Note:** a day whose Octopus cost settles after the digest (e.g. Saturday's, landing Sunday 22:00) still counts in `days_in_period` but not `days_with_cost_data`.


## Efficiency KPIs in the digest (09/10/2026, phase 14)

The `weekly_cost_summary` line also carries `planning.week_kpis` over the same trailing week: `week_grid_import_{offpeak,day,peak}_kwh`, `week_avoidable_import_gbp`, `week_export_peak_{kwh,gbp}`, `week_unused_charge_kwh` (summed; `None` when no day has the field), `week_self_sufficiency_pct` and `week_grid_independence_pct` (means over days that have them) and `week_kpi_days`. See data-logging.md.

## Monthly tariff comparison (13/10/2026, phase 28)

Options `octopus_import_consumption_sensor` / `octopus_export_consumption_sensor` point at the Octopus "previous accumulative consumption" sensors, whose `charges` attribute holds 48 half-hourly `{start, end, consumption}` kWh. `_async_capture_half_hourly` (06:00/22:00 cost capture) logs each settled day as `half_hourly_import` / `half_hourly_export` (dedup by date). Import and export settle on different days, so they are logged separately and paired by date at report time; a day that isn't 48 complete numeric slots (including DST days) is skipped, never part-logged.

On the first Sunday of a month (day ≤ 7) the 18:00 digest calls `_async_send_monthly_tariff_comparison`: `planning.compare_tariffs` costs last month's days that have both import and export under Flux (the user's configured `charges` bands), Octopus Go and Cosy (`TARIFF_IMPORT_BANDS` + `TARIFF_DEFAULT_RATES`, dated `TARIFF_RATES_AS_OF`; override via the `tariff_rate_overrides` JSON option, e.g. `{"go": {"cheap": 8.5}}`). A tariff that can't price every counted day is `None`, never a partial total. JSON line (`monthly_tariff_comparison`) goes to the debug stream, human text to the notify target.

Caveats stated in the message: usage held fixed (battery behaviour would change), unit rates only (no standing charge), rates approximate. Agile and Intelligent are not covered: they need historic half-hourly rates from the public Octopus API (follow-up).

## Fuller tariff comparison (14/10/2026)

Phase 35 completes phase 28's deferred part. `compare_tariffs` now takes `standing` (p/day per tariff) and `vat_percent`:
- **`net_gbp`** (kept for continuity): unit rates only, import minus export.
- **`total_gbp`**: `(import + standing × days) × (1 + VAT) − export`. VAT is not applied to export income.
- **`cheapest`**: ranked on totals.

Defaults are dated constants and can be overridden through the options JSON:
- Standing charge 56.61p/day for every tariff (`TARIFF_STANDING_P_PER_DAY`, from the user's Flux bill of 10/12/2026; was 54.62p). Override with `{"go": {"standing": …}}`.
- VAT 0% (`TARIFF_VAT_PERCENT`, per bills from 01/10/2026). Override with `"vat_percent"`.

Unit rates are treated as ex-VAT.

Two tariffs added:
- **Intelligent Octopus Go:** a fixed 23:30–05:30 cheap window (smart-charge extras out of scope).
- **Agile:** priced per slot from the public Octopus API (`octopus_public.async_fetch_agile_rates`).
  - The fetch picks the newest Agile import product on sale on the 1st of the month (`planning.newest_agile_product`, listing filtered by `available_at`).
  - It reads `standard-unit-rates` for the month and uses `value_exc_vat`.
  - `planning.agile_prices_by_date` keeps only complete 48-slot days.
  - Results are cached as `agile_<region>_<YYYY-MM>.json` in the data dir.
  - Region comes from the `"agile_region"` override, else the import rates entity's `tariff_code` (`planning.octopus_region`).
  - With no region, or a failed fetch, Agile reports n/a and the other tariffs are still priced.
  - Agile export uses a flat rate (`agile.export`).

The report shows the total per tariff with the unit-only figure in brackets. Tests are in `tests/test_tariff_comparison.py`.

## Value-of-the-system report (14/10/2026, phase 37)

At 22:00 `planning.no_battery_baseline` prices the 00:00–22:00 KPI day twice from the meter snapshots, once as it happened and once with no battery:
- **Solar per Flux segment:** load − import + export + battery gain (SOC change × capacity). The two night segments, 00:00–02:00 and 02:00–05:00, have none.
- **No battery:** that solar first covers the segment's load; the rest of the load is imported at the band price and the surplus exported at the export price from `charges`.
- **With battery:** metered import − export at the same prices.
- **Saving:** baseline − actual − wear (phase 24 p/kWh × kWh the battery took in).

The saving is conservative, because coarse bands overstate direct solar use and 22:00–24:00 is not covered. A missing snapshot, a missing SOC on a solar segment, or a missing price with energy behind it puts `None` in all four fields, so the day is excluded rather than counted as 0. Fields on `day_kpis`: `no_battery_gbp`, `with_battery_gbp`, `battery_saving_gbp`, `battery_cycled_kwh`.

`battery_saving_gbp` is in `DAY_KPI_FIELDS`, so the weekly JSON carries `week_battery_saving_gbp` and `battery_saving_days`. On the first Sunday of the month, `_async_send_monthly_battery_value` sums last month's paired days (`planning.battery_value_summary`) and sends:
- a `monthly_battery_value` JSON line to the debug stream;
- "🔋 Sunsynk: battery value for YYYY-MM" ("Battery saved ~£X this month (N days)") to the notify target.

Nothing is sent when no day qualifies. Tests: `test_no_battery_baseline_*` and `test_battery_value_summary` in `tests/test_kpis.py`.

## Bill reconciliation (14/10/2026, phase 36)

**Feasibility:** the Octopus Energy integration has no account-balance or statement sensor we could rely on. So the billed figure is entered by hand in `number.billed_last_month` (£, `number.py`, the first number platform).

Setting the number:
- stores `{month: last calendar month, billed_gbp}` in `state.bill_reconciliation`;
- runs `async_run_bill_reconciliation` straight away.

The run sums last month's paired days with `planning.logged_day_cost_gbp` (import − export, plus gas when a gas cost sensor is configured; a missing field gives `None` for that day). `planning.reconcile_month` then returns logged £, gap £ and %, days logged versus days in the month, and `partial`.

Standing charges are not added, because the Octopus "previous accumulative cost" sensors already include them; `standing_p_per_day` exists for logs that exclude them.

It alerts when the projected gap (phase 85) is over £2 and at least 25 of 30 days were logged (a complete month projects to itself): "⚠️ Sunsynk: bill differs from logged cost". Otherwise it sends "🔋 Sunsynk: bill check for YYYY-MM". A `bill_reconciliation` JSON line goes to the debug stream. The number's attributes hold the last result.

### Prorated check (phase 85, 10/11/2026)

A partial period is projected: `projected_logged_gbp` = logged / days logged × days in period, and `gap_per_day_pct` is the projected gap as a % of the bill. Under 25/30 days logged sets `coverage_low` (no alert) and raises the `bill_coverage_low` Repairs issue, cleared by the next bill with enough days. Real case: 8 Sep-7 Oct logged £39.39 over 19 days vs £65.02 billed, a 39% raw gap but 4.3% projected. No Octopus consumption-API backfill (needs a key).

Assumes the bill covers a calendar month. Read-only. Tests: `test_reconcile_*` and `test_logged_day_cost` in `tests/test_kpis.py`.


## Bill period start day (05/11/2026)

**Root cause.** Octopus bills don't cover calendar months. The user's bill shows usage from 8 Sep to 7 Oct (the account period is printed as 9 Sep – 8 Oct), so a calendar-month check compared different days.

**Design.** New option `CONF_BILL_START_DAY` (`bill_start_day`, 1–28, default 1). `planning.bill_period(today, start_day)` returns the latest complete period before today, from `start_day` to the day before it next month, with a label: `YYYY-MM` for day 1 (unchanged), otherwise `YYYY-MM-DD to YYYY-MM-DD`. Setting `number.billed_last_month` stores `month` (the label) plus `start`/`end`. The reconciliation sums the logged days from `start` to `end`, and `days_in_month` is the period length. A stored state without `start`/`end` is still read as a calendar month. The dashboard shows "Latest bill, net of export (£)" with a "Bill period" column. Use the first date in the bill's "We have charged you" lines as the start day. The billed figure is the bill's "Total charges for bill" (charges minus export credit, including gas when a gas cost sensor is set). Weekend Happy Hour credits are listed separately and are not in that total.

**Verification.** `tests/test_kpis.py::test_bill_period_calendar_month_and_start_day` (the user's 8 Sep – 7 Oct bill, the start day itself, year wrap, clamping).

## Monthly report catch-up (01/11/2026, phase 57)

The monthly tariff comparison, battery value and capacity estimate now run through `_async_monthly_reports`, called daily at 18:00 and at startup. `planning.monthly_report_due` makes them run once per month after the first Sunday, so a Sunday missed while HA was down is sent at the next 18:00 or restart. `last_monthly_report_month` (persisted) prevents duplicates. Sunsynk API calls now time out after 30 s.

## Battery and PV upgrade advisor (05/11/2026, phase 50)

**Design.** `planning.simulate_system` re-runs one logged day (the five 00:00–22:00 KPI segments from the meter snapshots, load and solar derived as in phase 37) with a battery of any size and PV × `pv_scale`. The simulated battery starts at its 25% floor, charges at 02:00–05:00 (capped at charge rate × 3 h) only for the later deficits it can serve cheaper than the grid after round-trip losses and wear, soaks up solar surplus and discharges into deficits; energy left at 22:00 is credited at the off-peak price. `upgrade_advisor` runs the current size, +5 kWh, +10 kWh and (when `pv_kwp` is set) +2 kWp on up to 90 days of snapshots at today's tariff prices, skipping free-event days. Saving = simulated current − simulated scenario, so the model's bias largely cancels; reported in total, per month and annualised, with payback when `upgrade_price_per_kwh` / `pv_upgrade_price_per_kwp` are set. Sent with the monthly reports (`_async_send_upgrade_advisor`): an `upgrade_advisor` JSON line to the debug stream and a summary notification; stored in `state.upgrade_advisor`. Report only: never changes a setting. Offline: `tools/backtest.py DATA_DIR --upgrade --pv-kwp 4.2`.

**Caveats.** Perfect-foresight charging is an upper bound; the segment model ignores in-segment dynamics; winter-only data understates PV, which is why the months covered are listed. Fewer than 7 usable days → no scenarios.

**Verification.** `tests/test_upgrade_advisor.py`: a 0 kWh battery reproduces phase 37's `no_battery_gbp` exactly; cost falls monotonically with size and saturates; the charge-rate cap, PV scale, wear and the "not worth charging" rule; missing data → None; scenario naming, per-month split, payback and the CLI.

## Electrification advisor: heat pump and inverter limit (05/11/2026, phase 78)

**Design.** The monthly upgrade advisor (`_async_send_upgrade_advisor`) now also calls `_add_electrification`, which works over the 13-month paired log.

`planning.heat_pump_scenario` handles the heat pump:
- Per day: gas kWh = (gas cost − `gas_standing_pence`) ÷ `gas_unit_pence`.
- Heat = gas kWh × 0.9 boiler efficiency.
- Heat-pump kWh = heat ÷ `heat_pump_cop(day's mean outside °C)`. The COP is linear (2.8 at 0 °C, +0.08 per °C), clamped to 2.0–4.5, and 2.8 on days with no temperature.
- Saving = the whole gas cost (supply assumed capped off) − heat-pump kWh × the Cosy all-day mean price (`mean_band_price`, VAT applied).
- Away days and days without a gas cost are skipped. At least 14 days are needed.
- Payback is shown when `heat_pump_price_gbp` is set and the saving is positive.
- Always flagged "low" confidence, with the assumptions spelled out.

`export_limit_scenario` prices the logged `clipped_solar_kwh` at the midday Flux export rate ("medium" confidence: the clipping is estimated, phase 29).

Both scenarios go into the report as `heat_pump` / `export_limit` (None when they can't run) and onto the notification via `electrification_summary`. The battery and PV scenarios are unchanged.

**Use.** Report only: nothing is controlled. The heat-pump scenario needs `gas_unit_pence`. Annualising from the logged days follows the season they cover, so a winter-only log overstates the yearly saving; the notification says so.

**Verification.** `tests/test_electrification.py`:
- COP curve and clamps; the Cosy mean, and None when a half-hour has no price.
- Heat-pump maths (standing charge, COP, payback); skipping away and missing days; required inputs; negative saving gives no payback.
- Export-limit maths and minimum days; summary lines.

## Weekly digest additions (13/11/2026, phase 104)

- **Step.** Sunday 18:00 `_async_weekly_digest` (before the cost summary) builds `weekly_digest` in state from logged records only (pure `planning/digest.py`); read-only and independent of the debug target. The weekly summary JSON carries it as `digest`, and the AI insight prompt gets `digest_text(...)`.
- **Import causes.** Phase 42 ledger summed over the 7 days, kWh by cause. £ uses each day's own average price (settled import cost over import kWh), so it covers priced days only and is `null` when none; `priced_days` says how many.
- **Charge shortfalls.** Nights from the `charge_outcome` records more than 3 points short (below the 5-point alert, so near misses show), with the likely cause counts and the worst gap.
- **Forecast error.** Raw and corrected solar forecast against actual over the paired days: mean absolute error and bias (forecast minus actual).
- **Shadow verdicts.** The scorecard is recomputed weekly (30-day window) and diffed against `shadow_verdicts` kept in state; the first run only sets the baseline. The monthly scorecard notification is unchanged.
- **Weekly KPI sensors.** `sensor.kpi_week_*` (avoidable import, peak export income, self-sufficiency, unused charge, over-limit import) read `last_week_kpis`, the same `week_kpis` roll-up as the summary, updated each Sunday. Plain measurements with the period as attributes.
- **Not built.** Per-feature £ of verdict changes (the scorecard's own `delta_gbp` already holds it) and a human-readable digest message (the digest goes to the debug stream and the AI insight).

## Shiftable-load report (13/11/2026, phase 102)

Monthly (first-Sunday catch-up in `_async_monthly_reports`). `planning.shiftable_loads` finds recurring day-rate import blocks in the logged half-hourly import and prices moving them to the cheap window; `_async_send_shiftable_report` sends the debug JSON line and a notification. Report only. See `docs/plans/phases/102-shiftable-load-report.md` for the baseline choice and deviations.

## Cost without solar and battery (phase 117, 16/11/2026)

`planning.no_system_baseline` prices each 00:00–22:00 segment's house load at the band import price as if it all came from the grid, against the metered import less export at the same prices. The three figures (`no_system_gbp`, `system_actual_gbp`, `system_saving_gbp`) ride on the 22:00 `day_kpis` record and `DAY_KPI_FIELDS`, so the weekly JSON carries `week_*` totals and `sensor.kpi_week_no_system_cost` / `kpi_week_system_saving` read them. `_async_weekly_digest` adds `digest.system_value` (only days with both costs) and sends the "last week with and without solar and battery" notification (report priority). Free events cost nothing on both sides; battery wear is not deducted (phase 37 carries it). Days logged before 117 are excluded.

## Savings ledger (phase 118, 16/11/2026)

`planning/savings.py` keeps `{date: [no_system_gbp, actual_gbp, basis]}` in `savings_ledger` (state, not pruned with the logs). The 22:00 day-KPI run adds the day (`day`, that day's rates). `async_run_savings_backfill` runs once at startup and adds every stored snapshot day at today's rates (`est`); free-event days and incomplete days are skipped. `savings_total` (all-time, per month) feeds `sensor.savings_total`, the "Savings by month" dashboard card and the Sunday line "Saved in total since …".

## Review fixes: reports and digest (22/11/2026, phase 129)

**Scorecard capacity window.** The weekly scorecard and shadow scorecard loaded only `SCORECARD_WINDOW_DAYS + 2` (32) days of records, but the capacity feature inside `shadow_scorecard` looks back 70 days. New `kpis.CAPACITY_SCORECARD_WINDOW_DAYS = 70` replaces the magic number; both loads now use `max(SCORECARD_WINDOW_DAYS, CAPACITY_SCORECARD_WINDOW_DAYS) + 2`, so capacity no longer reads `no_records` after a gap of more than 32 days.

**Monthly report retry (locked decision: per-report, the documented behaviour).** `_guarded` swallowed each report's exception, after which the whole month was marked sent regardless of which reports actually succeeded. `coordinator.OptimizerState` gained `monthly_reports_sent: dict[str, str]` (report name → month sent); `_async_monthly_reports` tracks each of the six reports separately, and a failed report isn't marked sent — it retries on its own next run. The month-level gate only advances once every report has succeeded.

**Bill reconciliation.** A `£0` bill with partial-but-sufficient coverage raised a `TypeError` formatting `gap_per_day_pct` (correctly `None` at zero billed) with `:+.1f`; guarded with an `elif ... is not None`. Reconciliation also switched from `async_load_paired_days` to `cost_days_from_records` (see `octopus-cost.md`), so a day with a logged Octopus cost but no import_plan/day_actuals still counts. Monthly battery value's fixed `days=40` window is now computed dynamically back to the 1st of the report month, so a late catch-up run no longer misses the start of the month.

**Stale digest resend.** New `_fresh_weekly_digest()` returns `{}` unless `weekly_digest["date"]` is today; used by both the weekly cost-summary notification and the AI weekly insight prompt, so a failed Sunday digest no longer presents last week's figures as this week's.

**`export_data` blocking I/O.** CSV building (including redaction) now happens inside the executor-job closure, not on the event loop.

**`kpi_week_over_limit_import` always unknown.** `over_limit_import_kwh` was missing from `DAY_KPI_FIELDS`, so `week_kpis` never summed it; added.

**Weekly import-cause £ (locked decision).** `digest.weekly_import_causes` now prices free-event kWh at 0 (shown explicitly, excluded from the `gbp` accumulation) and divides the day's spend by paid kWh only (`imported − free_kwh`), not total imported.

See `docs/plans/phases/129-review-logging-reports.md`.

## Meter bands and unseen export (10/12/2026, phase 146)

**Why:** the bill for 08/11–07/12/2026 showed 85.9 kWh export (71.9 kWh at the 10.70p day rate) while the inverter logged 31.0 kWh. On dark December days Octopus paid £0.31–£0.83 of export a day with the inverter reading 0.0 kWh, so energy was leaving unseen, likely from the battery and below what it cost.

**Design:** `_async_reconcile_meters` (opt_capture, after the phase 44 comparison) calls `_async_report_meter_bands`:
- For each newly settled day it sends a `meter_bands` line to the debug stream: the meter's import and export split into Flux bands (`night` 02:00–05:00, `peak` 16:00–19:00, `day` otherwise) as kWh and £ at the configured Flux charges, the inverter's export, the meter's export to 22:00, and `unseen_export_kwh` (meter minus inverter, never negative). Built by `planning.meter_bands_record` / `meter_band_split`.
- `planning.unseen_export_summary` sums unseen export over the latest 7 reconciled days. At 5 kWh or more (over at least 3 days) it notifies "🔋 Sunsynk: export the inverter didn't see", with the meter's day-band export kWh and £. `state.unseen_export_alerted` (persisted) holds the newest date covered, so it notifies at most weekly.

**Verification:** `tests/test_meter_bands.py`. Live: a `meter_bands` line per settled day in `#sunsynkdebug`; compare its export bands with the next bill's "Breakdown by rate".

