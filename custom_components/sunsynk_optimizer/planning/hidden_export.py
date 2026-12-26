# Copyright 2026 Dave Harvey
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Why the smart meter records export the inverter doesn't see (phase 152). Pure, read-only.

The inverter holds its own grid reading at the Grid Trickle Feed value while the battery runs the
house. If that reading is a steady amount too high, the battery quietly exports the difference the
whole time. Comparing half-hours with no sun, split into "battery runs the house" and "grid runs the
house", separates that from spare solar and from short spikes when a big load switches off.
"""

from __future__ import annotations

from statistics import median
from typing import Any

HALF_HOURS = 48
HIDDEN_EXPORT_WINDOW_DAYS = 14
HIDDEN_EXPORT_MIN_DAYS = 3
HIDDEN_EXPORT_MIN_SLOTS = 20
HIDDEN_EXPORT_MIN_W = 20.0  # a half-hour counts as exporting (or importing) from here
HIDDEN_EXPORT_STEADY_SHARE = 0.75  # share of battery half-hours exporting for the cause to be a steady offset
HIDDEN_EXPORT_MAX_TRICKLE_W = 200  # above this a trickle feed is the wrong fix: check the CT clamp
HIDDEN_EXPORT_NOTIFY_W = 30  # smallest change to the setting worth a message
TRICKLE_TOLERANCE_W = 20.0

_BATTERY_MAX_IMPORT_KWH = 0.05  # per half-hour: the meter saw next to no import
_GRID_MIN_IMPORT_KWH = 0.1
_DARK_PV_KWH = 0.02  # an hour's solar at or below this is dark
_SEEN_EXPORT_KWH = 0.15  # the inverter itself reported exporting in this part of the day
_UNKNOWN_MAX_EXPORT_KWH = 0.25  # with no inverter figure, a bigger half-hour may be deliberate export
_SEGMENTS = (("00:00", 0), ("02:00", 4), ("05:00", 10), ("16:00", 32), ("19:00", 38), ("22:00", 44))


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _slots_ok(slots: Any) -> bool:
    return isinstance(slots, (list, tuple)) and len(slots) == HALF_HOURS and all(_num(v) is not None for v in slots)


def _inverter_export(snapshots: Any, idx: int) -> float | None:
    """kWh the inverter reported exporting in the part of the day holding half-hour ``idx``; None if unknown."""
    snaps = snapshots if isinstance(snapshots, dict) else {}
    for (start, first), (end, last) in zip(_SEGMENTS, _SEGMENTS[1:]):
        if first <= idx < last:
            before = 0.0 if first == 0 else _num((snaps.get(start) or {}).get("grid_export_kwh"))
            after = _num((snaps.get(end) or {}).get("grid_export_kwh"))
            return None if before is None or after is None or after < before else after - before
    return None


def hidden_export_slots(
    half_import: dict[str, Any],
    half_export: dict[str, Any],
    pv_by_date: dict[str, dict[int, float | None]],
    snapshots_by_date: dict[str, Any],
    since: str | None = None,
    window_days: int = HIDDEN_EXPORT_WINDOW_DAYS,
) -> list[dict[str, Any]]:
    """Dark half-hours of the latest ``window_days`` settled days: {date, idx, kind, net_w}.

    ``kind`` is "battery" (the meter saw next to no import, so the battery ran the house) or "grid"
    (it imported). ``net_w`` is meter export minus import, as average watts. Dark means 22:00-05:00, or
    an hour whose logged solar was about zero; an hour with unknown solar is left out, never guessed.
    Parts of the day where the inverter itself reported export are left out: that is not hidden.
    Only days after ``since`` (the date the trickle feed last changed) count.
    """
    dates = sorted(
        d for d in half_export
        if _slots_ok(half_export[d]) and _slots_ok(half_import.get(d)) and (since is None or d > since)
    )[-window_days:]
    out: list[dict[str, Any]] = []
    for day in dates:
        pv = pv_by_date.get(day) or {}
        for idx in range(HALF_HOURS):
            hour = idx // 2
            if 5 <= hour < 22:
                solar = _num(pv.get(hour))
                if solar is None or solar > _DARK_PV_KWH:
                    continue
            imported, exported = float(half_import[day][idx]), float(half_export[day][idx])
            seen = _inverter_export(snapshots_by_date.get(day), idx)
            if (seen is not None and seen > _SEEN_EXPORT_KWH) or (seen is None and exported > _UNKNOWN_MAX_EXPORT_KWH):
                continue
            if imported <= _BATTERY_MAX_IMPORT_KWH:
                kind = "battery"
            elif imported >= _GRID_MIN_IMPORT_KWH:
                kind = "grid"
            else:
                continue
            out.append({"date": day, "idx": idx, "kind": kind, "net_w": (exported - imported) * 2000.0,
                        "export_w": exported * 2000.0})
    return out


def hidden_export_diagnosis(slots: list[dict[str, Any]], trickle_w: float | None) -> dict[str, Any]:
    """Name the likely cause and, for a steady offset, the Grid Trickle Feed that would cancel it.

    ``verdict``: "not_enough_data"; "steady_offset" (nearly every battery half-hour exports);
    "trickle_too_high" (nearly every one imports, with a trickle feed set); "spikes" (only some
    export, so load changes, which a trickle feed doesn't fix); or "none". ``suggested_trickle_w`` is
    the current setting plus the median offset, to the nearest 10 W; None when the current setting is
    unknown, the cause is something else, or it would pass HIDDEN_EXPORT_MAX_TRICKLE_W.
    """
    battery = [s for s in slots if s["kind"] == "battery"]
    grid = [s["export_w"] for s in slots if s["kind"] == "grid"]
    nets = sorted(s["net_w"] for s in battery)
    days = len({s["date"] for s in battery})
    out: dict[str, Any] = {
        "verdict": "not_enough_data", "days": days, "battery_slots": len(battery), "grid_slots": len(grid),
        "battery_w": None, "battery_w_low": None, "battery_w_high": None, "exporting_share": None,
        "grid_w": round(median(grid)) if grid else None,
        "trickle_w": trickle_w, "suggested_trickle_w": None,
    }
    if days < HIDDEN_EXPORT_MIN_DAYS or len(nets) < HIDDEN_EXPORT_MIN_SLOTS:
        return out
    mid = median(nets)
    exporting = sum(n >= HIDDEN_EXPORT_MIN_W for n in nets) / len(nets)
    importing = sum(n <= -HIDDEN_EXPORT_MIN_W for n in nets) / len(nets)
    out.update(
        battery_w=round(mid), battery_w_low=round(nets[len(nets) // 4]), battery_w_high=round(nets[(3 * len(nets)) // 4]),
        exporting_share=round(exporting, 2),
    )
    if exporting >= HIDDEN_EXPORT_STEADY_SHARE:
        out["verdict"] = "steady_offset"
    elif trickle_w and importing >= HIDDEN_EXPORT_STEADY_SHARE:
        out["verdict"] = "trickle_too_high"
    else:
        mean = sum(nets) / len(nets)
        out["verdict"] = "spikes" if mean >= HIDDEN_EXPORT_MIN_W else "none"
        return out
    if trickle_w is not None:
        wanted = max(0, int(round((trickle_w + mid) / 10.0)) * 10)
        out["suggested_trickle_w"] = wanted if wanted <= HIDDEN_EXPORT_MAX_TRICKLE_W else None
    return out


def hidden_export_text(diag: Any) -> str | None:
    """One or two plain sentences on the likely cause; None when there is nothing useful to say."""
    if not isinstance(diag, dict):
        return None
    verdict, watts, wanted = diag.get("verdict"), diag.get("battery_w"), diag.get("suggested_trickle_w")
    if verdict == "steady_offset":
        text = f"The battery sends out about {watts} W whenever it runs the house, so the inverter's grid sensor looks slightly off."
        if wanted is not None:
            return f"{text} Setting Grid Trickle Feed to {wanted} W should stop it (now {diag['trickle_w']:g} W)."
        if diag.get("trickle_w") is not None:
            return f"{text} That is too much to correct with Grid Trickle Feed: check the CT clamp."
        return text
    if verdict == "trickle_too_high":
        text = f"The house now buys about {abs(watts)} W whenever the battery runs it."
        return text if wanted is None else f"{text} Lower Grid Trickle Feed to {wanted} W (now {diag['trickle_w']:g} W)."
    if verdict == "spikes":
        return "It comes in bursts, most likely when large appliances switch off. Changing Grid Trickle Feed won't fix that."
    return None


def hidden_export_notify_due(diag: dict[str, Any], notified: Any) -> bool:
    """Whether to message the user: a setting change worth making, once per current setting and verdict."""
    wanted, now = diag.get("suggested_trickle_w"), diag.get("trickle_w")
    if wanted is None or now is None or abs(wanted - now) < HIDDEN_EXPORT_NOTIFY_W:
        return False
    return notified != hidden_export_signature(diag)


def hidden_export_signature(diag: dict[str, Any]) -> str:
    return f"{diag.get('verdict')}@{diag.get('trickle_w')}"


def trickle_feed_update(previous: Any, watts: float | None, today: str) -> dict[str, Any]:
    """Track the inverter's Grid Trickle Feed: {w, since}. ``since`` is None until a change is seen."""
    prev = previous if isinstance(previous, dict) else {}
    if watts is None:
        return dict(prev)
    if prev.get("w") is None:
        return {"w": watts, "since": None}
    return dict(prev) if prev["w"] == watts else {"w": watts, "since": today}


def trickle_allowance(previous: Any, diag: dict[str, Any]) -> float:
    """Trickle feed (W) known to be justified, so the settings check doesn't flag it; kept until replaced."""
    if diag.get("suggested_trickle_w") is not None:
        return float(diag["suggested_trickle_w"])
    if diag.get("verdict") == "none" and diag.get("trickle_w") is not None:
        return float(diag["trickle_w"])
    return _num((previous or {}).get("allowed_trickle_w")) or 0.0
