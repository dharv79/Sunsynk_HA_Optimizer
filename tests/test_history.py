"""Phase 157: months of hourly history from Home Assistant's statistics, and the phase 153 saving on it."""

from datetime import date, timedelta, timezone
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "sunsynk_optimizer"
BUY = [(120, 300, 15.56), (960, 1140, 35.99), (300, 960, 25.78), (1140, 120, 25.78)]
SELL = [(120, 300, 4.54), (960, 1140, 29.18), (300, 960, 10.70), (1140, 120, 10.70)]


def _hours(value):
    return {h: value for h in range(24)}


def _day(load=0.7, pv=0.0, **extra):
    return {"load": [load] * 24, "pv": [pv] * 24, "import": [load] * 24, "export": [0.0] * 24, "soc_19": 50.0, **extra}


def _run(planning, day, **kw):
    return planning.day_strategies(day, planning.slot_prices(BUY), planning.slot_prices(SELL), 10.6, 20.0, 0.81, **kw)


def test_only_whole_days_are_kept(planning):
    load = {"2026-07-01": _hours(0.5), "2026-07-02": {h: 0.5 for h in range(23)}, "2026-07-03": _hours(0.5), "2026-07-04": _hours(0.5)}
    pv = {d: _hours(0.1) for d in load if d != "2026-07-03"}
    days = planning.history_days(load, pv, {"2026-07-01": {0: 1.0}}, {}, {"2026-07-01": {19: 44.0}}, {"2026-07-04"})
    assert list(days) == ["2026-07-01"]
    assert days["2026-07-01"]["import"] is None and days["2026-07-01"]["soc_19"] == 44.0


def _record(kind, day, hours=range(24), load=0.5, pv=None):
    rows = [{"hour": h, "soc": 60 if h == 19 else None, "grid_import_kwh": load, "load_kwh": load, "pv_kwh": pv} for h in hours]
    return {"type": kind, "date": day, "hourly": rows}


def _night_dark(rec):
    for row in rec["hourly"]:
        if 4 <= row["hour"] < 22:
            row["pv_kwh"] = 0.1
    return rec


def test_logged_days_fill_what_home_assistant_lacks(planning):
    ha = {d: _day(load=0.5) for d in ("2026-12-01", "2026-12-02", "2026-12-03")}
    records = [_night_dark(_record("hourly_day", "2026-12-01", load=0.51)), _night_dark(_record("hourly_day", "2026-11-30"))]
    days, sources = planning.join_history(ha, records, "2026-12-10")
    assert days["2026-12-01"]["load"] == [0.5] * 24  # Home Assistant's day wins
    assert days["2026-11-30"]["export"] is None and days["2026-11-30"]["pv"][23] == 0.0
    assert days["2026-11-30"]["soc_19"] == 60
    assert sources == {"ha_days": 3, "log_days": 1, "estimated_days": 0, "overlap_days": 1, "load_diff_pct": 2.0}


def test_logged_days_without_late_hours_are_part_estimated(planning):
    records = [_night_dark(_record("hourly_profile", f"2026-12-0{i}", range(22))) for i in (1, 2, 3, 4)]
    records.append(_night_dark(_record("hourly_day", "2026-12-04", load=0.5)))  # whole record beats the 22:00 one
    records += [_night_dark(_record("hourly_day", f"2026-12-0{i}", load=0.6)) for i in (5, 6)]
    days, sources = planning.join_history({}, records, "2026-12-10")
    assert days["2026-12-01"]["load"][22] == 0.6 and days["2026-12-01"]["import"] is None
    assert sources["estimated_days"] == 3 and sources["log_days"] == 6


def test_logged_days_skipped_gaps_and_today(planning):
    records = [_night_dark(_record("hourly_day", d)) for d in ("2026-12-01", "2026-12-02", "2026-12-03")]
    records.append(_night_dark(_record("hourly_profile", "2026-12-04", range(1, 22))))  # early hour missing
    records.append(_record("hourly_day", "2026-12-05"))  # daytime solar unread
    days, _ = planning.join_history({}, records, "2026-12-03", {"2026-12-01"})
    assert list(days) == ["2026-12-02"]
    days, _ = planning.join_history({}, records, "2026-12-10")
    assert "2026-12-04" not in days and "2026-12-05" not in days


def test_no_estimate_without_enough_whole_days(planning):
    days, sources = planning.join_history({}, [_night_dark(_record("hourly_profile", "2026-12-01", range(22)))], "2026-12-10")
    assert days == {} and sources["log_days"] == 0


def test_full_day_hours_adds_the_counter_head(planning):
    samples = [{"minute": 20, "soc": 50, "load_kwh": 0.2, "grid_import_kwh": 0.1, "pv_kwh": 0.0},
               {"minute": 50, "soc": 50, "load_kwh": 0.6, "grid_import_kwh": 0.3, "pv_kwh": 0.0}]
    assert planning.full_day_hours(samples)[0]["load_kwh"] == 0.6
    samples[0]["load_kwh"] = 14.0  # yesterday's figure, not reset yet
    assert planning.full_day_hours(samples)[0]["load_kwh"] is None


