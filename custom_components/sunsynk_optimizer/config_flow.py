# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Config flow for Sunsynk Optimizer."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SunsynkApiClient
from .const import (
    CONF_AVG_CONSUMPTION_KW,
    CONF_WEEKEND_AVG_CONSUMPTION_KW,
    CONF_AUTO_AWAY_CALENDAR,
    CONF_AUTO_AWAY_KEYWORD,
    CONF_AUTO_AWAY_MIN_HOURS,
    CONF_AUTO_AWAY_PERSONS,
    CONF_AWAY_AVG_CONSUMPTION_KW,
    CONF_EXPORT_LIMIT_W,
    CONF_BATTERY_CAPACITY,
    CONF_CHARGES,
    CONF_CHARGE_RATE,
    CONF_CURRENCY,
    CONF_DATA_REPORT_TARGET,
    CONF_MORNING_BRIEF_TIME,
    CONF_NOTIFY_MIN_LEVEL,
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_DEFAULT_FULL_CHARGE_DAY,
    CONF_ENABLE_AI_WEEKLY_INSIGHT,
    CONF_EXPORT_DISABLE_THRESHOLD,
    CONF_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
    CONF_COST_AWARE_EXPORT_SHADOW_MODE,
    CONF_IMPORT_FEEDBACK_LIVE,
    CONF_PEAK_EXPORT_LIVE,
    CONF_SYSTEM_COST_GBP,
    CONF_BATTERY_COST_GBP,
    CONF_BATTERY_LIFETIME_KWH,
    CONF_UPGRADE_PRICE_PER_KWH,
    CONF_PV_KWP,
    CONF_PV_TILT,
    CONF_PV_AZIMUTH,
    CONF_PV2_TILT,
    CONF_PV2_AZIMUTH,
    CONF_PV2_SHARE_PCT,
    CONF_PV_UPGRADE_PRICE_PER_KWP,
    CONF_SPARE_SOLAR_NOTIFY_KWH,
    CONF_FLEX_EVENT_ENTITY,
    CONF_FLEX_PRICE_PENCE,
    CONF_GAS_UNIT_PENCE,
    CONF_GAS_STANDING_PENCE,
    CONF_HEAT_PUMP_PRICE_GBP,
    CONF_FULL_WINDOW_LIVE,
    CONF_EVENING_LOAD_LIVE,
    CONF_LOAD_PROFILE_LIVE,
    CONF_BMS_RATE_LIVE,
    CONF_MEASURED_RATE_LIVE,
    CONF_GENTLE_CHARGE_LIVE,
    CONF_PEAK_COVER_LIVE,
    CONF_DAYTIME_HOLD_LIVE,
    DEFAULT_DAYTIME_HOLD_LIVE,
    CONF_SLOT_FLOOR_LIVE,
    DEFAULT_SLOT_FLOOR_LIVE,
    CONF_OPEN_METEO_LIVE,
    DEFAULT_OPEN_METEO_LIVE,
    CONF_TRIM_DEFER_LIVE,
    CONF_FULL_CHARGE_SKIP_LIVE,
    CONF_BASELOAD_ALERT,
    DEFAULT_BASELOAD_ALERT,
    CONF_BATTERY_VOLTAGE,
    CONF_FLUX_PRODUCTS,
    CONF_FREE_EVENT_CHARGE_RATE_KW,
    CONF_FREE_EVENT_MIN_FLOOR_SOC,
    CONF_FREE_EVENT_EXPORT_RATE_KW,
    CONF_INVEST,
    CONF_INVERTER_SERIAL,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_TARGET,
    CONF_OPERATION_MODE,
    CONF_PASSWORD,
    CONF_PLANT_ID,
    CONF_SOLAR_FORECAST_SENSOR,
    CONF_SOLAR_START_OFFSET_HOURS,
    CONF_HOURLY_FORECAST_SENSOR,
    CONF_HOURLY_FORECAST_ATTRIBUTE,
    CONF_TOMORROW_FORECAST_SENSOR,
    CONF_OCTOPUS_IMPORT_COST_SENSOR,
    CONF_OCTOPUS_EXPORT_INCOME_SENSOR,
    CONF_OCTOPUS_GAS_COST_SENSOR,
    CONF_BILL_START_DAY,
    DEFAULT_BILL_START_DAY,
    CONF_OCTOPUS_IMPORT_CONSUMPTION_SENSOR,
    CONF_OCTOPUS_EXPORT_CONSUMPTION_SENSOR,
    CONF_TARIFF_RATE_OVERRIDES,
    CONF_OCTOPUS_IMPORT_RATES_ENTITY,
    CONF_OCTOPUS_EXPORT_RATES_ENTITY,
    CONF_USERNAME,
    CONF_WEATHER_ENTITY,
    DEFAULT_AVG_CONSUMPTION_KW,
    DEFAULT_WEEKEND_AVG_CONSUMPTION_KW,
    DEFAULT_AUTO_AWAY_KEYWORD,
    DEFAULT_AUTO_AWAY_MIN_HOURS,
    DEFAULT_AWAY_AVG_CONSUMPTION_KW,
    DEFAULT_EXPORT_LIMIT_W,
    DEFAULT_BATTERY_CAPACITY,
    DEFAULT_CHARGE_RATE,
    DEFAULT_CURRENCY,
    DEFAULT_ENABLE_AI_WEEKLY_INSIGHT,
    DEFAULT_EXPORT_DISABLE_THRESHOLD,
    DEFAULT_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
    DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE,
    DEFAULT_IMPORT_FEEDBACK_LIVE,
    DEFAULT_PEAK_EXPORT_LIVE,
    DEFAULT_FULL_WINDOW_LIVE,
    DEFAULT_EVENING_LOAD_LIVE,
    DEFAULT_LOAD_PROFILE_LIVE,
    DEFAULT_BMS_RATE_LIVE,
    DEFAULT_MEASURED_RATE_LIVE,
    DEFAULT_GENTLE_CHARGE_LIVE,
    DEFAULT_PEAK_COVER_LIVE,
    DEFAULT_TRIM_DEFER_LIVE,
    DEFAULT_FULL_CHARGE_SKIP_LIVE,
    DEFAULT_FULL_CHARGE_DAY,
    DEFAULT_INVEST,
    DEFAULT_NOTIFY_SERVICE,
    DEFAULT_NOTIFY_TARGET,
    DEFAULT_OPERATION_MODE,
    DEFAULT_SOLAR_FORECAST_SENSOR,
    DEFAULT_TOMORROW_FORECAST_SENSOR,
    DEFAULT_SOLAR_START_OFFSET_HOURS,
    DEFAULT_HOURLY_FORECAST_ATTRIBUTE,
    DEFAULT_WEATHER_ENTITY,
    DOMAIN,
    FULL_CHARGE_DAY_OPTIONS,
    OPERATION_MODE_OPTIONS,
)
from .flux_helpers import default_charges, default_flux_products, merge_entry_data
from .planning import DEFAULT_BATTERY_VOLTAGE, DEFAULT_NOTIFY_MIN_LEVEL, time_field_errors, valid_hhmm

