# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0


"""Weekly digest additions (phase 104): why the week cost what it did. Pure; reads logged records only."""

from __future__ import annotations

from typing import Any

from .core import IMPORT_CAUSES, _num
from .health import HEALTH_TAPER_TOLERANCE_PCT
from .kpis import KPI_SENSORS

DIGEST_MISS_PCT = 3.0  # a night this many points short of target counts as a miss (below the 5-point alert)

# Weekly twins of KPI_SENSORS: (sensor key, week_kpis field, name, unit). Plain measurements: a weekly total is not a resetting total.
WEEKLY_KPI_SENSORS = tuple(
    (key.replace("kpi_", "kpi_week_", 1), f"week_{field}", name.replace(" today", " last week"), unit)
    for key, field, name, unit, _kind in KPI_SENSORS
)


def _in_week(records: list[dict[str, Any]], rtype: str, start: str, end: str) -> list[dict[str, Any]]:
    """One record per date of `rtype` dated within [start, end] (the last logged wins)."""
    by_date = {
        str(r["date"]): r for r in records
        if r.get("type") == rtype and isinstance(r.get("date"), str) and start <= r["date"] <= end
    }
    return [by_date[d] for d in sorted(by_date)]


def weekly_import_causes(
    records: list[dict[str, Any]], paired_days: list[dict[str, Any]], start: str, end: str
) -> dict[str, Any] | None:
    """Grid import by cause over the week (phase 42 ledger): kWh, and £ at each day's own average price.

    A day's price is its settled import cost over its PAID import kWh (the day's grid import less its
    own free_event kWh, phase 129) — free-event import costs nothing, so it must not inflate or share in
    the average, and its own cause is never charged. £ covers only days with both cost and paid kWh and
    is None when none has. None overall when the ledger has no record in the week.
    """
    rows = _in_week(records, "import_causes", start, end)
    if not rows:
        return None
    cost = {d.get("date"): d for d in paired_days}
    kwh = {c: 0.0 for c in IMPORT_CAUSES}
    gbp = {c: 0.0 for c in IMPORT_CAUSES}
    priced = 0
    for row in rows:
        day = cost.get(row["date"]) or {}
        free_kwh = _num(row.get("free_event")) or 0.0
        spent, imported = _num(day.get("actual_import_cost_gbp")), _num(day.get("day_grid_import_kwh"))
        paid_kwh = None if imported is None else max(0.0, imported - free_kwh)
        price = spent / paid_kwh if spent is not None and paid_kwh else None
        priced += price is not None
        for cause in IMPORT_CAUSES:
            value = _num(row.get(cause)) or 0.0
            kwh[cause] += value
            if price is not None and cause != "free_event":
                gbp[cause] += value * price
    grid = [v for v in (_num(r.get("grid_import_kwh")) for r in rows) if v is not None]
    return {
        "days": len(rows),
        "kwh": {c: round(v, 2) for c, v in kwh.items() if v},
        "total_kwh": round(sum(kwh.values()), 2),
        "grid_import_kwh": round(sum(grid), 2) if grid else None,
        "gbp": {c: round(v, 2) for c, v in gbp.items() if kwh[c]} if priced else None,
        "priced_days": priced,
    }


def _small_taper_gap(row: dict[str, Any]) -> bool:
    """Phase 150: a small taper gap is the battery, not a fault; same tolerance as the health check (phase 134)."""
    return row.get("likely_cause") == "taper" and (_num(row.get("shortfall_pct")) or 0) <= HEALTH_TAPER_TOLERANCE_PCT


def weekly_charge_shortfalls(records: list[dict[str, Any]], start: str, end: str) -> dict[str, Any] | None:
    """Nights that missed the overnight charge target (phase 54 records); None when no night was logged."""
    rows = _in_week(records, "charge_outcome", start, end)
    if not rows:
        return None
    missed = [
        {
            "date": r["date"], "target_soc": r.get("target_soc"), "reached_soc": r.get("reached_soc"),
            "shortfall_pct": r["shortfall_pct"], "likely_cause": r.get("likely_cause"),
        }
        for r in rows
        if (_num(r.get("shortfall_pct")) or 0) > DIGEST_MISS_PCT
        and not _small_taper_gap(r)  # phase 150: the battery tapering at the top is not a miss
    ]
    gaps = [_num(r.get("shortfall_pct")) for r in rows if _num(r.get("shortfall_pct")) is not None]
    return {
        "nights": len(rows),
        "missed": missed,
        "worst_pct": max(gaps) if gaps else None,
        "causes": {c: sum(1 for m in missed if m["likely_cause"] == c) for c in sorted({m["likely_cause"] for m in missed if m["likely_cause"]})},
    }


