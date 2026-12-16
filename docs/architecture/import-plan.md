# Import plan and full-charge day

01:55 plan, target SOC selection, Flux 1 window sizing, full-charge-day scoring.

Moved verbatim from CLAUDE.md (26/09/2026). Read only when changing this area.

### Import plan logic

Runs nightly at 01:55. Begins with a pre-flight check: battery SOC and forecast sensor must be available. If either is unavailable the plan is skipped and `last_error` is set. The forecast sensor has a fallback: if unavailable but a prior `raw_forecast_kwh` exists in `last_import_plan`, it is reused (with no correction factor applied).

Before calculating targets, four adaptive corrections are fetched from `data_logger.py` (each returns a neutral value until enough history exists):

1. **Forecast correction factor** — raw forecast kWh × the median actual/forecast ratio from the last 30 days (see `compute_forecast_correction` above).
2. **Overnight drain adjustment** — p75 extra % added to `target_soc` to compensate for battery drain between charge end and 06:00, measured only on real-charge nights.
3. **Evening SOC adjustment** — ±5% nudge to `target_soc` based on whether the battery has been ending the day too full or too empty (high-solar days excluded from the nudge direction but counted toward the progress threshold).
4. **Effective charge rate** — calibrated (or last-known, see above) kW rate used to size the Flux 1 window precisely.

**`low_solar_forecast_kwh` = min(raw, corrected).** All low-solar decisions (the `< 7 kWh` target override, the full-charge-day bridge-vs-grid choice, and the extend-window-to-05:00 rule) key on this pessimistic value, not the corrected forecast. The learned uplift is derived mostly from good days; on a genuinely bad day the raw forecast is already right, and multiplying it above 7 kWh would skip the max-import override and leave the battery short. If either forecast says a bad day, believe it.

**SOC target selection:**
- **Full charge day** (selected weekly best day): if `low_solar_forecast_kwh ≥ 7` and `sun.sun` is available, bridges like a normal day — same margin, blend, synthetic ramp and hourly walk — never below the bare "charge to solar start" bridge (reason `weekly_full_charge_day_bridge`; see phase 126 below). Falls back to grid-to-100% if forecast is poor.
- **Low solar (`low_solar_forecast_kwh < 7`)**: winter_like → 100%, other bands → 95%.
- **Solar bridge** (normal path when `sun.sun` available): `target = 20 + (hours_to_solar × avg_consumption / battery_capacity) × 100`, clamped 30–100%.
- **Band fallback** (no `sun.sun`): summer_like → 80%, shoulder → 85%, winter_like → 95%.

Drain and evening-nudge adjustments are applied whenever `target_soc < 100` (covers both regular nights and full-charge-day solar bridge plans). Skipped when target is already 100%.

Import window (Flux 1) is physics-based: `minutes = (energy_needed_kwh / charge_efficiency / used_charge_rate) × 60` (phase 13), rounded up to the next 15-minute slot, clamped 02:15–05:00. Extended to 05:00 when `low_solar_forecast_kwh < 7`. `used_charge_rate = min(config charge rate, effective_charge_rate)`, then multiplied by a battery-temperature deration factor.

All API pushes go through `_async_post_with_status()` which returns a bool. On failure the notification title switches to a "⚠️ Sunsynk: … NOT applied" variant. On a successful push the import plan clears any stale `last_error`. The plan state dict always includes `api_ok`, `source`, `forecast_fallback`, `low_solar_forecast_kwh`, and `charge_rate_from_cache` fields. Notification titles follow a `🔋 Sunsynk: <sentence case>` convention.

### Scoring logic (full-charge day)

Scores Monday–Friday from weather forecast: base score `100 - cloud_coverage - (rain_prob * 0.7)`, adjusted by condition string (+25 sunny/clear, +10 partly cloudy, −10 cloudy/fog, −25 rain/snow), temperature (±3), and day-of-week penalty (Thursday −5, Friday −15). Highest score wins.

### Startup re-plan vs nightly plan (03/10/2026, 1.0.11b15)

Every startup/reload runs a full plan (`_async_initial_refresh`) and pushes it. It was labelled `source: "automatic"` like the 01:55 run, and the 22:00 data report posted `last_import_plan`, so a daytime reload replaced the 01:55 plan in `#sunsynkdebug` (seen 30/09–02/10: plan SOC 60–82% vs 32–47% the previous evening).

- Startup runs now carry `source: "startup"` (`planning.STARTUP_PLAN_SOURCE`).
- `planning.should_log_import_plan`: a startup plan before 01:55 is not written to the JSONL log, since first-per-date dedup would otherwise pair it instead of the real 01:55 plan. Later startup plans log normally (dedup keeps the 01:55 record; if HA was down at 01:55 the startup plan is the one the inverter ran).
- `OptimizerState.nightly_import_plan` holds the last non-startup plan; `planning.daily_report_plans` posts it first at 22:00 and appends a same-day startup re-plan as a second line.
- **Phase 126 (21/11/2026):** a startup or `grid_restored` re-plan is now the night's record only inside the same 01:55–05:00 window, not "at or after 01:55": outside it (a daytime reload, or `grid_restored` hours after an outage), that night's charge already ran on whatever was pushed before, so a later re-plan is tomorrow night's setup and must not be paired as a sample of tonight's. `GRID_RESTORED_PLAN_SOURCE` names the `grid_restored` source.

Verification: `tests/test_planning.py` (`should_log_import_plan` cut-off, including `grid_restored`; `daily_report_plans` ordering/dedup/stale date); the 22:00 post shows `source: "startup"` lines only after a reload.

### Daily full-charge-day re-check (06/10/2026, phase 19)

Forecast.Solar only gives today and tomorrow, so the Sunday pick can only score Tue–Fri by weather. Every day at 18:00 (after the Sunday pick on Sundays), `async_recheck_full_charge_day` may move this week's full-charge day to tomorrow:

- `tomorrow_kwh` = `min(raw, raw × forecast correction)` from `tomorrow_forecast_sensor` (default `sensor.energy_production_tomorrow`; blank disables).
- `planning.full_charge_day_move` moves only if: tomorrow is a weekday before the chosen day; not already moved this week (`OptimizerState.full_charge_day_moved_to`, cleared by the Sunday pick); `tomorrow_kwh ≥ planning.solar_kwh_to_fill` (battery capacity + 8 h × avg load); and tomorrow's fresh weather score beats the chosen day's. Any missing input → no move.
- Every check that reaches the decision logs a `full_charge_recheck` record (moved + reason); a move notifies "🔋 Sunsynk: full-charge day moved". Skipped in monitor mode.

Verification: `tests/test_planning.py` (`full_charge_day_move` reasons, threshold, `solar_kwh_to_fill`); on a sunny-tomorrow evening before a cloudier chosen day the move notification fires and the "Selected full charge day" sensor shows tomorrow.

## Weighted forecast correction, shadow (06/10/2026, phase 20) — retired 16/12/2026 (phase 148)

**Retired.** Open-Meteo now drives the plan, so a Forecast.Solar correction no longer feeds decisions. `weighted_forecast_correction`, its two logged fields, the scorecard row and the backtest comparison were removed. Older JSONL records keep the fields; nothing reads them. The design below is kept for history.

**Problem.** The live correction is the plain median of actual/forecast over 30 paired days, so it lags about two weeks behind spring/autumn changes and mixes sunny and dull days.

**Design.** `planning.weighted_forecast_correction(paired_days, today, band)` weights each day `0.5 ** (age / 14)` and takes the weighted median. It uses only days in tonight's forecast band when there are at least 7, otherwise all days (`basis` "global"); below 7 days overall it returns `(1.0, "none")`. Same 0.5–3.0 cap and >0.5 kWh forecast filter as `data_logger.compute_forecast_correction`.

**Shadow.** The 01:55 plan logs `forecast_correction_weighted` and `forecast_correction_weighted_basis` beside `forecast_correction_factor` (both in `_IMPORT_PLAN_FIELDS`, so the JSONL record keeps them for the backtest); the live factor is unchanged. Switch over only after the phase 14 backtest shows the weighted factor tracks actual solar better. Low-solar decisions keep `min(raw, corrected)` either way (do-not-break 8). Solcast P10 was not added (Forecast.Solar is the configured source).

