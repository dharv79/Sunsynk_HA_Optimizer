# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Optimizer mixin: SOC listener, Flux 2 check, trim, peak cover, peak export and re-checks."""
from __future__ import annotations

import logging
from datetime import (
    datetime,
)
from typing import Any
from homeassistant.core import Event
from homeassistant.helpers.event import async_call_later, async_track_point_in_time
from homeassistant.util import dt as dt_util
from .const import (
    CONF_EXPORT_LIMIT_W,
    CONF_CHARGE_RATE,
    CONF_CHARGES,
    CONF_EXPORT_DISABLE_THRESHOLD,
    CONF_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
    CONF_COST_AWARE_EXPORT_SHADOW_MODE,
    CONF_PEAK_EXPORT_LIVE,
    CONF_SPARE_SOLAR_NOTIFY_KWH,
    CONF_PEAK_COVER_LIVE,
    CONF_DAYTIME_HOLD_LIVE,
    DEFAULT_DAYTIME_HOLD_LIVE,
    CONF_TRIM_DEFER_LIVE,
    CONF_BASELOAD_ALERT,
    DEFAULT_BASELOAD_ALERT,
    DEFAULT_CHARGE_RATE,
    DEFAULT_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
    DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE,
    DEFAULT_PEAK_EXPORT_LIVE,
    DEFAULT_PEAK_COVER_LIVE,
    DEFAULT_TRIM_DEFER_LIVE,
)
from .flux_helpers import price_source
from .planning import (
    full_trim_delay_s,
    GRID_RESTORED_PLAN_SOURCE,
    round_trip_shadow,
    daytime_hold_floor,
    daytime_hold_slot,
    hold_floor_needs_reassert,
    hold_floor_restore_due,
    hold_readback_ok,
    tou_slots_from_settings,
    grid_online_from_voltage,
    outage_record,
    outage_runtime_hours,
    outage_track,
    flux_bands_from_charges,
    CLIPPED_SOC_PCT,
    estimate_clipped_kwh,
    is_clipping,
    DAYTIME_IMPORT_AWAY_THRESHOLD_W,
    DAYTIME_IMPORT_CHECKS,
    DAYTIME_IMPORT_FROM_HOUR,
    DAYTIME_IMPORT_THRESHOLD_W,
    DAYTIME_IMPORT_UNTIL_HOUR,
    daytime_import_anomaly,
    cheapest_hour_today,
    marginal_cost_pence,
    minutes_to_hhmm,
    solar_is_spare,
    VOLTAGE_DERATE_PERIOD_MIN,
    voltage_derate_suspect,
    record_for_date,
    SPARE_SOLAR_FIRST_HOUR,
    expected_spare_solar,
    PEAK_COVER_FROM_MINUTES,
    PEAK_COVER_HOLD_FROM_MINUTES,
    PEAK_COVER_PEAK_START_MINUTES,
    PEAK_COVER_TOPUP_BUFFER_KWH,
    daytime_load_kw,
    evening_reserve_soc,
    exclude_away_days,
    export_pause_clear_slot,
    export_pause_restore_due,
    flux2_branch,
    flux2_push_still_active,
    flux2_trim_due,
    peak_cover_plan_split,
    peak_cover_last_log_minutes,
    peak_cover_retry_due,
    no_buy_extra_load_kwh,
    no_buy_start_minutes,
    peak_cover_startup_retry_due,
    peak_export_floor_soc,
    peak_export_plan,
    peak_export_recheck,
    peak_export_skip_reason,
    peak_load_estimate_kwh,
    peak_load_estimate_split,
    peak_load_recent_high,
    peak_load_typical,
    peak_need_soc,
    over_limit_import_step,
    intraday_forecast_scale,
    reserve_hours_to_offpeak,
    scaled_solar_kwh,
    solar_until_kwh,
    import_cause_step,
    trim_defer_kwh,
    trim_full_day_active,
    trim_slot_end_minutes,
    EXPORT_PAUSE_FLUX2_SLOT,
    carry_held_flux1,
)
from .opt_common import (
    _api_note,
    _reserve_note,
)

_LOGGER = logging.getLogger(__name__)

FLUX2_SKIPPED_ERROR = "Flux 2 check skipped — unavailable: "

