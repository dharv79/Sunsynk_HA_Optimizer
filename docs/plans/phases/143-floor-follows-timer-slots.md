# Phase 143: Planner floor follows the inverter's timer slots

Status: Done, merged (808a0558cd9e7334f6d7448d87563a1322c40253, PR #273), released in 2.3.18

## Why

Phase 142 read only Low Batt (`batteryLowCap`). With Use Timer on, each Time of Use slot's SOC is also where discharge stops in that slot. After the user set Low Batt to 15% (29/11/2026), the battery still stopped at 20% overnight and at midday on 30/11, because the discharge slots held 20%. The planner then assumed 5% (about 0.5 kWh) more usable battery than it got.

## Decisions

User request (01/12/2026): make the floor follow the slot values.

- **Floor:** the higher of Low Batt and the slot floor, since either stops the discharge.
- **Slot floor:** the highest SOC among slots with grid charge off that start outside 16:00-19:00 and hold at most `FLOOR_MAX_SOC` (60).
  - Grid-charge slots hold a charge target, not a floor.
  - Slots starting 16:00-19:00 are the optimiser's peak cover, export and trim slots.
  - A higher SOC is a temporary peak-cover hold or a free-event slot.
- **Free events:** the stored floor is not updated while an event holds the slots.
- **Fallback:** either part alone when the other can't be read; neither readable keeps the last stored value, then 20/25.
- **Read-only:** nothing is written.

## What

- **Planning:** `planning.slot_floor_soc` and `planning.effective_floor_soc` (`SLOT_FLOOR_SKIP_FROM_MINUTES`, `SLOT_FLOOR_SKIP_TO_MINUTES`) in `planning/battery.py`, using `tou_slots_from_settings`.
- **06:20 settings check and 22:00 floor review:** store `effective_floor_soc(...)["floor"]` via `_remember_inverter_floor`, which now skips while `_slots_held()`.
- **Logging:** the `battery_floor` record's `battery_floor_soc` is the effective floor; it adds `low_batt_soc` and `slot_floor_soc`, and `floor_key` reads `timer_slot` when the slots set it. The phase 84 saving now counts days that sat on the real floor.

## Correction

Phase 144 changed the 16:00-19:00 rule: a slot is skipped only when it lies wholly inside that window. Skipping by start time missed the 16:25 slot that runs to 02:00.

## Verification

- `tests/test_battery_floor.py`: slot floor skips charge, 16:00-19:00 and hold slots; unreadable slots give None; the higher setting wins; either part alone is used.
- Live: the next 22:00 `battery_floor` record shows `"battery_floor_soc": 20.0`, `"slot_floor_soc": 20`, `"floor_key": "timer_slot"`, and the next 01:55 plan logs `"planning_floor_soc": 20` while the slots stay at 20. Setting the slots to 15 then gives 15.
