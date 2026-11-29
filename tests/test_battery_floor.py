"""Phase 84: inverter low-battery floor review (read-only)."""

from __future__ import annotations

from conftest import _data_logger, _planning as planning

PRICES = {"day": 25.78, "offpeak": 15.56}


def test_floor_found_by_name_and_range():
    value, key, names = planning.battery_floor_soc({"batteryLowCap": "25", "batteryCap": "100", "other": 1})
    assert (value, key) == (25.0, "batteryLowCap") and names == ["batteryCap", "batteryLowCap"]


def test_floor_missing_lists_candidate_keys_only():
    value, key, names = planning.battery_floor_soc({"shutdownSoc": "10", "mode": "1"})
    assert value is None and key is None and names == ["shutdownSoc"]
    assert planning.battery_floor_soc({"batteryLowCap": "bad"})[0] is None
    assert planning.battery_floor_soc({"batteryLowCap": "250"})[0] is None
    assert planning.battery_floor_soc(None) == (None, None, [])


def test_saving_counts_floor_days_and_skips_away():
    days = [{"evening_soc": 25.0}] * 8 + [{"evening_soc": 60.0}] * 2 + [{"evening_soc": 25.0, "away": True}]
    out = planning.floor_saving_gbp(days, 25.0, 15, 10.0, PRICES)
    assert out["days"] == 10 and out["hit_days"] == 8
    per_day = 1.0 * (25.78 - 15.56 / planning.CHARGE_EFFICIENCY) / 100
    assert out["saving_gbp"] == round(8 * per_day, 2)


def test_saving_none_when_inputs_missing():
    days = [{"evening_soc": 25.0}]
    assert planning.floor_saving_gbp(days, None, 15, 10.0, PRICES)["saving_gbp"] is None
    assert planning.floor_saving_gbp(days, 25.0, 15, None, PRICES)["saving_gbp"] is None
    assert planning.floor_saving_gbp(days, 25.0, 15, 10.0, {"day": None, "offpeak": 15.0})["saving_gbp"] is None
    assert planning.floor_saving_gbp([], 25.0, 15, 10.0, PRICES) == {"days": 0, "hit_days": 0, "saving_gbp": 0.0}


def test_record_type_is_deduped():
    assert "battery_floor" in _data_logger.DataLogger._DEDUP_TYPES


# Phase 142: the planner follows the inverter's low-battery setting.


def test_planning_floors_follow_inverter_setting():
    assert planning.planning_floors(15.0) == (15, 20)
    assert planning.planning_floors(20) == (20, 25)
    assert planning.planning_floors(30.4) == (30, 35)


def test_planning_floors_fall_back_to_fixed_values():
    fixed = (planning.BATTERY_BOTTOM_SOC, planning.BATTERY_LOW_SOC)
    for bad in (None, "15", True, float("nan"), 5, 9.9, 61, 100):
        assert planning.planning_floors(bad) == fixed
    assert planning.planning_floors(planning.FLOOR_MIN_SOC) == (10, 15)


def test_bridge_and_adjustments_use_given_floor():
    assert planning.bridge_soc(3.0, 10.0) == 50
    assert planning.bridge_soc(3.0, 10.0, 15) == 45
    assert planning.apply_soc_adjustments(10, 0, 0) == 20
    assert planning.apply_soc_adjustments(10, 0, 0, 15, 20) == 15
    # The drain buffer keeps the estimated 06:00 SOC above the low mark.
    assert planning.apply_soc_adjustments(22, 5, 0) == 30
    assert planning.apply_soc_adjustments(22, 5, 0, 15, 20) == 27


def test_select_target_and_override_use_given_floor():
    kwargs = dict(
        is_full_day=False, low_solar_forecast_kwh=12.0, band="summer_like", hours_to_solar=6.0,
        avg_consumption_kw=0.5, battery_capacity_kwh=10.0,
    )
    default = planning.select_target_soc(**kwargs).target_soc
    lower = planning.select_target_soc(**kwargs, bottom_soc=15).target_soc
    assert default - lower == 5
    override = {"date": "2026-11-30", "soc": 5}
    assert planning.apply_user_override(50, override, "2026-11-30", 40.0) == (20, "set")
    assert planning.apply_user_override(50, override, "2026-11-30", 40.0, 15) == (15, "set")


def test_peak_cover_needs_less_with_lower_floor():
    args = (40.0, 10.6, 180, 0.2, 0.5, 5.0, 3.7, 2.0, 25.78, 35.99)
    default = planning.peak_cover_plan_split(*args)
    lower = planning.peak_cover_plan_split(*args, floor_soc=20)
    assert lower["required_soc"] < default["required_soc"]