class DaytimeMixin:
    """SOC listener, Flux 2 check, trim, peak cover, peak export and re-checks (methods of SunsynkOptimizer)."""

    async def async_run_flux2_check(self, source: str = "automatic", tally: bool = False) -> None:
        """Run Flux 2 evening export / trim logic.

        ``tally`` (phase 127) adds this check's cost/watt-trigger divergence to the weekly shadow
        stat; only the 30-minute periodic check passes it, so the SOC-change listener (which can
        fire every ~30s in the window) doesn't inflate the figure many times over.
        """
        async with self._flux2_lock:
            notice = await self._async_flux2_decide(source, tally)
        if notice:
            await self.async_notify(*notice)

    async def _async_flux2_decide(self, source: str, tally: bool = False) -> tuple[str, str] | None:
        """Decide and push under the Flux 2 lock; returns the notification to send after it."""
        if self._outage_active():
            return  # Phase 48: a push cannot reach the inverter during an outage.
        if self.operation_mode == "monitor":
            self.coordinator.update_state(
                operation_mode="monitor",
                last_flux2_action={"action": "monitor_only", "notified": False, "source": source},
            )
            return

        held_by = self._slots_held_by()
        if held_by:
            self.coordinator.update_state(
                operation_mode=self.operation_mode,
                last_flux2_action={"action": f"paused_{held_by}", "notified": False, "source": source},
            )
            return

        # Pre-flight: both SOC and grid_pac are decision inputs. If either is
        # missing the trim/export logic would fire on garbage data.
        soc = self._essential_state(self.battery_soc_entity)
        grid_pac = self._essential_state(self.grid_pac_entity)
        if soc is None or grid_pac is None:
            missing = [
                entity
                for entity, value in ((self.battery_soc_entity, soc), (self.grid_pac_entity, grid_pac))
                if value is None
            ]
            msg = f"{FLUX2_SKIPPED_ERROR}{', '.join(missing)}"
            _LOGGER.warning(msg)
            self.coordinator.update_state(
                last_error=msg,
                last_flux2_action={
                    "action": "skipped",
                    "notified": False,
                    "source": source,
                    "reason": "essential_entity_unavailable",
                    "missing": missing,
                },
            )
            return
        self._clear_resolved_error(FLUX2_SKIPPED_ERROR)  # phase 133: inputs are back

        cfg = self.cfg
        now_local = dt_util.now()
        today_iso = now_local.date().isoformat()
        weekday_is_full_day = now_local.strftime("%A") == self.selected_full_charge_day
        plan = self.coordinator.state.nightly_import_plan or {}
        trim_full_day = trim_full_day_active(plan.get("date"), plan.get("is_full_day"), today_iso, weekday_is_full_day)
        base_action = {"soc": soc, "grid_pac": grid_pac, "source": source}

        export_threshold = float(cfg[CONF_EXPORT_DISABLE_THRESHOLD])
        now_minutes = now_local.hour * 60 + now_local.minute
        in_peak_window = 16 <= now_local.hour < 19
        watt_trigger = in_peak_window and grid_pac > export_threshold

        # Cost-aware trigger (v1.0.11 Part 3): the same decision, computed from
        # the user's own configured 16:00-19:00 import price instead of a flat
        # Watt number. cost_trigger stays None outside the window or when the
        # charges config has no matching import row — never a false 0p price.
        cost_threshold = float(
            cfg.get(
                CONF_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
                DEFAULT_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
            )
        )
        cost_pence_per_hour: float | None = None
        cost_trigger: bool | None = None
        if in_peak_window:
            prices, sources = self._tariff_prices(now_local.date())
            peak_price = prices["peak"]
            base_action["price_source"] = sources["peak"]
            if peak_price is not None:
                cost_pence_per_hour = (grid_pac / 1000) * peak_price
                cost_trigger = cost_pence_per_hour > cost_threshold
                if tally and cost_trigger != watt_trigger:
                    self._tally_shadow_export_divergence(cost_pence_per_hour, cost_threshold, cost_trigger)

        shadow_mode = bool(cfg.get(CONF_COST_AWARE_EXPORT_SHADOW_MODE, DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE))
        use_cost = not shadow_mode and cost_trigger is not None
        trigger_disable = cost_trigger if use_cost else watt_trigger

        # Trim if SOC exceeds 85% on a non-full-charge day. Target 82% leaves a 3% gap
        # below the trigger so normal fluctuation doesn't immediately re-trigger a trim.
        # Never below the evening reserve, never at night, never below tonight's charge.
        trim_target, reserve = self._trim_target(soc, now_local)
        trim_due = flux2_trim_due(
            trim_full_day, soc, trim_target, self._peak_export_holds_flux2(now_local), self._cooldown_ok()
        )
        export_disabled = bool(self.coordinator.state.evening_export_disabled)
        started = dt_util.parse_datetime(self.coordinator.state.export_pause_started or "")
        elapsed_min = None if started is None else (now_local - dt_util.as_local(started)).total_seconds() / 60.0
        restore_due = export_pause_restore_due(elapsed_min, in_peak_window)
        push_active = self._peak_export_holds_flux2(now_local) or flux2_push_still_active(
            self.coordinator.state.last_flux2_action, now_minutes
        )
        # Phase 131: which of the four actions (pause / already paused / trim / restore) fires,
        # decided by one tested planning helper instead of the nested if/elif this used to be.
        branch = flux2_branch(
            trigger_disable, export_disabled, trim_due, export_disabled, in_peak_window, restore_due, push_active
        )

        if branch == "already_disabled":
            # Idempotency: SOC changes can fire this check every ~30s for the whole
            # 16:00–19:00 window. If export is already paused, don't re-push the
            # identical payload to the API or re-notify on every tick.
            self.coordinator.update_state(
                last_flux2_action={
                    "action": "disable_evening_export",
                    **base_action,
                    "notified": False,
                    "reason": "already_disabled",
                    "api_ok": True,
                },
                evening_export_disabled=True,
                operation_mode=self.operation_mode,
                touch=False,
            )
            return None

        if branch == "disable":
            if use_cost:
                reason = f"cost_{round(cost_pence_per_hour, 1)}p/h_exceeds_{round(cost_threshold, 1)}p/h"
                trigger_desc = f"Cost is {round(cost_pence_per_hour, 1)}p/h during the 16:00–19:00 export window"
            else:
                reason = f"grid_pac_{round(grid_pac)}W_exceeds_{round(export_threshold)}W"
                trigger_desc = f"Grid draw is {round(grid_pac)} W during the 16:00–19:00 export window"
            api_ok = await self._async_push_flux2_action(
                "disable_evening_export",
                dict(EXPORT_PAUSE_FLUX2_SLOT),
                base_action,
                reason,
                evening_export_disabled=True,
            )
            title = "🔋 Sunsynk: evening export paused" if api_ok else "⚠️ Sunsynk: export pause NOT applied"
            return (
                title,
                f"{trigger_desc}. "
                f"Export paused by holding target SOC at 100%; it re-enables automatically.{_api_note(api_ok)}",
            )

        if branch == "trim":
            self._mark_trim()
            trim_target = await self._async_trim_defer(soc, trim_target, now_local, cfg, base_action)
            if trim_target is None:
                return None
            api_ok = await self._async_push_flux2_action(
                "trim_to_82",
                {
                    "startTime": now_local.strftime("%H:%M"),
                    "endTime": minutes_to_hhmm(trim_slot_end_minutes(now_minutes, 45)),
                    "targetSoc": trim_target,
                },
                {**base_action, "evening_reserve_soc": reserve,
                 "evening_reserve_soc_learned": self._evening_reserve_pair()[1]},
                f"soc_{round(soc)}%_exceeds_85",
            )
            title = "🔋 Sunsynk: battery trim" if api_ok else "⚠️ Sunsynk: battery trim NOT applied"
            return (
                title,
                f"SOC {round(soc, 1)}% is above 85%. Trimming to {trim_target}%"
                f"{_reserve_note(trim_target, reserve)}.{_api_note(api_ok)}",
            )

        if branch == "restore_deferred":
            # Held < 30 min: the inverter is still holding 100%, so state must keep saying so
            # — restoring is deferred, not abandoned, to avoid flip-flopping a kettle spike.
            self.coordinator.update_state(
                last_flux2_action={
                    "action": "none", **base_action, "notified": False, "reason": "no_trigger_pause_holding",
                },
                evening_export_disabled=True,
                operation_mode=self.operation_mode,
                touch=False,
            )
            return None

        if branch == "restore":
            export_rec = record_for_date(self.coordinator.state.peak_export, today_iso)
            restore_target = export_rec.get("target_soc") if self._peak_export_holds_flux2(now_local) else None
            api_ok = await self._async_push_flux2_action(
                "restore_after_pause",
                export_pause_clear_slot(restore_target, now_minutes),
                base_action,
                "export_pause_held_30min_cleared",
            )
            if api_ok:
                self.coordinator.update_state(touch=False, export_pause_started=None)
            title = "🔋 Sunsynk: export pause ended" if api_ok else "⚠️ Sunsynk: export pause restore NOT applied"
            back_to = f"selling at {restore_target}% until 19:00" if restore_target is not None else "the normal Flux 2 slot"
            return (title, f"The export pause's 30-minute hold is up; back to {back_to}.{_api_note(api_ok)}")

        # branch in ("none", "none_active"): nothing to push.
        fields: dict[str, Any] = {
            "evening_export_disabled": False,
            "operation_mode": self.operation_mode,
            # Runs on every SOC change above 85%: only a real change (the pause clearing) is
            # stamped and saved; the live soc/grid_pac in the action still reach the entities.
            "touch": export_disabled,
            "persist": export_disabled,
        }
        if branch == "none":
            # A live peak export or trim slot still owns Flux 2 — don't blot out its
            # last_flux2_action with "No action" until that slot itself ends (phase 127).
            fields["last_flux2_action"] = {
                "action": "none", **base_action, "notified": False, "reason": "no_trigger",
            }
        self.coordinator.update_state(**fields)
        return None

    async def _async_trim_defer(self, soc, trim_target, now_local, cfg, base_action) -> int | None:
        """Phase 65: size the trim to the solar that would overflow; the rest waits for the peak.

        Always logs a trim_shadow record before 16:00. Live only with trim_defer_live and peak_export_live
        (the deferred kWh is sold by the peak export). Returns the target to push, or None to skip the push.
        """
        minutes = now_local.hour * 60 + now_local.minute
        if minutes >= PEAK_COVER_PEAK_START_MINUTES:
            return trim_target
        hour_now = minutes / 60.0
        hourly = self._hourly_or_synthetic_forecast(cfg, now_local)
        raw = solar_until_kwh(hourly, hour_now)
        scale = intraday_forecast_scale(
            self._essential_state(self.day_pv_energy_entity), solar_until_kwh(hourly, 0.0, hour_now), hour_now
        )
        # Overflow risk: use the higher of raw and scaled solar so a surprise sunny day still trims.
        pv = raw if raw is None or scale is None else max(raw, scaled_solar_kwh(raw, scale))
        clipped = (self._clipped.get("date") == now_local.date().isoformat()) and bool(self._clipped.get("periods"))
        plan = trim_defer_kwh(
            soc, trim_target, self._capacity_kwh(cfg), pv, self._plan_load_kw(cfg),
            (PEAK_COVER_PEAK_START_MINUTES - minutes) / 60.0, clipped,
        )
        prices, _src = self._tariff_prices(now_local.date())
        live = (
            bool(cfg.get(CONF_TRIM_DEFER_LIVE, DEFAULT_TRIM_DEFER_LIVE))
            and bool(cfg.get(CONF_PEAK_EXPORT_LIVE, DEFAULT_PEAK_EXPORT_LIVE))
            and self.operation_mode != "monitor"
        )
        await self.data_logger.async_log_trim_shadow(
            date=now_local.date().isoformat(), time=now_local.strftime("%H:%M"), soc=soc, trim_target=trim_target,
            remaining_pv_kwh=pv, intraday_scale=scale, clipped_today=clipped,
            export_peak_pence=prices["export_peak"], live=live, **plan,
        )
        if not live or plan["defer_kwh"] <= 0:
            return trim_target
        if plan["needed_soc"] >= soc:
            self.coordinator.update_state(
                last_flux2_action={"action": "trim_deferred", **base_action, "notified": False,
                                   "reason": f"defer_{plan['defer_kwh']}kWh_to_peak", "api_ok": True},
                touch=False,
            )
            return None
        return plan["needed_soc"]

    async def _async_push_flux2_action(
        self,
        action: str,
        flux_2: dict[str, Any],
        base_action: dict[str, Any],
        reason: str,
        evening_export_disabled: bool = False,
    ) -> bool:
        """Push a Flux 2 override and record it as last_flux2_action. Returns api_ok."""
        now = dt_util.now()
        hold_slot = self._cover_hold_slot(now)
        payload = carry_held_flux1({"flux_2": flux_2}, hold_slot, now.hour * 60 + now.minute)
        api_ok = await self.async_push_flux_override(payload)
        if hold_slot is not None and payload.get("flux_1") == hold_slot:
            # Phase 127: this push carried the peak-cover hold's own Flux 1 slot (instead of
            # carry_plan_flux1's overnight slot) — 16:00 must put the real plan back, not just
            # the cap, or the cloud's Flux 1 stays at the daytime hold slot until 01:55.
            cover = self._peak_cover
            if cover and cover.get("date") == now.date().isoformat():
                cover["carried"] = True
        # Phase 127: stamp when a fresh pause actually took hold on the inverter — export_pause_started
        # drives the 30-minute restore hysteresis, export_paused_date survives the flag being cleared
        # later today so the 22:00 capture still knows a pause happened (both set once per pause).
        pause_fields: dict[str, Any] = {}
        if evening_export_disabled and api_ok and not self.coordinator.state.evening_export_disabled:
            pause_fields = {"export_pause_started": now.isoformat(), "export_paused_date": now.date().isoformat()}
        self.coordinator.update_state(
            last_flux2_action={
                "action": action,
                **base_action,
                "payload": payload,
                "notified": True,
                "reason": reason,
                "api_ok": api_ok,
            },
            # Rule 5: the pause flag follows the push, so a failed pause is retried on the next check.
            evening_export_disabled=(
                evening_export_disabled if api_ok else bool(self.coordinator.state.evening_export_disabled)
            ),
            operation_mode=self.operation_mode,
            **pause_fields,
        )
        return api_ok

    def _tally_shadow_export_divergence(
        self,
        cost_pence_per_hour: float,
        cost_threshold: float,
        cost_trigger: bool,
    ) -> None:
        """Record one 30-minute check where the cost trigger disagreed with the Watt trigger.

        estimated_gbp_delta is a rough indicator, not a precise financial
        claim: it only accumulates when the cost trigger would pause export
        but the Watt trigger didn't, valuing the half-hour of exposure above
        the cost threshold at the configured peak import price. The reverse
        case (Watt paused, cost trigger says it's fine) carries no cost risk —
        export was already disabled, so nothing is added for it, only the
        check count.
        """
        self._shadow_export_stats["divergent_checks"] += 1
        if cost_trigger:
            excess_pence_per_hour = cost_pence_per_hour - cost_threshold
            self._shadow_export_stats["estimated_gbp_delta"] += round(excess_pence_per_hour * 0.5 / 100, 4)

    async def _async_peak_cover_after_startup(self, _now=None) -> None:
        """Peak cover straight after a restart, retried a minute later while SOC is unreadable or an
        outage is still flagged (phase 75 follow-up: 04/11 lost its 66% hold this way)."""
        await self._guarded(self.async_run_peak_cover, "Peak cover")
        now = dt_util.now()
        if peak_cover_startup_retry_due(
            now.hour * 60 + now.minute, self._essential_state(self.battery_soc_entity),
            self._outage_active(), self._peak_cover_startup_attempts, self._no_buy_start(now),
        ):
            self._peak_cover_startup_attempts += 1
            _LOGGER.info("Peak cover after restart deferred — SOC unavailable or outage flagged")
            self.unsubs.append(async_call_later(self.hass, 60, self._async_peak_cover_after_startup))

    async def _async_periodic_flux2_check(self, _now) -> None:
        """30-minute interval callback."""
        await self._guarded(lambda: self.async_run_flux2_check(tally=True), "Periodic Flux 2 check")
        await self._guarded(self.async_restore_charge_current, "Grid charge current restore")
        await self._guarded(self.async_run_peak_cover, "Peak cover")
        await self._guarded(self._async_track_clipped_solar, "Clipped solar tracking")
        await self._guarded(self._async_track_voltage_derate, "Voltage derate tracking")
        self._sample_hourly()
        await self._guarded(self._async_track_pv_strings, "PV string tracking")
        await self._guarded(self._async_track_over_limit_import, "Over-limit import tracking")
        await self._guarded(self._async_daytime_import_check, "Daytime import check")
        await self._guarded(self._async_refresh_marginal_cost, "Cost of 1 kWh now")
        await self._guarded(self._async_track_outside_temp, "Outside temperature")
        self._save_day_buffers()
        await self._guarded(self.async_run_mpc_shadow, "MPC shadow plan")
        await self._guarded(self.async_run_flex_event_shadow, "Flex event shadow")

    async def _async_track_clipped_solar(self) -> None:
        """Tally solar lost while the battery is full and export is at the limit (phase 29); no writes."""
        limit = float(self.cfg.get(CONF_EXPORT_LIMIT_W) or 0)
        if limit <= 0:
            return
        now = dt_util.now()
        today = now.date().isoformat()
        if self._clipped.get("date") != today:
            self._clipped = {"date": today, "kwh": None, "periods": 0, "first_full_hour": None}
        soc = self._essential_state(self.battery_soc_entity)
        if soc is not None and soc >= CLIPPED_SOC_PCT and self._clipped["first_full_hour"] is None:
            self._clipped["first_full_hour"] = now.hour + now.minute / 60.0
        if not is_clipping(soc, self._essential_state(self.grid_pac_entity), limit):
            return
        hourly = self._get_hourly_forecast_kwh()
        pv_parts = [self._essential_state(e) for e in (self.pv_mppt0_entity, self.pv_mppt1_entity)]
        pv_w = sum(p for p in pv_parts if p is not None) if any(p is not None for p in pv_parts) else None
        lost = estimate_clipped_kwh(hourly.get(now.hour) if hourly else None, pv_w)
        self._clipped["periods"] += 1
        if lost is not None:
            self._clipped["kwh"] = (self._clipped["kwh"] or 0.0) + lost

    async def _async_track_voltage_derate(self) -> None:
        """30-min: tally minutes where high grid voltage looks to be curtailing solar (phase 83); no writes.

        Logged as ``export_derated_min`` on day_actuals so the feasibility scan can count affected
        days. Missing voltage/PV/load reads are never counted. Saved with the day buffers (phase 152)."""
        today = dt_util.now().date().isoformat()
        if self._derated.get("date") != today:
            self._derated = {"date": today, "minutes": 0, "seen": False}
        pv_parts = [self._essential_state(e) for e in (self.pv_mppt0_entity, self.pv_mppt1_entity)]
        pv_w = sum(p for p in pv_parts if p is not None) if any(p is not None for p in pv_parts) else None
        voltage = self._essential_state(self.grid_voltage_entity)
        self._derated["seen"] = self._derated["seen"] or voltage is not None
        if voltage_derate_suspect(
            voltage, self._essential_state(self.grid_pac_entity), pv_w,
            self._essential_state(self.load_power_entity), self._essential_state(self.battery_soc_entity),
        ):
            self._derated["minutes"] += VOLTAGE_DERATE_PERIOD_MIN

    async def _async_track_over_limit_import(self) -> None:
        """Tally import the battery could not cover (load above the inverter's output); no writes.

        Sampled on every SOC change, the 30-min tick and each meter snapshot.
        Saved with the other day buffers (phase 152), so a restart loses at most
        30 minutes, and that import only counts as avoidable. Skipped while an event
        holds the slots (its import is credited separately).
        """
        now = dt_util.now()
        today = now.date().isoformat()
        if self._over_limit.get("date") != today:
            self._over_limit = {"date": today, "prev": None, "kwh": {}}
        sample = {
            "minute": now.hour * 60 + now.minute + now.second / 60.0,
            "soc": self._essential_state(self.battery_soc_entity),
            "grid_import_kwh": self._essential_state(self.day_grid_import_entity),
        }
        if not self._slots_held():
            segment, kwh = over_limit_import_step(self._over_limit["prev"], sample)
            if segment:
                self._over_limit["kwh"][segment] = self._over_limit["kwh"].get(segment, 0.0) + kwh
        self._over_limit["prev"] = sample
        self._track_import_cause(now, today, sample)

    def _track_import_cause(self, now, today: str, sample: dict[str, Any]) -> None:
        """Phase 42: assign import since the last sample to a cause (no writes); saved like _over_limit."""
        if self._import_causes.get("date") != today:
            self._import_causes = {"date": today, "prev": None, "kwh": {}}
        cover = self._peak_cover or {}
        sample = {
            **sample,
            "slots_held": bool(self._slots_held()),
            "slot_hold": bool(cover.get("pushed") and cover.get("date") == today),
        }
        cause, kwh = import_cause_step(self._import_causes["prev"], sample)
        if cause:
            self._import_causes["kwh"][cause] = self._import_causes["kwh"].get(cause, 0.0) + kwh
        self._import_causes["prev"] = sample
        totals = {k: round(v, 2) for k, v in self._import_causes["kwh"].items()}
        shown = {"date": today, **totals, "total_kwh": round(sum(totals.values()), 2)}
        if shown != self.coordinator.state.import_causes:
            self.coordinator.update_state(touch=False, persist=False, import_causes=shown)

    async def _async_daytime_import_check(self) -> None:
        """05:00-16:00: alert once a day on sustained grid import while the battery should cover the house (phase 40).

        Read-only, so it runs in monitor mode too. Skipped while an event or
        peak cover holds the slots (import is intended then).
        """
        if not self.cfg.get(CONF_BASELOAD_ALERT, DEFAULT_BASELOAD_ALERT):
            return
        now = dt_util.now()
        today = now.date().isoformat()
        if self._daytime_import.get("date") != today:
            self._daytime_import = {"date": today, "samples": [], "alerted": False}
        state = self._daytime_import
        if not DAYTIME_IMPORT_FROM_HOUR <= now.hour < DAYTIME_IMPORT_UNTIL_HOUR or state["alerted"]:
            return
        if self._slots_held() or (self._peak_cover or {}).get("pushed"):
            state["samples"] = []
            return
        state["samples"] = (state["samples"] + [self._essential_state(self.grid_pac_entity)])[-DAYTIME_IMPORT_CHECKS:]
        away = bool(self.coordinator.state.away_mode)
        threshold = DAYTIME_IMPORT_AWAY_THRESHOLD_W if away else DAYTIME_IMPORT_THRESHOLD_W
        anomaly = daytime_import_anomaly(
            state["samples"], self._essential_state(self.battery_soc_entity), threshold
        )
        if anomaly is None:
            return
        state["alerted"] = True
        await self.async_notify(
            "🔋 Sunsynk: daytime grid import",
            f"Importing {anomaly['grid_w']} W from the grid for the last {anomaly['checks']} checks "
            f"with the battery at {anomaly['soc']}% — inverter limit, wrong priority or a heater left on?",
        )

    async def _async_peak_export(self, _now) -> None:
        await self._guarded(self.async_run_peak_export, "Peak surplus export")

    async def async_run_peak_export(self) -> None:
        """16:00: sell the SOC above the evening reserve + margin at the peak rate (phase 17).

        Shadow by default: the decision, kWh and £ are logged and nothing is
        pushed. Live (CONF_PEAK_EXPORT_LIVE) pushes Flux 2 16:00-19:00 to the
        target via _async_post_with_status. Skipped while a free event
        holds the slots; never pushes in monitor mode; the export-disable (watt
        trigger) wins — if it already fired, or fires later, it holds 100%.
        """
        now = dt_util.now()
        slots_held = self._slots_held()
        outage = self._outage_active()
        if not slots_held and not outage:
            async with self._flux2_lock:  # phase 127: the same lock as every other Flux 2 decide-and-push
                await self._async_peak_cover_end()
        soc = self._essential_state(self.battery_soc_entity)
        skip = peak_export_skip_reason(slots_held, soc, outage)
        if skip:
            # Logged so the 22:00 debug bundle always says why there was no export.
            record = {"type": "peak_export", "date": now.date().isoformat(), "soc": soc, "decision": skip}
            self.coordinator.update_state(touch=False, peak_export=record)
            await self.data_logger.async_log_peak_export(**{k: v for k, v in record.items() if k != "type"})
            return
        cfg = self.cfg
        reserve = self._evening_reserve_soc()
        capacity = self._capacity_kwh(cfg)
        # Keep the 16:00-19:00 house load too, sized like peak cover, so the peak isn't bought back.
        away_dates = {d["date"] for d in await self.data_logger.async_load_paired_days(30) if d.get("away")}
        peak_load_kwh, peak_load_source = peak_load_estimate_kwh(
            [kwh for _, kwh in exclude_away_days(await self.data_logger.async_recent_peak_load_days(), away_dates)],
            3.0 * self._plan_load_kw(cfg),
        )
        need = peak_need_soc(peak_load_kwh, capacity)
        prices, sources = self._tariff_prices(now.date())
        # Phase 127 user decision: never sell below the user's Peak minimum SOC or today's
        # peak-cover requirement — the export target is floored at the higher of the two.
        cover_rec = (self._peak_cover or {}).get("record") if (self._peak_cover or {}).get("date") == now.date().isoformat() else {}
        floor_soc, floor_label = peak_export_floor_soc(
            self.coordinator.state.peak_min_soc, (cover_rec or {}).get("required_soc")
        )
        plan = peak_export_plan(
            soc,
            reserve,
            capacity,
            prices["export_peak"],
            prices["offpeak"],
            wear_pence=self._wear_pence(),
            peak_need_soc=need,
            min_target_soc=floor_soc,
            min_target_label=floor_label,
        )
        live = bool(cfg.get(CONF_PEAK_EXPORT_LIVE, DEFAULT_PEAK_EXPORT_LIVE)) and self.operation_mode != "monitor"
        api_ok = None
        async with self._flux2_lock:  # re-read the pause flag once any in-flight pause has finished
            if plan["decision"] == "export" and self.coordinator.state.evening_export_disabled:
                plan["decision"] = "export_disabled"
            if live and plan["decision"] == "export":
                api_ok = await self._async_push_flux2_action(
                    "peak_export",
                    {"startTime": "16:00", "endTime": "19:00", "targetSoc": plan["target_soc"]},
                    {"soc": soc, "source": "automatic", "evening_reserve_soc": reserve},
                    f"surplus_{plan['export_kwh']}kWh_above_{plan['target_soc']}%",
                )
        if api_ok is not None:
            title = "🔋 Sunsynk: selling surplus at peak rate" if api_ok else "⚠️ Sunsynk: peak export NOT applied"
            await self.async_notify(
                title,
                f"SOC {round(soc, 1)}%: exporting about {plan['export_kwh']} kWh down to "
                f"{plan['target_soc']}% (evening reserve {reserve}% + peak use) until 19:00.{_api_note(api_ok)}",
            )
        record = {
            "type": "peak_export",
            "date": now.date().isoformat(),
            "soc": soc,
            "evening_reserve_soc": reserve,
            "peak_load_kwh": peak_load_kwh,
            "peak_load_source": peak_load_source,
            "peak_need_soc": round(need, 1),
            **plan,
            "price_source": price_source(sources, "export_peak", "offpeak"),
            "round_trip_shadow": round_trip_shadow(  # phase 103: gain under the measured round trip, never acted on
                plan["export_kwh"], prices["offpeak"], prices["export_peak"],
                self.coordinator.state.round_trip_measured.get("ac_eff"), self._wear_pence(),
            ),
            "live": live,
            "api_ok": api_ok,
        }
        self.coordinator.update_state(touch=False, peak_export=record)
        await self.data_logger.async_log_peak_export(**{k: v for k, v in record.items() if k != "type"})
        await self._async_log_multi_day_shadow("peak_export", peak_target_soc=plan["target_soc"], reserve=reserve)

    async def _async_peak_export_recheck(self, _now) -> None:
        await self._guarded(self.async_run_peak_export_recheck, "Peak export re-check")

    async def async_run_peak_export_recheck(self) -> None:
        """17:00 and 18:00: re-size today's peak export from the load seen since 16:00 (phase 66).

        Builds on the 16:00 decision (the stored peak_export record). Always logs
        a peak_export_recheck record; pushes Flux 2 now->19:00 only when live
        (CONF_PEAK_EXPORT_LIVE), not in monitor mode, no free event holds the
        slots and the export-disable has not fired.
        """
        now = dt_util.now()
        today = now.date().isoformat()
        prior = record_for_date(self.coordinator.state.peak_export, today)
        if (
            self._slots_held() or self._outage_active()  # phase 127
            or self.coordinator.state.evening_export_disabled or prior.get("target_soc") is None
        ):
            return
        soc = self._essential_state(self.battery_soc_entity)
        snapshots = await self.data_logger.async_load_meter_snapshots(today)
        load_16 = (snapshots.get("16:00") or {}).get("load_kwh")
        load_now = self._essential_state(self.day_load_entity)
        observed = round(load_now - load_16, 3) if load_now is not None and load_16 is not None else None
        elapsed = now.hour * 60 + now.minute - 16 * 60
        cfg = self.cfg
        reserve = self._evening_reserve_soc()
        prices, sources = self._tariff_prices(now.date())
        cover_rec = (self._peak_cover or {}).get("record") if (self._peak_cover or {}).get("date") == today else {}
        floor_soc, floor_label = peak_export_floor_soc(
            self.coordinator.state.peak_min_soc, (cover_rec or {}).get("required_soc")
        )
        result = peak_export_recheck(
            soc, reserve, self._capacity_kwh(cfg), elapsed, 19 * 60 - (16 * 60 + elapsed), observed,
            prior.get("target_soc"), prior.get("api_ok") is True,
            prices["export_peak"], prices["offpeak"], wear_pence=self._wear_pence(),
            min_target_soc=floor_soc, min_target_label=floor_label,
        )
        live = bool(cfg.get(CONF_PEAK_EXPORT_LIVE, DEFAULT_PEAK_EXPORT_LIVE)) and self.operation_mode != "monitor"
        api_ok = None
        async with self._flux2_lock:  # a pause that fired meanwhile wins
            if live and result["action"] and not self.coordinator.state.evening_export_disabled:
                api_ok = await self._async_push_flux2_action(
                    "peak_export",
                    {"startTime": now.strftime("%H:%M"), "endTime": "19:00", "targetSoc": result["target_soc"]},
                    {"soc": soc, "source": "automatic", "evening_reserve_soc": reserve},
                    f"recheck_{result['action']}_to_{result['target_soc']}%",
                )
        if api_ok is not None:
            title = "🔋 Sunsynk: peak export adjusted" if api_ok else "⚠️ Sunsynk: peak export adjustment NOT applied"
            await self.async_notify(
                title,
                f"Load since 16:00 is {observed} kWh, so the peak export target moves from "
                f"{prior.get('target_soc')}% to {result['target_soc']}% until 19:00.{_api_note(api_ok)}",
            )
            if api_ok:
                # Keep the 16:00 record in step so the window stays owned until 19:00 and reports match.
                self.coordinator.update_state(
                    touch=False,
                    peak_export={**prior, "api_ok": True, "target_soc": result["target_soc"], "rechecked_at": now.strftime("%H:%M")},
                )
        record = {
            "date": today,
            "checked_at": now.strftime("%H:%M"),
            "soc": soc,
            "evening_reserve_soc": reserve,
            **result,
            "price_source": price_source(sources, "export_peak", "offpeak"),
            "live": live,
            "api_ok": api_ok,
        }
        await self.data_logger.async_log_peak_export_recheck(**record)

    def _outage_active(self) -> bool:
        """True while a grid outage is open (phase 48): plan, trim, export and retry pushes are held."""
        return bool((self.coordinator.state.grid_outage or {}).get("active"))

    def _refresh_battery_runtime(self) -> None:
        """Battery runtime left at the live load (phase 48); unknown when SOC or load is unavailable."""
        soc = self._essential_state(self.battery_soc_entity)
        load_w = self._essential_state(self.load_power_entity)
        hours = outage_runtime_hours(
            soc, self._floors()[0], self._capacity_kwh(), None if load_w is None else load_w / 1000
        )
        self.coordinator.update_state(
            touch=False, persist=False,
            battery_runtime={"hours": hours, "soc": soc, "load_kw": None if load_w is None else round(load_w / 1000, 2)},
        )

    async def _async_grid_status_changed(self, event: Event) -> None:
        """Voltage event → outage open/close."""
        new_state = event.data.get("new_state")
        await self._guarded(
            lambda: self._async_apply_grid_online(grid_online_from_voltage(None if new_state is None else new_state.state)),
            "Grid status change",
        )

    async def _async_grid_reconcile(self) -> None:
        """At startup, close a persisted outage that the live voltage says is over (or never was)."""
        await self._guarded(
            lambda: self._async_apply_grid_online(grid_online_from_voltage(getattr(self._available_state(self.grid_voltage_entity), "state", None))),
            "Grid reconcile",
        )

    async def _async_apply_grid_online(self, online: bool | None) -> None:
        if online is None:
            return
        state = self.coordinator.state
        now_iso = dt_util.now().isoformat()
        soc = self._essential_state(self.battery_soc_entity)
        if online is False and not self._outage_active():
            self.coordinator.update_state(
                grid_outage={"active": True, "start": now_iso, "soc_start": soc, "soc_low": soc}
            )
            self._refresh_battery_runtime()
            runtime = (state.battery_runtime or {}).get("hours")
            await self.async_notify(
                "🔋 Sunsynk: grid outage",
                f"Grid power lost. Battery {'' if soc is None else f'{soc:.0f}% '}"
                + (f"should last about {runtime:g} h at the current load." if runtime is not None else "runtime unknown.")
                + " Plan and export pushes are paused until it returns.",
            )
        elif online is True and self._outage_active():
            outage = outage_track(dict(state.grid_outage), soc)
            record = outage_record(outage, now_iso, soc, self._capacity_kwh())
            await self.data_logger.async_log_outage(**record)
            skipped = bool(state.grid_outage.get("plan_skipped"))
            self.coordinator.update_state(grid_outage={"active": False, "last": record})
            self._refresh_battery_runtime()
            minutes = record.get("minutes")
            await self.async_notify(
                "🔋 Sunsynk: grid restored",
                "Grid power is back" + (f" after {minutes} min" if minutes is not None else "")
                + (f"; the battery went down to {record['soc_low']:.0f}%." if record.get("soc_low") is not None else ".")
                + " Normal planning resumes.",
            )
            if skipped:
                await self._guarded(lambda: self.async_run_import_plan(source=GRID_RESTORED_PLAN_SOURCE), "Post-outage plan")

    def _peak_export_holds_flux2(self, now_local) -> bool:
        """True while today's live peak export window owns Flux 2 (16:00-19:00)."""
        rec = record_for_date(self.coordinator.state.peak_export, now_local.date().isoformat())
        return (
            rec.get("api_ok") is True
            and 16 <= now_local.hour < 19
        )

    def _no_buy_start(self, now_local: datetime) -> int:
        """Phase 135: today's no-buy start in minutes (16:00 unless the user set an earlier one for today)."""
        raw = self.coordinator.state.no_buy_from
        parsed = dt_util.parse_datetime(raw) if raw else None
        return no_buy_start_minutes(dt_util.as_local(parsed) if parsed else None, now_local.date())

    async def async_set_no_buy_from(self, value: datetime | None) -> None:
        """Phase 135 (the dashboard 'No-buy from' picker): store it and end pre-peak buying at that time."""
        self.coordinator.update_state(no_buy_from=value.isoformat() if value else None)
        self._arm_no_buy_timer()

    def _arm_no_buy_timer(self) -> None:
        """End any peak-cover top-up or hold at an earlier no-buy start (now, if it has already passed)."""
        if self._no_buy_unsub:
            self._no_buy_unsub()
            self._no_buy_unsub = None
        now = dt_util.now()
        start = self._no_buy_start(now)
        if start >= PEAK_COVER_PEAK_START_MINUTES:
            return
        at = now.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
        if at > now:
            self._no_buy_unsub = async_track_point_in_time(self.hass, self._async_no_buy_start_reached, at)
        elif now.hour * 60 + now.minute < PEAK_COVER_PEAK_START_MINUTES:
            self.hass.async_create_task(self._async_no_buy_start_reached(now))

    async def _async_no_buy_start_reached(self, _now) -> None:
        self._no_buy_unsub = None
        await self._guarded(self._async_end_cover_for_no_buy, "No-buy start")

    async def _async_end_cover_for_no_buy(self) -> None:
        if self._slots_held() or self._outage_active():  # as at 16:00
            return
        async with self._flux2_lock:
            await self._async_peak_cover_end()

    async def _async_no_buy_expire(self, _now) -> None:
        await self._guarded(self.async_expire_no_buy_from, "No-buy expiry")

    async def async_expire_no_buy_from(self) -> None:
        """19:01: today's no-buy start has done its job; clear it (phase 135)."""
        raw = self.coordinator.state.no_buy_from
        parsed = dt_util.parse_datetime(raw) if raw else None
        if parsed is not None and dt_util.as_local(parsed).date() <= dt_util.now().date():
            self.coordinator.update_state(no_buy_from=None)

    def _cover_hold_slot(self, now_local: datetime) -> dict[str, Any] | None:
        """Today's live peak-cover Flux 1 hold while it is in force (pushed, before 16:00), else None."""
        state = self._peak_cover or {}
        if not state.get("pushed") or state.get("date") != now_local.date().isoformat():
            return None
        if now_local.hour * 60 + now_local.minute >= self._no_buy_start(now_local):
            return None
        return state.get("slot")

    async def _async_battery_soc_changed(self, event: Event) -> None:
        await self._guarded(lambda: self._async_do_battery_soc_changed(event), "SOC change")

    async def _async_do_battery_soc_changed(self, event: Event) -> None:
        """Handle SOC threshold-based reactions."""
        new_state = event.data.get("new_state")
        if new_state is None:
            return
        self._read_soc()
        self._refresh_battery_runtime()
        if self._outage_active():
            try:
                self.coordinator.update_state(
                    touch=False, grid_outage=outage_track(dict(self.coordinator.state.grid_outage), float(new_state.state))
                )
            except (ValueError, TypeError):
                pass
            return
        await self._guarded(self._async_refresh_marginal_cost, "Cost of 1 kWh now")
        await self._guarded(self._async_track_over_limit_import, "Over-limit import tracking")
        if self._slots_held():
            return

        try:
            soc = float(new_state.state)
        except (ValueError, TypeError):
            return

        now_local = dt_util.now()
        is_full_day = now_local.strftime("%A") == self.selected_full_charge_day
        if soc >= 99.5 and is_full_day:
            if self.pending_full_trim_cancel or self.operation_mode == "monitor":  # rule 16
                return

            async def _delayed_full_trim(_later) -> None:
                await self._guarded(_do_full_trim, "Full-charge trim")

            async def _do_full_trim() -> None:
                self.pending_full_trim_cancel = None
                if self.operation_mode == "monitor" or self._outage_active():
                    return
                current_soc = self._state_float(self.battery_soc_entity, 0)
                if current_soc < 99.5:
                    return
                async with self._flux2_lock:
                    now_local = dt_util.now()
                    trim_target, reserve = self._trim_target(current_soc, now_local)
                    # Don't replace a live peak export (it already sells lower), an export
                    # pause or an event's slots.
                    if (
                        trim_target is None
                        or self._peak_export_holds_flux2(now_local)
                        or self.coordinator.state.evening_export_disabled
                        or self._slots_held()
                    ):
                        return
                    api_ok = await self._async_push_flux2_action(
                        "full_day_trim_to_82",
                        {
                            "startTime": now_local.strftime("%H:%M"),
                            "endTime": minutes_to_hhmm(
                                trim_slot_end_minutes(now_local.hour * 60 + now_local.minute, 60)
                            ),
                            "targetSoc": trim_target,
                        },
                        {
                            "soc": current_soc,
                            "grid_pac": self._state_float(self.grid_pac_entity, 0),
                            "source": "automatic",
                            "evening_reserve_soc": reserve,
                        },
                        "held_100%_for_1h",
                    )
                title = "🔋 Sunsynk: full-charge hold complete" if api_ok else "⚠️ Sunsynk: full-charge trim NOT applied"
                await self.async_notify(
                    title,
                    f"Held at 100% for at least an hour. Trimming to {trim_target}%"
                    f"{_reserve_note(trim_target, reserve)}.{_api_note(api_ok)}",
                )

            # Hold at 100% for at least an hour to condition the cells, then trim to 82% — never
            # before the 16:00 peak (the trim guard refuses earlier sells), so a battery full in
            # the morning stays at 100% until then.
            self.pending_full_trim_cancel = async_call_later(
                self.hass,
                full_trim_delay_s(now_local.hour * 60 + now_local.minute),
                _delayed_full_trim,
            )
            self.coordinator.update_state(
                last_flux2_action={
                    "action": "schedule_full_trim",
                    "soc": soc,
                    "notified": False,
                    "source": "automatic",
                    "reason": "soc_reached_99.5%_on_full_day",
                },
                operation_mode=self.operation_mode,
            )

        elif soc > 85 and not is_full_day:
            await self.async_run_flux2_check()

    async def _async_refresh_marginal_cost(self) -> None:
        """Recompute sensor.cost_of_1_kwh_now (phase 38); read-only, writes state only when it changes."""
        cfg = self.cfg
        now = dt_util.now()
        minutes = now.hour * 60 + now.minute
        prices, _sources = self._tariff_prices(now.date())
        export_bands = flux_bands_from_charges(cfg.get(CONF_CHARGES, []), "export")
        soc = self._essential_state(self.battery_soc_entity)
        # Battery must still cover the house from now (or 16:00) to 02:00.
        hours = reserve_hours_to_offpeak(minutes)
        reserve = evening_reserve_soc(self._plan_load_kw(cfg), self._capacity_kwh(cfg), hours=hours)
        pv_parts = [self._essential_state(e) for e in (self.pv_mppt0_entity, self.pv_mppt1_entity)]
        pv_w = sum(p for p in pv_parts if p is not None) if any(p is not None for p in pv_parts) else None
        spare = solar_is_spare(self._essential_state(self.grid_pac_entity), pv_w)
        result = marginal_cost_pence(minutes, soc, reserve, spare, prices, export_bands, self._wear_pence())
        spare_solar = self.coordinator.state.spare_solar or {}
        spare_hours = spare_solar.get("hours") if spare_solar.get("date") == now.date().isoformat() else None
        result["cheapest_hour_today"] = cheapest_hour_today(now.hour, prices, export_bands, spare_hours)
        result["reserve_soc"] = reserve
        if result != self.coordinator.state.marginal_cost:
            self.coordinator.update_state(touch=False, persist=False, marginal_cost=result)

    def _refresh_spare_solar(self) -> dict[str, Any] | None:
        """Recompute the spare-solar estimate into state (no inverter writes); None without a forecast."""
        cfg = self.cfg
        now = dt_util.now()
        today = now.date().isoformat()
        soc = self._essential_state(self.battery_soc_entity)
        if soc is None:
            # Rule 11: an unavailable SOC is unknown headroom, never a full (or empty) battery.
            result = {"total_kwh": None, "hours": [], "window": None, "date": today}
            self.coordinator.update_state(spare_solar=result)
            return result
        capacity = self._capacity_kwh(cfg)
        hourly = self._hourly_or_synthetic_forecast(cfg, now)
        plan = self.coordinator.state.last_import_plan or {}
        # Open-Meteo's hourly forecast is already learned for this roof (phase 137): no Forecast.Solar factor on top.
        om = self._om_hourly_today(cfg, now) is not None
        correction = 1.0 if om else float(plan.get("forecast_correction_factor") or 1.0)
        # Phase 56: from 10:00 rescale the rest of the day by PV produced so far (advisory only).
        hour_now = now.hour + now.minute / 60.0
        scale = intraday_forecast_scale(
            self._essential_state(self.day_pv_energy_entity), solar_until_kwh(hourly, 0.0, hour_now), hour_now
        )
        if scale is not None:
            correction *= scale
        load_kw = self._plan_load_kw(cfg)
        headroom = capacity * (100.0 - soc) / 100.0
        result = expected_spare_solar(
            hourly, correction, load_kw, headroom, from_hour=max(SPARE_SOLAR_FIRST_HOUR, now.hour + now.minute / 60.0)
        )
        result["date"] = today
        self.coordinator.update_state(spare_solar=result)
        return result

    async def _async_spare_solar_startup(self, _now) -> None:
        """90 s after startup: first spare-solar estimate. A coroutine so HA runs it on the event loop."""
        await self._guarded(self._async_do_spare_solar, "Spare solar")

    async def _async_do_spare_solar(self) -> None:
        self._refresh_spare_solar()

    async def _async_spare_solar_morning(self, _now) -> None:
        await self._guarded(self._async_do_spare_solar_morning, "Spare solar")

    async def _async_do_spare_solar_morning(self) -> None:
        """06:05: refresh the estimate and, if the option is set, tell the user when to run appliances."""
        result = self._refresh_spare_solar()
        raw = self.cfg.get(CONF_SPARE_SOLAR_NOTIFY_KWH)
        try:
            threshold = float(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            threshold = None
        window = (result or {}).get("window")
        if threshold is None or not window or (result.get("total_kwh") or 0) < threshold:
            return
        await self.async_notify(
            "🔋 Sunsynk: spare solar today",
            f"Spare solar {window['start']}–{window['end']} (~{window['kwh']} kWh) — good time for the washing, "
            f"dishwasher or EV.",
        )

    async def async_run_peak_cover(self) -> None:
        """12:00-16:00, every 30 minutes: will the battery last the 16:00-19:00 peak window?

        Projects SOC at 16:00 and, when it falls short, tops up at the day rate
        with a Flux 1 slot now->16:00 (the inverter only imports below the
        target, so it holds the battery there). Shadow by default
        (CONF_PEAK_COVER_LIVE); never pushes in monitor mode or while an event
        holds the slots. One decision is logged a day: the first actionable
        top-up, else the last check before 16:00.
        """
        now = dt_util.now()
        minutes = now.hour * 60 + now.minute
        start = self._no_buy_start(now)  # phase 135: 16:00, or the user's earlier no-buy start today
        if not PEAK_COVER_HOLD_FROM_MINUTES <= minutes < start or self._slots_held() or self._outage_active():
            return
        today = now.date().isoformat()
        if (self._peak_cover or {}).get("date") != today:
            self._peak_cover = {"date": today, "logged": False, "pushed": False, "attempts": 0}
        state = self._peak_cover
        await self._async_reassert_hold_floor(state)
        if state["logged"]:
            return
        soc = self._essential_state(self.battery_soc_entity)
        if soc is None:
            return
        cfg = self.cfg
        capacity = self._capacity_kwh(cfg)
        charge_rate_kw = float(cfg.get(CONF_CHARGE_RATE, DEFAULT_CHARGE_RATE))
        fallback_kw = self._plan_load_kw(cfg)
        snapshots = await self.data_logger.async_load_meter_snapshots(today)
        load_at_05 = (snapshots.get("05:00") or {}).get("load_kwh")
        load_now = self._essential_state(self.day_load_entity)
        load_kw, load_source = daytime_load_kw(load_now, load_at_05, now.hour + now.minute / 60.0 - 5.0, fallback_kw)
        away_dates = {d["date"] for d in await self.data_logger.async_load_paired_days(30) if d.get("away")}
        peak_days = exclude_away_days(await self.data_logger.async_recent_peak_load_days(), away_dates)
        peak_load_kwh, peak_load_source, peak_margin = peak_load_estimate_split(
            peak_days, 3.0 * load_kw, now.weekday() >= 5
        )
        profile_peak_kwh = (self._load_profile or {}).get("peak_kwh")
        if self._profile_live() is not None and profile_peak_kwh is not None:  # phase 71 live
            peak_load_kwh, peak_load_source, peak_margin = profile_peak_kwh, "load_profile", 1.0
        base_load_kwh, base_load_source, base_margin = peak_load_kwh, peak_load_source, peak_margin
        peak_load_kwh, recent_source, peak_margin = peak_load_recent_high(
            peak_days, peak_load_kwh, peak_margin, self._outside_temp_now()
        )
        if recent_source:
            peak_load_source = recent_source
        # Phase 132: a top-up buys only the typical evening plus a fixed buffer; a hold keeps the
        # cautious estimate above, since unused held charge is spent after 19:00 at the same day rate.
        typical_kwh, typical_source = peak_load_typical(peak_days, 3.0 * load_kw)
        # Phase 135: an earlier no-buy start means the battery also carries the house until 16:00.
        no_buy_extra_kwh = no_buy_extra_load_kwh(start, load_kw)
        peak_load_kwh = round(peak_load_kwh + no_buy_extra_kwh, 2)
        typical_kwh = round(typical_kwh + no_buy_extra_kwh, 2)
        # Pessimistic solar, like the low-solar decisions: the raw (uncorrected) forecast.
        hourly = self._hourly_or_synthetic_forecast(cfg, now)
        solar_kwh = solar_until_kwh(hourly, now.hour + now.minute / 60.0)
        prices, sources = self._tariff_prices(now.date())
        # Phase 56 (shadow): PV produced so far vs the forecast for the same hours. Only the
        # logged what-if uses it; the decision keeps the raw figure (min(raw, scaled) would be the
        # low-solar-safe choice if it goes live).
        hour_now = now.hour + now.minute / 60.0
        intraday_scale = intraday_forecast_scale(
            self._essential_state(self.day_pv_energy_entity), solar_until_kwh(hourly, 0.0, hour_now), hour_now
        )
        scaled_kwh = scaled_solar_kwh(solar_kwh, intraday_scale)
        if solar_kwh is None:
            solar_kwh = 0.0  # no forecast: assume none rather than guess
        plan = peak_cover_plan_split(
            soc, capacity, start - minutes, solar_kwh, load_kw, peak_load_kwh, typical_kwh,
            charge_rate_kw, prices["day"], prices["peak"], margin=peak_margin, wear_pence=self._wear_pence(),
            min_soc=self.coordinator.state.peak_min_soc, floor_soc=self._floors()[1],
        )
        actionable = plan["decision"] in ("top_up", "hold") and plan["push_now"]
        if minutes < PEAK_COVER_FROM_MINUTES and plan["decision"] != "hold":
            return  # 09:00-12:00 is for catching a falling SOC with a hold only
        last_log = peak_cover_last_log_minutes(start)
        if not actionable and minutes < last_log:
            return
        live = bool(cfg.get(CONF_PEAK_COVER_LIVE, DEFAULT_PEAK_COVER_LIVE)) and self.operation_mode != "monitor"
        api_ok = None
        hold_floor = await self._async_hold_floor_decide(plan, soc, minutes, actionable)
        if live and actionable:
            slot = {"startTime": now.strftime("%H:%M"), "endTime": minutes_to_hhmm(start), "targetSoc": plan["target_soc"]}
            native = hold_floor["live"] and await self._async_apply_hold_floor(state, hold_floor)
            api_ok = True if native else await self.async_push_flux_override({"flux_1": slot})
            state["pushed"] = api_ok is True
            state["slot"] = slot
            hold = plan["decision"] == "hold"
            if hold:
                title = "🔋 Sunsynk: holding the battery for the peak" if api_ok else "⚠️ Sunsynk: peak hold NOT applied"
            else:
                title = "🔋 Sunsynk: topping up before the peak" if api_ok else "⚠️ Sunsynk: peak top-up NOT applied"
            await self.async_notify(
                title,
                f"SOC {round(soc)}% would reach about {round(plan['projected_soc_16'])}% by 16:00 but the peak window "
                f"needs {plan['required_soc']}%. Holding {plan['target_soc']}% at the day rate until 16:00 "
                f"(about {plan['topup_kwh']} kWh{' kept in the battery' if hold else ''}).{_api_note(api_ok)}",
            )
            if api_ok is False:
                state["attempts"] = state.get("attempts", 0) + 1
                if peak_cover_retry_due(api_ok, minutes, state["attempts"], last_log):
                    # Phase 127: a transient failure retries on the next 30-minute check instead
                    # of leaving the day uncovered — nothing is logged yet.
                    return
        state["logged"] = True
        record = {
            "date": today,
            "checked_at": now.strftime("%H:%M"),
            "soc": soc,
            **plan,
            "solar_kwh_to_16": solar_kwh,
            "intraday_scale": intraday_scale,
            "solar_kwh_to_16_scaled": scaled_kwh,
            "intraday_decision": self._intraday_cover_decision(
                scaled_kwh, solar_kwh, soc, capacity, start - minutes, load_kw, peak_load_kwh, typical_kwh,
                charge_rate_kw, prices, peak_margin,
            ),
            "load_kw": load_kw,
            "load_source": load_source,
            "peak_load_kwh": peak_load_kwh,
            "peak_load_source": peak_load_source,
            "peak_load_kwh_profile": profile_peak_kwh,
            "peak_margin": peak_margin,
            "peak_load_kwh_base": base_load_kwh,
            "peak_load_source_base": base_load_source,
            "peak_margin_base": base_margin,
            "peak_load_kwh_typical": typical_kwh,
            "peak_load_source_typical": typical_source,
            "peak_buffer_kwh": PEAK_COVER_TOPUP_BUFFER_KWH,
            "no_buy_start": minutes_to_hhmm(start),
            "no_buy_extra_kwh": no_buy_extra_kwh,
            "wear_cost_p": self._wear_pence(),
            "day_pence": prices["day"],
            "peak_pence": prices["peak"],
            "price_source": price_source(sources, "day", "peak"),
            "round_trip_shadow": round_trip_shadow(  # phase 103: gain under the measured round trip, never acted on
                plan.get("topup_kwh"), prices["day"], prices["peak"],
                self.coordinator.state.round_trip_measured.get("ac_eff"), self._wear_pence(),
            ),
            "live": live,
            "api_ok": api_ok,
            "hold_floor": hold_floor,
        }
        state["record"] = record
        await self.data_logger.async_log_peak_cover(**record)

    def _intraday_cover_decision(
        self, scaled_kwh, raw_kwh, soc, capacity, minutes_to_peak, load_kw, peak_load_kwh, typical_kwh, charge_rate_kw,
        prices, margin,
    ) -> str | None:
        """What peak cover would decide on min(raw, scaled) solar (phase 56 shadow); None without a scale."""
        if scaled_kwh is None or raw_kwh is None or scaled_kwh == raw_kwh:
            return None
        return peak_cover_plan_split(
            soc, capacity, minutes_to_peak, min(raw_kwh, scaled_kwh), load_kw, peak_load_kwh,
            typical_kwh, charge_rate_kw, prices["day"], prices["peak"], margin=margin, wear_pence=self._wear_pence(),
            min_soc=self.coordinator.state.peak_min_soc, floor_soc=self._floors()[1],
        )["decision"]

    async def _async_hold_floor_decide(self, plan: dict[str, Any], soc: float, minutes: int, actionable: bool) -> dict[str, Any]:
        """Phase 114: what raising the daytime timer-slot floor would do for a peak-cover hold (read-only).

        Always logged for a hold decision; written only behind daytime_hold_live (see _async_apply_hold_floor)."""
        live = (
            bool(self.cfg.get(CONF_DAYTIME_HOLD_LIVE, DEFAULT_DAYTIME_HOLD_LIVE))
            and bool(self.cfg.get(CONF_PEAK_COVER_LIVE, DEFAULT_PEAK_COVER_LIVE))
            and self.operation_mode != "monitor"
        )
        out: dict[str, Any] = {"live": False, "slot": None, "floor": None, "current_cap": None, "applied": False}
        if plan["decision"] != "hold" or not actionable:
            return out
        settings = await self._async_api_read("Daytime hold slots", self.coordinator.api.async_read_settings, self.inverter_serial)
        slot = daytime_hold_slot(tou_slots_from_settings(settings), minutes)
        current = settings.get(f"cap{slot}") if slot and isinstance(settings, dict) else None
        floor = daytime_hold_floor(plan["decision"], plan["required_soc"], current, soc)
        out.update({"slot": slot, "floor": floor, "current_cap": current, "live": live and slot is not None and floor is not None})
        return out

    async def _async_apply_hold_floor(self, state: dict[str, Any], hold_floor: dict[str, Any]) -> bool:
        """Write the hold floor to the slot's cap and read it back; True when it is in force.

        False (nothing held) means the caller falls back to the Flux 1 hold."""
        slot, floor = hold_floor["slot"], hold_floor["floor"]
        ok, previous = await self._async_write_setting(f"cap{slot}", floor)
        if ok is not True:
            return False
        settings = await self._async_api_read("Daytime hold read-back", self.coordinator.api.async_read_settings, self.inverter_serial)
        if hold_readback_ok(settings, slot, floor) is not True:
            await self._async_write_setting(f"cap{slot}", int(previous), allow_in_monitor=True)
            return False
        state["hold_floor"] = {"slot": slot, "floor": floor, "previous": int(previous)}
        hold_floor["applied"] = True
        return True

    async def _async_reassert_hold_floor(self, state: dict[str, Any]) -> None:
        """Each 30-minute check: a later Flux push can reset the slot floor, so put the hold back."""
        held = state.get("hold_floor")
        now_local = dt_util.now()
        if not held or state.get("date") != now_local.date().isoformat() or self._slots_held():
            return
        if self.operation_mode == "monitor":
            return
        settings = await self._async_api_read("Daytime hold check", self.coordinator.api.async_read_settings, self.inverter_serial)
        # Phase 127: a push since the hold was applied may have moved the slot layout itself
        # (e.g. the overnight plan); writing the floor to the wrong slot would misconfigure it.
        if daytime_hold_slot(tou_slots_from_settings(settings), now_local.hour * 60 + now_local.minute) != held["slot"]:
            return
        # Phase 122: only a floor that dropped below the hold is put back; a value the user raised is kept.
        if hold_floor_needs_reassert(settings, held["slot"], held["floor"]):
            await self._async_write_setting(f"cap{held['slot']}", held["floor"])

    async def _async_peak_cover_end(self) -> None:
        """16:00: put the normal Flux plan back after a live peak-cover top-up slot, or the slot floor after a native hold."""
        state = self._peak_cover or {}
        if not state.get("pushed") or state.get("date") != dt_util.now().date().isoformat():
            return
        state["pushed"] = False
        held = state.pop("hold_floor", None)
        carried = state.pop("carried", False)
        if held:
            settings = await self._async_api_read("Daytime hold end", self.coordinator.api.async_read_settings, self.inverter_serial)
            if hold_floor_restore_due(settings, held["slot"], held["floor"]):  # phase 122: a user-raised slot is left alone
                await self._async_write_setting(f"cap{held['slot']}", held["previous"], allow_in_monitor=True)
            if carried:
                # Phase 127: a trim carried the native hold's own Flux 1 slot onto the cloud —
                # restoring just the cap leaves that slot there until 01:55.
                await self._async_restore_normal_plan()
        else:
            await self._async_restore_normal_plan()
