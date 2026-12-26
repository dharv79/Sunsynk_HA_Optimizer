# Phase 151: Free event lowest sell-down SOC is an option

Status: Done, merged (45d2d9b, PR #295), released in 2.3.26

## Why

On a 25 Dec 12:00-16:00 free event the plan sold only to a 40% floor, although 4 h at 3.0 kW could refill the whole battery. 40% is the hard clamp `FREE_EVENT_MIN_FLOOR_SOC` (phase 10), a safety minimum so the house does not run the battery to the inverter minimum before the free start (18/10/2026 event). Selling to 20% would add about 2 kWh of export (about £0.20), at a risk the owner may want to take on a long window.

## Change

- New option `free_event_min_floor_soc` (`CONF_FREE_EVENT_MIN_FLOOR_SOC`, 20-90 %, blank = 40, options flow + strings).
- `planning.plan_free_event(..., min_floor_soc=FREE_EVENT_MIN_FLOOR_SOC)` clamps the sell floor to it instead of the constant; `opt_events` passes the option.
- Default behaviour unchanged. Test: `test_free_event_min_floor_option_lowers_the_clamp`.
- No new planning exports.