**Verification.** `tests/test_planning.py` (min days, recency, band and fallback, cap, bad rows). In HA: after 01:55 the `import_plan` debug line carries both factors.

## Learned household load (07/10/2026, phase 12)

**Design.** The solar bridge (`bridge_soc`, `walk_bridge_gap`) used a fixed `avg_consumption_kw` from config (weekday/weekend/away). Home nights now use a rate learned from the 06:00 `morning_state.overnight_load_kwh`, which is the SolarSynkV3 daily load at 06:00, so it covers 00:00–06:00:

- `planning.learned_load_kw(paired_days, today, weekend)` takes the median of `overnight_load_kwh / 6` over the last 28 complete days. It needs at least 7 days, otherwise it returns `None`.
- Days that are excluded:
  - away days (do-not-break 18);
  - full-charge days;
  - days with a missing or zero load;
  - today.
- The weekday/weekend split uses only matching days when there are 7 of them, otherwise all days.
- `planning.resolve_load_kw` clamps the learned rate to 0.5×–2× the matching config rate. With no learned rate it falls back to config.
- Away nights always use the config away rate.

**Prerequisite fix.** A meter unavailable at 22:00 or 06:00 used to log `0.0` load, like the zeroed 28/09 `day_actuals`. It now logs `None`: `_async_capture_day_actuals` and `_async_capture_morning_state` read the meters with `_essential_state`. Zero and `None` days are skipped by the learning.

**Logged.** The plan sets `avg_consumption_kw` (the rate used, which the dashboard reads) and also logs:

- `load_source` (`learned` / `config`);
- `learned_load_kw` (before the clamp, `None` when there is too little history);
- `learned_load_days`.

The first three fields are in `_IMPORT_PLAN_FIELDS`, so the JSONL record and the 22:00 bundle plan line both carry them. They are not read back by pairing.

**Verification.** `tests/test_planning.py` covers the minimum day count, the median, the exclusions, the weekend split with its fallback, and the clamp. `tests/test_day_actuals.py` checks that missing meters log `None`.


## Charge watchdog (07/10/2026, phase 22)

Catches a night where the Flux 1 charge silently fails (cloud write lost, inverter ignored it).

- **When:** 02:20 listener (`CHARGE_WATCHDOG_MINUTES`), run through `_guarded`. Skipped in monitor mode, while a free event holds the slots, when tonight's 01:55 plan (`nightly_import_plan`) never pushed (`api_ok is None`), when no charge was planned (`target_soc <= soc`), or when the window has already ended.
- **Judgement:** pure `planning.charge_progress_ok(start_soc, now_soc, minutes, expected_rate_kw, capacity_kwh, grid_import_w, target_soc)` → `ok | stalled | unknown`. `ok` when SOC rose by at least 25% of the expected rise (1% floor), grid import is at least 50% of the expected charge power (SOC lags the cloud poll), or SOC reached target. `unknown` on any missing sensor — never acted on.
- **On stalled:** re-push the plan's payload once via `async_push_flux_override` → `_async_post_with_status`, then re-check 15 min later (`async_call_later`, handle cancelled on shutdown, unpersisted), judged from the retry-time SOC over the minutes the window was still open. Still stalled → "⚠️ Sunsynk: overnight charge not running" with SOC, target, window and grid figures; wording gated on the re-push bool.
- **Log:** `charge_watchdog` record (`result` ok / unknown / recovered / stalled, `retried`, `retry_api_ok`, `soc_start`, `soc_now`, `grid_import_w`, `first_check`); in `_DEDUP_TYPES`, so one per night.
- **Verification:** `tests/test_planning.py` (rising SOC, flat with import, flat without, missing sensors, target reached, 1% floor); `tests/test_day_actuals.py` dedup. Live behaviour needs a real failed night; the listener path is HA-only.


## Charge losses and in-window load (09/10/2026, phase 13)

**Problem.** Flux 1 was sized as if every imported kWh landed in the battery, and the plan never said how much grid energy the night would buy.

**Check first.** `compute_effective_charge_rate_kw` measures SOC gained per window hour, so the learned rate already embeds losses. Applying an efficiency on top of it would double-count.

**Design.**

- `planning.charge_efficiency(config_rate, effective_rate)` returns `CHARGE_EFFICIENCY` (0.92) when the nameplate rate is used, and 1.0 when the learned rate is used. It uses the same "more than 10% lower" test as `resolve_used_charge_rate`.
- The window is `flux1_end_minutes(energy_needed / efficiency, used_charge_rate)`, still clamped 02:15–05:00. The low-solar 05:00 window is unchanged.
- In-window house load is served from the grid in parallel with the battery charge, so it does not lengthen the window. Charge-end to 06:00 drain is already covered by the drain adjustment. `planning.window_grid_kwh` adds the load to the grid kWh instead: `grid_kwh_needed = energy_needed / efficiency + load_kw × window_hours`, where the load is phase 12's resolved `avg_consumption_kw`.

**Logged.** The plan carries `charge_efficiency`, `energy_needed_kwh`, `window_load_kwh` and `grid_kwh_needed`. `charge_efficiency`, `window_load_kwh` and `grid_kwh_needed` are in `_IMPORT_PLAN_FIELDS`, so the JSONL record keeps them for the phase 14 KPIs.

**Verification.** `tests/test_planning.py` checks that efficiency 1.0 with zero load reproduces the old minutes, that losses lengthen the window (2.9 kWh at 3 kW goes from 03:00 to 03:15), that the clamp holds, that the learned-rate path uses 1.0, and the grid kWh arithmetic. In HA, the Test plan button shows the new fields.


## Day-rate import feedback (09/10/2026, phase 15)

**Problem.** The evening SOC nudge uses fixed 35%/20% thresholds at 22:00. They were set for 80–85% targets and are a weak proxy for cost (see logic.md §8).

**Design.** `planning.import_feedback_adjustment(paired_days, today, band, away)` uses the phase 14 KPIs.

- It looks at the last 14 days in tonight's band and regime. It excludes full-charge days, export-disabled days, nights already at a 100% target, and days with no `grid_import_morning_kwh`. It needs at least 5 days.
- If the median 05:00–16:00 import is above 0.3 kWh, the result is +5.
- Otherwise, if the median `unused_charge_kwh` is above 0.5 kWh, the result is −5.
- Otherwise the result is 0.
- It returns `(adjustment, days, reason)` with reason `day_rate_import` / `unused_charge` / `on_target` / `insufficient_days`, or `target_full` when the plan is already at 100%.
- `day_kpis` gains `grid_import_morning_kwh` (05:00–16:00) for this.

**Shadow.** The plan logs `import_feedback_adjustment`, `import_feedback_days`, `import_feedback_reason` and `import_feedback_live`. The first, third and fourth are in `_IMPORT_PLAN_FIELDS`. The 22:00 bundle plan line shows them.

- The new option `import_feedback_live` defaults off. When it is on, the feedback replaces the evening SOC nudge in `apply_soc_adjustments`. The drain adjustment is unchanged.
- Turn it on once a week or two of KPIs exists and the backtest agrees.

**Verification.** `tests/test_kpis.py` covers import raising the target, unused charge lowering it, on-target, the minimum days, each exclusion, and the away regime.

## Gentler charging (09/10/2026, phase 23)

**Goal.** Charge at the lowest grid-charge current that still reaches the target by 05:00, instead of full rate then idle — fewer conversion/I²R losses and less battery heat.