def test_mean_rows_by_local_hour(planning):
    tz = timezone(timedelta(hours=1))
    rows = [{"start": "2026-07-01T18:00:00+00:00", "mean": 40}, {"start": 1782932400000, "mean": 30.5}, {"start": "x", "mean": 1},
            {"start": "2026-07-01T20:00:00+00:00", "mean": None}]
    out = planning.stats_hourly_mean(rows, tz)
    assert out["2026-07-01"][19] == 40.0 and sum(len(v) for v in out.values()) == 2


def test_slot_prices_need_every_half_hour(planning):
    prices = planning.slot_prices(BUY)
    assert prices[4] == 15.56 and prices[33] == 35.99 and prices[0] == 25.78
    assert planning.slot_prices(BUY[:2]) is None


def test_winter_day_gains_from_selling_and_holding(planning):
    runs = _run(planning, _day())
    assert runs["sell"]["pence"] < runs["now"]["pence"]
    assert runs["hold"]["pence"] < runs["now"]["pence"]


def test_no_sale_when_peak_export_pays_less_than_the_evening(planning):
    buy, poor = planning.slot_prices(BUY), planning.slot_prices([(0, 1440, 10.0)])
    runs = planning.day_strategies(_day(), buy, poor, 10.6, 20.0, 0.81)
    assert runs["sell"]["pence"] >= runs["now"]["pence"]


def test_flat_day_cost_matches_hand_sum_without_a_battery(planning):
    runs = planning.day_strategies(_day(1.0), planning.slot_prices(BUY), planning.slot_prices(SELL), 0.0, 20.0)
    assert runs["now"]["pence"] == pytest.approx(3 * 15.56 + 3 * 35.99 + 18 * 25.78)
    assert runs["hold"]["out_kwh"] == 0


def test_wear_counts_against_extra_cycling(planning):
    cheap, dear = _run(planning, _day()), _run(planning, _day(), wear_pence=50.0)
    assert dear["now"]["out_kwh"] < cheap["now"]["out_kwh"]


def test_summary_by_month_and_missing_prices(planning):
    days = {(date(2026, 11, 29) + timedelta(days=i)).isoformat(): _day() for i in range(4)}
    buy, sell = planning.slot_prices(BUY), planning.slot_prices(SELL)
    s = planning.history_summary(days, buy, sell, 10.6, 20.0, 0.81, 5.0)
    assert [m["month"] for m in s["months"]] == ["2026-11", "2026-12"] and s["days"] == 4
    assert s["overall"]["best_gbp"] >= max(s["overall"]["sell_gbp"], s["overall"]["hold_gbp"])
    assert s["overall"]["actual_gbp"] == pytest.approx((3 * 15.56 + 3 * 35.99 + 18 * 25.78) * 0.7 / 100, abs=0.01)
    assert "a month" in planning.history_text(s)
    blank = planning.history_summary(days, None, sell, 10.6, 20.0)
    assert blank["overall"]["hold_gbp"] is None and blank["overall"]["load_kwh"] == 16.8
    assert "prices are missing" in planning.history_text(blank)


def test_hour_profile_splits_workdays_and_weekends(planning):
    days = {}
    for i in range(14):
        d = date(2026, 12, 1) + timedelta(days=i)
        days[d.isoformat()] = _day(1.0 if d.weekday() < 5 else 0.2)
    p = planning.hour_profile(days)
    assert p["workday"][7] == 1.0 and p["weekend"][7] == 0.2
    assert planning.hour_profile({})["workday"] is None


def test_peak_load_check_uses_earlier_days_only(planning):
    days = {}
    for i in range(60):
        d = date(2026, 10, 1) + timedelta(days=i)
        days[d.isoformat()] = _day(1.0 if d.weekday() < 5 else 0.5)
    c = planning.peak_load_check(days)
    assert c["days"] > 20 and c["day_type_mae_kwh"] == 0 and c["same_weekday_mae_kwh"] == 0 and c["recent_mae_kwh"] > 0
    assert planning.peak_load_check({})["recent_mae_kwh"] is None


def test_due_monthly(planning):
    assert planning.history_due(None, "2026-12-27") and planning.history_due("2026-11-27", "2026-12-27")
    assert not planning.history_due("2026-12-01", "2026-12-27")


def test_run_is_read_only():
    src = (PKG / "opt_shadow.py").read_text().split("async def async_run_load_history")[1].split("def _newsvendor_shadow")[0]
    assert "_async_post_with_status" not in src and "_async_write_setting" not in src and "async_push" not in src


def test_payback_cost_comes_from_the_options(planning):
    ledger = {f"2026-11-{d:02d}": [6.0, 2.0, "day"] for d in range(1, 11)}
    for blank in (None, 0, ""):
        s = planning.payback_summary(ledger, 10.0, "2026-11-12", blank)
        assert s["investment_gbp"] is None and s["percent"] is None and s["remaining_gbp"] is None and s["payback_date"] is None
        assert s["saved_gbp"] == 50.0 and s["per_day_gbp"] == 4.0
    assert planning.payback_summary(ledger, 10.0, "2026-11-12", "500")["percent"] == 10.0
    for name in ("sensor.py", "dashboard_installer.py", "planning/savings.py"):
        assert "9000" not in (PKG / name).read_text() and "9499" not in (PKG / name).read_text()
