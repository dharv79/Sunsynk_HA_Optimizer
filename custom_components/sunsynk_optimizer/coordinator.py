# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Coordinator for Sunsynk Optimizer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import SunsynkApiClient
from .const import STORAGE_KEY, STORAGE_VERSION, CONF_PASSWORD, CONF_USERNAME
from .flux_helpers import merge_entry_data
from .planning import state_fields_changed
from .optimizer import SunsynkOptimizer

_SAVE_DELAY_SECONDS = 1


@dataclass
class OptimizerState:
    """Single source of truth for all optimizer runtime state.

    Every field is persisted to HA storage after each mutation via update_state()
    (writes within a second coalesce; flushed on unload and HA shutdown), so state
    survives HA restarts. All entity property methods read from here.
    """

    selected_full_charge_day: str | None = None
    last_full_charge_scores: dict[str, float] = field(default_factory=dict)
    # Day the daily re-check moved this week's full-charge day to (phase 19);
    # cleared by the Sunday pick so it moves at most once a week.
    full_charge_day_moved_to: str | None = None
    last_import_plan: dict[str, Any] = field(default_factory=dict)
    # Last non-startup plan (the 01:55 run). last_import_plan also takes
    # startup/reload re-plans; this one feeds the 22:00 data report.
    nightly_import_plan: dict[str, Any] = field(default_factory=dict)
    last_flux2_action: dict[str, Any] = field(default_factory=dict)
    evening_export_disabled: bool = False
    updated_at: str | None = None
    last_error: str | None = None
    last_notification: dict[str, Any] = field(default_factory=dict)
    last_api_result: dict[str, Any] = field(default_factory=dict)
    next_import_window: str | None = None
    current_soc_target: int | None = None
    operation_mode: str = "auto"
    last_morning_state: dict = field(default_factory=dict)
    # Most recent 22:00 day-actuals capture (evening SOC, actual solar, and the
    # v1.0.10 load/grid daily totals). Not previously persisted — captured only
    # in the JSONL log and the optional Slack data report — so the dashboard's
    # Consumption sensor has something to read.
    last_day_actuals: dict[str, Any] = field(default_factory=dict)
    # User-set "away" flag (holiday). When on, plans use the away calibration
    # profile and logged days are tagged away, so low-load holiday days don't
    # skew the home (occupied) drain / evening-nudge learning, and vice versa.
    away_mode: bool = False
    # Most recent successfully-calibrated charge rate (kW). Reused as the window-
    # sizing rate when calibration thins out (e.g. summer nights with charge gaps
    # < 10% never qualify), instead of snapping back to the optimistic nameplate
    # config, which would under-size the window and under-charge.
    last_effective_charge_rate_kw: float | None = None
    # Most recent 16:00-19:00 peak-window load/grid usage, captured at 19:00 from the exact
    # meter_snapshot records (optimizer._async_log_peak_window_usage). Diagnostic only —
    # surfaced in the 22:00 data-report notification alongside the plan/morning/actuals.
    last_peak_window_usage: dict[str, Any] = field(default_factory=dict)
    # Most recent settled daily cost (electricity import/export + gas), read
    # from the optional Octopus Energy sensors and captured at 06:00 tagged
    # with the PRIOR day's date (their "previous accumulative cost" sensors
    # only settle a few hours after midnight). Diagnostic only.
    last_daily_cost: dict[str, Any] = field(default_factory=dict)
    # Newest day with import, export and gas all settled (Octopus lags differ
    # per sensor, so last_daily_cost is usually partial). Diagnostic only.
    last_complete_daily_cost: dict[str, Any] = field(default_factory=dict)
    # Running year-to-date net cost (electricity + gas), recomputed daily
    # alongside last_daily_cost from the full paired-day history.
    last_year_to_date_cost: dict[str, Any] = field(default_factory=dict)
    # Free electricity event (phase 10): source, times, floor, expected kWh and
    # phase (scheduled / selling / charging / done / cancelled). Persisted so a
    # restart mid-event resumes correctly — see SunsynkOptimizer._arm_free_event_timers.
    free_event: dict[str, Any] = field(default_factory=dict)
    # Pending manual start/end entered via the dashboard datetime entities, held
    # here (not just on the entities) so a restart doesn't lose a not-yet-paired
    # value. Cleared once the event finishes or is cancelled.
    free_event_manual_start: str | None = None
    free_event_manual_end: str | None = None
    # Phase 135: an earlier start for today's no-buy window (ISO), e.g. a saving session at 15:00.
    no_buy_from: str | None = None
    # Gentler charging (phase 23) live write: phase applied / restored,
    # current_a, restore_current_a, restore_at. Persisted so a restart before
    # 05:00 still restores the inverter's normal grid-charge current.
    gentle_charge: dict[str, Any] = field(default_factory=dict)
    # Spare solar for flexible loads (phase 25): total_kwh, best window, per-hour list.
    spare_solar: dict[str, Any] = field(default_factory=dict)
    # Inverter drift check (phase 31): fluxProducts of the last successful
    # income POST (the expected side), and the current drift episode's
    # signature so one episode alerts once.
    last_pushed_flux: list[dict[str, Any]] = field(default_factory=list)
    inverter_drift: dict[str, Any] = field(default_factory=dict)
    inverter_events: dict[str, Any] = field(default_factory=dict)
    cloud_grid_notices: dict[str, Any] = field(default_factory=dict)
    battery_health: dict[str, Any] = field(default_factory=dict)
    # Tariff price-change alert (phase 33): bands whose Octopus rate differs
    # from the configured `charges`, and the signature so each set alerts once.
    tariff_price_alert: dict[str, Any] = field(default_factory=dict)
    # "Cost of 1 kWh now" (phase 38): pence, source, cheapest_hour_today, reserve_soc.
    marginal_cost: dict[str, Any] = field(default_factory=dict)
    import_causes: dict[str, Any] = field(default_factory=dict)
    # Nightly data audit (phase 45): {count, classes: {kind: ["date type", ...]}}.
    data_health: dict[str, Any] = field(default_factory=dict)
    # Latest 22:00 day_kpis record (phase 47), the source of the KPI statistics sensors.
    last_day_kpis: dict[str, Any] = field(default_factory=dict)
    # Grid outage (phase 48): {active, start, soc_start, soc_low, plan_skipped} or {active: False, last}.
    grid_outage: dict[str, Any] = field(default_factory=dict)
    # Battery runtime left at the live load (phase 48): {hours, soc, load_kw}.
    battery_runtime: dict[str, Any] = field(default_factory=dict)
    # PV string health (phase 49): date, share, median, streak, weaker, mppt0_kwh, mppt1_kwh.
    pv_strings: dict[str, Any] = field(default_factory=dict)
    # One-night target override from a service call (phase 46): {date, soc} or {date, skip: True}.
    user_override: dict[str, Any] = field(default_factory=dict)
    # Battery capacity tracking (phase 34): date, estimate_kwh, samples,
    # configured_kwh, pct_of_configured. Shadow: never changes battery_capacity.
    battery_capacity_estimate: dict[str, Any] = field(default_factory=dict)
    shadow_scorecard: dict[str, Any] = field(default_factory=dict)
    upgrade_advisor: dict[str, Any] = field(default_factory=dict)  # phase 50 monthly report
    # Latest shadow MPC plan (phase 69): summary fields + per-slot path; never pushed.
    mpc_plan: dict[str, Any] = field(default_factory=dict)
    # Nightly Agile-vs-Flux shadow comparison (phase 76); never pushed.
    dynamic_tariff: dict[str, Any] = field(default_factory=dict)
    # Native TOU slots the last plan would need vs the inverter's (phase 73); never written.
    tou_shadow: dict[str, Any] = field(default_factory=dict)
    # Latest flexibility export event offer (phase 77, shadow).
    flex_event: dict[str, Any] = field(default_factory=dict)
    # Learned half-hourly load profile (phase 71): 48 slots, days, day_type, temp_scale, peak/evening/day bands.
    load_profile: dict[str, Any] = field(default_factory=dict)
    # Month (YYYY-MM) the monthly reports last covered; None until the first send (phase 57).
    last_monthly_report_month: str | None = None
    # {report key: YYYY-MM it was last sent for} (phase 129): lets a failed monthly report
    # retry on its own without resending reports that already went out this month.
    monthly_reports_sent: dict[str, str] = field(default_factory=dict)
    # Today's 16:00 peak export decision (phase 17). Persisted so a restart
    # keeps the 22:00 debug line and a live export's hold on Flux 2.
    peak_export: dict[str, Any] = field(default_factory=dict)
    # Phase 100: latest 22:00 health verdict, and the version / record types seen at the last start.
    daily_health: dict[str, Any] = field(default_factory=dict)
    # Phase 103 (shadow): measured round trip {battery_eff, ac_eff, warm, cold, ...}; ac_eff feeds the decision shadow lines only.
    round_trip_measured: dict[str, Any] = field(default_factory=dict)
    # Phase 104: the Sunday digest (import causes, charge misses, forecast error, shadow verdict
    # changes), last week's KPI roll-up for the kpi_week_* sensors, and last week's shadow verdicts.
    weekly_digest: dict[str, Any] = field(default_factory=dict)
    # Phase 118: {date: [no_system_gbp, actual_gbp, "day"|"est"]}, its all-time totals, and the date it was back-dated.
    savings_ledger: dict[str, list[Any]] = field(default_factory=dict)
    savings_total: dict[str, Any] = field(default_factory=dict)
    savings_backfilled: str | None = None
    # Phase 138: date the Open-Meteo model was backfilled from the forecast archive (None = not yet).
    om_backfilled: str | None = None
    # Phase 141: latest backfill outcome {date, status, reason} (shown in the diagnostics download).
    om_backfill_status: dict[str, Any] = field(default_factory=dict)
    # Phase 142: the inverter's low-battery SOC from the last settings read (None = never read).
    inverter_floor_soc: float | None = None
    # Phase 119: savings before tracking began (user-entered £), counted towards the payback.
    payback_opening_gbp: float = 0.0
    # Phase 122: user's minimum SOC at 16:00 for the peak top-up/hold (0 = off, the load estimate alone).
    peak_min_soc: int = 0
    last_week_kpis: dict[str, Any] = field(default_factory=dict)
    shadow_verdicts: dict[str, str] = field(default_factory=dict)
    # Phase 101: latest day's cloud API counters and the last 14 days (for the 3-day alert and weekly line).
    api_health: dict[str, Any] = field(default_factory=dict)
    api_health_days: list[dict[str, Any]] = field(default_factory=list)
    # Phase 105: today's load against the temperature fit (date, load_kwh, expected_kwh, diff_kwh, pct, temp_c).
    load_vs_expected: dict[str, Any] = field(default_factory=dict)
    # Phase 107: last weekly inverter settings snapshot {date, values}.
    settings_snapshot: dict[str, Any] = field(default_factory=dict)
    # Phase 112: daily efficiency check {date, signature, flags, matched, unmatched}.
    settings_flags: dict[str, Any] = field(default_factory=dict)
    # Phase 108: non-action notifications held for the morning brief ({when, title, message}).
    held_notifications: list[dict[str, Any]] = field(default_factory=list)
    deployed_version: str | None = None
    # Phase 119: the version whose one-off settings dump has been sent.
    settings_dump_version: str | None = None
    known_record_types: list[str] = field(default_factory=list)
    # Bill reconciliation (phase 36): month, billed_gbp (user-entered) and the last result.
    bill_reconciliation: dict[str, Any] = field(default_factory=dict)
    # Phase 127: the date an export pause actually took hold on the inverter (set only on a
    # successful push), kept even after the live flag clears so the 22:00 day_actuals capture —
    # which otherwise always reads the flag after it has been cleared — can still say a pause
    # happened today.
    export_paused_date: str | None = None
    # Phase 127: local-time timestamp the current export pause took hold; cleared once the
    # restore succeeds. Drives the 30-minute hold before the no-trigger branch pushes a restore.
    export_pause_started: str | None = None
    # Phase 146: newest settled date the "export the inverter didn't see" alert covered (weekly at most).
    unseen_export_alerted: str | None = None
    # Phase 152: today's running samples and tallies, saved every 30 min so a restart keeps the day.
    day_buffers: dict[str, Any] = field(default_factory=dict)
    # Phase 152: Grid Trickle Feed {w, since}, and the latest hidden-export diagnosis.
    trickle_feed: dict[str, Any] = field(default_factory=dict)
    hidden_export: dict[str, Any] = field(default_factory=dict)
    # Phase 157: latest read of Home Assistant's own history {date, status, days, from, to}.
    load_history: dict[str, Any] = field(default_factory=dict)


