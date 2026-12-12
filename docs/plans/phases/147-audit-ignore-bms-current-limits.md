# Phase 147: Settings audit ignores the BMS-driven current limits

Status: Done, merged (c929f1c863585257545451a4c4c144a7cb5c589b, PR #284), released in 2.3.23

## Why

The 6 Dec settings audit reported `chargeCurrent` 88 → 104 A as a change made outside the integration. It was not: the inverter's `chargeCurrent` / `chargeCurrentLimit` (and `dischargeCurrent` / `dischargeCurrentLimit`) follow the battery's own BMS limit, which moves with cell temperature. Over 6–10 Dec `chargeCurrent` read 104, 84 and 135 A and the BMS limit in the 22:00 plan line read 104, 128, 92 and 135 A; `dischargeCurrent` read 156 and 200 A. The owner's cap, `batteryMaxCurrentCharge`, stayed at 90 A.

## Change

`AUDIT_IGNORE_KEYS` in `planning/settings_audit.py` gains the four keys. `batteryMaxCurrentCharge` stays audited. This is the widening phase 107 asked for once a real diff showed volatile keys.

## Tests

`tests/test_settings_audit.py`: a BMS-driven change is not reported while a `batteryMaxCurrentCharge` or `batteryLowCap` change still is.
