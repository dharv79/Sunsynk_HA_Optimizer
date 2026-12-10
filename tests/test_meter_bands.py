"""Phase 146: smart-meter kWh by Flux band, and export the inverter didn't see."""

from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "sunsynk_optimizer"

# Flux-style bands (minutes, p/kWh): night 02-05, peak 16-19, day otherwise.
EXPORT_BANDS = [(120, 300, 4.54), (960, 1140, 29.18), (300, 960, 10.70), (1140, 120, 10.70)]


def _slots(value=0.0):
    return [value] * 48


def test_flux_band_name_edges(planning):
    assert planning.flux_band_name(119) == "day"
    assert planning.flux_band_name(120) == "night"
    assert planning.flux_band_name(299) == "night"
    assert planning.flux_band_name(300) == "day"
    assert planning.flux_band_name(960) == "peak"
    assert planning.flux_band_name(1139) == "peak"
    assert planning.flux_band_name(1140) == "day"


def test_split_counts_each_band_and_prices_it(planning):
    slots = _slots()
    slots[5] = 1.0   # 02:30 night
    slots[24] = 2.0  # 12:00 day
    slots[33] = 0.5  # 16:30 peak
    slots[46] = 1.0  # 23:00 day
    r = planning.meter_band_split(slots, EXPORT_BANDS)
    assert r["kwh"] == {"night": 1.0, "day": 3.0, "peak": 0.5}
    assert r["total_kwh"] == 4.5
    assert r["gbp"] == {"night": 0.05, "day": 0.32, "peak": 0.15}


def test_split_without_prices_or_with_bad_slots(planning):
    assert planning.meter_band_split(_slots(0.1))["gbp"] is None
    assert planning.meter_band_split([0.1] * 47) is None
    assert planning.meter_band_split([0.1] * 47 + [None]) is None
    assert planning.meter_band_split(None) is None


def test_split_unpriced_slot_gives_no_gbp(planning):
    slots = _slots()
    slots[24] = 1.0
    assert planning.meter_band_split(slots, [(120, 300, 4.54)])["gbp"] is None


def test_unseen_export_is_meter_minus_inverter_never_negative(planning):
    assert planning.unseen_export_kwh({"meter_kwh": 3.2, "inverter_kwh": 0.0}) == 3.2
    assert planning.unseen_export_kwh({"meter_kwh": 1.0, "inverter_kwh": 1.4}) == 0.0
    assert planning.unseen_export_kwh({"meter_kwh": None, "inverter_kwh": 1.0}) is None
    assert planning.unseen_export_kwh(None) is None


def test_meter_bands_record(planning):
    rec = planning.meter_bands_record(
        "2026-12-02", _slots(0.5), _slots(0.1), None, EXPORT_BANDS, {"meter_kwh": 4.4, "inverter_kwh": 0.0}
    )
    assert rec["type"] == "meter_bands"
    assert rec["import"]["total_kwh"] == 24.0
    assert rec["export"]["kwh"]["night"] == 0.6
    assert rec["unseen_export_kwh"] == 4.4
    assert planning.meter_bands_record("2026-12-02", None, None) is None


def _rows(unseen, start=1):
    return [
        {"date": f"2026-12-{start + i:02d}", "unseen_kwh": u, "day_kwh": u, "day_gbp": round(u * 0.107, 2)}
        for i, u in enumerate(unseen)
    ]


def test_summary_alerts_over_threshold_in_the_latest_week(planning):
    s = planning.unseen_export_summary(_rows([9.0, 0.5, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]))
    assert s["days"] == 7 and s["from"] == "2026-12-02" and s["to"] == "2026-12-08"
    assert s["unseen_kwh"] == 6.5 and s["alert"] and s["due"]
    assert s["meter_day_export_kwh"] == 6.5


def test_summary_quiet_below_threshold_or_too_few_days(planning):
    assert not planning.unseen_export_summary(_rows([0.5] * 7))["alert"]
    assert not planning.unseen_export_summary(_rows([4.0, 4.0]))["alert"]
    assert planning.unseen_export_summary([{"date": "2026-12-01", "unseen_kwh": None}]) is None


def test_summary_notifies_at_most_weekly(planning):
    rows = _rows([2.0] * 7)
    # newest row is 2026-12-07
    assert not planning.unseen_export_summary(rows, last_alerted="2026-12-01")["due"]
    assert planning.unseen_export_summary(rows, last_alerted="2026-11-30")["due"]
    assert planning.unseen_export_summary(rows, last_alerted="junk")["due"]


def test_standing_charge_default_from_latest_bill(planning):
    assert planning.TARIFF_STANDING_P_PER_DAY == 56.61


def test_capture_reports_bands_and_persists_alert_date():
    capture = (PKG / "opt_capture.py").read_text()
    assert "await self._async_report_meter_bands(half_import, half_export, export_recon, new_dates)" in capture
    assert 'unseen_export_alerted=summary["to"]' in capture
    assert '"Sunsynk Meter Bands"' in capture
    assert "unseen_export_alerted: str | None = None" in (PKG / "coordinator.py").read_text()
