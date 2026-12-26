"""Phase 152: day buffers survive a restart, and why the meter sees export the inverter doesn't."""

from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "sunsynk_optimizer"
DARK = {h: 0.0 for h in range(24)}
SNAPS = {t: {"grid_export_kwh": 0.0} for t in ("02:00", "05:00", "16:00", "19:00", "22:00")}


def _days(n, export_w=0.0, import_w=0.0, house_w=600.0, battery=range(32, 44)):
    """n days: grid runs the house except in the ``battery`` half-hours, which export/import steadily."""
    imp, exp = {}, {}
    for i in range(n):
        day = f"2026-12-{i + 1:02d}"
        imp[day] = [import_w / 2000 if s in battery else house_w / 2000 for s in range(48)]
        exp[day] = [export_w / 2000 if s in battery else 0.0 for s in range(48)]
    return imp, exp


def _diagnose(planning, imp, exp, trickle=0.0, pv=None, snaps=None, since=None):
    slots = planning.hidden_export_slots(
        imp, exp, {d: (DARK if pv is None else pv) for d in exp}, {d: (SNAPS if snaps is None else snaps) for d in exp}, since
    )
    return planning.hidden_export_diagnosis(slots, trickle)


# ---- restart -------------------------------------------------------------------------------------

def test_restore_keeps_only_todays_buffers(planning):
    stored = {
        "hourly": {"date": "2026-12-27", "samples": [{"minute": 5}]}, "over_limit": {"date": "2026-12-26", "kwh": {}},
        "clipped": {}, "derated": None, "other": {"date": "2026-12-27"},
    }
    assert planning.restore_day_buffers(stored, "2026-12-27") == {"hourly": stored["hourly"]}
    assert planning.restore_day_buffers(None, "2026-12-27") == {}


def test_profile_does_not_credit_a_long_gap_to_one_hour(planning):
    def s(minute, load):
        return {"minute": minute, "soc": 50, "grid_import_kwh": 0.0, "load_kwh": load}

    short = planning.hourly_profile([s(600, 1.0), s(690, 2.0)])
    assert short[0]["load_kwh"] == 1.0
    rows = {r["hour"]: r for r in planning.hourly_profile([s(600, 1.0), s(630, 1.5), s(900, 6.0), s(930, 6.4)])}
    assert rows[10]["load_kwh"] == 0.5 and rows[15]["load_kwh"] == 0.4


def test_buffers_are_saved_on_the_tick_and_restored_before_listeners():
    daytime = (PKG / "opt_daytime.py").read_text()
    tick = daytime.split("async def _async_periodic_flux2_check")[1].split("async def ")[0]
    assert "self._save_day_buffers()" in tick
    optimizer = (PKG / "optimizer.py").read_text()
    setup = optimizer.split("async def async_setup")[1].split("async def ")[0]
    assert setup.index("_restore_day_buffers()") < setup.index("async_track_time_change")
    assert "_save_day_buffers(persist=False)" in optimizer.split("async def async_shutdown")[1].split("def ")[0]


def test_every_buffer_key_is_an_optimizer_attribute(planning):
    source = (PKG / "optimizer.py").read_text()
    for key in planning.DAY_BUFFER_KEYS:
        assert f"self._{key}: dict[str, Any] = {{}}" in source


# ---- hidden export -------------------------------------------------------------------------------

def test_steady_offset_suggests_the_trickle_feed(planning):
    d = _diagnose(planning, *_days(5, export_w=130))
    assert d["verdict"] == "steady_offset" and d["battery_w"] == 130 and d["grid_w"] == 0
    assert d["suggested_trickle_w"] == 130 and d["days"] == 5
    assert "130 W" in planning.hidden_export_text(d)


def test_suggestion_adds_to_the_current_setting(planning):
    assert _diagnose(planning, *_days(5, export_w=52), trickle=100.0)["suggested_trickle_w"] == 150


def test_overshoot_suggests_a_lower_setting(planning):
    d = _diagnose(planning, *_days(5, import_w=60), trickle=150.0)
    assert d["verdict"] == "trickle_too_high" and d["suggested_trickle_w"] == 90
    assert "Lower" in planning.hidden_export_text(d)
    assert _diagnose(planning, *_days(5, import_w=60), trickle=0.0)["verdict"] == "none"