_LOGGER = logging.getLogger(__name__)
STATUS_OPTIONS = ["import", "export"]


def _time_selector() -> selector.TextSelector:
    """Return a plain text selector used for HH:MM time entry fields."""
    return selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT))


def _base_schema(values: dict[str, Any] | None = None, include_credentials: bool = True) -> vol.Schema:
    """Build the main settings schema, pre-populated with `values` when reconfiguring.

    `include_credentials` is False for the options (reconfigure) flow: credentials
    are captured once at initial setup and live in entry.data, so the reconfigure
    form neither collects nor echoes the stored password back to the browser.
    """
    values = values or {}
    fields: dict[Any, Any] = {}
    if include_credentials:
        fields[vol.Required(CONF_USERNAME, default=values.get(CONF_USERNAME, ""))] = selector.TextSelector()
        fields[vol.Required(CONF_PASSWORD, default=values.get(CONF_PASSWORD, ""))] = selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
    fields.update(
        {
            vol.Required(CONF_INVERTER_SERIAL, description={"suggested_value": values.get(CONF_INVERTER_SERIAL, "")}): selector.TextSelector(),
            vol.Required(CONF_PLANT_ID, description={"suggested_value": values.get(CONF_PLANT_ID, "")}): selector.TextSelector(),
            vol.Required(CONF_WEATHER_ENTITY, default=values.get(CONF_WEATHER_ENTITY, DEFAULT_WEATHER_ENTITY)): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="weather")
            ),
            vol.Required(
                CONF_SOLAR_FORECAST_SENSOR,
                default=values.get(CONF_SOLAR_FORECAST_SENSOR, DEFAULT_SOLAR_FORECAST_SENSOR),
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor")),
            vol.Required(CONF_NOTIFY_SERVICE, default=values.get(CONF_NOTIFY_SERVICE, DEFAULT_NOTIFY_SERVICE)): selector.TextSelector(),
            vol.Optional(CONF_NOTIFY_TARGET, default=values.get(CONF_NOTIFY_TARGET, DEFAULT_NOTIFY_TARGET)): selector.TextSelector(),
            vol.Required(CONF_OPERATION_MODE, default=values.get(CONF_OPERATION_MODE, DEFAULT_OPERATION_MODE)): selector.SelectSelector(
                selector.SelectSelectorConfig(options=OPERATION_MODE_OPTIONS, mode=selector.SelectSelectorMode.DROPDOWN)
            ),
            vol.Required(CONF_CURRENCY, default=values.get(CONF_CURRENCY, DEFAULT_CURRENCY)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=999, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required(CONF_INVEST, default=values.get(CONF_INVEST, DEFAULT_INVEST)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=1000000, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required(
                CONF_EXPORT_DISABLE_THRESHOLD,
                default=values.get(CONF_EXPORT_DISABLE_THRESHOLD, DEFAULT_EXPORT_DISABLE_THRESHOLD),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=100, max=10000, step=100, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required(
                CONF_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
                default=values.get(
                    CONF_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
                    DEFAULT_EXPORT_DISABLE_COST_THRESHOLD_PENCE_PER_HOUR,
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=500, step=0.01, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="p/h")
            ),
            vol.Required(
                CONF_COST_AWARE_EXPORT_SHADOW_MODE,
                default=values.get(CONF_COST_AWARE_EXPORT_SHADOW_MODE, DEFAULT_COST_AWARE_EXPORT_SHADOW_MODE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_IMPORT_FEEDBACK_LIVE,
                default=values.get(CONF_IMPORT_FEEDBACK_LIVE, DEFAULT_IMPORT_FEEDBACK_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_PEAK_EXPORT_LIVE,
                default=values.get(CONF_PEAK_EXPORT_LIVE, DEFAULT_PEAK_EXPORT_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_GENTLE_CHARGE_LIVE,
                default=values.get(CONF_GENTLE_CHARGE_LIVE, DEFAULT_GENTLE_CHARGE_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_FULL_WINDOW_LIVE,
                default=values.get(CONF_FULL_WINDOW_LIVE, DEFAULT_FULL_WINDOW_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_MEASURED_RATE_LIVE,
                default=values.get(CONF_MEASURED_RATE_LIVE, DEFAULT_MEASURED_RATE_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_BMS_RATE_LIVE,
                default=values.get(CONF_BMS_RATE_LIVE, DEFAULT_BMS_RATE_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_EVENING_LOAD_LIVE,
                default=values.get(CONF_EVENING_LOAD_LIVE, DEFAULT_EVENING_LOAD_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_LOAD_PROFILE_LIVE,
                default=values.get(CONF_LOAD_PROFILE_LIVE, DEFAULT_LOAD_PROFILE_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_PEAK_COVER_LIVE,
                default=values.get(CONF_PEAK_COVER_LIVE, DEFAULT_PEAK_COVER_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_DAYTIME_HOLD_LIVE,
                default=values.get(CONF_DAYTIME_HOLD_LIVE, DEFAULT_DAYTIME_HOLD_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_SLOT_FLOOR_LIVE,
                default=values.get(CONF_SLOT_FLOOR_LIVE, DEFAULT_SLOT_FLOOR_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_OPEN_METEO_LIVE,
                default=values.get(CONF_OPEN_METEO_LIVE, DEFAULT_OPEN_METEO_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_TRIM_DEFER_LIVE,
                default=values.get(CONF_TRIM_DEFER_LIVE, DEFAULT_TRIM_DEFER_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_FULL_CHARGE_SKIP_LIVE,
                default=values.get(CONF_FULL_CHARGE_SKIP_LIVE, DEFAULT_FULL_CHARGE_SKIP_LIVE),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_BASELOAD_ALERT,
                default=values.get(CONF_BASELOAD_ALERT, DEFAULT_BASELOAD_ALERT),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_DEFAULT_FULL_CHARGE_DAY,
                default=values.get(CONF_DEFAULT_FULL_CHARGE_DAY, DEFAULT_FULL_CHARGE_DAY),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(options=FULL_CHARGE_DAY_OPTIONS, mode=selector.SelectSelectorMode.DROPDOWN)
            ),
            vol.Required(CONF_BATTERY_CAPACITY, default=values.get(CONF_BATTERY_CAPACITY, DEFAULT_BATTERY_CAPACITY)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=50, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kWh")
            ),
            vol.Required(CONF_CHARGE_RATE, default=values.get(CONF_CHARGE_RATE, DEFAULT_CHARGE_RATE)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.5, max=20, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kW")
            ),
            vol.Required(
                CONF_BATTERY_VOLTAGE,
                default=values.get(CONF_BATTERY_VOLTAGE) or DEFAULT_BATTERY_VOLTAGE,
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=12, max=1000, step=0.1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="V")
            ),
            vol.Optional(
                CONF_FREE_EVENT_CHARGE_RATE_KW,
                description={"suggested_value": values.get(CONF_FREE_EVENT_CHARGE_RATE_KW)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.5, max=20, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kW")
            ),
            vol.Optional(
                CONF_FREE_EVENT_EXPORT_RATE_KW,
                description={"suggested_value": values.get(CONF_FREE_EVENT_EXPORT_RATE_KW)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.5, max=20, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kW")
            ),
            vol.Optional(
                CONF_FREE_EVENT_MIN_FLOOR_SOC,
                description={"suggested_value": values.get(CONF_FREE_EVENT_MIN_FLOOR_SOC)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=20, max=90, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="%")
            ),
            vol.Optional(
                CONF_SYSTEM_COST_GBP,
                description={"suggested_value": values.get(CONF_SYSTEM_COST_GBP)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100000, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="£")
            ),
            vol.Optional(
                CONF_BATTERY_COST_GBP,
                description={"suggested_value": values.get(CONF_BATTERY_COST_GBP)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100000, step=10, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="£")
            ),
            vol.Optional(
                CONF_BATTERY_LIFETIME_KWH,
                description={"suggested_value": values.get(CONF_BATTERY_LIFETIME_KWH)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=1000000, step=100, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kWh")
            ),
            vol.Optional(
                CONF_UPGRADE_PRICE_PER_KWH,
                description={"suggested_value": values.get(CONF_UPGRADE_PRICE_PER_KWH)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5000, step=10, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="£/kWh")
            ),
            vol.Optional(
                CONF_PV_KWP,
                description={"suggested_value": values.get(CONF_PV_KWP)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100, step=0.1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kWp")
            ),
            vol.Optional(
                CONF_PV_TILT,
                description={"suggested_value": values.get(CONF_PV_TILT)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=90, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="°")
            ),
            vol.Optional(
                CONF_PV_AZIMUTH,
                description={"suggested_value": values.get(CONF_PV_AZIMUTH)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=359, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="°")
            ),
            vol.Optional(
                CONF_PV2_TILT,
                description={"suggested_value": values.get(CONF_PV2_TILT)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=90, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="°")
            ),
            vol.Optional(
                CONF_PV2_AZIMUTH,
                description={"suggested_value": values.get(CONF_PV2_AZIMUTH)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=359, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="°")
            ),
            vol.Optional(
                CONF_PV2_SHARE_PCT,
                description={"suggested_value": values.get(CONF_PV2_SHARE_PCT)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=99, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="%")
            ),
            vol.Optional(
                CONF_PV_UPGRADE_PRICE_PER_KWP,
                description={"suggested_value": values.get(CONF_PV_UPGRADE_PRICE_PER_KWP)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=10000, step=10, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="£/kWp")
            ),
            vol.Optional(
                CONF_SPARE_SOLAR_NOTIFY_KWH,
                description={"suggested_value": values.get(CONF_SPARE_SOLAR_NOTIFY_KWH)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.5, max=50, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kWh")
            ),
            vol.Optional(CONF_FLEX_EVENT_ENTITY, description={"suggested_value": values.get(CONF_FLEX_EVENT_ENTITY)}): selector.TextSelector(),
            vol.Optional(
                CONF_FLEX_PRICE_PENCE,
                description={"suggested_value": values.get(CONF_FLEX_PRICE_PENCE)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=1000, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="p/kWh")
            ),
            vol.Optional(
                CONF_GAS_UNIT_PENCE,
                description={"suggested_value": values.get(CONF_GAS_UNIT_PENCE)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100, step=0.01, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="p/kWh")
            ),
            vol.Optional(
                CONF_GAS_STANDING_PENCE,
                description={"suggested_value": values.get(CONF_GAS_STANDING_PENCE)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=200, step=0.01, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="p/day")
            ),
            vol.Optional(
                CONF_HEAT_PUMP_PRICE_GBP,
                description={"suggested_value": values.get(CONF_HEAT_PUMP_PRICE_GBP)},
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=50000, step=100, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="£")
            ),
            vol.Required(CONF_AVG_CONSUMPTION_KW, default=values.get(CONF_AVG_CONSUMPTION_KW, DEFAULT_AVG_CONSUMPTION_KW)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.1, max=5.0, step=0.05, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kW")
            ),
            vol.Optional(CONF_WEEKEND_AVG_CONSUMPTION_KW, default=values.get(CONF_WEEKEND_AVG_CONSUMPTION_KW, DEFAULT_WEEKEND_AVG_CONSUMPTION_KW)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.1, max=5.0, step=0.05, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kW")
            ),
            vol.Optional(CONF_AWAY_AVG_CONSUMPTION_KW, default=values.get(CONF_AWAY_AVG_CONSUMPTION_KW, DEFAULT_AWAY_AVG_CONSUMPTION_KW)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.1, max=5.0, step=0.05, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kW")
            ),
            vol.Optional(CONF_AUTO_AWAY_PERSONS, description={"suggested_value": values.get(CONF_AUTO_AWAY_PERSONS)}): selector.TextSelector(),
            vol.Optional(CONF_AUTO_AWAY_CALENDAR, description={"suggested_value": values.get(CONF_AUTO_AWAY_CALENDAR)}): selector.TextSelector(),
            vol.Optional(CONF_AUTO_AWAY_KEYWORD, default=values.get(CONF_AUTO_AWAY_KEYWORD, DEFAULT_AUTO_AWAY_KEYWORD)): selector.TextSelector(),
            vol.Optional(CONF_AUTO_AWAY_MIN_HOURS, default=values.get(CONF_AUTO_AWAY_MIN_HOURS, DEFAULT_AUTO_AWAY_MIN_HOURS)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=168, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="h")
            ),
            vol.Optional(CONF_EXPORT_LIMIT_W, default=values.get(CONF_EXPORT_LIMIT_W, DEFAULT_EXPORT_LIMIT_W)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=30000, step=100, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="W")
            ),
            vol.Required(CONF_SOLAR_START_OFFSET_HOURS, default=values.get(CONF_SOLAR_START_OFFSET_HOURS, DEFAULT_SOLAR_START_OFFSET_HOURS)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.5, max=6.0, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="h")
            ),
            vol.Optional(CONF_HOURLY_FORECAST_SENSOR, description={"suggested_value": values.get(CONF_HOURLY_FORECAST_SENSOR)}): selector.TextSelector(),
            vol.Optional(CONF_HOURLY_FORECAST_ATTRIBUTE, default=values.get(CONF_HOURLY_FORECAST_ATTRIBUTE, DEFAULT_HOURLY_FORECAST_ATTRIBUTE)): selector.TextSelector(),
            vol.Optional(CONF_TOMORROW_FORECAST_SENSOR, default=values.get(CONF_TOMORROW_FORECAST_SENSOR, DEFAULT_TOMORROW_FORECAST_SENSOR)): selector.TextSelector(),
            vol.Optional(CONF_OCTOPUS_IMPORT_COST_SENSOR, description={"suggested_value": values.get(CONF_OCTOPUS_IMPORT_COST_SENSOR)}): selector.TextSelector(),
            vol.Optional(CONF_OCTOPUS_EXPORT_INCOME_SENSOR, description={"suggested_value": values.get(CONF_OCTOPUS_EXPORT_INCOME_SENSOR)}): selector.TextSelector(),
            vol.Optional(CONF_OCTOPUS_GAS_COST_SENSOR, description={"suggested_value": values.get(CONF_OCTOPUS_GAS_COST_SENSOR)}): selector.TextSelector(),
            vol.Optional(CONF_BILL_START_DAY, default=values.get(CONF_BILL_START_DAY, DEFAULT_BILL_START_DAY)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=28, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(CONF_OCTOPUS_IMPORT_RATES_ENTITY, description={"suggested_value": values.get(CONF_OCTOPUS_IMPORT_RATES_ENTITY)}): selector.TextSelector(),
            vol.Optional(CONF_OCTOPUS_EXPORT_RATES_ENTITY, description={"suggested_value": values.get(CONF_OCTOPUS_EXPORT_RATES_ENTITY)}): selector.TextSelector(),
            vol.Optional(CONF_OCTOPUS_IMPORT_CONSUMPTION_SENSOR, description={"suggested_value": values.get(CONF_OCTOPUS_IMPORT_CONSUMPTION_SENSOR)}): selector.TextSelector(),
            vol.Optional(CONF_OCTOPUS_EXPORT_CONSUMPTION_SENSOR, description={"suggested_value": values.get(CONF_OCTOPUS_EXPORT_CONSUMPTION_SENSOR)}): selector.TextSelector(),
            vol.Optional(CONF_TARIFF_RATE_OVERRIDES, description={"suggested_value": values.get(CONF_TARIFF_RATE_OVERRIDES)}): selector.TextSelector(),
            vol.Optional(
                CONF_DATA_REPORT_TARGET,
                description={"suggested_value": values.get(CONF_DATA_REPORT_TARGET)},
            ): selector.TextSelector(),
            vol.Required(
                CONF_NOTIFY_MIN_LEVEL, default=values.get(CONF_NOTIFY_MIN_LEVEL, DEFAULT_NOTIFY_MIN_LEVEL)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value="report", label="Everything, reports included"),
                        selector.SelectOptionDict(value="info", label="Plans and alerts (hold weekly and monthly reports)"),
                        selector.SelectOptionDict(value="action", label="Action needed only (hold the rest)"),
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(CONF_QUIET_START, description={"suggested_value": values.get(CONF_QUIET_START)}): selector.TextSelector(),
            vol.Optional(CONF_QUIET_END, description={"suggested_value": values.get(CONF_QUIET_END)}): selector.TextSelector(),
            vol.Optional(CONF_MORNING_BRIEF_TIME, description={"suggested_value": values.get(CONF_MORNING_BRIEF_TIME)}): selector.TextSelector(),
            vol.Required(
                CONF_ENABLE_AI_WEEKLY_INSIGHT,
                default=values.get(CONF_ENABLE_AI_WEEKLY_INSIGHT, DEFAULT_ENABLE_AI_WEEKLY_INSIGHT),
            ): selector.BooleanSelector(),
        }
    )
    return vol.Schema(fields)


def _charge_schema(charges: list[dict[str, Any]], start: int, end: int) -> vol.Schema:
    """Build schema for tariff rows `start` to `end` (exclusive) from the charges list."""
    schema: dict[Any, Any] = {}
    for idx in range(start, end):
        entry = charges[idx]
        line = idx + 1
        schema[vol.Required(f"charge_{line}_price", default=float(entry["price"]))] = selector.NumberSelector(
            selector.NumberSelectorConfig(min=0, max=1000, step=0.01, mode=selector.NumberSelectorMode.BOX)
        )
        schema[vol.Required(f"charge_{line}_start", default=str(entry["startRange"]))] = _time_selector()
        schema[vol.Required(f"charge_{line}_end", default=str(entry["endRange"]))] = _time_selector()
        schema[vol.Required(f"charge_{line}_status", default=str(entry["status"]))] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=STATUS_OPTIONS)
        )
    return vol.Schema(schema)


def _flux_schema(flux_products: list[dict[str, Any]]) -> vol.Schema:
    """Build schema for the two Flux windows (index 0 = import, index 1 = export)."""
    return vol.Schema(
        {
            vol.Required("flux_1_start", default=str(flux_products[0]["startTime"])): _time_selector(),
            vol.Required("flux_1_end", default=str(flux_products[0]["endTime"])): _time_selector(),
            vol.Required("flux_1_target", default=int(flux_products[0]["targetSoc"])): selector.NumberSelector(
                selector.NumberSelectorConfig(min=20, max=100, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required("flux_2_start", default=str(flux_products[1]["startTime"])): _time_selector(),
            vol.Required("flux_2_end", default=str(flux_products[1]["endTime"])): _time_selector(),
            vol.Required("flux_2_target", default=int(flux_products[1]["targetSoc"])): selector.NumberSelector(
                selector.NumberSelectorConfig(min=20, max=100, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
        }
    )


async def _validate_input(hass: HomeAssistant, user_input: dict[str, Any], validate_login: bool = True) -> dict[str, str]:
    """Validate config form input. Returns a dict of field → error key (empty = valid).

    Checks that the SolarSynkV3 battery_soc and grid_pac entities exist, the weather and
    forecast entities exist, the notify service is registered, and (on initial setup only)
    that the Sunsynk API credentials are accepted.
    """
    errors: dict[str, str] = {}
    plant_id = str(user_input[CONF_PLANT_ID]).strip()
    inverter_serial = str(user_input[CONF_INVERTER_SERIAL]).strip()

    battery_soc_entity = f"sensor.solarsynkv3_{inverter_serial}_battery_soc"
    grid_pac_entity = f"sensor.solarsynkv3_{inverter_serial}_grid_pac"

    if not inverter_serial:
        errors[CONF_INVERTER_SERIAL] = "required"
    if not plant_id:
        errors[CONF_PLANT_ID] = "required"
    if hass.states.get(battery_soc_entity) is None:
        errors["base"] = "battery_soc_not_found"
    elif hass.states.get(grid_pac_entity) is None:
        errors["base"] = "grid_pac_not_found"

    if hass.states.get(user_input[CONF_WEATHER_ENTITY]) is None:
        errors[CONF_WEATHER_ENTITY] = "entity_not_found"
    if hass.states.get(user_input[CONF_SOLAR_FORECAST_SENSOR]) is None:
        errors[CONF_SOLAR_FORECAST_SENSOR] = "entity_not_found"

    notify_service = str(user_input[CONF_NOTIFY_SERVICE]).strip()
    if "." not in notify_service:
        errors[CONF_NOTIFY_SERVICE] = "invalid_service"
    else:
        domain, service = notify_service.split(".", 1)
        if not hass.services.has_service(domain, service):
            errors[CONF_NOTIFY_SERVICE] = "service_not_found"

    for name in (CONF_QUIET_START, CONF_QUIET_END, CONF_MORNING_BRIEF_TIME):
        value = str(user_input.get(name) or "").strip()
        if value and not valid_hhmm(value):
            errors[name] = "invalid_time"
    if bool(str(user_input.get(CONF_QUIET_START) or "").strip()) != bool(str(user_input.get(CONF_QUIET_END) or "").strip()):
        errors.setdefault(CONF_QUIET_END if not str(user_input.get(CONF_QUIET_END) or "").strip() else CONF_QUIET_START, "quiet_pair")

    if validate_login:
        try:
            client = SunsynkApiClient(
                async_get_clientsession(hass),
                str(user_input[CONF_USERNAME]),
                str(user_input[CONF_PASSWORD]),
            )
            await client.async_login()
        except Exception as err:
            _LOGGER.exception("Sunsynk login validation failed: %s", err)
            errors["base"] = "cannot_connect"
    return errors


class SunsynkOptimizerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _validate_input(self.hass, user_input, validate_login=True)
            if not errors:
                data = dict(user_input)
                data.setdefault(CONF_NOTIFY_TARGET, DEFAULT_NOTIFY_TARGET)
                data.setdefault(CONF_OPERATION_MODE, DEFAULT_OPERATION_MODE)
                data.setdefault(CONF_CHARGES, default_charges())
                data.setdefault(CONF_FLUX_PRODUCTS, default_flux_products())
                title = f"Sunsynk Optimizer ({user_input[CONF_PLANT_ID]})"
                return self.async_create_entry(title=title, data=data)

        return self.async_show_form(step_id="user", data_schema=_base_schema(user_input), errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return SunsynkOptimizerOptionsFlow(config_entry)


class SunsynkOptimizerOptionsFlow(config_entries.OptionsFlow):
    """Multi-step options flow: init → charges_1 → charges_2 → flux.

    Settings accumulate in self._working across steps and are saved as options
    on the final step, which triggers a config-entry reload.
    """

    def __init__(self, config_entry):
        self._working = merge_entry_data(dict(config_entry.data), dict(config_entry.options))

    async def async_step_init(self, user_input=None):
        """Step 1 of 4 — main settings (credentials excluded, all other fields)."""
        if user_input is not None:
            errors = await _validate_input(self.hass, user_input, validate_login=False)
            if not errors:
                # An emptied optional field is left out of user_input: drop it so "blank = off" sticks.
                for key in _base_schema(self._working, include_credentials=False).schema:
                    if isinstance(key, vol.Optional) and key.schema not in user_input:
                        self._working.pop(key.schema, None)
                self._working.update(user_input)
                self._working.setdefault(CONF_NOTIFY_TARGET, DEFAULT_NOTIFY_TARGET)
                self._working.setdefault(CONF_OPERATION_MODE, DEFAULT_OPERATION_MODE)
                return await self.async_step_charges_1()
            return self.async_show_form(step_id="init", data_schema=_base_schema(user_input, include_credentials=False), errors=errors)

        return self.async_show_form(step_id="init", data_schema=_base_schema(self._working, include_credentials=False))

    async def async_step_charges_1(self, user_input=None):
        """Step 2 of 4 — tariff rows 1–4 (import and export prices for the first four windows)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = self._save_charge_rows(user_input, 0, 4)
            if not errors:
                return await self.async_step_charges_2()
        return self.async_show_form(
            step_id="charges_1", data_schema=_charge_schema(self._working[CONF_CHARGES], 0, 4), errors=errors
        )

    async def async_step_charges_2(self, user_input=None):
        """Step 3 of 4 — tariff rows 5–8 (import and export prices for the remaining windows)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = self._save_charge_rows(user_input, 4, 8)
            if not errors:
                return await self.async_step_flux()
        return self.async_show_form(
            step_id="charges_2", data_schema=_charge_schema(self._working[CONF_CHARGES], 4, 8), errors=errors
        )

    async def async_step_flux(self, user_input=None):
        """Step 4 of 4 — baseline Flux 1 (import) and Flux 2 (export) windows."""
        errors: dict[str, str] = {}
        if user_input is not None:
            names = ("flux_1_start", "flux_1_end", "flux_2_start", "flux_2_end")
            errors = time_field_errors(
                {name: user_input[name] for name in names},
                (("flux_1_start", "flux_1_end"), ("flux_2_start", "flux_2_end")),
            )
            # Kept in the working copy (saved only on success) so the form re-shows what was typed.
            self._working[CONF_FLUX_PRODUCTS] = [
                {"provider": 2, "direction": 1, "startTime": user_input["flux_1_start"], "endTime": user_input["flux_1_end"], "targetSoc": int(user_input["flux_1_target"])},
                {"provider": 2, "direction": 0, "startTime": user_input["flux_2_start"], "endTime": user_input["flux_2_end"], "targetSoc": int(user_input["flux_2_target"])},
            ]
            if not errors:
                return self.async_create_entry(title="", data=self._working)
        return self.async_show_form(
            step_id="flux", data_schema=_flux_schema(self._working[CONF_FLUX_PRODUCTS]), errors=errors
        )

    def _save_charge_rows(self, user_input: dict[str, Any], start: int, end: int) -> dict[str, str]:
        """Write the numbered charge_N_* fields to self._working; returns form errors for bad times.

        The working copy is only saved on the last step, and a step with errors is re-shown.
        """
        charges = self._working[CONF_CHARGES]
        for idx in range(start, end):
            line = idx + 1
            charges[idx] = {
                "price": float(user_input[f"charge_{line}_price"]),
                "type": "3",
                "startRange": user_input[f"charge_{line}_start"],
                "endRange": user_input[f"charge_{line}_end"],
                "status": user_input[f"charge_{line}_status"],
            }
        return time_field_errors({
            f"charge_{idx + 1}_{part}": user_input[f"charge_{idx + 1}_{part}"]
            for idx in range(start, end) for part in ("start", "end")
        })
