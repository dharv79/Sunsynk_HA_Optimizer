# Phase 142: Planner uses the inverter's own low-battery floor

Status: Done, merged (5f9cdae8aa9acbff42c92cfddf5c630f47947b93, PR #271)

## Why

The planner assumed a fixed floor: 20% bottom and a 25% low mark. The inverter's real low-battery setting was only read for the phase 84 what-if record. If the user lowers the inverter to 15%, the overnight targets and peak cover would still have planned as if the battery stopped at 20%.

## Decisions

User request (29/11/2026), after checking the Sunsynk W5.3 datasheet (90% recommended depth of discharge):

- **Bottom:** the inverter's `batteryLowCap`.
- **Low mark:** the bottom + 5, the same gap as before.
- **Fallback:** an unknown read, or a value outside 10 to 60, keeps the old 20/25. No plan ever goes below 10%.
- **Read-only:** the setting is never written.

## What

- **Planning:** `planning.planning_floors` (`FLOOR_LOW_MARGIN`, `FLOOR_MIN_SOC`, `FLOOR_MAX_SOC`) in `planning/battery.py`.
- **State:** `OptimizerState.inverter_floor_soc`, set from the 06:20 settings check and the 22:00 floor review (`_remember_inverter_floor`). `_floors()` on the optimizer.
- **Uses:**
  - `bridge_soc`, `select_target_soc` and `apply_user_override` take `bottom_soc`;
  - `apply_soc_adjustments` takes `bottom_soc` and `low_soc`;
  - peak cover gets `floor_soc` = low;
  - the newsvendor shadow target and the outage runtime estimate use the same floors.
- **Logging:** the 01:55 plan record logs `planning_floor_soc`.

## Verification

- `tests/test_battery_floor.py`:
  - floors follow the setting;
  - fallback for unknown or out-of-range values;
  - bridge, adjustments, target selection and override use the floor;
  - peak cover needs less with a lower floor.
- Live: after the inverter is set to 15%, the next 06:20 check stores it, and the next plan logs `"planning_floor_soc": 15`.
