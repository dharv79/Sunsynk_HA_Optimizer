# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Optimizer mixin: free electricity events and flex events, plus the service entry points."""
from __future__ import annotations

import json
from datetime import (
    datetime,
    timedelta,
)
from typing import Any
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util
from .const import (
    CONF_CHARGE_RATE,
    CONF_CHARGES,
    CONF_DATA_REPORT_TARGET,
    CONF_FREE_EVENT_CHARGE_RATE_KW,
    CONF_FREE_EVENT_MIN_FLOOR_SOC,
    CONF_FREE_EVENT_EXPORT_RATE_KW,
    DEFAULT_CHARGE_RATE,
)
from .flux_helpers import band_price_pence_per_kwh
from .planning import (
    event_probe_paths,
    next_plan_date,
    manual_free_event_error,
    free_event_push_retry_due,
    free_event_dismiss_due,
    free_event_result,
    free_event_schedule_error,
    FREE_EVENT_FINISHED_PHASES,
    plan_free_event,
    FREE_EVENT_MIN_FLOOR_SOC,
    FREE_EVENT_PUSH_RETRY_MINUTES,
    FREE_EVENT_WATCH_MINUTES,
    free_event_sell_decision,
    elapsed_seconds,
    free_event_in_watch,
    free_event_timer_plan,
    free_event_watch_from,
    soc_trend_kw,
    restore_flux2_slot,
)
from .opt_common import (
    _api_note,
    _kwh,
    _pct,
)

