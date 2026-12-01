# Phase 144: Re-apply Low Batt to the filler timer slots after each Flux push

Status: Done, merged (5a854c002e2b46fb7ca806349f23507926d22d31, PR #275), released in 2.3.19

## Why

The user set every timer slot to 15% (with Low Batt 15%), and the slots went back to 20%. The Sunsynk cloud rebuilds all six timer slots from each Flux (income) push and gives the slots between the Flux windows its own 20%. The optimiser pushes several times a day (01:55 plan, startup, peak-cover top-up, 16:00 restore), so a manual 15% never lasts. The 2.3.18 settings dump (01/12/2026) showed the layout: 02:00 100, 05:00 20, 16:00 85, 16:15 20, 16:20 20, 16:25 20.

It also showed a phase 143 bug: slots were skipped by start time inside 16:00-19:00, so the 16:25 slot, which runs to 02:00 and covers the whole night, was ignored.

## Decisions

User choice (01/12/2026): re-apply after each push, live, behind its own switch (default on).

- **Value:** the inverter's Low Batt (`batteryLowCap`), only when it is within 10 to 60.
- **Which slots:** filler slots only, meaning any slot whose start is not one of the pushed Flux windows' starts, and not the native peak-cover hold's slot. Only a slot whose SOC is above Low Batt and at most 60 is lowered; a lower or higher (user or hold) value is left alone.
- **Safety:** nothing is written unless the slots read back show the pushed Flux windows (a stale read written back would undo the push), and the fresh read inside the write must give the same plan. Skipped in monitor mode and while a free event holds the slots.
- **When:** with the post-push drift check (10 minutes after the latest write) and the 2-hourly drift check.
- **Reporting:** each write (or failed write) posts a `slot_floor` line to the debug stream; a failure notifies "⚠️ Sunsynk: battery floor NOT re-applied" once a day.
- **Phase 143 fix:** a slot is skipped only when it lies wholly inside 16:00-19:00.

## What

- **Planning (`planning/battery.py`):** `slot_floor_writes(settings, pushed_flux, held_slot)`; `slot_floor_soc` uses slot spans (`_slot_spans`, `_inside_peak`).
- **Optimizer:** `_async_reapply_slot_floor` in `opt_monitor.py`, run after the one-shot and periodic drift checks. `_async_write_setting` gains `extra` (more keys in the same write) and `still_wanted` (check the fresh read).
- **Config:** `slot_floor_live` (`CONF_SLOT_FLOOR_LIVE`, default on) in the options flow.

## Verification

- `tests/test_battery_floor.py`: the overnight 16:25 slot counts; filler slots go to Low Batt; Flux, held, lower and raised slots are left; nothing is written without Low Batt, slots, a push, or with a stale read.
- Live: about 10 minutes after the next push, a `slot_floor` debug line shows `cap2`, `cap4`-`cap6` set to 15 with `"ok": true`; the Sunsynk app shows 15 on those slots; the next 22:00 `battery_floor` record shows `slot_floor_soc` 15 and the plan `planning_floor_soc` 15.