class SunsynkOptimizerCoordinator(DataUpdateCoordinator[OptimizerState]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            logger=logging.getLogger(__package__),
            name="Sunsynk Optimizer",
        )
        self.entry = entry
        self.storage = Store[dict[str, Any]](hass, STORAGE_VERSION, f"{STORAGE_KEY}_{entry.entry_id}")
        merged = merge_entry_data(dict(entry.data), dict(entry.options))
        self.api = SunsynkApiClient(async_get_clientsession(hass), merged[CONF_USERNAME], merged[CONF_PASSWORD])
        self.optimizer = SunsynkOptimizer(hass, entry, self)
        self.state = OptimizerState()

    async def async_initialize(self) -> None:
        """Start up sequence: restore persisted state → prune old logs → register listeners → push initial data."""
        stored = await self.storage.async_load() or {}
        for key, value in stored.items():
            if hasattr(self.state, key):
                setattr(self.state, key, value)
        merged = merge_entry_data(dict(self.entry.data), dict(self.entry.options))
        # Always re-read operation_mode from config so a reconfiguration takes effect immediately.
        self.state.operation_mode = merged.get("operation_mode", "auto")
        await self.optimizer.data_logger.async_prune_old_files()
        await self.optimizer.async_setup()
        self.async_set_updated_data(self.state)

    async def async_shutdown(self) -> None:
        await self.optimizer.async_shutdown()
        # Flush any pending delayed save before a reload re-reads the store.
        await self._async_save_state()

    def update_state(self, touch: bool = True, persist: bool = True, **kwargs: Any) -> None:
        """Update one or more state fields and persist to storage.

        Pass touch=False to skip updating updated_at (used when setting operational
        metadata that shouldn't be surfaced as a user-visible state change).
        Pass persist=False for derived, live-refreshed fields only (battery runtime,
        marginal cost, import causes): entities still update, but the storage write
        waits for the next persisting change (phase 92). Never for decision state.
        """
        if kwargs and not state_fields_changed(self.state, kwargs):
            return  # Nothing differs: no touch, recorder write, storage save or listener notify (phase 67).
        for key, value in kwargs.items():
            if hasattr(self.state, key):
                setattr(self.state, key, value)
        if touch:
            self.state.updated_at = datetime.now(timezone.utc).isoformat()
        self.async_set_updated_data(self.state)
        if not persist:
            return
        # Bursts of updates (several per callback) coalesce into one write.
        self.storage.async_delay_save(lambda: dict(self.state.__dict__), _SAVE_DELAY_SECONDS)

    async def _async_save_state(self) -> None:
        """Persist state to storage with error handling.

        A failure here means subsequent restarts lose recent state, so log loudly
        and surface via last_error so the user notices on the dashboard.
        """
        try:
            await self.storage.async_save(dict(self.state.__dict__))
        except Exception as exc:  # pragma: no cover
            self.logger.exception("Failed to persist optimizer state")
            self.state.last_error = f"State persistence failed: {exc}"
            self.async_set_updated_data(self.state)