**API check (prerequisite).** The Sunsynk cloud API exposes inverter settings at `GET /api/v1/common/setting/{sn}/read` and `POST …/{sn}/set` (the same endpoints SolarSynkV3 uses; `sn` = `inverter_serial`). The grid-charge current is `sdBatteryCurrent` ("sd" = mains, as in the grid-charge enable `sdChargeOn`); `batteryMaxCurrentCharge` is the overall battery limit and also caps solar, so it is not used. The current is **global, not per time-of-use slot** (slots carry only time, power, SOC and grid/gen enable), so it must be restored after the window. The write posts the full settings dict just read with one key changed (the portal posts the whole form; a partial body could blank fields). The key name is inferred from SolarSynkV3's settings list — verify on the first live night.

**Maths.** `planning.gentle_charge_current_a(kwh_needed, 3 h, battery_voltage, max_current_a, margin=1.2, min 10 A)`: `ceil(kWh × 1000 × margin / (V × h))`, clamped to `[min, max]`; `None` when nothing to charge. `max_current_a` = nameplate `charge_rate` / voltage. `kwh_needed` is the battery-side `energy_needed_kwh`; the margin covers in-window house load and calibration error.

**Logged first.** Every plan (including the dry run) records `gentle_current_a`, `gentle_max_current_a`, `gentle_charge_rate_kw`, `battery_voltage` and `gentle_charge_applied`; `gentle_current_a` / `gentle_charge_applied` are in `_IMPORT_PLAN_FIELDS` so phase 14 KPIs can compare kWh imported per SOC% on gentle vs normal nights.

**Live (`gentle_charge_live`, default off).** Applies only when the gentle current is below the max, before 05:00 (so a daytime reload never throttles), and while no event holds the slots. `_async_write_setting` reads the settings, refuses if the current value isn't numeric, and writes the gentle current; on success Flux 1 ends at 05:00 instead of the physics-sized end and `OptimizerState.gentle_charge` (persisted) holds `restore_current_a` / `restore_at`. A re-plan before 05:00 keeps the original restore value rather than reading back its own. If the write fails the normal window is pushed unchanged. With the option off, window sizing is untouched.

**Ceiling fix (10/10/2026).** The first live design compared the gentle current with the nameplate `charge_rate` (3 kW ≈ 58 A), so on a big night it could write a current *above* the user's own Grid Amps (40 A at the time, seen in the debug data) and speed charging up. `_async_apply_gentle_charge` now passes `write_if` to `_async_write_setting`: the settings are read, and nothing is written unless `planning.gentle_current_lowers(gentle, user_a)` — the user's Grid Amps (or, on a re-plan, the original value held for restore) is the ceiling. The plan records `inverter_grid_current_a`. User raised Grid Amps to 60 A (two W5.3 modules: 100 A recommended) on 10/10/2026.