def test_too_big_or_unknown_setting_gives_no_suggestion(planning):
    big = _diagnose(planning, *_days(5, export_w=300))
    assert big["verdict"] == "steady_offset" and big["suggested_trickle_w"] is None
    assert "CT clamp" in planning.hidden_export_text(big)
    unknown = _diagnose(planning, *_days(5, export_w=130), trickle=None)
    assert unknown["suggested_trickle_w"] is None and "CT clamp" not in planning.hidden_export_text(unknown)


def test_bursts_are_not_a_steady_offset(planning):
    imp, exp = _days(6)
    for day in exp:
        for s in range(32, 44, 3):
            exp[day][s] = 0.2
    d = _diagnose(planning, imp, exp)
    assert d["verdict"] == "spikes" and d["suggested_trickle_w"] is None


def test_no_export_is_none(planning):
    d = _diagnose(planning, *_days(5))
    assert d["verdict"] == "none" and planning.hidden_export_text(d) is None


def test_too_little_data(planning):
    assert _diagnose(planning, *_days(2, export_w=130))["verdict"] == "not_enough_data"
    assert planning.hidden_export_diagnosis([], 0.0)["verdict"] == "not_enough_data"


def test_sunny_unknown_and_deliberate_export_left_out(planning):
    imp, exp = _days(5, export_w=130)
    assert _diagnose(planning, imp, exp, pv={h: 0.5 for h in range(24)})["battery_slots"] == 0
    assert _diagnose(planning, imp, exp, pv={})["battery_slots"] == 0  # unknown solar is never read as dark
    sold = {**SNAPS, "19:00": {"grid_export_kwh": 1.8}, "22:00": {"grid_export_kwh": 1.8}}
    assert _diagnose(planning, imp, exp, snaps=sold)["battery_slots"] == 5 * 6  # 16:00-19:00 dropped, 19:00-22:00 kept


def test_night_needs_no_solar_reading_and_bad_days_are_skipped(planning):
    imp, exp = _days(5, export_w=100, battery=range(0, 4))
    exp["2026-12-05"] = [0.1] * 47
    assert _diagnose(planning, imp, exp, pv={})["battery_slots"] == 4 * 4


def test_only_days_after_a_setting_change_count(planning):
    assert _diagnose(planning, *_days(9, export_w=130), since="2026-12-04")["days"] == 5


def test_trickle_tracking(planning):
    first = planning.trickle_feed_update({}, 0.0, "2026-12-27")
    assert first == {"w": 0.0, "since": None}
    assert planning.trickle_feed_update(first, None, "2026-12-28") == first
    assert planning.trickle_feed_update(first, 0.0, "2026-12-28") == first
    assert planning.trickle_feed_update(first, 100.0, "2026-12-29") == {"w": 100.0, "since": "2026-12-29"}


def test_notify_once_per_setting(planning):
    d = _diagnose(planning, *_days(5, export_w=130))
    assert planning.hidden_export_notify_due(d, None)
    assert not planning.hidden_export_notify_due(d, planning.hidden_export_signature(d))
    assert not planning.hidden_export_notify_due(_diagnose(planning, *_days(5, export_w=22)), None)  # too small


def test_allowance_stops_the_settings_check_flagging_a_justified_feed(planning):
    d = _diagnose(planning, *_days(5, export_w=130))
    allowed = planning.trickle_allowance({}, d)
    assert allowed == 130.0
    waiting = _diagnose(planning, *_days(1), trickle=130.0)
    assert planning.trickle_allowance({"allowed_trickle_w": allowed}, waiting) == 130.0
    limit = {"max_trickle_w": allowed + planning.TRICKLE_TOLERANCE_W}
    assert planning.settings_efficiency_flags({"zeroExportPower": "130"}, limit) == []
    assert planning.settings_efficiency_flags({"zeroExportPower": "200"}, limit)
    assert planning.trickle_allowance({}, waiting) == 0.0
