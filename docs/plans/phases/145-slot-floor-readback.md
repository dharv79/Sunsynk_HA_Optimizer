# Phase 145: Slot-floor re-apply must read back, and stops looping

Status: Done, merged (19be2d253ce337015c5f7bb44f9fd9a078442c69, PR #277), released in 2.3.20

## Why

Phase 144 went live in 2.3.19 (01/12/2026 22:52). On 02/12 it wrote the four filler slots to 15% every 10 minutes, all day. Every write returned success (code 0), yet the slots still read 20% and the battery stopped at 20%: the Sunsynk cloud accepts the settings write and keeps its Flux-derived 20%. Each write re-armed the post-push drift check, so it looped every 10 minutes: 873 API calls that day (normally 35-70). After each "successful" write it also stored 15 as the floor, so the 01:55 plan used `planning_floor_soc` 15 while the battery really stopped at 20.

## Decisions

Hotfix, user-reported (02/12/2026):

- **Read-back:** a write counts only when the written `capN` keys read back as written (`planning.slot_floor_readback`). The floor is stored only from that read-back.
- **No loop:** a write that doesn't stick is not retried for the same Flux layout on the same day.
- **Notification:** a failure notifies "⚠️ Sunsynk: battery floor NOT applied" once a day.
- **Default off:** `slot_floor_live` now defaults off until a write is shown to stick.
- **Debug line:** the `slot_floor` line adds `applied` and `readback`.

## What

- `planning.slot_floor_readback(settings, writes)` in `planning/battery.py`.
- `_async_reapply_slot_floor` (opt_monitor): read-back after the write, `_slot_floor_failed_key` (date + pushed Flux) guard, no optimistic `_remember_inverter_floor`.
- `DEFAULT_SLOT_FLOOR_LIVE = False`.

## Verification

- `tests/test_battery_floor.py`: read-back detects a discarded write, accepts a kept one, None when unreadable; the switch defaults off.
- Live: with the switch on, at most one `slot_floor` line per Flux layout per day, showing `applied` and `readback`. With it off (default), no writes. API calls back to normal in `api_health`.