**Restore.** 05:00 timer (re-armed on startup), retried by the 30-minute check until it sticks; the first failure notifies "⚠️ Sunsynk: grid charge current NOT restored". Runs even in monitor mode (it only undoes this integration's own write).

**Watchdog.** On a live gentle night the phase 22 watchdog expects `gentle_charge_rate_kw` instead of `used_charge_rate_kw` (`_watchdog_rate_kw`), so slow-by-design charging isn't flagged as stalled.

## Battery limits (14/10/2026)

`planning.BATTERY_BOTTOM_SOC = 20` (the inverter stops discharging) and `BATTERY_LOW_SOC = 25` (it starts slowing discharge). The bottom is the floor for the solar bridge and the evening reserve / KPI reserve. The low mark is the target for the estimated 06:00 SOC (`apply_soc_adjustments`) and the peak-cover floor, so the house gets full-power discharge through the morning and the 16:00–19:00 peak. Values unchanged; previously literals.

### Planner follows the inverter's floor (phase 142, 29/11/2026)

- **Source:** the inverter's low-battery SOC (`batteryLowCap`, via `planning.battery_floor_soc`) is kept in `OptimizerState.inverter_floor_soc` from the 06:20 settings check and the 22:00 floor review. A failed read keeps the last value.
- **Floors:** `planning.planning_floors(floor)` gives (bottom, low) = (floor, floor + `FLOOR_LOW_MARGIN` 5). Unknown, or outside `FLOOR_MIN_SOC` 10 to `FLOOR_MAX_SOC` 60, falls back to the fixed (20, 25), so nothing moves until a read succeeds. 10% is the Sunsynk W5.3's 90% depth of discharge.
- **Used by:** the overnight bridge (`bridge_soc` via `select_target_soc`), `apply_soc_adjustments`, `apply_user_override`, peak cover (`floor_soc` = low), the newsvendor shadow target and the outage runtime estimate. The 01:55 plan record logs `planning_floor_soc`.
- **Unchanged:** KPI, report, twin and MPC shadow maths keep the fixed constants. They are measurement only.
- **Effect:** with the inverter at 20% nothing changes. At 15% every target and the peak-cover requirement drop by 5 points.

### Floor follows the timer slots (phase 143, 01/12/2026)

- **Why:** with Use Timer on, a slot's SOC also stops discharge. On 30/11 Low Batt was 15% but the discharge slots held 20%, and the battery stopped at 20%.
- **Floor:** `planning.effective_floor_soc(settings)` = the higher of Low Batt and `planning.slot_floor_soc`. The slot floor is the highest SOC among grid-charge-off slots starting outside 16:00-19:00 with SOC at most `FLOOR_MAX_SOC`. That skips charge targets, the optimiser's peak slots, holds and free-event slots. Either part alone is used if the other can't be read.
- **Stored:** by the 06:20 settings check and the 22:00 floor review, not while a free event holds the slots.
- **Logged:** the `battery_floor` record adds `low_batt_soc` and `slot_floor_soc`; `floor_key` is `timer_slot` when the slots set the floor.

### Low Batt re-applied to the filler slots (phase 144, 01/12/2026)

- **Why:** the Sunsynk cloud rebuilds all six timer slots from each Flux push and gives the slots between the Flux windows 20%, so a user's 15% never lasted. Seen layout: 02:00 100, 05:00 20, 16:00 85, 16:15 20, 16:20 20, 16:25 20 (the 16:25 slot runs to 02:00).
- **Re-apply:** `_async_reapply_slot_floor` (opt_monitor) runs after the one-shot post-push drift check and the 2-hourly one. `planning.slot_floor_writes` lowers filler slots (start not a pushed Flux start, not the native hold's slot, SOC above Low Batt and at most 60) to Low Batt (10 to 60). Nothing is written unless the read-back shows the pushed Flux windows, and `_async_write_setting(..., extra=, still_wanted=)` re-checks the fresh read. Off in monitor mode, while a free event holds the slots, or with `slot_floor_live` off (default on).
- **Reporting:** a `slot_floor` debug line per write; a failure notifies "⚠️ Sunsynk: battery floor NOT re-applied" once a day.
- **Slot floor fix:** `slot_floor_soc` skips a slot only when it lies wholly inside 16:00-19:00 (phase 143 skipped by start time and missed the overnight 16:25 slot).

### Slot-floor write read-back (phase 145, 02/12/2026)

- **Finding:** live on 02/12 every write returned code 0 but the slots still read 20% and the battery stopped at 20%: the cloud discards it. Each write re-armed the drift check, so it looped every 10 minutes (873 API calls), and the floor was stored as 15 after each write, so the plan used 15.
- **Now:** a write counts only when `planning.slot_floor_readback` confirms the caps; the floor is stored only from that read. A write that doesn't stick is not retried for the same Flux layout that day, and notifies "⚠️ Sunsynk: battery floor NOT applied" once a day. `slot_floor_live` defaults off. The `slot_floor` line adds `applied` and `readback`.

## Plan push retry (14/10/2026)

Phase 32. When the 01:55 (or startup) plan push fails, `_arm_plan_retry` re-pushes the same payload every `PLAN_RETRY_INTERVAL_MINUTES` (10) while `planning.plan_retry_due` holds: the retry lands between 01:30 and 02:40 and fewer than 5 retries have run. A daytime startup failure therefore doesn't retry. The handle is unpersisted; any new plan run cancels it. Each retry stops in monitor mode or while `_slots_held()`. On success it sets `api_ok`/`retrying` on `last_import_plan` (and `nightly_import_plan` when the payload matches), clears `last_error` and notifies "import plan set (retry N)". When the window runs out it notifies "import plan NOT applied". The plan notification says "retrying every 10 min" while a retry is armed. The 02:20 watchdog may also re-push; both pushes are idempotent. Tests: `test_plan_retry_due`.

## Multi-day low-solar planning, shadow (14/10/2026)

Phase 39. This is shadow only: nothing it decides is pushed. `_async_multi_day_outlook` reads today's forecast and the tomorrow forecast sensor, each pessimistic (`min(raw, corrected)`, rule 8). `planning.low_solar_run` then counts the consecutive days below `LOW_SOLAR_THRESHOLD_KWH`, and a missing forecast ends the run.

In a run of 2 or more days, `multi_day_shadow` records what would change and logs it as a `multi_day_plan` record (not deduped; one per stage):
- **01:55 plan:** target 100%.
- **Daytime trims:** off.
- **16:00 peak export:** sells no lower than `multi_day_peak_floor_soc`. That is the reserve plus tomorrow's 05:00–19:00 shortfall, where shortfall = plan load × 14 h − tomorrow's solar − overnight refill (plan charge rate × 3 h × efficiency), clamped to [reserve, 100]. It holds back only what the cheap window can't put back, since a sale at peak that is refilled off-peak still pays.

With a single low day or a missing forecast, nothing is logged and behaviour is unchanged. A live option comes after the shadow log has been reviewed. Tests: `test_low_solar_run`, `test_multi_day_peak_floor_soc`, `test_multi_day_shadow`.

## Battery capacity tracking, shadow (14/10/2026, phase 34)

`planning.capacity_samples` takes one day's meter snapshots and gives at most two samples, each in kWh per 100% SOC:
- **Charge night (02:00→05:00):** (grid in − load − export) × 0.92 over the SOC gained.
- **Evening discharge (19:00→22:00):** (load − grid in + export) / 0.92 over the SOC lost. October–March only, so no solar is mixed in.
- **Why not 19:00→02:00:** the meters reset at midnight, so the 22:00–24:00 hours are not covered.

A swing under 30% SOC or any missing meter gives no sample. Away days count, because capacity is a physical property.

`planning.capacity_estimate` returns the median of the last 60 days' samples, needing at least 5, otherwise `None`.

`async_run_capacity_estimate` runs on the first Sunday of the month at 18:00. It:
- logs a `capacity_estimate` record (deduped per day);
- updates `state.battery_capacity_estimate`;
- alerts "🔋 Sunsynk: battery capacity low" when the estimate is below 90% of the configured `battery_capacity` (`planning.capacity_low`).

While no estimate exists yet (`planning.capacity_estimate_pending`: no record, or `estimate_kwh` is `None` because there are fewer than 5 samples), it also runs at startup and after the 05:00 and 22:00 snapshots. These runs fill the state without logging or alerting, so the sensor shows a value as soon as the 5th sample lands rather than waiting for the monthly run (14/10/2026).

Exposed as the diagnostic sensor `sensor.battery_capacity_estimate` (kWh; attributes: samples, configured_kwh, pct_of_configured). Shadow: it never changes `battery_capacity`; that is an option for later. Tests: `test_capacity_*` in `tests/test_kpis.py`.


## 85% cap shadow on low-solar nights (28/10/2026)

**Question.** Low-solar nights (forecast < 7 kWh) charge to 95–100%, so in autumn most nights end at 100%, not only the weekly full-charge day. The user kept that behaviour but prefers battery health, so this logs whether a cap would have cost anything before any live change.

**Design.** Shadow only; nothing is pushed. `planning.soc_cap_shadow(plan, snapshots, capacity, late_load_kw, prices)` runs at 22:00 in `_async_capture_day_kpis` on the day's 01:55 plan. It applies only when `target_soc_reason` starts with `low_solar_override` and the target is above `SOC_CAP_SHADOW_SOC` (85); the weekly full-charge day and free-event days are left out.
- `cut_kwh`: charge above the cap (05:00 SOC, capped at the target, minus 85).
- `lowest_soc`: the lowest of the 05:00/16:00/19:00 snapshots and the 22:00 SOC projected to 02:00 at `late_load_kw` × 4 h.
- `shortfall_kwh`: the part of the cut the day actually needed, `max(0, cut − (lowest − BATTERY_LOW_SOC))`.
- `extra_cost_gbp`: shortfall × (day − off-peak price).
Missing inputs → `None` fields (rule 11).

**Logged.** Nested as `soc_cap_shadow` in the `day_kpis` record (null on non-qualifying days), so it reaches the 22:00 debug bundle. Review after a few weeks of dull days; a live cap is a separate decision.

**Verification.** `tests/test_kpis.py` (`test_soc_cap_shadow_*`): only low-solar overrides qualify, fully-used top, partly-spare top, missing inputs. Live: the next low-solar day's 22:00 `day_kpis` carries the field.

## Unavailable SOC at 01:55 and at meter snapshots (01/11/2026)

**Problem.** On 29/10 no plan was recorded: with the battery SOC sensor unavailable at 01:55 the plan was skipped once, with no retry, and the inverter ran on the previous night's settings. On 29/10 and 30/10 the 02:00 meter snapshot also had no SOC, so `battery_cycled_kwh` read 0.0 and `unused_charge_kwh` was null. SolarSynkV3 appears to drop the SOC briefly around 02:00.

**Design.**
- `planning.soc_retry_due(now_minutes)`: when the SOC is unavailable, a non-dry-run plan re-runs every `SOC_RETRY_INTERVAL_MINUTES` (5) while the next run lands in 01:30–02:30 (`SOC_RETRY_UNTIL_MINUTES`). The handle reuses `_plan_retry`, so a fresh plan or unload cancels it. `last_error` says it is retrying; only the final skip notifies "⚠️ Sunsynk: plan skipped". Daytime re-plans never loop.
- `planning.recent_soc(current, last, now)`: `_read_soc` remembers the last numeric SOC (on every SOC change and each snapshot read). A meter snapshot with no live SOC uses it if at most `SNAPSHOT_SOC_MAX_AGE_MINUTES` (30) old, and logs `soc_from_cache: true`.

**Verification.** `tests/test_planning.py` (`test_soc_retry_due`, `test_recent_soc`). Live: a night with an SOC dropout shows a plan with `source: automatic` a few minutes after 01:55, and the 02:00 snapshot keeps an SOC.

## Full window to 05:00 (01/11/2026, phase 62)

`CONF_FULL_WINDOW_LIVE` (default off) ends Flux 1 at 05:00 on every charge night so the battery holds the target and the grid serves the house. `import_plan` logs `full_window_end`/`full_window_live`; such nights are excluded from drain learning (`_is_drain_night`).

## Measured charge rate (01/11/2026, phase 61)

The 02:00 and 05:00 meter snapshots give the charge power directly (`planning.measured_charge_kw`). `data_logger.compute_measured_charge_rate_kw` takes the p75 over 14 nights, bucketed by battery temperature. `CONF_MEASURED_RATE_LIVE` (default off) switches the plan to it and stops the temperature derate being applied twice; off, `measured_charge_rate_kw` is logged only.

## Plain-English plan explanation (01/11/2026, phase 58)

`planning.explain_plan(plan_state, shadow=None)` turns the plan's reason code and adjustment fields into short sentences. It feeds the `explanation` attribute on the import-plan sensor, the "Why:" line of the plan notification and the dry-run notification. It reads only fields already in `plan_state`, so it cannot drift from the decision; `tests/test_explain_plan.py` covers each reason code.

## Newsvendor bridge target, shadow (04/11/2026, phase 64)

**Design.** On `solar_bridge_hourly` nights the live bridge scales the hourly forecast by the 30-day median correction. The shadow re-runs the same walk at the recency-weighted quantile of logged actual/forecast ratios that balances the two errors: under-buy `day - offpeak/0.92` (import the shortfall at the day rate) against over-buy `offpeak/0.92 - export_peak + wear` (floored at 0.1p). More solar means a smaller bridge, so the quantile is `1 - CR` with `CR = under/(under+over)`, bounded 0.2-0.8 (`planning.newsvendor_costs/quantile/quantile_correction/newsvendor_target`). Drain and evening nudge are added as for the live target.

**Guards.** Needs 20 days (in-band when the band has 20, else all); a missing price, a thin history, no hourly forecast or a forecast fallback leaves every field `None` (never 0). Low-solar and full-day branches are untouched (do-not-break 8). Nothing is pushed.

**Logged.** `target_soc_newsvendor`, `newsvendor_ratio`, `newsvendor_quantile`, `newsvendor_under_p`, `newsvendor_over_p` in `_IMPORT_PLAN_FIELDS`; the shadow scorecard entry `newsvendor_target` compares asymmetric p-cost of the ratio error against the live factor. A live switch is a follow-up once the scorecard says "ready".

## Trim deferral and full-charge skip, shadow (04/11/2026, phases 65 and 68)

`trim_defer_kwh` (planning.py) sizes a pre-16:00 trim to the PV overflow and logs a `trim_shadow` record; `trim_defer_live` plus `peak_export_live` makes it act. `days_since_full` / `full_charge_due` log whether the weekly 100% could be skipped (`full_charge_skip_would` in `import_plan`); `full_charge_skip_live` makes the plan treat the day as normal. Both default off.

## MPC planner in shadow (05/11/2026, phase 69)

**Design.** `planning.mpc_slots` builds up to 48 half-hour slots from now: band import price (`band_key_at`), export band price (0p when none), house load from three bands (overnight 22:00–06:00 = tonight's plan rate, evening 16:00–22:00 = the learned evening rate, else the config day rate; a 48-value `load_profile` overrides, for phase 71) and solar = half the forecast hour (tomorrow's from the tomorrow sensor as a sine profile; without it the horizon stops at 06:00). `mpc_solve` is a backward dynamic program over whole-% SOC: each slot may move up to the charge/discharge rate, the grid covers load − solar ± battery at the slot price, charged kWh pay wear, the floor is 25%, and SOC left at the end is worth the off-peak refill price. Ties keep the smaller move. About 0.04 s per solve; run in the executor. Every 30 min `async_run_mpc_shadow` logs an `mpc_plan` record (`mpc_summary`: next action, SOC at the next 05:00, off-peak/day grid charge, export kWh, cost) next to the rule plan's `target_soc`, and stores the full path in `state.mpc_plan` (`sensor.mpc_plan`, diagnostic: state = next action). Shadow only: nothing is pushed and no option makes it live yet.

**Backtest.** `planning.mpc_backtest_day` re-runs 02:00–22:00 of a logged day with hindsight (segment load/solar spread evenly per half-hour) and compares it with the metered cost, both crediting the 22:00 SOC at the refill price: `tools/backtest.py DATA_DIR --planner mpc`. Headroom is an upper bound, and can be negative when the meters imply better battery efficiency than the model's 0.92.

**Verification.** `tests/test_mpc.py`: charges cheap / discharges dear and only as much as needed; holds when nothing pays; wear blocks marginal arbitrage; floor and rate limits; solar soak and peak export; terminal value; slot building (rounding, horizon, solar halves, profile override); missing inputs → None; summary; backtest and CLI.

## Learned solar forecast quantiles (05/11/2026, phase 70)

**Design.** At each plan run `planning.forecast_ratio_samples` turns up to 13 months of paired days into actual ÷ raw-forecast ratios (raw ≤ 0.5 kWh skipped, capped 0.05–5). `forecast_quantiles` takes P10/P50/P90 (linear interpolation) from the narrowest bin with ≥14 days: forecast band × season (month ± 1), then season, band, all; below that in every bin → None. Logged on the plan as `forecast_quantiles` {bin, days, pXX_ratio, pXX_kwh} (in `_IMPORT_PLAN_FIELDS`), None when the forecast fell back to yesterday's. Shown on `sensor.solar_forecast_p50` (diagnostic). The live target keeps the locked `min(raw, corrected)` rule (do-not-break 8); the quantiles only feed the shadow MPC, which re-solves at today's P10 and P90 ratios and logs `soc_0500_p10/p90`, `first_action_p10/p90` and `cost_gbp_p10/p90` beside the base plan. Cloud/temperature bins aren't used: weather isn't on the paired record.

**Calibration.** `forecast_quantile_coverage` scores each day walk-forward against quantiles from earlier days only (≈10% / 80% / 10% when calibrated); `tools/backtest.py` reports it as `forecast_quantile_coverage`.

**Verification.** `tests/test_forecast_quantiles.py`: sample filtering and capping, bin order and fallback, season wrap, quantile maths and kWh, coverage, `scale_hourly`, the plan field.

## Learned half-hourly load profile (05/11/2026, phase 71)

**Design.** `planning.day_load_slots` turns one logged day into 48 half-hour house-load kWh: each snapshot segment's metered load (00–02, 02–05, 05–16, 16–19, 19–22) is spread in the shape of the Octopus half-hourly import when that import covered ≥90% of the segment's load (battery and solar idle, so import ≈ load), otherwise evenly; 22:00–24:00 repeats the 19:00–22:00 rate (no snapshot). `load_profile` takes the per-slot median over the last 28 days (away days skipped) of today's day type when ≥7 such days exist, else all days, and summarises it: `peak_kwh` (16–19), `evening_kw` (19:00–02:00 ÷ 7 h), `day_kw` (05–16), `total_kwh`. Temperature: the 30-min tick averages the weather entity's `temperature` attribute into `day_kpis.outside_temp_c`; `heating_scale` fits daily load on heating degrees (15.5 °C base) once 14 days have a temperature, and scales the profile for the current reading (0.7–1.5, positive slope only). Refreshed with the plan (`_refresh_load_profile`), held in `_load_profile` (unpersisted) and `state.load_profile` (`sensor.load_profile`, kWh, diagnostic).

**Use.** The shadow MPC always takes the profile as its load. With `load_profile_live` (default off) the evening reserve uses the profile's `evening_kw` and peak cover its `peak_kwh` (source `load_profile`, no margin). Shadow fields: `day_kpis.evening_reserve_soc_profile`, `peak_cover.peak_load_kwh_profile`.

**Backtest.** `load_profile_backtest` / `tools/backtest.py DATA_DIR --load-profile`: walk-forward 16:00–19:00 MAE of the profile vs the phase 60 day-type median.

**Verification.** `tests/test_load_profile.py`: even and import-shaped slots, 22–24 fill, missing segment → None; min days, day-type choice, away/window filters; heating fit and scaling; backtest, MPC hand-off and CLI.

## Dynamic-tariff shadow: Agile vs Flux (05/11/2026, phase 76)

**Design.** At 22:05 `async_run_dynamic_tariff_shadow` fetches today's and tomorrow's Agile half-hour import prices for the user's region from the Octopus public API (`_async_agile_day_vectors`; region from the `agile_region` override or the import rates entity's tariff code; VAT from `vat_percent`). Tomorrow's prices are published around 16:00. It then solves the same 24 h MPC twice from the same SOC, solar and load: once on the Flux bands, once with `mpc_slots(import_vectors={0: today, 1: tomorrow}, export_flat_p=<agile export rate>)`. Both sides use the same terminal value (off-peak ÷ charge efficiency), so the gap is the price curve and not the end-of-horizon credit. Without tomorrow's prices the Agile horizon stops at midnight.

`planning.cheapest_window_plan` picks the cheapest half-hours from now that cover the Flux plan's grid-charge kWh at the charge rate. Rules: the last slot may be partial; negative-price slots are always taken; slots above `max_price_p` (spike guard) or with no price are never used. Overlapping slots merge into HH:MM windows. `dynamic_tariff_summary` reports `saving_gbp` (Flux − Agile; positive means Agile is cheaper), both costs and grid-charge kWh, Agile export kWh, SOC at 05:00, min/max price, spike slots (≥ 35p), negative slots and the cheapest windows. Standing charges are left out because they are equal in the default rates.

**Use.** Shadow only: control stays on Flux (no `tariff_mode` option yet). Expressing several cheap windows needs native time-of-use slots (phase 73) or a live MPC. A skipped run logs `skipped` (`no_soc` / `no_region` / `no_prices`). Shown on `sensor.dynamic_tariff_shadow` (diagnostic, GBP, state = `saving_gbp`).

**Verification.** `tests/test_dynamic_tariff.py`:
- Cheapest-first filling, partial last slot and split windows.
- Spike guard and shortfall; negative slots; `from_slot` across two days; missing prices or rate → None.
- `mpc_slots` priced from the vectors and stopping where they end, and unchanged without them.
- The Agile MPC charges only in the cheap run; the summary maths; a missing plan gives None, never 0.

## Native time-of-use slots in shadow (05/11/2026, phase 73)

**Design.** After each 01:55 plan (not the startup plan or the dry run), `async_run_tou_shadow` maps the plan onto the inverter's six system-mode slots with `planning.tou_slots_from_plan`. In a slot the battery discharges no lower than the slot's SOC, and with grid charge on it charges from the grid up to that SOC. The mapping:
- 00:00 → the 25% floor (the battery runs the house until the charge).
- Flux 1 start → target SOC with grid charge on.
- Flux 1 end → the floor.
- An optional peak hold (start, SOC) between the charge end and 16:00, for a later peak-cover hand-off.
- 16:00 → the evening reserve (the SOC to hold at 19:00).
- 19:00 → the floor (the reserve then carries the house to 02:00).

The first version (05/11/2026) mapped 00:00 to the reserve and had no 19:00 slot. That would have blocked evening and pre-charge discharge, importing at the day rate. The smoke run caught it before any live use.

Equal neighbours merge, and the longest slot is split on the half-hour until there are exactly six. The run then reads the inverter's settings (read-only, so it also runs in monitor mode) and parses `sellTimeN` / `capN` / `timeNon` with `tou_slots_from_settings` (None if any slot is missing or unreadable). It logs a `tou_shadow` record with the proposed slots, the inverter's slots, `readable`, and the per-slot `diffs` and their count, and stores it in `state.tou_shadow`. `tou_settings_payload` builds the write payload for a later live mode; nothing calls it yet.

**Use.** Shadow only. The setting names are the commonly documented Sunsynk ones and are not yet confirmed on this inverter: `readable: false` in the logs means they differ. A live `native_tou_live` mode needs those names confirmed, a few weeks of diffs that make sense, and monitor-mode gating on the write.

**Verification.** `tests/test_native_tou.py`:
- The plan becomes six ordered slots with the right SOC and grid-charge flags.
- Padding stays on the half-hour and keeps the settings.
- Peak hold and merging; missing inputs → None.
- The payload round-trips through the settings parser; the diff; parser variants and unreadable settings.

## Marginal-forecast target fix (12/11/2026)

**Root cause.** 12/11 forecast was 7.19 kWh, 0.19 above the 7 kWh low-solar line, so the plan fell from 100% to the bare solar bridge: 45% (40% + 5% drain), window 02:00→03:30. The bridge sized the charge to exactly the learned average load down to the floor at solar start, so the battery hit the 25% floor about 06:40, roughly 3 h before solar, and the morning ran on day-rate import.

**Change (`planning.py`).** `blend_toward_full`: from 7 kWh to `LOW_SOLAR_BLEND_END_KWH` (10), the bridge target is blended linearly toward 100% (reason `solar_bridge_blend`); it never lowers a target. The simple bridge also carries `BRIDGE_LOAD_MARGIN` (1.25) on its energy. The hourly walk and the 05:00 hours-to-solar assumption are unchanged; the learned drain adjustment already covers charge-end to 06:00, so the gap is not counted again.

**Verification.** `tests/test_planning.py`: blend near/mid/far/below the line, margin on the simple bridge, blend never lowers or touches 100%. Live: a 7–10 kWh forecast day should show `target_soc_reason: solar_bridge_blend` and a target above the plain bridge.

## Recent-nights load floor (12/11/2026)

Root cause: the bridge load was the 28-night median overnight rate, which lagged a cold snap (0.417 kW used against 0.72 and 0.52 kW on the last two nights). Change: `learned_load_kw` returns the larger of the median and the mean of the last 3 nights (min 2, same day type when split). Verification: `test_learned_load_follows_recent_cold_snap`.

## BMS charge limit as a rate input (15/11/2026, phase 113)

`resolve_used_charge_rate` derates cold nights with fixed bands (x0.85 / x0.70 / x0.55). Phase 113 adds the live BMS limit (`DeyeBatChargeLimitCurrent`, from the phase 75 battery-health snapshot) as an alternative.

- `planning.bms_limited_rate_kw(limit_a, battery_v)` = `min(limit, 90 A) x volts`; `None` for a missing or non-positive limit; nominal 51.2 V without a voltage.
- The 01:55 plan reads the limit from a snapshot under an hour old, refreshing first (not on a dry run). Missing means bands, as before.
- Shadow by default: the plan record logs `bms_charge_limit_a`, `bms_rate_kw`, `rate_source` (`bms` / `bands` / `measured`) and `bms_shadow_window_end` (the Flux 1 end the BMS rate would give).
- Option `bms_rate_live` (off) makes the BMS rate cap the rate in place of the band factor. The phase 61 measured rate at tonight's temperature keeps priority.
- Not built: the scorecard row comparing each rate with the measured 05:00 rate. Compare `bms_rate_kw` against `measured_charge_rate_kw` from the logged plans before turning the option on.

## Review fixes: overnight plan (21/11/2026, phase 126)

From the 21/11/2026 code review.

- **Mid-window re-plan sizing.** A re-plan already inside 02:00–05:00 (the startup/reload one-shot, a SOC-unavailable retry up to 02:30, a post-outage `grid_restored` plan) used to size Flux 1's end time — and the gentle-charge current, and the window's grid kWh — as if the charge started at 02:00, whatever the actual time. A plan pushed at 03:01 with a window sized from 02:00 could already have an end time in the past, stopping the charge the moment it was pushed. `planning.flux1_replan_start_minutes(now_minutes)` returns `now_minutes` when it is inside 02:00–05:00, else the 02:00 default (a daytime startup plan still sizes tonight's *next* charge, not one in progress). `flux1_end_minutes`, `window_grid_kwh` and the gentle-charge window hours all take this `start_minutes`. The pushed `startTime` stays `"02:00"` (the inverter only cares about `endTime` once `now` is already past `startTime`).
- **Full-charge-day bridge** (see the SOC target selection bullets above): the full day used to return a bare `bridge_soc(hours_to_solar × load)` with none of a normal day's margin, blend, synthetic ramp or hourly walk — at 7–10 kWh forecasts this gave a far lower target than any other day (39% vs 90% at 7.5 kWh in the review's repro), and PV in that range can't fill the battery either, so the weekly 100% was usually missed too. `select_target_soc`'s full-day branch now runs the same bridge logic as a normal day via the shared `_bridge_decision` helper and returns `max(that, the bare bridge)` under its own reason code `weekly_full_charge_day_bridge`. `explain_plan` has a matching sentence that doesn't call it a full charge.
- **DST.** The 01:55 listener is a local wall-clock time, so on the UK spring clock change (local 01:00–01:59 doesn't exist) it never fires, and on the autumn change it fires twice. `_async_run_import_plan` now skips the second autumn fire (today's `nightly_import_plan` already has `source: "automatic"`). A new 02:00 safety net (`_async_nightly_plan_catch_up`, called from the 02:00 meter snapshot) runs the plan if neither `nightly_import_plan` nor `last_import_plan` is dated today yet — `planning.nightly_plan_catch_up_due` is the pure decision, gated on monitor mode, an active outage and `_slots_held()`.
- **Forecast fallback no longer chains.** `_resolve_raw_forecast` used to accept a reused fallback value forever (each fallback plan re-stamped it under today's date, so the next night's sensor-down check saw a "fresh" plan to reuse again). It now refuses to reuse a plan that is itself `forecast_fallback`, so a down sensor skips the plan (with the existing warning) after one night, not silently forever. The correction-factor note and the `×factor` text in the notification are now suppressed on a fallback night, since no correction is actually applied then.
- **Charge watchdog and plan retry during an outage.** The 02:20 watchdog (and its 15-minute re-check) now skip during a grid outage instead of re-pushing a plan that can't land and sending a misleading "check the time-of-use settings" alert; they log `result: "grid_outage"` instead. A plan-push retry that was pending when an outage starts now marks `grid_outage.plan_skipped`, so the grid-restore path re-plans fresh instead of the retry being dropped silently.
- **`hours_to_solar`** is logged as `None` (via `planning.round_or_none`), not `0.0`, when `sun.sun` is unavailable — `0.0` is also a real mid-summer value, and the twin was replaying "unknown" nights as a 30% simple bridge instead of the band fallback.
- **Hourly forecast parser.** An hourly-forecast attribute covering more than one date (today and tomorrow) used to sum the same hour across dates, understating the morning solar gap. `planning.parse_naive_hourly_forecast` (the Forecast.Solar dict format) and the inline Solcast list parsing now keep only today's entries.
- **Full-charge-day weather scoring** now converts to local time before taking the weekday (`dt_util.as_local`, matching `_async_today_cloud_cover`) and keeps only the first occurrence of each weekday within the coming week, so a forecast longer than 7 days can't let next week's same-named day overwrite this week's score. If every weekday score comes back `None`, this week's current pick is kept rather than defaulting to Monday.
- **Import-feedback display.** With `import_feedback_live` on, the notification and `explain_plan` used to show both the computed evening nudge and the applied import-feedback adjustment, reading as if both had been added. The evening-nudge line is now left out when feedback is live; only the feedback line shows, labelled "(applied)".

Verification: `tests/test_planning.py`, `tests/test_explain_plan.py`, `tests/test_forecast_quantiles.py` (new/updated cases per item above); `tests/test_overnight_review_fixes.py` pins the outage/DST/fallback/hourly-forecast/weekday-scoring behaviour that lives in the optimizer's own instance methods (not pure planning logic) by inspecting the source, since this repo's tests are HA-free.

## Review fixes: overnight plan, twin and planning maths (22/11/2026, phase 129)

**Drain adjustment computed unconditionally.** See `data-logging.md`'s "Review fixes: logging" — `overnight_drain_adjustment` is now always computed in `async_run_import_plan` (only *applied* to `target_soc` inside `if target_soc < 100`), since the charge-rate calibration below it needs the real value on every night, not just one with headroom.

**Load-profile heating scale.** `_refresh_load_profile` was passing the current 01:55 instantaneous outside temperature into `heating_scale`, but that function's fit (`fit_load_temp`) is built on logged *daily-mean* temperatures — an instant reading doesn't sit on the same scale. Now passes yesterday's logged daily-mean temperature, falling back to `None` (no scaling) rather than the mismatched instant value when yesterday's mean is missing.

**Digital twin full-charge detection.** `twin_target` re-derived "is tonight a full-charge day" from `full_charge_due`/`full_charge_skip_would` using a formula that had drifted from the live `is_full_day = today == full_day` / `skip_would` logic in `opt_overnight.py`. It now reads the logged `plan.get("is_full_day")` directly.

**Dynamic-tariff shadow horizon mismatch.** When tomorrow's Agile prices aren't published, `mpc_slots` stops the Agile horizon at midnight tonight (no day-1 price vector), but the Flux side kept using `hourly_tomorrow` and ran on into tomorrow via the solar forecast — comparing a ~24h Flux total against a shorter Agile total in `saving_gbp`. `opt_shadow.async_run_flux2_check` now computes `tomorrow_for_slots = hourly_tomorrow if vectors.get(1) is not None else None` and passes that (not the raw `hourly_tomorrow`) to both `_solve` calls, so both horizons stop at the same point.

**Planning maths (shared helpers).** `core._num`/`_is_number`/`percentile`/`median` now reject/drop NaN (`v == v` check) — a NaN value passes a plain `isinstance(x, float)` guard and corrupts `sorted()` ordering. `shiftable.py`'s clustering now anchors each cluster to its *first* block's start slot instead of its last, so it no longer transitively chains genuinely separate appliance runs into one. `weather_load.fit_load_temp`/`month_vs_fit` now also return `se_base_kwh` (the fitted base load's standard error); `monthly_load_report`'s `base_flag` gates on standard errors as well as the raw `LOAD_BASE_SHIFT_PCT` threshold, so a zero-noise perfect fit still flags correctly and a noisy one doesn't flag on chance. `load_report_text` uses a first-letter-only uppercase instead of `.capitalize()`, which was lowercasing "kWh" to "kwh" in the notification.

**Backtest `--load-kw` resize.** `tools/backtest.py` used to apply a raw linear SOC delta for an alternative load figure, skipping `bridge_soc`'s own `BRIDGE_LOAD_MARGIN` and its rounding/clamp. It now recomputes `bridge_soc()` for both the logged and alternative load and applies the difference between the two, matching what the live planner would actually have targeted.

See `docs/plans/phases/129-review-logging-reports.md`.

## Refactor: split `async_run_import_plan` (22/11/2026, phase 131)

Behaviour-preserving: the review found the ~375-line function untested and its "rate and window
glue" the densest, most defect-prone section (phases 61, 113 and 126 among the fixes that have
landed there). Split into three pieces, same inputs and outputs:

- **`async_run_import_plan`** — pre-flight, forecast correction, `select_target_soc`, the
  drain/nudge adjustments and the free-event/user-override caps; then the push, retry, logging
  and notification tail.
- **`_async_rate_and_window`** — effective/used/BMS-limited charge rate (learned, measured,
  gentle-charge current) and the Flux 1 window sized from it; returns every `plan_state` field
  this computes, plus `flux1_end`/`gentle_charge_applied`/`next_import_window` again at top
  level for the caller's own payload build and post-push gentle-charge undo.
- **`_async_shadow_forecast_fields`** — the phase 64/70/82 shadow-only newsvendor/quantile
  fields, which never feed `target_soc` or get pushed.

`planning.forecast._ratio_samples` also now backs both `weighted_forecast_correction` and
`quantile_correction` (previously two copies of the same actual/forecast sampling loop).

Verification: `tests/test_refactor_review_fixes.py` confirms the split (AST source-pinning, the
function bodies no longer in each other); the full `tests/test_overnight_review_fixes.py` and
`tests/test_planning.py` suites, unaffected by the split, stayed green throughout. See
`docs/plans/phases/131-review-refactor.md`.

## Open-Meteo solar forecast, shadow (27/11/2026, phase 136)

**Design.** At 01:55 `opt_shadow._async_open_meteo_shadow` fetches Open-Meteo's hourly global tilted irradiance for each panel string (`pv_tilt`/`pv_azimuth`, optional second string, `pv_kwp`) and turns it into reference kWh (`planning.om_reference_hours`, GTI/1000 × kWp; a value stamped T covers the hour before T). `om_learn` fits two factors from the logged `om_forecast` records joined with `hourly_profile.pv_kwh`: a shade factor per sun-position bin (15° azimuth × 5° elevation, from clear hours) and a weather ratio per cloud bucket. `om_predict` gives the day's kWh and hourly profile; `om_solar_start` the time forecast solar first covers the house load. The plan line carries `om_forecast_kwh`, `om_basis`, `om_solar_start`, `om_days` and `om_cloud_pct`; nothing feeds the target until phase 137.

**Root cause it addresses.** Forecast.Solar's mean daily error was 4.16 kWh (15–21/11), and the phase 82 cloud bins had no data because Met.no's daily forecast carries no `cloud_coverage`; `_async_today_cloud_cover` now falls back to the hourly forecast's daylight mean.

**Verification.** `tests/test_open_meteo_forecast.py`; the scorecard's `open_meteo` row compares its error with the live corrected forecast.

## Open-Meteo archive backfill (28/11/2026, phase 138)

**Design.** `opt_shadow.async_run_om_backfill` runs once, 3 minutes after startup while `om_backfilled` is unset, and again on the **Backfill solar forecast history** button. It is read-only. For up to 365 days (and not before 2024-01-02), it fetches archived hourly GTI per string in 31-day chunks (`open_meteo.async_fetch_tilted_archive`). It prefers the Previous Runs API's `global_tilted_irradiance_previous_day1`, the forecast made a day ahead, which is close to what the 01:55 plan sees; the Historical Forecast API is the fallback. Hourly solar comes from HA's long-term statistics for the PV day counter (`statistics_during_period`, hourly `change`, through `planning.stats_hourly_kwh`). `planning.om_archive_training_hours` joins the two. The hours are stored in `<data dir>/om_backfill.json`, a file that log pruning does not touch.

The live 01:55 forecast learns from them through `om_split_backfill`. Dates the live log covers are dropped. Hours inside the 120-day window feed the shading and the weather ratios; older hours feed the shading only (`om_learn(hours, shade_hours)`). `planning.om_backtest` replays every archive day walk-forward, each day predicted only from earlier days, against `day_actuals`. It logs an `om_backfill` record (archive, lead time, day counts, MAE, error sums vs the live corrected forecast) and sends it to the debug stream.

**Root cause it addresses.** Phase 136 learned only from nights logged since 2.3.13, so phase 137's go-live decision needed weeks of scorecard data.

**Decisions (28/11/2026).** The backtest is a separate scorecard row (`open_meteo_backtest`, the latest `ok` backfill, not window-limited), not part of the live `open_meteo` row; phase 137 still needs at least 7 live days. It goes back up to a year. Without PV statistics only the daily score runs, with the default ratio and nothing trained.

**Verification.** `tests/test_open_meteo_backfill.py`. Live: press the button (or restart). An `om_backfill` record appears and the scorecard shows `open_meteo_backtest`.


## Solcast low and high estimates, shadow (28/11/2026, phase 139)

**Design.** `opt_overnight._solcast_band_fields` (called from `_async_shadow_forecast_fields`) logs `solcast_p10_kwh` and `solcast_p90_kwh` on the 01:55 plan. `planning.solcast_band` reads the daily sensor's `estimate10`/`estimate90` attributes (kWh) first. Failing that, it sums the detailed forecast's `pv_estimate10`/`pv_estimate90` over today and applies them as ratios to the raw forecast, so the list's units do not matter. Forecast.Solar has no band, so both fields are None there. The low-solar rule keeps `min(raw, corrected)` (do-not-break 8).

**Scoring.** The `solcast_band` scorecard row (`kpis._band_row`, shared with phase 140) compares the calibration from `planning.band_calibration` (share below P10, inside, above P90; `miss` = how far each tail is from 10%) with the phase 70 learned band, on the same days. It is `ready` when Solcast's `miss` is at least 0.05 lower. `daily_health.shadow_features` lists `solcast_band` when tonight's plan carried the band.

**Verification.** `tests/test_solcast_band.py`. Live (Solcast only): the 01:55 plan line carries both fields.

## Open-Meteo ensemble band, shadow (28/11/2026, phase 140)

**Design.** In `_async_open_meteo_shadow`, after the learned forecast, `opt_shadow._async_om_ensemble` fetches the ECMWF IFS ensemble (`open_meteo.async_fetch_ensemble`: hourly GTI for a control run plus 50 members, one request per string, location rounded to 2 dp). `planning.om_ensemble_band` takes each run's daylight total as a ratio to the runs' mean and scales `om_forecast_kwh` by the ratios' P10/P50/P90, so the shading model still applies. It needs at least `OM_ENSEMBLE_MIN_MEMBERS` (10) runs. The plan logs `om_p10_kwh`, `om_p50_kwh`, `om_p90_kwh`, `om_spread` (P90−P10 as % of P50) and `om_members`. A failed fetch gives None fields; the target and the low-solar rule are unchanged.

**Feasibility (28/11/2026).** The ensemble API returns `global_tilted_irradiance` and `_member01`..`_member50` with tilt and azimuth. A live London response gave 51 runs and a band of 2.03 / 2.89 / 4.17 kWh around a 3 kWh forecast.

**Scoring.** The `om_ensemble` scorecard row uses the shared `kpis._band_row` (as phase 139) against the phase 70 learned band. `daily_health.shadow_features` lists `om_ensemble`. Whether a tight spread may shrink the hold margin is a later decision.

**Verification.** `tests/test_open_meteo_ensemble.py`. Live: with the Open-Meteo options set, the 01:55 plan line carries the band fields.

## Open-Meteo backfill outcome reporting (28/11/2026, phase 141)

**Design.** `opt_shadow.async_run_om_backfill` wraps `_async_om_backfill_run`. Every outcome goes through `_async_om_backfill_outcome`, which writes the `om_backfill` record, keeps `{date, status, reason}` in `state.om_backfill_status` (so it shows in the diagnostics download), and posts an `om_backfill` line to `CONF_DATA_REPORT_TARGET`. The statuses are:
- `started`, with `from` and `to` (posted only, not logged);
- `not_configured`: `reason` names the blank options or the missing location, from `planning.om_backfill_missing`;
- `unavailable`: `tried` lists the archives;
- `ok`;
- `error`: `reason` is the exception text, and the exception is then raised again.

The button runs it through `_guarded` too, so a failure sets **Last error**. Only `ok` sets `om_backfilled`, so a failed startup run is retried at the next restart. Training, the backtest and the once-only behaviour are unchanged.

**Root cause it addresses.** After the 2.3.14 deploy nothing reached `#sunsynkdebug`, because only `ok` was posted. Blank options returned silently, `unavailable` went to the file only, and an exception set only Last error.

**Verification.** `tests/test_open_meteo_backfill.py`. Live: press **Backfill solar forecast history**. A `started` line, then one outcome line, appears in `#sunsynkdebug`.

## Open-Meteo forecast live (06/12/2026, phase 137)

**Design.** Option `CONF_OPEN_METEO_LIVE` (off by default). When it is on and tonight's Open-Meteo forecast is `learned` (not `default` or `unavailable`), `planning.select_solar_forecast` picks Open-Meteo; otherwise Forecast.Solar, exactly as before.
- **Overnight target (01:55):** the band and target use `planning_forecast_kwh`. The low-solar value is the lower of the raw Forecast.Solar figure and the forecast used (do-not-break 8). The hourly bridge uses Open-Meteo's hourly forecast with no correction factor. The solar start comes from `om_solar_start` (when solar first covers the house load), falling back to sunrise + offset when solar never covers the load.
- **Logged plan:** `forecast_source` and `planning_forecast_kwh`. `solar_forecast_kwh` stays the corrected Forecast.Solar value, because `compute_forecast_correction` learns from it and the scorecard's `open_meteo` row compares against it. The weighted-correction and quantile shadows keep the Forecast.Solar band (`fs_band`). `om_hourly` is kept in state only.
- **Daytime:** `_hourly_or_synthetic_forecast` returns today's Open-Meteo hours (`_om_hourly_today`, from `last_import_plan`) when live. That covers peak cover, trim defer and spare solar. Spare solar then applies no Forecast.Solar correction factor.
- **Full-charge day move (18:00):** `_async_om_predict(tomorrow)` fetches and predicts tomorrow. The move uses the lower of raw Forecast.Solar and Open-Meteo, or Open-Meteo alone when no tomorrow sensor is set.
- **Fallback:** an Open-Meteo error or a default-basis forecast leaves every decision on Forecast.Solar. The fetch failing never stops the plan.

**Why.** The scorecard's `open_meteo` row reached "ready" on 7 live days at 5.52 kWp (gate set 28/11/2026).

**Verification.** `tests/test_open_meteo_live.py`. Live: with the option on, the 01:55 plan shows `forecast_source: open_meteo`, and the notification reads "Solar forecast: X kWh (Open-Meteo; Forecast.Solar Y kWh)".
