# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Constants for Sunsynk Optimizer."""

from __future__ import annotations

import json
from pathlib import Path

DOMAIN = "sunsynk_optimizer"


def _manifest_version() -> str | None:
    try:
        return json.loads((Path(__file__).parent / "manifest.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return None


# Read once at import (off the event loop) and stamped on every log record and
# the 22:00 debug bundle, so each line says which build produced it.
INTEGRATION_VERSION = _manifest_version()
PLATFORMS = ["sensor", "button", "binary_sensor", "switch", "datetime", "number"]
STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}_state"

CONF_WEATHER_ENTITY = "weather_entity"
CONF_SOLAR_FORECAST_SENSOR = "solar_forecast_sensor"
CONF_NOTIFY_SERVICE = "notify_service"
CONF_NOTIFY_TARGET = "notify_target"
CONF_EXPORT_DISABLE_THRESHOLD = "export_disable_threshold"
CONF_DEFAULT_FULL_CHARGE_DAY = "default_full_charge_day"
CONF_OPERATION_MODE = "operation_mode"

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_PLANT_ID = "plant_id"
CONF_INVERTER_SERIAL = "inverter_serial"
CONF_CURRENCY = "currency"
CONF_INVEST = "invest"
CONF_CHARGES = "charges"
CONF_FLUX_PRODUCTS = "flux_products"

DEFAULT_EXPORT_DISABLE_THRESHOLD = 1500  # watts; above this between 16–19h suggests heavy self-consumption, so export is counterproductive
DEFAULT_SOLAR_FORECAST_SENSOR = "sensor.energy_production_today"
DEFAULT_WEATHER_ENTITY = "weather.forecast_home"
DEFAULT_NOTIFY_SERVICE = "notify.notify"
DEFAULT_NOTIFY_TARGET = ""
DEFAULT_FULL_CHARGE_DAY = "Wednesday"
DEFAULT_CURRENCY = 366   # Sunsynk API internal currency code for GBP (not ISO 4217)
DEFAULT_INVEST = 9400    # default battery system cost in the above currency unit, used for ROI display in the Sunsynk portal
DEFAULT_OPERATION_MODE = "auto"
DEFAULT_BATTERY_CAPACITY = 10.0  # kWh — typical home battery system size
DEFAULT_CHARGE_RATE = 3.0        # kW — 0.3C rate typical for LiFePO4 systems
DEFAULT_AVG_CONSUMPTION_KW = 0.75        # kW — mid-range of typical 500–1000 W home load
DEFAULT_WEEKEND_AVG_CONSUMPTION_KW = 0.9 # kW — slightly higher: people home during the day
DEFAULT_AWAY_AVG_CONSUMPTION_KW = 0.3    # kW — holiday base load only (fridge, standby)
DEFAULT_SOLAR_START_OFFSET_HOURS = 2.5  # hours after sunrise when solar covers home load

CONF_BATTERY_CAPACITY = "battery_capacity_kwh"
CONF_CHARGE_RATE = "charge_rate_kw"
CONF_AVG_CONSUMPTION_KW = "avg_consumption_kw"
CONF_WEEKEND_AVG_CONSUMPTION_KW = "weekend_avg_consumption_kw"
CONF_AWAY_AVG_CONSUMPTION_KW = "away_avg_consumption_kw"
CONF_SOLAR_START_OFFSET_HOURS = "solar_start_offset_hours"
# Phase 29: inverter export limit (W); 0/blank turns clipped-solar detection off.
CONF_EXPORT_LIMIT_W = "export_limit_w"
DEFAULT_EXPORT_LIMIT_W = 0
# Phase 27: automatic away mode. Comma-separated person.* entities and/or a calendar.* entity.
CONF_AUTO_AWAY_PERSONS = "auto_away_persons"
CONF_AUTO_AWAY_CALENDAR = "auto_away_calendar"
CONF_AUTO_AWAY_KEYWORD = "auto_away_keyword"
CONF_AUTO_AWAY_MIN_HOURS = "auto_away_min_hours"
DEFAULT_AUTO_AWAY_KEYWORD = "holiday"
DEFAULT_AUTO_AWAY_MIN_HOURS = 24
CONF_HOURLY_FORECAST_SENSOR = "hourly_forecast_sensor"
CONF_HOURLY_FORECAST_ATTRIBUTE = "hourly_forecast_attribute"
DEFAULT_HOURLY_FORECAST_ATTRIBUTE = "hourly"
# Tomorrow's daily kWh (Forecast.Solar default); drives the daily full-charge-day re-check.
CONF_TOMORROW_FORECAST_SENSOR = "tomorrow_forecast_sensor"
DEFAULT_TOMORROW_FORECAST_SENSOR = "sensor.energy_production_tomorrow"

FULL_CHARGE_DAY_OPTIONS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
OPERATION_MODE_OPTIONS = ["auto", "monitor"]

CONF_DATA_REPORT_TARGET = "data_report_target"

# Notification priorities (phase 108). Defaults send everything at once: no change until set.
CONF_NOTIFY_MIN_LEVEL = "notify_min_level"
CONF_QUIET_START = "notify_quiet_start"
CONF_QUIET_END = "notify_quiet_end"
CONF_MORNING_BRIEF_TIME = "morning_brief_time"

# Optional link to the separately-installed Home Assistant Octopus Energy
# integration. Free text (not EntitySelector) because Octopus entity IDs carry
# an unpredictable MPAN/MPRN/serial suffix the user must copy from their own
# install. Point at the "previous accumulative cost" sensors, which settle to
# reflect the prior calendar day a few hours after midnight.
CONF_OCTOPUS_IMPORT_COST_SENSOR = "octopus_import_cost_sensor"
CONF_OCTOPUS_EXPORT_INCOME_SENSOR = "octopus_export_income_sensor"
CONF_OCTOPUS_GAS_COST_SENSOR = "octopus_gas_cost_sensor"
# Bill check: day of the month the Octopus bill's usage period starts (1 = calendar month).
CONF_BILL_START_DAY = "bill_start_day"
DEFAULT_BILL_START_DAY = 1

# Phase 28: "previous accumulative consumption" sensors (their `charges` attribute
# holds 48 half-hourly kWh) and optional tariff-rate overrides (JSON).
CONF_OCTOPUS_IMPORT_CONSUMPTION_SENSOR = "octopus_import_consumption_sensor"
CONF_OCTOPUS_EXPORT_CONSUMPTION_SENSOR = "octopus_export_consumption_sensor"
CONF_TARIFF_RATE_OVERRIDES = "tariff_rate_overrides"

# Phase 18: optional Octopus Energy rate entities (current-rate sensor or the
# current-day-rates event). Blank keeps pricing on the configured `charges`.
CONF_OCTOPUS_IMPORT_RATES_ENTITY = "octopus_import_rates_entity"
CONF_OCTOPUS_EXPORT_RATES_ENTITY = "octopus_export_rates_entity"

# Cost-aware export-disable threshold (v1.0.11 Part 3). Ships in shadow mode
# by default — the cost trigger is computed and logged alongside the existing
# Watt trigger, but the real decision keeps using the Watt trigger until the
# user explicitly turns shadow mode off after reviewing a few weeks of data.
CONF_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR = "export_disable_cost_threshold_pence_per_hour"
CONF_COST_AWARE_EXPORT_SHADOW_MODE = "cost_aware_export_shadow_mode"
# = 1.5 kW (DEFAULT_EXPORT_DISABLE_THRESHOLD) x 38.88 p/kWh (default 16:00-19:00
# import price) — back-computed so a fresh upgrade is behaviour-neutral even if
# shadow mode is later turned off without the user changing this default.
DEFAULT_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR = 58.32
DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE = True

# Day-rate import feedback for the overnight target (phase 15). Off = shadow:
# the adjustment is logged beside the evening-SOC nudge but not applied. On =
# it replaces the evening-SOC nudge.
CONF_IMPORT_FEEDBACK_LIVE = "import_feedback_live"
DEFAULT_IMPORT_FEEDBACK_LIVE = False

# Peak surplus export at 16:00 (phase 17). Off = shadow: the decision and £
# are logged but nothing is pushed. On = Flux 2 exports 16:00-19:00 down to
# the evening reserve + margin.
CONF_PEAK_EXPORT_LIVE = "peak_export_live"
DEFAULT_PEAK_EXPORT_LIVE = False

# Gentler charging (phase 23). Off = logged only: the plan records the lowest
# grid-charge current that would still reach the target by 05:00. On = the
# 01:55 plan writes that current to the inverter (global setting, not
# per-slot), keeps the window open to 05:00, and restores the previous value
# at 05:00. GENTLE_CHARGE_SETTING is the Sunsynk "Grid charge A" field ("sd" =
# mains, as in sdChargeOn), read/written via common/setting/{inverter sn}.
CONF_GENTLE_CHARGE_LIVE = "gentle_charge_live"
DEFAULT_GENTLE_CHARGE_LIVE = False
CONF_FULL_WINDOW_LIVE = "full_window_live"   # phase 62: Flux 1 runs to 05:00 every night
DEFAULT_FULL_WINDOW_LIVE = False
CONF_MEASURED_RATE_LIVE = "measured_charge_rate_live"   # phase 61: size Flux 1 from the measured charge rate
DEFAULT_MEASURED_RATE_LIVE = False
CONF_BMS_RATE_LIVE = "bms_rate_live"   # phase 113: cap the charge rate with the live BMS limit
DEFAULT_BMS_RATE_LIVE = False
CONF_EVENING_LOAD_LIVE = "evening_load_live"   # phase 55: size the evening reserve from the learned 16:00-22:00 load
DEFAULT_EVENING_LOAD_LIVE = False
CONF_LOAD_PROFILE_LIVE = "load_profile_live"   # phase 71: evening reserve + peak cover from the learned half-hourly profile
DEFAULT_LOAD_PROFILE_LIVE = False
CONF_BATTERY_VOLTAGE = "battery_voltage"
GENTLE_CHARGE_SETTING = "sdBatteryCurrent"

# Battery wear cost (phase 24). Blank = no wear term. Wear p/kWh = cost / lifetime throughput.
CONF_SYSTEM_COST_GBP = "system_cost_gbp"  # what the solar and battery cost, for the payback tracker (phase 157)
CONF_BATTERY_COST_GBP = "battery_cost_gbp"
CONF_BATTERY_LIFETIME_KWH = "battery_lifetime_kwh"
# Upgrade advisor (phase 50): optional prices for the payback line and the installed PV size.
CONF_UPGRADE_PRICE_PER_KWH = "upgrade_price_per_kwh"
CONF_PV_KWP = "pv_kwp"
# Open-Meteo solar forecast (phase 136, shadow): panel tilt (° from flat) and compass direction
# (180 = south) per string; string 2 is optional and takes this % of pv_kwp. Blank tilt = off.
CONF_PV_TILT = "pv_tilt"
CONF_PV_AZIMUTH = "pv_azimuth"
CONF_PV2_TILT = "pv2_tilt"
CONF_PV2_AZIMUTH = "pv2_azimuth"
CONF_PV2_SHARE_PCT = "pv2_share_pct"
DEFAULT_PV2_SHARE_PCT = 50
CONF_PV_UPGRADE_PRICE_PER_KWP = "pv_upgrade_price_per_kwp"
CONF_SPARE_SOLAR_NOTIFY_KWH = "spare_solar_notify_kwh"  # blank = no morning notification
# Flexibility-market export events (phase 77, shadow): an on/off or calendar entity and the p/kWh it pays.
CONF_FLEX_EVENT_ENTITY = "flex_event_entity"
CONF_FLEX_PRICE_PENCE = "flex_price_pence"
# Electrification advisor (phase 78, report only): gas prices for the heat-pump scenario and its install price.
CONF_GAS_UNIT_PENCE = "gas_unit_pence"
CONF_GAS_STANDING_PENCE = "gas_standing_pence"
CONF_HEAT_PUMP_PRICE_GBP = "heat_pump_price_gbp"

# Overnight baseload alert (phase 26): 05:00 notification when 00:00-05:00 house load is well above normal.
CONF_BASELOAD_ALERT = "baseload_alert"
DEFAULT_BASELOAD_ALERT = True

# Peak cover (phase 30). Off = shadow: the midday projection of SOC at 16:00 and
# the top-up it would make are logged and nothing is pushed. On = a Flux 1 slot
# now->16:00 holds the battery at the SOC the peak window needs, at the day rate.
CONF_PEAK_COVER_LIVE = "peak_cover_live"
DEFAULT_PEAK_COVER_LIVE = False
CONF_DAYTIME_HOLD_LIVE = "daytime_hold_live"
DEFAULT_DAYTIME_HOLD_LIVE = False
CONF_SLOT_FLOOR_LIVE = "slot_floor_live"  # phase 144: re-apply Low Batt to the filler timer slots after a Flux push
DEFAULT_SLOT_FLOOR_LIVE = False  # phase 145: the cloud discards the write; off until proven
CONF_OPEN_METEO_LIVE = "open_meteo_live"  # phase 137: Open-Meteo drives the solar decisions; Forecast.Solar falls back
DEFAULT_OPEN_METEO_LIVE = False
CONF_TRIM_DEFER_LIVE = "trim_defer_live"
DEFAULT_TRIM_DEFER_LIVE = False
CONF_FULL_CHARGE_SKIP_LIVE = "full_charge_skip_live"
DEFAULT_FULL_CHARGE_SKIP_LIVE = False

# Optional HA AI Task-generated weekly insight (v1.0.11 Part 4). Off by
# default: depends on the user having an AI Task provider configured in this
# HA instance (Settings -> Voice assistants), which may incur cost on their
# own configured LLM. Graceful-degrade like every other optional integration
# in this component — checked at call time, not assumed from this toggle alone.
CONF_ENABLE_AI_WEEKLY_INSIGHT = "enable_ai_weekly_insight"
DEFAULT_ENABLE_AI_WEEKLY_INSIGHT = False

# Free electricity event (phase 10). Rates default to the configured charge
# rate (CONF_CHARGE_RATE) when unset — see SunsynkOptimizer.async_schedule_free_event.
CONF_FREE_EVENT_CHARGE_RATE_KW = "free_event_charge_rate_kw"
CONF_FREE_EVENT_EXPORT_RATE_KW = "free_event_export_rate_kw"
# Lowest SOC the pre-event sell may reach (phase 151). Blank = 40 (planning.FREE_EVENT_MIN_FLOOR_SOC).
CONF_FREE_EVENT_MIN_FLOOR_SOC = "free_event_min_floor_soc"

# Saving sessions (phase 21) were removed on 16/10/2026: entities left in the
# registry by older versions, removed at setup (__init__._remove_stale_entities).
REMOVED_ENTITY_KEYS = ("saving_session", "saving_session_start", "saving_session_end", "cancel_saving_session")
