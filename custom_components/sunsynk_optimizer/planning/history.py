# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Months of hourly history from Home Assistant's own statistics (phase 157). Pure, read-only.

Sizes phase 153 (hold the battery all day and sell the evening reserve at peak) on every whole day Home
Assistant remembers, at today's prices, and describes the house load by month and hour. Nothing here
feeds a live decision.
"""

from __future__ import annotations

from datetime import date, datetime, timezone, tzinfo
from math import sqrt
from statistics import mean, median
from typing import Any

from .core import CHARGE_EFFICIENCY, ROUND_TRIP_EFFICIENCY, _is_number, price_at, round_or_none
from .load import hourly_profile

HISTORY_DAYS = 400
HISTORY_RERUN_DAYS = 30
HISTORY_OUTPUT_KW = 3.6  # inverter limit, both ways
HISTORY_SELL_FLOOR_SOC = 25  # phase 153's default: never sell below this
HISTORY_PROFILE_DAYS = 90

_NIGHT = range(4, 10)  # half-hours 02:00-05:00
_DAY_HOLD = range(10, 32)  # 05:00-16:00
_PEAK = range(32, 38)  # 16:00-19:00
_ORDER = (*range(4, 48), *range(0, 4))  # a day runs 02:00 to 02:00, one cheap window to the next
_TARGET_STEPS = 10
_DARK_HOURS = frozenset((0, 1, 2, 3, 22, 23))  # no solar in these, so an unread solar hour is 0
_UNLOGGED_HOURS = frozenset((22, 23))  # the 22:00 record stops here
_MIN_TYPICAL_DAYS = 3


def stats_hourly_mean(rows: list[dict[str, Any]], tz: tzinfo) -> dict[str, dict[int, float]]:
    """{date: {local hour: mean}} from HA statistics rows ({"start", "mean"}); unusable rows are left out."""
    out: dict[str, dict[int, float]] = {}
    for row in rows or []:
        start, value = row.get("start"), row.get("mean")
        if not _is_number(value):
            continue
        if isinstance(start, (int, float)) and not isinstance(start, bool):
            when = datetime.fromtimestamp(start / 1000 if start > 1e11 else start, tz=timezone.utc)
        elif isinstance(start, datetime):
            when = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        else:
            try:
                when = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
            except ValueError:
                continue
            when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        local = when.astimezone(tz)
        out.setdefault(local.date().isoformat(), {})[local.hour] = float(value)
    return out


def history_days(
    load: dict[str, dict[int, float]], pv: dict[str, dict[int, float]],
    grid_import: dict[str, dict[int, float]], grid_export: dict[str, dict[int, float]],
    soc: dict[str, dict[int, float]], skip_dates: set[str] | frozenset[str] = frozenset(),
) -> dict[str, dict[str, Any]]:
    """Whole days only: {date: {load, pv: 24 kWh; import, export: 24 kWh or None; soc_19}}.

    A day with any hour of load or solar missing is left out (Home Assistant was off, or the clocks
    changed), as are ``skip_dates``. Missing grid or SOC hours only blank those fields.
    """
    def _full(source: dict[str, dict[int, float]], day: str) -> list[float] | None:
        hours = source.get(day) or {}
        return [hours[h] for h in range(24)] if all(h in hours for h in range(24)) else None

    out: dict[str, dict[str, Any]] = {}
    for day in sorted(load):
        used, solar = _full(load, day), _full(pv, day)
        if used is None or solar is None or day in skip_dates or sum(used) <= 0:
            continue
        out[day] = {
            "load": used, "pv": solar, "import": _full(grid_import, day), "export": _full(grid_export, day),
            "soc_19": (soc.get(day) or {}).get(19),
        }
    return out


def full_day_hours(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``hourly_profile`` of a whole day's samples (phase 159), plus what the day counters already held
    at the first sample, when that was before 01:00 and the counter had started again from zero."""
    ordered = sorted((s for s in samples if _is_number(s.get("minute"))), key=lambda s: s["minute"])
    rows = hourly_profile(ordered)
    if len(ordered) > 1 and ordered[0]["minute"] < 60 and rows:
        for key in ("load_kwh", "grid_import_kwh"):
            first, second = ordered[0].get(key), ordered[1].get(key)
            if _is_number(first) and _is_number(second) and 0 <= first <= second and rows[0][key] is not None:
                rows[0][key] = round(rows[0][key] + first, 3)
    return rows


def _logged_rows(records: list[dict[str, Any]], before: str, skip: set[str] | frozenset[str]) -> dict[str, dict[int, dict]]:
    """{date: {hour: row}} from our own log; the whole-day record wins over the 22:00 one."""
    out: dict[str, dict[int, dict]] = {}
    for kind in ("hourly_profile", "hourly_day"):
        for rec in records:
            day = str(rec.get("date") or "")
            if rec.get("type") == kind and day and day < before and day not in skip:
                out[day] = {int(h["hour"]): h for h in rec.get("hourly") or [] if _is_number(h.get("hour"))}
    return out