class EventsMixin:
    """Free electricity events and flex events, plus the service entry points (methods of SunsynkOptimizer)."""

    def _event_rates_kw(self, cfg: dict[str, Any]) -> tuple[float, float]:
        """(charge, export) kW for free events; blank = the charge rate."""
        default_rate = float(cfg.get(CONF_CHARGE_RATE, DEFAULT_CHARGE_RATE))
        return (
            float(cfg.get(CONF_FREE_EVENT_CHARGE_RATE_KW) or default_rate),
            float(cfg.get(CONF_FREE_EVENT_EXPORT_RATE_KW) or default_rate),
        )

    def _service_guard(self, write: bool = True) -> None:
        """Refuse a service write in monitor mode or while an event holds the slots (rules 7 and 16)."""
        if not write:
            return
        if self.operation_mode == "monitor":
            raise HomeAssistantError("Monitor mode: the optimizer makes no changes to the inverter")
        if self._slots_held():
            raise HomeAssistantError("A free event is holding the inverter slots")

    async def async_service_override(self, soc: int | None = None, skip: bool = False) -> dict[str, Any]:
        """Service: set or skip the next 01:55 plan's overnight target (phase 46). Nothing is pushed now."""
        self._service_guard()
        if not skip and soc is None:
            raise HomeAssistantError("Give a target SOC or skip")
        plan_date = next_plan_date(dt_util.now()).isoformat()
        override = {"date": plan_date, **({"skip": True} if skip else {"soc": int(soc)})}
        self.coordinator.update_state(user_override=override)
        return override

    async def async_service_schedule_free_event(self, start: datetime, end: datetime) -> bool:
        self._service_guard()
        free_start, free_end = dt_util.as_local(start), dt_util.as_local(end)
        error = free_event_schedule_error(free_start, free_end, dt_util.now())
        if error:
            raise HomeAssistantError(error)
        return await self.async_schedule_free_event(free_start, free_end, "service")

    async def async_service_cancel_free_event(self) -> None:
        await self.async_cancel_free_event()

    async def async_service_probe_events(self) -> dict[str, Any]:
        """Service: probe the Sunsynk cloud's alarm/event routes (phase 43), read-only. Reply and debug stream."""
        now = dt_util.now()
        paths = event_probe_paths(
            self.inverter_serial, self.plant_id, now.strftime("%Y-%m-%d"), (now - timedelta(days=30)).strftime("%Y-%m-%d")
        )
        results = await self.coordinator.api.async_probe_events(paths)
        target = self._cfg_str(CONF_DATA_REPORT_TARGET)
        if target:
            await self.async_notify_debug(
                "🔋 Sunsynk: events probe", json.dumps({"type": "events_probe", "results": results}), target=target
            )
        return {"results": results}

    def _free_event_active(self) -> bool:
        """True while a free event holds the Flux slots (scheduled/selling/charging)."""
        return self.coordinator.state.free_event.get("phase") in ("scheduled", "selling", "charging")

    def _clear_free_event_timers(self) -> None:
        for unsub in self._free_event_unsubs:
            unsub()
        self._free_event_unsubs = []

    def _arm_free_event_timers(self, event: dict[str, Any]) -> None:
        """(Re-)arm the point-in-time callbacks for a scheduled/in-progress free event.

        Called right after scheduling and on startup to resume an event that
        survived an HA restart — each callback fires immediately (0-second
        delay) if its trigger time has already passed. Which timers that is,
        and their delay, is `free_event_timer_plan` (phase 131); the sell
        start itself is decided live from the SOC and its trend
        (_async_do_free_event_watch), not by a fixed timer.
        """
        self._clear_free_event_timers()
        now = dt_util.now()
        free_start = dt_util.as_local(dt_util.parse_datetime(event["free_start"]))
        free_end = dt_util.as_local(dt_util.parse_datetime(event["free_end"]))
        watch_from = free_event_watch_from(free_start)
        plan = dict(free_event_timer_plan(event.get("phase"), watch_from, free_start, free_end, now))
        # Callbacks stay literal self.attr references (not a name -> callback dict) so
        # test_code_integrity's static check can still confirm each one is a real coroutine.
        if "watch_start" in plan:
            self._free_event_unsubs.append(
                async_call_later(self.hass, plan["watch_start"], self._async_free_event_watch_start)
            )
        if "free_start" in plan:
            self._free_event_unsubs.append(
                async_call_later(self.hass, plan["free_start"], self._async_free_event_free_start)
            )
        if "free_end" in plan:
            self._free_event_unsubs.append(
                async_call_later(self.hass, plan["free_end"], self._async_free_event_free_end)
            )

    async def async_try_schedule_manual_free_event(self, changed: str = "end") -> None:
        """Called after either manual start/end datetime entity is set (``changed`` names which).

        Schedules the event once both are present and valid; otherwise waits
        for the other one (or, if invalid, notifies and leaves both as-is for
        the user to correct).
        """
        state = self.coordinator.state
        if not state.free_event_manual_start or not state.free_event_manual_end:
            return
        try:
            self._service_guard()  # do-not-break 16: monitor mode / a held event refuses this too
        except HomeAssistantError as exc:
            await self.async_notify("⚠️ Sunsynk: free event NOT scheduled", str(exc))
            return
        free_start = dt_util.as_local(dt_util.parse_datetime(state.free_event_manual_start))
        free_end = dt_util.as_local(dt_util.parse_datetime(state.free_event_manual_end))
        error = manual_free_event_error(changed, free_start, free_end, dt_util.now())
        if error:
            await self.async_notify("⚠️ Sunsynk: free event NOT scheduled", error)
            return
        if free_end <= free_start or free_start <= dt_util.now():
            return  # stale counterpart: wait for the other field to be set
        await self.async_schedule_free_event(free_start, free_end, source="manual")

    async def async_schedule_free_event(self, free_start: datetime, free_end: datetime, source: str) -> bool:
        """Plan and arm a free-electricity event. Returns True if it was scheduled."""
        if self._free_event_active():
            await self.async_notify(
                "⚠️ Sunsynk: free event NOT scheduled",
                "A free event is already scheduled or in progress. Cancel it first.",
            )
            return False

        soc = self._essential_state(self.battery_soc_entity)
        if soc is None:
            await self.async_notify(
                "⚠️ Sunsynk: free event NOT scheduled",
                f"Battery SOC entity {self.battery_soc_entity} unavailable.",
            )
            return False

        cfg = self.cfg
        battery_capacity_kwh = self._capacity_kwh(cfg)
        charge_rate_kw, export_rate_kw = self._event_rates_kw(cfg)

        result = plan_free_event(
            free_start, free_end, soc, battery_capacity_kwh, charge_rate_kw, export_rate_kw,
            min_floor_soc=int(cfg.get(CONF_FREE_EVENT_MIN_FLOOR_SOC) or FREE_EVENT_MIN_FLOOR_SOC),
        )
        watch_from = free_event_watch_from(free_start)

        # The sell start and kWh are decided live from watch_from, so no estimate is stored.
        event = {
            "source": source,
            "free_start": free_start.isoformat(),
            "free_end": free_end.isoformat(),
            "watch_from": watch_from.isoformat(),
            "sell_floor_soc": result.sell_floor_soc,
            "expected_refill_kwh": result.expected_refill_kwh,
            "charge_rate_kw": charge_rate_kw,
            "export_rate_kw": export_rate_kw,
            "phase": "scheduled",
        }
        self.coordinator.update_state(free_event=event)
        self._arm_free_event_timers(event)

        await self.async_notify(
            "🔋 Sunsynk: free event scheduled",
            (
                f"Free period {free_start.strftime('%Y-%m-%d %H:%M')} → {free_end.strftime('%H:%M')} ({source}). "
                f"Sell floor {result.sell_floor_soc}%, refill up to {result.expected_refill_kwh} kWh. "
                f"Watching from {watch_from.strftime('%a %H:%M')}: selling starts when the battery's "
                "level and charge rate need it."
            ),
        )
        await self.data_logger.async_log_free_event({"phase": "scheduled", **event})
        await self._async_report_event("scheduled", event)
        return True

    async def _async_free_event_watch_start(self, _now) -> None:
        """Start the live sell-start watch: check now, then every FREE_EVENT_WATCH_MINUTES."""
        self._free_event_soc_samples = []
        self._free_event_unsubs.append(
            async_track_time_interval(
                self.hass, self._async_free_event_watch, timedelta(minutes=FREE_EVENT_WATCH_MINUTES)
            )
        )
        await self._async_free_event_watch(_now)

    async def _async_free_event_watch(self, _now) -> None:
        await self._guarded(self._async_do_free_event_watch, "Free event sell watch")

    async def _async_do_free_event_watch(self) -> None:
        """Start selling once the projected SOC at the free start needs all the time left to export."""
        event = dict(self.coordinator.state.free_event)
        if event.get("phase") != "scheduled":
            return
        soc = self._essential_state(self.battery_soc_entity)
        if soc is None:
            return
        now = dt_util.now()
        free_start = dt_util.as_local(dt_util.parse_datetime(event["free_start"]))
        watch_from = dt_util.parse_datetime(event.get("watch_from") or "")
        if not free_event_in_watch(now, free_start, dt_util.as_local(watch_from) if watch_from else None):
            return
        capacity = self._capacity_kwh()
        self._free_event_soc_samples = [
            *[s for s in self._free_event_soc_samples if elapsed_seconds(now, s[0]) <= 3600], (now, soc)
        ]
        decision = free_event_sell_decision(
            soc, event["sell_floor_soc"], capacity, soc_trend_kw(self._free_event_soc_samples, capacity, now),
            event["export_rate_kw"], max(0.0, elapsed_seconds(free_start, now) / 3600),
        )
        if not decision["sell_now"]:
            return
        event.update(
            sell_start=now.isoformat(),
            expected_export_kwh=decision["energy_kwh"],
            skip_sell=False,
            sell_trigger={"soc": soc, **decision},
        )
        self.coordinator.update_state(free_event=event)
        await self._async_do_free_event_sell_start()

    async def _async_free_event_sell_retry(self, _now) -> None:
        await self._guarded(self._async_do_free_event_sell_start, "Free event sell retry")

    async def _async_do_free_event_sell_start(self) -> None:
        # Phase 130: the whole read-push-write runs under the Flux 2 lock, so a
        # concurrent free-start/free-end transition can never write back a stale
        # copy of this event (the restart race that left one stuck in "charging").
        async with self._flux2_lock:
            event = dict(self.coordinator.state.free_event)
            if event.get("phase") != "scheduled":
                return
            free_start = dt_util.as_local(dt_util.parse_datetime(event["free_start"]))
            payload = {
                "flux_2": {
                    "startTime": dt_util.now().strftime("%H:%M"),
                    "endTime": free_start.strftime("%H:%M"),
                    "targetSoc": event["sell_floor_soc"],
                }
            }
            api_ok = await self.async_push_flux_override(payload)
            attempts = event.get("sell_push_attempts", 0)
            if not api_ok and free_event_push_retry_due(attempts):
                event["sell_push_attempts"] = attempts + 1
                self.coordinator.update_state(free_event=event)
                self._free_event_unsubs.append(
                    async_call_later(self.hass, FREE_EVENT_PUSH_RETRY_MINUTES * 60, self._async_free_event_sell_retry)
                )
                await self.async_notify(
                    "⚠️ Sunsynk: free event sell NOT applied",
                    f"Retrying in {FREE_EVENT_PUSH_RETRY_MINUTES} min (attempt {event['sell_push_attempts']}).",
                )
                return
            event["phase"] = "selling"
            event["soc_at_sell_start"] = self._essential_state(self.battery_soc_entity)
            event["meters_at_sell_start"] = self._read_daily_meters()
            self.coordinator.update_state(free_event=event)
        title = "🔋 Sunsynk: free event sell started" if api_ok else "⚠️ Sunsynk: free event sell NOT applied"
        await self.async_notify(
            title,
            f"Selling about {event['expected_export_kwh']} kWh down to {event['sell_floor_soc']}% "
            f"before the free period at {free_start.strftime('%H:%M')}.{_api_note(api_ok)}",
        )
        await self._async_report_event("selling", event)

    async def _async_free_event_free_start(self, _now) -> None:
        await self._guarded(self._async_do_free_event_free_start, "Free event free start")

    async def _async_do_free_event_free_start(self) -> None:
        async with self._flux2_lock:  # phase 130: serialised against sell-start/free-end, see above
            event = dict(self.coordinator.state.free_event)
            if event.get("phase") not in ("scheduled", "selling"):
                return
            free_end = dt_util.as_local(dt_util.parse_datetime(event["free_end"]))
            payload = {
                "flux_1": {
                    "startTime": dt_util.now().strftime("%H:%M"),
                    "endTime": free_end.strftime("%H:%M"),
                    "targetSoc": 100,
                }
            }
            api_ok = await self.async_push_flux_override(payload)
            attempts = event.get("free_push_attempts", 0)
            if not api_ok and free_event_push_retry_due(attempts):
                event["free_push_attempts"] = attempts + 1
                self.coordinator.update_state(free_event=event)
                self._free_event_unsubs.append(
                    async_call_later(self.hass, FREE_EVENT_PUSH_RETRY_MINUTES * 60, self._async_free_event_free_start)
                )
                await self.async_notify(
                    "⚠️ Sunsynk: free event NOT applied",
                    f"Retrying in {FREE_EVENT_PUSH_RETRY_MINUTES} min (attempt {event['free_push_attempts']}).",
                )
                return
            event["phase"] = "charging"
            event["soc_at_free_start"] = self._essential_state(self.battery_soc_entity)
            event["meters_at_free_start"] = self._read_daily_meters()
            self.coordinator.update_state(free_event=event)
        title = "🔋 Sunsynk: free event started" if api_ok else "⚠️ Sunsynk: free event NOT applied"
        await self.async_notify(title, f"Free period active — charging to 100%.{_api_note(api_ok)}")

    async def _async_free_event_free_end(self, _now) -> None:
        await self._guarded(self._async_do_free_event_free_end, "Free event free end")

    async def _async_do_free_event_free_end(self) -> None:
        async with self._flux2_lock:  # phase 130: serialised against sell-start/free-start, see above
            event = dict(self.coordinator.state.free_event)
            if event.get("phase") not in ("scheduled", "selling", "charging"):
                return
            restore_ok = await self._async_restore_normal_plan()
            free_start = dt_util.as_local(dt_util.parse_datetime(event["free_start"]))
            free_end = dt_util.as_local(dt_util.parse_datetime(event["free_end"]))
            normal_pence = band_price_pence_per_kwh(
                self.cfg.get(CONF_CHARGES, []), free_start.strftime("%H:%M"), free_end.strftime("%H:%M"), "import"
            )
            event.update(free_event_result(
                event, self._read_daily_meters(), self._essential_state(self.battery_soc_entity), normal_pence,
                self._capacity_kwh(),
            ))
            event["phase"] = "done"
            self._clear_free_event_timers()
            self.coordinator.update_state(
                free_event=event, free_event_manual_start=None, free_event_manual_end=None
            )
        await self.data_logger.async_log_free_event({"phase": "done", **event})
        await self._async_report_event("done", event)
        await self.async_notify(
            "🔋 Sunsynk: free event finished" if restore_ok else "⚠️ Sunsynk: free event finished, normal plan NOT applied",
            (
                f"Free period ended. Sold {_kwh(event['sold_kwh'])} (expected {_kwh(event.get('expected_export_kwh', 0.0))}), "
                f"imported {_kwh(event['free_import_kwh'])} free (expected refill {event['expected_refill_kwh']} kWh), "
                f"SOC now {_pct(event['soc_at_end'])}. "
                f"{'Normal plan restored.' if restore_ok else 'Normal plan NOT restored; inverter unchanged.'}"
            ),
        )

    async def _async_restore_normal_plan(self) -> bool:
        """Re-push the latest computed Flux 1 plan plus the standard Flux 2 slot (or an active export pause)."""
        plan = self.coordinator.state.last_import_plan
        now = dt_util.now()
        payload: dict[str, Any] = {
            "flux_2": restore_flux2_slot(
                bool(self.coordinator.state.evening_export_disabled), now.hour * 60 + now.minute
            )
        }
        if isinstance(plan, dict) and isinstance(plan.get("payload"), dict) and plan["payload"].get("flux_1"):
            payload["flux_1"] = plan["payload"]["flux_1"]
        # Undoes the event's own slots, so it runs in monitor mode too (like the gentle-current restore).
        return await self.async_push_flux_override(payload, allow_in_monitor=True)

    async def async_clear_notices(self) -> None:
        """Clear Last error and hide a finished free event's notice (the dashboard 'Clear notices' button, phase 133).

        State only, so it also works in monitor mode; the event record itself is kept for the 22:00 report.
        """
        updates: dict[str, Any] = {"last_error": None}
        event = dict(self.coordinator.state.free_event)
        if event.get("phase") in FREE_EVENT_FINISHED_PHASES and not event.get("dismissed"):
            event["dismissed"] = True
            updates["free_event"] = event
        self.coordinator.update_state(touch=False, **updates)

    async def _async_free_event_notice_midnight(self, _now) -> None:
        await self._guarded(self.async_dismiss_finished_free_event, "Free event notice")

    async def async_dismiss_finished_free_event(self) -> None:
        """00:05: hide a done or cancelled event's dashboard notice once its day is over (phase 133)."""
        event = dict(self.coordinator.state.free_event)
        end = dt_util.parse_datetime(event.get("free_end") or "")
        end_date = dt_util.as_local(end).date() if end else None
        if free_event_dismiss_due(event, end_date, dt_util.now().date()):
            event["dismissed"] = True
            self.coordinator.update_state(touch=False, free_event=event)

    async def async_cancel_free_event(self) -> None:
        """Cancel a scheduled or in-progress free event (the dashboard 'Cancel free event' button)."""
        event = dict(self.coordinator.state.free_event)
        if event.get("phase") not in ("scheduled", "selling", "charging"):
            return
        was_holding_slots = event.get("phase") in ("selling", "charging")
        self._clear_free_event_timers()
        event["phase"] = "cancelled"
        self.coordinator.update_state(
            free_event=event, free_event_manual_start=None, free_event_manual_end=None
        )
        restore_ok = True
        if was_holding_slots:
            # Phase 127: clearing "cancelled" above already drops _slots_held(), so a concurrent
            # Flux 2 check can race this restore — the same lock every other decide-and-push uses.
            async with self._flux2_lock:
                restore_ok = await self._async_restore_normal_plan()
        await self.data_logger.async_log_free_event({"phase": "cancelled", **event})
        await self._async_report_event("cancelled", event)
        await self.async_notify(
            "🔋 Sunsynk: free event cancelled" if restore_ok else "⚠️ Sunsynk: free event cancelled, normal plan NOT applied",
            (
                "The free electricity event was cancelled."
                if restore_ok else "The free electricity event was cancelled; normal plan NOT restored."
            ),
        )

    def _slots_held_by(self) -> str | None:
        """Which event holds the Flux slots right now (do-not-break 7), if any.

        A free event holds them from its sell start (selling/charging), so the
        normal plan keeps running while it is only scheduled.
        """
        return "free_event" if self.coordinator.state.free_event.get("phase") in ("selling", "charging") else None

    def _slots_held(self) -> bool:
        return self._slots_held_by() is not None
