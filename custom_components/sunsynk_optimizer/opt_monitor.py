# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Optimizer mixin: drift check, data audit, tariff check, PV strings, inverter events, battery health."""
from __future__ import annotations

import json
import logging
from typing import Any
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from .const import (
    DOMAIN,
    INTEGRATION_VERSION,
    CONF_CHARGES,
    CONF_COST_AWARE_EXPORT_SHADOW_MODE,
    DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE,
    CONF_DATA_REPORT_TARGET,
    CONF_BATTERY_COST_GBP,
    CONF_BATTERY_LIFETIME_KWH,
    CONF_OCTOPUS_IMPORT_COST_SENSOR,
    CONF_SLOT_FLOOR_LIVE,
    DEFAULT_SLOT_FLOOR_LIVE,
    GENTLE_CHARGE_SETTING,
)
from .data_logger import RECORD_TYPES
from .flux_helpers import kpi_prices_pence
from .planning import (
    audit_daily_types,
    effective_floor_soc,
    slot_floor_readback,
    slot_floor_writes,
    redact_settings_changes,
    settings_change_text,
    settings_changes,
    settings_efficiency_check,
    settings_dump,
    HIDDEN_EXPORT_WINDOW_DAYS,
    TRICKLE_TOLERANCE_W,
    hidden_export_diagnosis,
    hidden_export_notify_due,
    hidden_export_signature,
    hidden_export_slots,
    hidden_export_text,
    trickle_allowance,
    trickle_feed_update,
    snapshot_settings,
    battery_health_trend,
    bms_summary_line,
    health_fault_flag,
    inverter_fault_flag,
    ledger_point,
    parse_battery_health,
    new_grid_notices,
    new_inverter_events,
    normalise_grid_notices,
    normalise_inverter_counts,
    normalise_inverter_events,
    STRING_ALERT_STREAK,
    STRING_MIN_TOTAL_KW,
    STRING_SAMPLE_FROM_HOUR,
    STRING_SAMPLE_TO_HOUR,
    string_ratio_anomaly,
    string_share,
    string_streak,
    AUDIT_DAYS,
    audit_days,
    audit_summary,
    API_FAIL_RATE_ALERT_PCT,
    api_alert_due,
    api_unreliable_streak,
    append_api_day,
    failure_detail,
    read_back_should_stop,
    CLIPPED_SOC_PCT,
    daily_health,
    deploy_announced,
    deploy_changes,
    records_today,
    DRIFT_CHECK_AFTER_PUSH_MINUTES,
    expected_grid_current_a,
    flux_drift,
    grid_current_drift,
    tariff_price_changes,
)
from .opt_common import (
    TARIFF_BAND_LABELS,
    _drift_line,
)

_LOGGER = logging.getLogger(__name__)

