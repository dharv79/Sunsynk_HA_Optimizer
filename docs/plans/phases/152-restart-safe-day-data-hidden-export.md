# Phase 152: Keep the day's data through a restart, and explain hidden export

Status: Done, merged (d3f18230be258e59c34d42b2fe90721976057c91, PR #297), released in 2.3.27. User request 26/12/2026.

## Why

- Today's hourly samples and tallies lived in memory only. 14 of 24 December days lost the hours before a restart, and the 20/12 digest attributed only 68.6 of 126.6 kWh of import.
- The smart meter recorded about 2 kWh a day of export on all 13 days with data (10-24/12), nearly all unseen by the inverter, and none in the 02:00-05:00 charge window. On 24/12 it was 2.33 kWh against 0.9 kWh of solar. In the 16:00-19:00 band it averages roughly 130 W. The likely cause is the inverter's grid sensor reading a steady amount high, which Grid Trickle Feed (`zeroExportPower`, 0 W now) would cancel. The half-hourly meter data to test that is already logged.

## Change

**Day buffers.** `state.day_buffers` holds the seven per-day buffers (`planning.DAY_BUFFER_KEYS`: hourly samples, over-limit import, import causes, outside temperature, clipped solar, voltage derating, PV strings). Saved on the 30-minute tick and on unload; restored first thing in `async_setup` when dated today. A sample is taken 90 s after startup. `hourly_profile` ignores a step over 90 minutes, so a long outage isn't credited to one hour.

**Hidden export** (`planning/hidden_export.py`, `async_run_hidden_export`; read-only):
- Runs with the 06:20 settings check, and once about 100 s after a new version starts.
- Uses dark half-hours of the last 14 settled days: 22:00-05:00, or an hour with logged solar about zero (unknown solar is left out). Parts of the day where the inverter itself saw export are left out.
- Splits them into "battery runs the house" (meter import <= 0.05 kWh) and "grid runs the house" (>= 0.1 kWh).
- `steady_offset` when at least 75% of the battery half-hours export 20 W or more. `suggested_trickle_w` is the current setting plus the median offset, to 10 W; above 200 W there is no suggestion (check the CT clamp). Also `trickle_too_high`, `spikes`, `none`, `not_enough_data` (under 3 days or 20 half-hours).
- Only days after the trickle feed last changed count (`state.trickle_feed`), so the result of a change is measured on its own.
- One message per setting when a change of 30 W or more is worth making, a daily `hidden_export` debug line, and the cause added to the phase 146 weekly alert.
- The settings check no longer flags a trickle feed up to the suggested value + 20 W.

Nothing writes the trickle feed: the user changes it in the Sunsynk app.

## Acceptance

- `tests/test_hidden_export.py`; py_compile, pyflakes, pytest pass.
- Live: the first `hidden_export` line after install; 3+ settled days after a change, `battery_w` near 0 and `unseen_export_kwh` well down.