def weekly_system_value(paired_days: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The week with solar and battery against with neither (phase 117); None when no day has both costs.

    Only days with both figures count, so the two totals always cover the same days.
    """
    rows = [
        (a, b) for d in paired_days
        if (a := _num(d.get("no_system_gbp"))) is not None and (b := _num(d.get("system_actual_gbp"))) is not None
    ]
    if not rows:
        return None
    without, actual = round(sum(a for a, _ in rows), 2), round(sum(b for _, b in rows), 2)
    return {"days": len(rows), "no_system_gbp": without, "actual_gbp": actual, "saving_gbp": round(without - actual, 2)}


def system_value_text(value: dict[str, Any] | None, total: dict[str, Any] | None = None) -> str:
    """One plain line for the weekly notification (plus the running total, phase 118); empty when there is no data."""
    if not value:
        return ""
    since = ""
    if total and total.get("days"):
        since = f" Saved in total since {total['since']}: £{total['saving_gbp']:.2f} over {total['days']} days."
    return (
        f"Without solar or battery your last {value['days']} days would have cost £{value['no_system_gbp']:.2f}. "
        f"You paid £{value['actual_gbp']:.2f}, so they saved £{value['saving_gbp']:.2f}. "
        "00:00-22:00 at your tariff rates; the house load priced as if it all came from the grid." + since
    )


def weekly_forecast_error(paired_days: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Raw against corrected solar forecast over the week's paired days (kWh); None with no complete day.

    Bias is forecast minus actual (positive = over-forecast). The corrected figure is the one the plan used.
    """
    rows = []
    for d in paired_days:
        actual, raw, corrected = _num(d.get("actual_solar_kwh")), _num(d.get("raw_forecast_kwh")), _num(d.get("solar_forecast_kwh"))
        if None not in (actual, raw, corrected):
            rows.append((raw - actual, corrected - actual))
    if not rows:
        return None
    n = len(rows)
    return {
        "days": n,
        "raw_mae_kwh": round(sum(abs(r) for r, _ in rows) / n, 2),
        "corrected_mae_kwh": round(sum(abs(c) for _, c in rows) / n, 2),
        "raw_bias_kwh": round(sum(r for r, _ in rows) / n, 2),
        "corrected_bias_kwh": round(sum(c for _, c in rows) / n, 2),
    }


def scorecard_verdicts(card: dict[str, dict[str, Any]] | None) -> dict[str, str]:
    """{feature: verdict} from a shadow_scorecard result."""
    return {name: str(s.get("verdict")) for name, s in (card or {}).items() if isinstance(s, dict)}


def verdict_changes(previous: dict[str, str] | None, current: dict[str, str]) -> list[dict[str, str]]:
    """Features whose verdict changed since `previous`. Empty on the first run (no baseline to compare)."""
    if not previous:
        return []
    return [
        {"feature": f, "from": previous[f], "to": v}
        for f, v in sorted(current.items())
        if f in previous and previous[f] != v
    ]


def weekly_kpi_values(record: dict[str, Any] | None) -> dict[str, float | None]:
    """Last week's KPI roll-up → {weekly sensor key: value}. Missing or non-numeric is None, never 0."""
    rec = record if isinstance(record, dict) else {}
    return {key: _num(rec.get(field)) for key, field, _name, _unit in WEEKLY_KPI_SENSORS}


def digest_text(digest: dict[str, Any] | None) -> str:
    """One plain sentence per available section, for the AI insight prompt. Empty when nothing is known."""
    d = digest or {}
    parts: list[str] = []
    causes = d.get("import_causes")
    if causes and causes.get("kwh"):
        top = sorted(causes["kwh"].items(), key=lambda kv: -kv[1])[:3]
        parts.append("Grid import by cause (kWh): " + ", ".join(f"{c.replace('_', ' ')} {v:g}" for c, v in top) + ".")
    charge = d.get("charge")
    if charge:
        parts.append(f"{len(charge['missed'])} of {charge['nights']} nights missed the charge target.")
    sv = system_value_text(d.get("system_value"))
    if sv:
        parts.append(sv)
    fc = d.get("forecast")
    if fc:
        parts.append(f"Solar forecast error: raw {fc['raw_mae_kwh']:g} kWh a day, corrected {fc['corrected_mae_kwh']:g} kWh.")
    trip = d.get("round_trip") or {}
    if trip.get("battery_eff") is not None:
        cold = (trip.get("cold") or {}).get("battery_eff")
        parts.append(
            f"Measured battery round trip {trip['battery_eff'] * 100:.1f}% (about {trip['ac_eff'] * 100:.0f}% at the AC side)"
            + (f", {cold * 100:.1f}% on cold days" if cold is not None else "") + "."
        )
    for change in d.get("shadow_changes") or []:
        parts.append(f"Shadow feature {change['feature']} went {change['from']} to {change['to']}.")
    return " ".join(parts)
