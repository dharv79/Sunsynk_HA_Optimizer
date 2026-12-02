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


# Phase 143: the floor follows the timer slots too (with Use Timer on, a slot's SOC stops discharge).


def _slots(rows):
    """Settings dict for six slots: (start, soc, grid_charge)."""
    out = {"batteryLowCap": "15"}
    for n, (start, soc, grid) in enumerate(rows, start=1):
        out.update({f"sellTime{n}": start, f"cap{n}": str(soc), f"time{n}on": "true" if grid else "false"})
    return out


USER_SLOTS = [("00:00", 20, False), ("02:00", 100, True), ("05:00", 20, False),
              ("16:00", 85, False), ("16:15", 20, False), ("19:00", 20, False)]


def test_slot_floor_ignores_charge_peak_and_hold_slots():
    assert planning.slot_floor_soc(_slots(USER_SLOTS)) == 20
    rows = [("00:00", 15, False), ("02:00", 100, True), ("05:00", 92, False),
            ("16:00", 40, False), ("17:00", 35, False), ("19:00", 18, False)]
    assert planning.slot_floor_soc(_slots(rows)) == 18  # 92 = hold, 16:00-19:00 = optimiser's slots


def test_slot_floor_none_when_unreadable_or_no_discharge_slot():
    assert planning.slot_floor_soc(None) is None
    assert planning.slot_floor_soc({"batteryLowCap": "15"}) is None
    rows = [("00:00", 100, True), ("05:00", 92, False), ("16:00", 85, False),
            ("16:15", 70, False), ("17:00", 80, False), ("18:00", 90, False)]
    assert planning.slot_floor_soc(_slots(rows)) is None


def test_effective_floor_takes_the_higher_setting():
    parts = planning.effective_floor_soc(_slots(USER_SLOTS))
    assert parts == {"floor": 20.0, "low_batt_soc": 15.0, "slot_floor_soc": 20}
    lower = [(t, 15 if s == 20 else s, g) for t, s, g in USER_SLOTS]
    assert planning.effective_floor_soc(_slots(lower))["floor"] == 15.0
    higher_low = dict(_slots(lower), batteryLowCap="25")
    assert planning.effective_floor_soc(higher_low)["floor"] == 25.0


def test_effective_floor_falls_back_to_either_part():
    assert planning.effective_floor_soc({"batteryLowCap": "15"}) == {"floor": 15.0, "low_batt_soc": 15.0, "slot_floor_soc": None}
    no_low = {k: v for k, v in _slots(USER_SLOTS).items() if k != "batteryLowCap"}
    assert planning.effective_floor_soc(no_low)["floor"] == 20.0
    assert planning.effective_floor_soc(None) == {"floor": None, "low_batt_soc": None, "slot_floor_soc": None}
    assert planning.planning_floors(planning.effective_floor_soc(_slots(USER_SLOTS))["floor"]) == (20, 25)


# Phase 144: the real cloud layout, and re-applying Low Batt to the filler slots after a Flux push.

CLOUD_SLOTS = [("02:00", 100, False), ("05:00", 20, False), ("16:00", 85, False),
               ("16:15", 20, False), ("16:20", 20, False), ("16:25", 20, False)]
PUSHED = [{"direction": 1, "startTime": "02:00", "endTime": "05:00", "targetSoc": 100},
          {"direction": 0, "startTime": "16:00", "endTime": "16:15", "targetSoc": 85}]


def test_slot_floor_counts_slot_running_past_peak():
    rows = [(t, 15 if t == "05:00" else s, g) for t, s, g in CLOUD_SLOTS]
    assert planning.slot_floor_soc(_slots(rows)) == 20  # 16:25 -> 02:00 is the overnight slot
    rows = [(t, 15 if s == 20 else s, g) for t, s, g in CLOUD_SLOTS]
    assert planning.slot_floor_soc(_slots(rows)) == 15


def test_slot_floor_writes_lower_filler_slots_to_low_batt():
    out = planning.slot_floor_writes(_slots(CLOUD_SLOTS), PUSHED)
    assert out == {"reason": "ok", "low_batt_soc": 15.0, "writes": {"cap2": 15, "cap4": 15, "cap5": 15, "cap6": 15}}
    assert planning.slot_floor_writes(_slots(CLOUD_SLOTS), PUSHED, held_slot=2)["writes"] == {"cap4": 15, "cap5": 15, "cap6": 15}


def test_slot_floor_writes_leaves_low_raised_and_flux_slots():
    rows = [("02:00", 100, False), ("05:00", 15, False), ("16:00", 40, False),
            ("16:15", 10, False), ("16:20", 70, False), ("16:25", 20, False)]
    pushed = [PUSHED[0], {"startTime": "16:00", "endTime": "16:15", "targetSoc": 40}]
    assert planning.slot_floor_writes(_slots(rows), pushed)["writes"] == {"cap6": 15}
    done = [(t, 15 if s == 20 else s, g) for t, s, g in CLOUD_SLOTS]
    assert planning.slot_floor_writes(_slots(done), PUSHED) == {"reason": "ok", "low_batt_soc": 15.0, "writes": {}}


def test_slot_floor_writes_nothing_without_safe_inputs():
    settings = _slots(CLOUD_SLOTS)
    assert planning.slot_floor_writes(settings, [])["reason"] == "no_push"
    assert planning.slot_floor_writes(settings, None)["writes"] == {}
    stale = [PUSHED[0], {"startTime": "13:30", "endTime": "16:00", "targetSoc": 76}]
    assert planning.slot_floor_writes(settings, stale) == {"reason": "not_applied", "low_batt_soc": 15.0, "writes": {}}
    for low in ("bad", "5", "70"):
        assert planning.slot_floor_writes(dict(settings, batteryLowCap=low), PUSHED)["reason"] == "no_low_batt"
    assert planning.slot_floor_writes({"batteryLowCap": "15"}, PUSHED)["reason"] == "no_slots"


# Phase 145: a slot-floor write only counts once it reads back (the cloud accepted writes but kept 20%).


def test_slot_floor_readback_detects_discarded_write():
    writes = {"cap2": 15, "cap4": 15}
    kept = planning.slot_floor_readback(_slots(CLOUD_SLOTS), writes)
    assert kept == {"applied": False, "caps": {"cap2": 20, "cap4": 20}}
    done = [(t, 15 if s == 20 else s, g) for t, s, g in CLOUD_SLOTS]
    assert planning.slot_floor_readback(_slots(done), writes) == {"applied": True, "caps": {"cap2": 15, "cap4": 15}}
    assert planning.slot_floor_readback(None, writes) is None
    assert planning.slot_floor_readback({"cap2": "15"}, writes)["applied"] is False


def test_slot_floor_live_defaults_off():
    import sys
    assert sys.modules["sunsynk_optimizer.const"].DEFAULT_SLOT_FLOOR_LIVE is False
