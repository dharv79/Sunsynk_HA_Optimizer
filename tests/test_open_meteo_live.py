"""Tests for phase 137: the Open-Meteo forecast live, Forecast.Solar as the fallback."""

from __future__ import annotations

import ast
import json
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "sunsynk_optimizer"


def _function_source(path: Path, name: str) -> str:
    for fn in ast.walk(ast.parse(path.read_text())):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name == name:
            return ast.unparse(fn)
    raise AssertionError(f"{name} not found in {path}")


def test_live_learned_open_meteo_drives(planning):
    out = planning.select_solar_forecast(True, 6.2, "learned", 5.0, 4.1)
    assert out == {"source": "open_meteo", "kwh": 6.2, "low_kwh": 5.0}


def test_low_solar_keeps_the_lower_of_raw_and_used(planning):
    # Rule 8: raw Forecast.Solar below Open-Meteo still decides the low-solar line.
    assert planning.select_solar_forecast(True, 3.0, "learned", 1.5, 1.2)["low_kwh"] == 1.5
    assert planning.select_solar_forecast(True, 1.0, "learned", 1.5, 1.2)["low_kwh"] == 1.0
    # No raw figure (tomorrow sensor missing): the used forecast alone.
    assert planning.select_solar_forecast(True, 2.4, "learned", None, None)["low_kwh"] == 2.4


def test_falls_back_to_forecast_solar(planning):
    expected = {"source": "forecast_solar", "kwh": 4.1, "low_kwh": 4.1}
    assert planning.select_solar_forecast(False, 6.2, "learned", 5.0, 4.1) == expected  # option off
    assert planning.select_solar_forecast(True, 6.2, "default", 5.0, 4.1) == expected  # nothing learned yet
    assert planning.select_solar_forecast(True, None, "unavailable", 5.0, 4.1) == expected  # fetch failed
    assert planning.select_solar_forecast(True, None, None, None, None) == {
        "source": "forecast_solar", "kwh": None, "low_kwh": None,
    }


def test_off_by_default_matches_the_old_rule(planning):
    # Option off: identical to min(raw, corrected) and the corrected forecast, as before phase 137.
    for raw, fs in ((5.0, 3.3), (2.0, 2.6), (0.8, 0.53)):
        out = planning.select_solar_forecast(False, 9.9, "learned", raw, fs)
        assert out["kwh"] == fs and out["low_kwh"] == round(min(raw, fs), 2)


def test_om_hourly_only_for_todays_open_meteo_plan(planning):
    plan = {"date": "2026-12-06", "forecast_source": "open_meteo", "om_hourly": {"9": 0.2, 10: 0.5, "x": 1, "12": None}}
    assert planning.om_hourly_for_today(plan, "2026-12-06") == {9: 0.2, 10: 0.5}
    assert planning.om_hourly_for_today(plan, "2026-12-07") is None
    assert planning.om_hourly_for_today({**plan, "forecast_source": "forecast_solar"}, "2026-12-06") is None
    assert planning.om_hourly_for_today({**plan, "om_hourly": {}}, "2026-12-06") is None
    assert planning.om_hourly_for_today(None, "2026-12-06") is None


def test_explain_plan_names_open_meteo(planning):
    plan = {
        "target_soc": 70, "target_soc_reason": "solar_bridge", "solar_forecast_kwh": 4.1, "raw_forecast_kwh": 5.0,
        "forecast_correction_factor": 0.82, "forecast_source": "open_meteo", "planning_forecast_kwh": 6.2,
    }
    text = " ".join(planning.explain_plan(plan))
    assert "6.2 kWh from Open-Meteo" in text and "Forecast.Solar 4.1 kWh" in text
    plain = " ".join(planning.explain_plan({**plan, "forecast_source": "forecast_solar"}))
    assert "Open-Meteo" not in plain and "raw 5.0 kWh x 0.82" in plain


def test_option_off_by_default_and_labelled():
    const = (PKG / "const.py").read_text()
    assert 'CONF_OPEN_METEO_LIVE = "open_meteo_live"' in const and "DEFAULT_OPEN_METEO_LIVE = False" in const
    assert "CONF_OPEN_METEO_LIVE" in (PKG / "config_flow.py").read_text()
    for name in ("strings.json", "translations/en.json"):
        assert json.dumps(json.loads((PKG / name).read_text())).count('"open_meteo_live"') == 2


def test_plan_logs_source_and_keeps_forecast_solar_for_learning():
    logger = (PKG / "data_logger.py").read_text()
    assert '"forecast_source"' in logger and '"planning_forecast_kwh"' in logger
    assert '"om_hourly"' not in logger  # state only, not logged
    plan = _function_source(PKG / "opt_overnight.py", "async_run_import_plan")
    # The correction learns from Forecast.Solar, so solar_forecast_kwh stays its corrected value.
    assert "'solar_forecast_kwh': solar_forecast_kwh" in plan
    assert "'forecast_source': chosen['source']" in plan
    assert "select_solar_forecast(" in plan and "band = forecast_band(planning_forecast_kwh)" in plan
    # Forecast.Solar shadows (weighted correction, quantiles) keep their own band.
    assert "weighted_forecast_correction(paired_days, now.date(), fs_band)" in plan
    # Hourly bridge and solar start from Open-Meteo when live; no Forecast.Solar factor on its hours.
    assert "om_fields.get('om_hourly') if om_live else self._get_hourly_forecast_kwh()" in plan
    assert "hourly_correction=1.0 if om_live else applied_correction" in plan
    assert "om_fields.get('om_solar_start') if om_live else None" in plan


def test_open_meteo_failure_never_stops_the_plan():
    plan = _function_source(PKG / "opt_overnight.py", "async_run_import_plan")
    assert "except Exception as exc:" in plan and "om_fields, om_record = ({'om_basis': 'unavailable'}, None)" in plan


def test_daytime_decisions_use_open_meteo_hourly_when_live():
    src = _function_source(PKG / "optimizer.py", "_hourly_or_synthetic_forecast")
    assert src.index("_om_hourly_today") < src.index("_get_hourly_forecast_kwh")
    helper = _function_source(PKG / "optimizer.py", "_om_hourly_today")
    assert "CONF_OPEN_METEO_LIVE" in helper and "om_hourly_for_today(" in helper
    spare = _function_source(PKG / "opt_daytime.py", "_refresh_spare_solar")
    assert "correction = 1.0 if om else" in spare


def test_full_charge_move_uses_open_meteo_tomorrow():
    src = _function_source(PKG / "opt_overnight.py", "async_recheck_full_charge_day")
    assert "if not sensor_id and (not om_live):" in src
    assert "self._async_om_predict(tomorrow_date)" in src and "select_solar_forecast(om_live" in src
    assert "['low_kwh']" in src