def join_history(
    ha_days: dict[str, dict[str, Any]], records: list[dict[str, Any]], before: str,
    skip: set[str] | frozenset[str] = frozenset(),
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """(days, sources): Home Assistant's whole days plus the integration's own logged days (phase 159).

    Home Assistant's day wins; hours are never mixed within a day. A logged day without 22:00-24:00 gets
    the typical load for those hours, from the days that have them, and is counted as part-estimated.
    Logged days have no export, and a part-estimated one no import either.
    """
    logged = _logged_rows(records, before, skip)

    def _values(rows: dict[int, dict], key: str, dark_zero: bool = False) -> list[float | None]:
        out = [(rows.get(h) or {}).get(key) for h in range(24)]
        return [0.0 if v is None and dark_zero and h in _DARK_HOURS else v for h, v in enumerate(out)]

    loads = {day: _values(rows, "load_kwh") for day, rows in logged.items()}
    known = [d["load"] for d in ha_days.values()] + [v for v in loads.values() if None not in v]
    typical = {h: median(v[h] for v in known) for h in _UNLOGGED_HOURS} if len(known) >= _MIN_TYPICAL_DAYS else {}

    ours: dict[str, dict[str, Any]] = {}
    estimated: set[str] = set()
    for day, rows in logged.items():
        load, solar = loads[day], _values(rows, "pv_kwh", dark_zero=True)
        missing = {h for h in range(24) if load[h] is None}
        if missing and typical and missing <= _UNLOGGED_HOURS:
            load = [typical[h] if h in missing else v for h, v in enumerate(load)]
            estimated.add(day)
        if None in load or None in solar or sum(load) <= 0:
            continue
        imported = _values(rows, "grid_import_kwh")
        ours[day] = {
            "load": load, "pv": solar, "import": None if None in imported else imported, "export": None,
            "soc_19": (rows.get(19) or {}).get("soc"),
        }

    both = [d for d in ours if d in ha_days and d not in estimated]
    gaps = [abs(sum(ours[d]["load"]) - sum(ha_days[d]["load"])) / sum(ha_days[d]["load"]) * 100 for d in both]
    added = [d for d in ours if d not in ha_days]
    return {**{d: ours[d] for d in added}, **ha_days}, {
        "ha_days": len(ha_days), "log_days": len(added), "estimated_days": len(estimated & set(added)),
        "overlap_days": len(both), "load_diff_pct": round(mean(gaps), 1) if gaps else None,
    }


def slot_prices(bands: list[tuple[int, int, float]]) -> list[float] | None:
    """48 half-hour prices (p/kWh) from tariff bands; None when any half-hour has no price."""
    prices = [price_at(bands, i * 30) for i in range(48)]
    return None if any(p is None for p in prices) else prices  # type: ignore[return-value]


def _run_day(
    load: list[float], pv: list[float], buy: list[float], sell: list[float], mode: str, target: float,
    usable: float, sell_floor: float, eta: float, output_kwh: float, top_up_pays: bool,
) -> tuple[float, float]:
    """(pence, kWh out of the battery) for one day, 02:00 to 02:00, starting and ending at the floor.

    What is left at the end is credited at what tonight's cheap charge would cost to put it there.
    """
    net = [(load[t // 2] - pv[t // 2]) / 2 for t in range(48)]
    peak_need = min(usable, sum(max(0.0, net[t]) for t in _PEAK) * 1.1 / eta + 0.05 * usable)
    energy = pence = out = 0.0
    for t in _ORDER:
        need, grid = net[t], net[t]
        if t in _NIGHT and energy < target:
            charge = min(output_kwh, (target - energy) / eta)
            energy += charge * eta
            grid = need + charge
        elif t in _NIGHT:
            pass  # at the target the grid runs the house until 05:00
        elif need <= 0:
            charge = min(-need, output_kwh, (usable - energy) / eta)
            energy += charge * eta
            grid = need + charge
        elif mode == "hold" and t in _DAY_HOLD:
            pass  # the grid runs the house; the battery waits for the peak
        elif mode != "hold" and 27 <= t < 32 and energy < peak_need and top_up_pays:
            charge = min(output_kwh, (peak_need - energy) / eta)  # peak cover's midday top-up
            energy += charge * eta
            grid = need + charge
        else:
            room = max(0.0, output_kwh - min(load[t // 2], pv[t // 2]) / 2)
            floor = peak_need if mode != "hold" and 18 <= t < 32 and energy >= peak_need else 0.0  # peak cover's hold
            used = min(need, room, max(0.0, energy - floor) * eta)
            energy -= used / eta
            out += used / eta
            grid = need - used
            if mode != "now" and t in _PEAK:
                rest = range(t + 1, _PEAK.stop)
                spare = (energy - sell_floor) * eta - sum(max(0.0, net[u]) for u in rest)
                later = sum(max(0.0, output_kwh - max(0.0, net[u])) for u in rest)
                sold = min(room - used, max(0.0, spare - later))  # as late as it still fits
                energy -= sold / eta
                out += sold / eta
                grid -= sold
        pence += grid * (buy[t] if grid > 0 else sell[t])
    return pence - energy / eta * buy[_NIGHT.start], out


def day_strategies(
    day: dict[str, Any], buy: list[float], sell: list[float], capacity_kwh: float, floor_soc: float,
    round_trip: float | None = None, wear_pence: float | None = None, output_kw: float = HISTORY_OUTPUT_KW,
) -> dict[str, dict[str, float]]:
    """{"now" | "sell" | "hold": {"pence", "out_kwh"}} for one history day.

    "now" follows today's rules (day use, then peak cover's hold and top-up); "sell" adds the late sale
    of what is spare before 19:00; "hold" keeps the battery for the peak all day, then sells. Each gets
    its own best overnight target, so a sunny day isn't charged to 100% in the model. The house load is
    known in advance here, so the savings are a ceiling.
    """
    eta = sqrt(round_trip if _is_number(round_trip) and 0.5 < round_trip <= 1 else ROUND_TRIP_EFFICIENCY)
    usable = max(0.0, capacity_kwh * (100.0 - floor_soc) / 100.0)
    sell_floor = capacity_kwh * max(0.0, HISTORY_SELL_FLOOR_SOC - floor_soc) / 100.0
    wear = wear_pence or 0.0
    top_up_pays = buy[_PEAK.start] > buy[27] / CHARGE_EFFICIENCY + wear
    out: dict[str, dict[str, float]] = {}
    for mode in ("now", "sell", "hold"):
        runs = [
            _run_day(day["load"], day["pv"], buy, sell, mode, usable * i / _TARGET_STEPS, usable, sell_floor, eta,
                     output_kw / 2, top_up_pays)
            for i in range(_TARGET_STEPS + 1)
        ]
        pence, kwh = min(runs, key=lambda r: r[0] + r[1] * wear)
        out[mode] = {"pence": pence, "out_kwh": kwh}
    return out


def _mean(values: list[Any], digits: int = 2) -> float | None:
    known = [float(v) for v in values if _is_number(v)]
    return round(mean(known), digits) if known else None


def history_summary(
    days: dict[str, dict[str, Any]], buy: list[float] | None, sell: list[float] | None, capacity_kwh: float,
    floor_soc: float, round_trip: float | None = None, wear_pence: float | None = None,
) -> dict[str, Any]:
    """Months of daily averages with the phase 153 savings (pounds a day, at today's prices), plus the overall figures.

    ``actual_gbp`` prices the logged grid use; ``model_gbp`` is today's rules in the model, so the gap
    between them shows how far to trust the savings. ``*_wear_gbp`` also counts battery wear when set.
    Without a full set of prices every pounds figure is None.
    """
    months: dict[str, list[dict[str, Any]]] = {}
    for day_str, day in sorted(days.items()):
        row: dict[str, Any] = {
            "load_kwh": sum(day["load"]), "pv_kwh": sum(day["pv"]), "peak_load_kwh": sum(day["load"][16:19]),
            "evening_load_kwh": sum(day["load"][19:24]) + sum(day["load"][0:2]),
            "import_kwh": None if day["import"] is None else sum(day["import"]),
            "export_kwh": None if day["export"] is None else sum(day["export"]), "soc_19": day["soc_19"],
        }
        if buy is not None and sell is not None:
            if day["import"] is not None and day["export"] is not None:
                row["actual_gbp"] = sum(
                    day["import"][h] * (buy[2 * h] + buy[2 * h + 1]) / 2 - day["export"][h] * (sell[2 * h] + sell[2 * h + 1]) / 2
                    for h in range(24)
                ) / 100
            runs = day_strategies(day, buy, sell, capacity_kwh, floor_soc, round_trip, wear_pence)
            now = runs["now"]
            row["model_gbp"] = now["pence"] / 100
            row["out_now_kwh"], row["out_hold_kwh"] = now["out_kwh"], runs["hold"]["out_kwh"]
            for mode in ("sell", "hold"):
                row[f"{mode}_gbp"] = (now["pence"] - runs[mode]["pence"]) / 100
                row[f"{mode}_wear_gbp"] = (
                    None if wear_pence is None
                    else row[f"{mode}_gbp"] + (now["out_kwh"] - runs[mode]["out_kwh"]) * wear_pence / 100
                )
            row["best_gbp"] = max(0.0, row["sell_gbp"], row["hold_gbp"])
            row["hold_best"] = row["hold_gbp"] > max(0.0, row["sell_gbp"])
        months.setdefault(day_str[:7], []).append(row)
    fields = (
        "load_kwh", "pv_kwh", "peak_load_kwh", "evening_load_kwh", "import_kwh", "export_kwh", "actual_gbp", "model_gbp",
        "sell_gbp", "hold_gbp", "best_gbp", "sell_wear_gbp", "hold_wear_gbp", "out_now_kwh", "out_hold_kwh",
    )
    out_months = [
        {
            "month": month, "days": len(rows), **{f: _mean([r.get(f) for r in rows]) for f in fields},
            "soc_19": _mean([r["soc_19"] for r in rows], 0), "hold_best_days": sum(bool(r.get("hold_best")) for r in rows),
        }
        for month, rows in months.items()
    ]
    every = [r for rows in months.values() for r in rows]
    return {
        "days": len(every), "from": min(days) if days else None, "to": max(days) if days else None,
        "overall": {f: _mean([r.get(f) for r in every]) for f in fields},
        "hold_best_days": sum(bool(r.get("hold_best")) for r in every),
        "months": out_months,
    }


def hour_profile(days: dict[str, dict[str, Any]], last: int = HISTORY_PROFILE_DAYS) -> dict[str, list[float] | None]:
    """Median house load (kWh) for each hour, workdays and weekends, over the latest ``last`` whole days."""
    out: dict[str, list[float] | None] = {}
    recent = sorted(days)[-last:]
    for name, weekend in (("workday", False), ("weekend", True)):
        rows = [days[d]["load"] for d in recent if (date.fromisoformat(d).weekday() >= 5) == weekend]
        out[name] = [round(median(r[h] for r in rows), 2) for h in range(24)] if rows else None
    return out


def peak_load_check(days: dict[str, dict[str, Any]], min_prior: int = 14) -> dict[str, Any]:
    """Walk-forward error (kWh) of three ways to predict the 16:00-19:00 load, each from earlier days only.

    "recent": median of the last 14 whole days. "day_type": median of the last 28 days' workdays or
    weekends. "same_weekday": median of the last 8 of that weekday. A longer history is only worth
    feeding to the live load profile if one of the last two beats the first.
    """
    order = sorted(days)
    peaks = {d: sum(days[d]["load"][16:19]) for d in order}
    errors: dict[str, list[float]] = {"recent": [], "day_type": [], "same_weekday": []}
    for i, day in enumerate(order):
        prior, weekday = order[:i], date.fromisoformat(day).weekday()
        kind = [d for d in prior[-28:] if (date.fromisoformat(d).weekday() >= 5) == (weekday >= 5)]
        same = [d for d in prior if date.fromisoformat(d).weekday() == weekday][-8:]
        if len(prior) < min_prior or len(kind) < 4 or len(same) < 4:
            continue
        for name, pool in (("recent", prior[-14:]), ("day_type", kind), ("same_weekday", same)):
            errors[name].append(abs(median(peaks[d] for d in pool) - peaks[day]))
    return {"days": len(errors["recent"]), **{f"{k}_mae_kwh": round_or_none(mean(v)) if v else None for k, v in errors.items()}}


def history_text(summary: dict[str, Any]) -> str:
    """The one message after a run, in plain words."""
    sources = summary.get("sources") or {}
    split = (
        f" {sources['ha_days']} came from Home Assistant and {sources['log_days']} from this integration's own log"
        f" ({sources['estimated_days']} with the last two hours estimated)."
        if sources.get("log_days") else ""
    )
    head = f"Read {summary['days']} whole days of hourly history ({summary['from']} to {summary['to']}).{split}"
    overall = summary.get("overall") or {}
    if overall.get("hold_gbp") is None:
        return f"{head} No savings worked out: some tariff prices are missing."

    def _month(key: str) -> str:
        value = overall[key] * 365 / 12
        return f"{'-' if value < 0 else ''}£{abs(value):.2f} a month"

    return (
        f"{head} At today's prices, selling what is spare before 19:00 would have saved about {_month('sell_gbp')}; "
        f"holding the battery all day and then selling, about {_month('hold_gbp')}; the better of the two each day, "
        f"{_month('best_gbp')}. These are upper limits. Nothing was changed."
    )


def history_due(last_run: Any, today: str, every_days: int = HISTORY_RERUN_DAYS) -> bool:
    """Whether to read the history again: never done, or at least ``every_days`` ago."""
    try:
        return (date.fromisoformat(today) - date.fromisoformat(str(last_run))).days >= every_days
    except ValueError:
        return True