class MonitorMixin:
    """Drift check, data audit, tariff check, PV strings, inverter events, battery health (methods of SunsynkOptimizer)."""

    async def _async_track_pv_strings(self) -> None:
        """Tally each MPPT string's energy over bright mid-day hours (phase 49); no writes.

        Skipped when the battery is full (clipping curtails strings unevenly), below
        1 kW total, outside 10:00-15:00, or when either string is unavailable
        (a single-MPPT system is a no-op).
        """
        now = dt_util.now()
        if not STRING_SAMPLE_FROM_HOUR <= now.hour < STRING_SAMPLE_TO_HOUR:
            return
        today = now.date().isoformat()
        if self._strings.get("date") != today:
            self._strings = {"date": today, "m0": 0.0, "m1": 0.0}
        p0, p1 = (self._essential_state(e) for e in (self.pv_mppt0_entity, self.pv_mppt1_entity))
        soc = self._essential_state(self.battery_soc_entity)
        if p0 is None or p1 is None or (soc is not None and soc >= CLIPPED_SOC_PCT):
            return
        if (p0 + p1) / 1000 < STRING_MIN_TOTAL_KW:
            return
        self._strings["m0"] += p0 / 1000 * 0.5
        self._strings["m1"] += p1 / 1000 * 0.5

    async def _async_capture_pv_strings(self, date: str) -> None:
        """22:00: log today's string energies, judge the split against the prior days, alert on a 3-day streak."""
        sample = self._strings if self._strings.get("date") == date else {}
        m0, m1 = sample.get("m0"), sample.get("m1")
        share = string_share(m0, m1)
        if share is None:
            return
        records = await self.data_logger.async_load_records(24)
        history = [
            r["share"] for r in records
            if r.get("type") == "pv_strings" and r.get("date") != date and isinstance(r.get("share"), (int, float))
        ]
        result = string_ratio_anomaly(history, share)
        await self.data_logger.async_log_pv_strings(
            date=date, mppt0_kwh=round(m0, 2), mppt1_kwh=round(m1, 2), share=share,
            median=None if result is None else result["median"], anomalous=None if result is None else result["anomalous"],
        )
        prev = self.coordinator.state.pv_strings or {}
        streak, weaker = string_streak(int(prev.get("streak") or 0), prev.get("weaker"), result)
        self.coordinator.update_state(
            touch=False,
            pv_strings={"date": date, "share": share, "median": None if result is None else result["median"],
                        "streak": streak, "weaker": weaker, "mppt0_kwh": round(m0, 2), "mppt1_kwh": round(m1, 2)},
        )
        if result is not None and streak == STRING_ALERT_STREAK and weaker:
            await self.async_notify(
                "🔋 Sunsynk: PV string output low",
                f"{weaker.upper()} has produced well below its usual share for {streak} days "
                f"(MPPT0 share {share * 100:.0f}% vs usual {result['median'] * 100:.0f}%). "
                "Check for shading, soiling or a failed connector.",
            )

    async def _async_capture_api_health(self, date: str) -> dict[str, Any]:
        """22:00: take the day's cloud API counters (phase 101), keep a 14-day history, raise or clear the Repairs issue."""
        rec = self.coordinator.api.stats.take(date)
        history = append_api_day(self.coordinator.state.api_health_days, rec)
        self.coordinator.update_state(touch=False, api_health=rec, api_health_days=history)
        if api_alert_due(history):
            ir.async_create_issue(
                self.hass, DOMAIN, "api_unreliable", is_fixable=False,
                severity=ir.IssueSeverity.WARNING, translation_key="api_unreliable",
                translation_placeholders={"days": str(api_unreliable_streak(history)), "rate": str(API_FAIL_RATE_ALERT_PCT)},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "api_unreliable")
        return rec

    async def _async_capture_daily_health(self, date: str, api_rec: dict[str, Any] | None = None) -> dict[str, Any]:
        """22:00: one-line health verdict (phase 100) into state and the bundle; read-only, resets the day's counters."""
        state = self.coordinator.state
        records = await self.data_logger.async_load_records(2)
        monitor = self.operation_mode == "monitor"
        written, expected = records_today(records, date, audit_daily_types(monitor))
        outcome = next((r for r in reversed(records) if r.get("type") == "charge_outcome" and r.get("date") == date), {})
        soc_state = self.hass.states.get(self.battery_soc_entity)
        seen = getattr(soc_state, "last_reported", None) or getattr(soc_state, "last_updated", None)
        soc_age = None if seen is None else max(0.0, (dt_util.utcnow() - seen).total_seconds() / 3600)
        api = state.last_api_result or {}
        shadows = [n for n in ("mpc_plan", "dynamic_tariff", "tou_shadow", "flex_event") if getattr(state, n)]
        if self.cfg.get(CONF_COST_AWARE_EXPORT_SHADOW_MODE, DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE):  # rule 15
            shadows.append("export_cost_trigger")
        if (state.nightly_import_plan or {}).get("om_basis") not in (None, "unavailable"):
            shadows.append("open_meteo")  # phase 136: tonight's plan carried an Open-Meteo forecast
        if (state.nightly_import_plan or {}).get("solcast_p10_kwh") is not None:
            shadows.append("solcast_band")  # phase 139: tonight's plan carried Solcast's band
        if (state.nightly_import_plan or {}).get("om_p10_kwh") is not None:
            shadows.append("om_ensemble")  # phase 140: tonight's plan carried the ensemble band
        rec = {
            "date": date,
            **daily_health(
                version=INTEGRATION_VERSION,
                api_ok=api.get("ok") if "ok" in api else None,
                charge_shortfall_pct=outcome.get("shortfall_pct"),
                charge_shortfall_cause=outcome.get("likely_cause"),
                records_written=written,
                records_expected=expected,
                guarded_errors=dict(self._guarded_errors),
                api_failures=(api_rec or {}).get("failures_total"),
                soc_age_hours=soc_age,
                shadow_features=shadows,
                settings_flag_count=(state.settings_flags or {}).get("count"),
                monitor=monitor,
            ),
        }
        self._guarded_errors.clear()
        self.coordinator.update_state(touch=False, daily_health=rec)
        return rec

    async def _async_deploy_check(self, _now) -> None:
        await self._guarded(self.async_run_deploy_check, "Deploy check")

    async def async_run_deploy_check(self) -> None:
        """Startup: when the manifest version differs from the last one seen, say what changed (phase 100).

        The debug stream always gets the `deployed` record; the notify target only when a previous
        version was known. New record types come from the list stored at the last deploy.
        """
        state = self.coordinator.state
        old = state.deployed_version
        if INTEGRATION_VERSION is None or old == INTEGRATION_VERSION:
            return
        new_types = deploy_changes(state.known_record_types, list(RECORD_TYPES))
        rec = {
            "type": "deployed",
            "old_version": old,
            "new_version": INTEGRATION_VERSION,
            "new_record_types": new_types,
            "recorded_at": dt_util.utcnow().isoformat(),
        }
        target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        await self._async_wait_for_notify_service()
        debug_sent = bool(target) and await self.async_notify_debug(
            "Sunsynk Deployed", json.dumps(rec), target=target
        )
        notify_sent = False
        # A failed debug record leaves the version unsaved, so the next start resends both
        # messages; skipping the phone one here avoids sending it twice.
        if old and (debug_sent or not target):
            added = f" New record types: {', '.join(new_types)}." if new_types else ""
            notify_sent = await self.async_notify(
                f"🔋 Sunsynk: Updated to {INTEGRATION_VERSION}", f"Was {old}.{added}"
            )
        if deploy_announced(bool(target), debug_sent, bool(old), notify_sent):
            self.coordinator.update_state(
                touch=False, deployed_version=INTEGRATION_VERSION, known_record_types=list(RECORD_TYPES)
            )

    async def _async_settings_dump_startup(self, _now) -> None:
        before = self.coordinator.state.settings_dump_version
        await self._guarded(self.async_run_settings_dump, "Settings dump")
        if self.coordinator.state.settings_dump_version != before:
            # Phase 152: a new version reports on hidden export now, not at the next 06:20.
            await self._guarded(self.async_run_settings_efficiency, "Settings efficiency check")

    async def async_run_settings_dump(self) -> None:
        """Once per installed version: send every inverter setting name and value to the debug stream (phase 119).

        Read-only (no writes, so also in monitor mode). Identifiers are redacted. It exists to confirm
        the real key names, such as the per-slot power limits phase 115 needs. A failed read or send
        tries again at the next start.
        """
        state = self.coordinator.state
        target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        if not target or INTEGRATION_VERSION is None or state.settings_dump_version == INTEGRATION_VERSION:
            return
        settings = await self._async_api_read(
            "Settings dump", self.coordinator.api.async_read_settings, self.inverter_serial
        )
        if settings is None:
            return
        values = settings_dump(settings, (self.inverter_serial, self.plant_id))
        if not values:
            return
        await self._async_wait_for_notify_service()
        if await self.async_notify_debug(
            "Sunsynk Settings Dump",
            json.dumps({"type": "settings_dump", "version": INTEGRATION_VERSION, "count": len(values), "values": values}),
            target=target,
        ):
            self.coordinator.update_state(touch=False, settings_dump_version=INTEGRATION_VERSION)

    async def _async_data_audit(self, _now) -> None:
        await self._guarded(self.async_run_data_audit, "Data audit")

    async def async_run_data_audit(self) -> None:
        """06:20: audit the last 14 days of records (phase 45); raise or clear HA Repairs issues.

        Read-only apart from the fill-only Octopus cost backfill (rule 12) when a settled
        daily_cost is missing. Issues are one Repairs entry per class (missing / duplicate /
        contradiction), deleted as soon as the class clears. Never rewrites a record.
        """
        today = dt_util.now().date()
        expect_cost = bool(self._cfg_str(CONF_OCTOPUS_IMPORT_COST_SENSOR))
        records = await self.data_logger.async_load_records(AUDIT_DAYS + 3)
        issues = audit_days(records, today, AUDIT_DAYS, expect_cost, audit_daily_types(self.operation_mode == "monitor"))
        if expect_cost and any(i["type"] == "daily_cost" for i in issues):
            await self._async_capture_daily_cost()
            records = await self.data_logger.async_load_records(AUDIT_DAYS + 3)
            issues = audit_days(records, today, AUDIT_DAYS, expect_cost, audit_daily_types(self.operation_mode == "monitor"))
        summary = audit_summary(issues)
        self.coordinator.update_state(touch=False, data_health=summary)
        await self._guarded(self.async_run_settings_efficiency, "Settings efficiency check")  # phase 112
        for kind in ("missing", "duplicate", "contradiction"):
            issue_id = f"data_{kind}"
            dates = summary["classes"].get(kind)
            if dates:
                ir.async_create_issue(
                    self.hass, DOMAIN, issue_id, is_fixable=False,
                    severity=ir.IssueSeverity.WARNING, translation_key=issue_id,
                    translation_placeholders={"count": str(len(dates)), "items": ", ".join(dates[:6])},
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    async def _async_tariff_price_check(self, _now) -> None:
        await self._guarded(self.async_run_tariff_price_check, "Tariff price check")

    async def async_run_tariff_price_check(self) -> None:
        """06:10: alert once when the Octopus rates no longer match the configured `charges` (phase 33)."""
        octopus = self._octopus_band_prices(dt_util.now().date())
        if not octopus:
            return  # No Octopus rate entities configured.
        if all(v is None for v in octopus.values()):
            return  # Phase 129: entities configured but unavailable right now; don't know yet, leave any alert alone.
        changes = tariff_price_changes(kpi_prices_pence(self.cfg.get(CONF_CHARGES, [])), octopus)
        previous = self.coordinator.state.tariff_price_alert.get("signature")
        if not changes:
            if previous:
                self.coordinator.update_state(tariff_price_alert={})
            return
        signature = json.dumps(changes)
        if signature == previous:
            return
        self.coordinator.update_state(
            tariff_price_alert={"signature": signature, "since": dt_util.now().date().isoformat(), "changes": changes}
        )
        await self.async_notify(
            "🔋 Sunsynk: Flux prices changed",
            "; ".join(f"{TARIFF_BAND_LABELS.get(b, b)} {mine:.2f}p → {theirs:.2f}p" for b, mine, theirs in changes)
            + ". Decisions already use the Octopus rates; update Configure → tariff rows so the "
            "Sunsynk app's income figures and the fallback match.",
        )

    def _schedule_drift_check(self) -> None:
        """(Re)arm a drift check DRIFT_CHECK_AFTER_PUSH_MINUTES after the latest write."""
        if self._drift_check_unsub:
            self._drift_check_unsub()
        self._drift_check_unsub = async_call_later(
            self.hass, DRIFT_CHECK_AFTER_PUSH_MINUTES * 60, self._async_drift_check
        )

    async def _async_drift_check(self, _now=None) -> None:
        """One-shot post-push check (phase 31); clears its own handle before running."""
        self._drift_check_unsub = None
        await self._guarded(self.async_run_drift_check, "Inverter drift check")
        await self._guarded(self._async_reapply_slot_floor, "Slot floor re-apply")

    async def _async_periodic_drift_check(self, _now=None) -> None:
        """Recurring DRIFT_CHECK_INTERVAL_HOURS check (phase 129): must not touch the
        one-shot post-push handle, which `_async_drift_check` owns exclusively."""
        await self._guarded(self.async_run_drift_check, "Inverter drift check")
        await self._guarded(self._async_reapply_slot_floor, "Slot floor re-apply")

    async def _async_reapply_slot_floor(self) -> None:
        """Phase 144: after a Flux push the cloud resets the filler timer slots to 20%; set them back to Low Batt.

        Runs with the post-push and 2-hourly checks, behind slot_floor_live (default off). Skipped in
        monitor mode or while a free event holds the slots; the native peak-cover hold's slot is left alone.
        Phase 145: a write only counts once it reads back. One that doesn't is not retried for the same
        Flux layout that day (each write re-arms the drift check, so a retry would loop every 10 minutes),
        and notifies once a day. Each attempt sends a `slot_floor` line to the debug stream."""
        if not self.cfg.get(CONF_SLOT_FLOOR_LIVE, DEFAULT_SLOT_FLOOR_LIVE):
            return
        if self.operation_mode == "monitor" or self._slots_held():
            return
        today = dt_util.now().date().isoformat()
        pushed = self.coordinator.state.last_pushed_flux
        attempt_key = json.dumps([today, pushed], sort_keys=True, default=str)
        if attempt_key == self._slot_floor_failed_key:
            return
        settings = await self._async_api_read("Slot floor", self.coordinator.api.async_read_settings, self.inverter_serial)
        if not isinstance(settings, dict):
            return
        cover = self._peak_cover or {}
        held = (cover.get("hold_floor") or {}).get("slot") if cover.get("date") == today else None
        plan = slot_floor_writes(settings, pushed, held)
        if not plan["writes"]:
            return
        (first, value), *rest = plan["writes"].items()
        result = (await self._async_write_setting(
            first, value, extra=dict(rest),
            # A push between the two reads may have rebuilt the slots: write only the same plan.
            still_wanted=lambda fresh: slot_floor_writes(fresh, pushed, held)["writes"] == plan["writes"],
        ))[0]
        if result is None:
            return
        after = None
        if result is True:
            after = await self._async_api_read("Slot floor read-back", self.coordinator.api.async_read_settings, self.inverter_serial)
        readback = slot_floor_readback(after, plan["writes"])
        applied = bool(readback and readback["applied"])
        target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        if target:
            line = {"type": "slot_floor", "date": today, "time": dt_util.now().strftime("%H:%M"),
                    "low_batt_soc": plan["low_batt_soc"], "writes": plan["writes"], "ok": result is True,
                    "applied": applied, "readback": (readback or {}).get("caps")}
            await self.async_notify_debug("Sunsynk Slot Floor", json.dumps(line), target=target)
        if applied:
            self._remember_inverter_floor(effective_floor_soc(after)["floor"])
            return
        self._slot_floor_failed_key = attempt_key
        if self._slot_floor_fail_date != today:
            self._slot_floor_fail_date = today
            await self.async_notify(
                "⚠️ Sunsynk: battery floor NOT applied",
                f"The timer slots didn't change to your Low Batt {plan['low_batt_soc']:g}% (the Sunsynk cloud kept them); "
                "the battery stops at the slot value. Not retried until the Flux plan changes or tomorrow.",
            )

    async def _async_read_flux_drift(self) -> list[dict[str, Any]] | None:
        """[] means genuinely checked (nothing expected, or gave up for good); None means this read
        failed and the caller must not treat that as a confirmed 'no drift' (phase 129)."""
        expected = self.coordinator.state.last_pushed_flux
        if not expected or self._flux_read_supported is False:
            return []
        try:
            actual = await self.coordinator.api.async_read_flux_products(self.plant_id)
        except Exception as exc:  # pragma: no cover - network
            # Phase 121: an undocumented route that keeps failing stops until restart, not every 2 h.
            self._flux_read_failures += 1
            _LOGGER.debug("Flux read-back failed: %s", exc)
            if read_back_should_stop(self._flux_read_failures, exc):
                _LOGGER.warning(
                    "Plant income read failed %d times in a row (%s); Flux drift check off until restart",
                    self._flux_read_failures, failure_detail(exc),
                )
                self._flux_read_supported = False
                return []
            return None
        self._flux_read_failures = 0
        if actual is None:
            _LOGGER.warning("Plant income read returned no fluxProducts; Flux drift check off until restart")
            self._flux_read_supported = False
            return []
        self._flux_read_supported = True
        return flux_drift(expected, actual)

    async def _async_read_current_drift(self, now) -> list[dict[str, Any]] | None:
        """See `_async_read_flux_drift`: None means this read failed, not 'no drift'."""
        expected = expected_grid_current_a(self.coordinator.state.gentle_charge, now.date().isoformat())
        if expected is None:
            return []
        settings = await self._async_api_read(
            "Current drift settings", self.coordinator.api.async_read_settings, self.inverter_serial
        )
        if settings is None:
            return None
        return grid_current_drift(expected, settings.get(GENTLE_CHARGE_SETTING))

    async def _async_api_read(self, label: str, reader, *args):
        """One read-only cloud call; None (logged at debug) on any failure."""
        try:
            return await reader(*args)
        except Exception as exc:  # pragma: no cover - network
            _LOGGER.debug("%s read failed: %s", label, exc)
            return None

    async def async_check_inverter_events(self) -> None:
        """Read the inverter's fault signals and the cloud grid notices (phase 43); read-only, so also in monitor mode.

        Realtime events and account fault counts drive binary_sensor.inverter_fault; an unreadable source
        keeps its last value (never 'no faults'). New events are logged once and quoted in one notification.
        New cloud grid notices are logged as grid_notice records alongside the voltage detector's state."""
        api = self.coordinator.api
        previous = self.coordinator.state.inverter_events or {}
        events = normalise_inverter_events(
            await self._async_api_read("Inverter events", api.async_read_inverter_events, self.inverter_serial)
        )
        counts = normalise_inverter_counts(await self._async_api_read("Inverter counts", api.async_read_inverter_counts))
        health = await self.async_refresh_battery_health()
        # Phase 129: a failed workdata read must not drop a BMS fault word that the last known
        # snapshot set; fall back to it rather than feeding this check's (missing) health into the flag.
        last_health = health if health is not None else (self.coordinator.state.battery_health or {}).get("latest")
        fresh = new_inverter_events(events, previous.get("seen") or []) if events is not None else []
        active = (
            [{k: e[k] for k in ("text", "code", "time", "category")} for e in events]
            if events is not None else previous.get("active")
        )
        counts = counts if counts is not None else previous.get("counts")
        if events is not None or counts is not None or health is not None:
            self.coordinator.update_state(
                touch=False,
                inverter_events={
                    "active": active,
                    "counts": counts,
                    "fault": inverter_fault_flag(active, counts, health_fault_flag(last_health)),
                    "seen": ((previous.get("seen") or []) + [e["key"] for e in fresh])[-100:],
                    "checked": dt_util.now().isoformat(),
                },
            )
        for event in fresh:
            await self.data_logger.async_log_inverter_event(
                text=event["text"], code=event["code"], event_time=event["time"],
                category=event["category"], raw=event["raw"],
            )
        if fresh:
            lines = [f"• {e['text'] or e['code'] or 'unknown event'} ({e['category']})" for e in fresh[:5]]
            await self.async_notify("🔋 Sunsynk: inverter event", "Inverter reported:\n" + "\n".join(lines))
        await self._async_log_cloud_grid_notices()

    async def async_refresh_battery_health(self) -> dict[str, Any] | None:
        """Read the newest BMS register snapshot (phase 75); read-only, so also in monitor mode.

        Updates state.battery_health (latest snapshot, a compact per-day ledger and the trend) and logs one
        battery_health record per day. Returns the parsed snapshot, or None when unreadable (state kept)."""
        now = dt_util.now()
        today = now.date().isoformat()
        health = parse_battery_health(
            await self._async_api_read(
                "Battery health", self.coordinator.api.async_read_latest_workdata, self.inverter_serial, today
            )
        )
        if health is None:
            return None
        previous = self.coordinator.state.battery_health or {}
        ledger = list(previous.get("ledger") or [])
        point = ledger_point(today, health)
        new_day = point is not None and (not ledger or ledger[-1].get("date") != today)
        if point is not None:
            ledger = (ledger if new_day else ledger[:-1]) + [point]
        ledger = ledger[-800:]
        cfg = self.cfg
        trend = battery_health_trend(ledger, cfg.get(CONF_BATTERY_COST_GBP), cfg.get(CONF_BATTERY_LIFETIME_KWH))
        self.coordinator.update_state(
            touch=False,
            battery_health={"latest": health, "ledger": ledger, "trend": trend, "checked": now.isoformat()},
        )
        if new_day:
            await self.data_logger.async_log_battery_health(
                date=today, soc=self._read_soc(), **{k: v for k, v in health.items() if k != "fault_words"},
                fault_words=health.get("fault_words") or {}, trend=trend,
            )
        return health

    async def _async_bms_line(self) -> str | None:
        """BMS context for a charge alert: the snapshot if read in the last 15 min, else a fresh read
        (falling back to the last snapshot when that read fails)."""
        stored = self.coordinator.state.battery_health or {}
        checked = dt_util.parse_datetime(stored.get("checked") or "")
        fresh = checked is not None and (dt_util.now() - checked).total_seconds() < 900
        health = stored.get("latest") if fresh else (await self.async_refresh_battery_health() or stored.get("latest"))
        return bms_summary_line(health)

    async def _async_log_cloud_grid_notices(self) -> None:
        notices = normalise_grid_notices(
            await self._async_api_read("Cloud notices", self.coordinator.api.async_read_notices), self.inverter_serial
        )
        if notices is None:
            return
        seen = (self.coordinator.state.cloud_grid_notices or {}).get("seen") or []
        fresh = new_grid_notices(notices, seen)
        if not fresh:
            return
        detector_active = self._outage_active()
        for notice in fresh:
            await self.data_logger.async_log_grid_notice(
                notice_id=notice["id"], kind=notice["kind"], notice_time=notice["time"],
                detector_outage_active=detector_active,
            )
        self.coordinator.update_state(
            touch=False,
            cloud_grid_notices={"seen": (seen + [n["id"] for n in fresh])[-100:], "last": fresh[-1]},
        )

    async def async_run_settings_audit(self) -> None:
        """Weekly (phase 107): snapshot the inverter's settings and report what changed since the last one.

        Read-only (no writes, so also in monitor mode). The keys the integration writes itself are not
        compared. The first snapshot only stores a baseline. A failed read keeps the old snapshot.
        """
        settings = await self._async_api_read(
            "Settings audit", self.coordinator.api.async_read_settings, self.inverter_serial
        )
        if settings is None:
            return
        current = snapshot_settings(settings)
        if not current:
            return
        now = dt_util.now()
        previous = (self.coordinator.state.settings_snapshot or {}).get("values")
        changes = settings_changes(previous, current)
        self.coordinator.update_state(
            touch=False, settings_snapshot={"date": now.date().isoformat(), "values": current}
        )
        if not changes:
            return
        # Mask any value that equals our own serial or plant id (phase 128), as settings_dump already
        # does: a settings-audit notification or debug line must never echo an identifier.
        changes = redact_settings_changes(changes, (self.inverter_serial, self.plant_id))
        await self.data_logger.async_log_settings_audit(date=now.date().isoformat(), changes=changes)
        data_report_target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        if data_report_target:
            await self.async_notify_debug(
                "Sunsynk Settings Audit",
                json.dumps({"type": "settings_audit", "date": now.date().isoformat(), "changes": changes}),
                target=data_report_target,
            )
        await self.async_notify(
            "🔋 Sunsynk: inverter settings changed",
            f"{settings_change_text(changes)}. Changed outside this integration (installer, app or firmware); "
            "nothing was re-pushed.",
        )

    async def async_run_settings_efficiency(self) -> None:
        """Daily (phase 112): flag inverter settings that cost energy. Read-only (also in monitor mode).

        Always logs a `settings_flags` debug line (flags, matched and unmatched rules, so key names can
        be verified); notifies only when the set of flags changes. A failed read keeps the last result.
        """
        settings = await self._async_api_read(
            "Settings efficiency", self.coordinator.api.async_read_settings, self.inverter_serial
        )
        if settings is None:
            return
        if not isinstance(settings, dict) or not settings:
            return
        _flags, matched, _unmatched = settings_efficiency_check(settings)
        await self._guarded(
            lambda: self.async_run_hidden_export(settings.get(matched.get("trickle"))), "Hidden export check"
        )
        allowed = (self.coordinator.state.hidden_export or {}).get("allowed_trickle_w") or 0.0
        flags, matched, unmatched = settings_efficiency_check(
            settings, {"max_trickle_w": allowed + TRICKLE_TOLERANCE_W} if allowed else None
        )
        self._remember_inverter_floor(effective_floor_soc(settings)["floor"])  # phases 142/143: before 13:30 peak cover
        signature = json.dumps([[f["key"], str(f["value"])] for f in flags])
        previous = (self.coordinator.state.settings_flags or {}).get("signature")
        date = dt_util.now().date().isoformat()
        self.coordinator.update_state(
            touch=False,
            settings_flags={
                "date": date, "signature": signature, "count": len(flags),
                "flags": flags, "matched": matched, "unmatched": unmatched,
            },
        )
        data_report_target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        if data_report_target:
            await self.async_notify_debug(
                "Sunsynk Settings Flags",
                json.dumps({"type": "settings_flags", "date": date, "flags": flags, "matched": matched, "unmatched": unmatched}),
                target=data_report_target,
            )
        if flags and signature != previous:
            lines = "; ".join(f"{f['key']} = {f['value']} ({f['why']}; want {f['expected']})" for f in flags)
            await self.async_notify("🔋 Sunsynk: inverter setting costs energy", f"{lines}. Nothing was changed.")

    async def async_run_hidden_export(self, trickle_raw: Any) -> None:
        """Daily (phase 152): say why the meter sees export the inverter doesn't. Read-only, no inverter writes.

        ``trickle_raw`` is the inverter's Grid Trickle Feed as read; only days since it last changed count.
        """
        try:
            watts = float(trickle_raw)
        except (TypeError, ValueError):
            watts = None
        state = self.coordinator.state
        today = dt_util.now().date().isoformat()
        trickle = trickle_feed_update(state.trickle_feed, watts, today)
        days = HIDDEN_EXPORT_WINDOW_DAYS + 4  # Octopus settles export a few days late
        half_import, half_export = await self.data_logger.async_load_half_hourly(days)
        pv_by_date = {
            str(r["date"]): {h.get("hour"): h.get("pv_kwh") for h in r.get("hourly") or []}
            for r in await self.data_logger.async_load_records(days)
            if r.get("type") == "hourly_profile" and r.get("date")
        }
        slots = hidden_export_slots(
            half_import, half_export, pv_by_date, await self.data_logger.async_load_snapshot_days(days), trickle.get("since")
        )
        diag = hidden_export_diagnosis(slots, watts)
        previous = state.hidden_export or {}
        text = hidden_export_text(diag)
        notified = previous.get("notified")
        if text and hidden_export_notify_due(diag, notified) and await self.async_notify(
            "🔋 Sunsynk: hidden export", f"{text} Change it in the Sunsynk app; nothing was changed for you."
        ):
            notified = hidden_export_signature(diag)
        self.coordinator.update_state(
            touch=False, trickle_feed=trickle,
            hidden_export={
                **diag, "date": today, "since": trickle.get("since"),
                "allowed_trickle_w": trickle_allowance(previous, diag), "notified": notified,
            },
        )
        target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        if target and half_export:
            await self.async_notify_debug(
                "Sunsynk Hidden Export",
                json.dumps({"type": "hidden_export", "date": today, "since": trickle.get("since"), **diag}), target=target,
            )

    async def async_run_drift_check(self) -> None:
        """Read back what the inverter holds and alert once per drift episode.

        Read-only: never re-pushes. Skipped in monitor mode (nothing pushed is
        authoritative there).
        """
        await self.async_check_inverter_events()
        if self.operation_mode == "monitor":
            return
        now = dt_util.now()
        flux_diffs = await self._async_read_flux_drift()
        current_diffs = await self._async_read_current_drift(now)
        if flux_diffs is None or current_diffs is None:
            # Phase 129: a failed read-back is not a confirmed "no drift" — leave any existing
            # episode alone rather than clearing it and alerting again once the read succeeds.
            return
        diffs = flux_diffs + current_diffs
        previous = self.coordinator.state.inverter_drift.get("signature")
        if not diffs:
            if previous:
                self.coordinator.update_state(inverter_drift={})
            return
        signature = json.dumps(diffs, sort_keys=True)
        if signature == previous:
            return
        self.coordinator.update_state(
            inverter_drift={"signature": signature, "since": now.isoformat(), "diffs": diffs}
        )
        await self.data_logger.async_log_inverter_drift(date=now.date().isoformat(), time=now.strftime("%H:%M"), diffs=diffs)
        await self.async_notify(
            "⚠️ Sunsynk: inverter settings differ from plan",
            "; ".join(_drift_line(d) for d in diffs) + ". Not re-pushed; check the Sunsynk app.",
        )
