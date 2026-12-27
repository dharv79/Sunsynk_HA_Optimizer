# Phase 159: Use the integration's own hourly log in the home history check

Status: Done, merged (3d48771, PR #307), released in 2.3.29. Size: S.

## Goal

Let the phase 157 history check also use the hourly days this integration logs itself, so it keeps growing even if Home Assistant's own hourly history is cleared.

## Why (evidence, 27/12/2026)

- The first live phase 157 run found hourly statistics from 22/12/2026 only: 5 days, of which 3 were whole and usable. Why Home Assistant has no more is not known yet.
- The 28/11/2026 backfill (phase 138) also found only 2 days of hourly solar. Its 208 days were daily totals from our own log, not hourly statistics.
- Our monthly log is kept for 13 months, and `hourly_profile` records already hold hourly load, solar, grid import and SOC. Phase 152 (2.3.27) stopped restarts from losing hours.
- The phase 153 saving is still unsettled: £4.56 a month for hold and sell on these 3 days, £7.00 on 12 logged winter days.

## Design

- **First check:** how many logged days are whole. The record is written at 22:00, so hours 22 and 23 are empty. Either save those two hours after midnight or fill them from a typical value and mark the day as part-estimated. Prefer saving the real hours.
- Pure `planning` helper that turns `hourly_profile` records into the shape `history_days` takes, then joins the two sources by date. Home Assistant's day wins when both are whole; never mix hours from the two in one day.
- `hourly_profile` has no hourly export, so that field stays `None` on logged days.
- Away days and free-event days are skipped, as now.
- `load_history` reports how many days came from each source.
- Read-only: no inverter writes, and nothing live uses it.

## Unlocks

- A decision on phase 153 once there are about 30 usable days.

## Acceptance

- Tests: overlap between sources, missing hours, part-estimated days, no statistics at all, away and free-event days.
- Where both sources have a day, daily load agrees within 5%.

## Built (27/12/2026)

- A second record type, `hourly_day`, holds all 24 hours and is written at 23:59. The 22:00 `hourly_profile` record is unchanged.
- `planning.join_history` adds logged days to Home Assistant's. Older days get the typical load for 22:00-24:00 and are counted as part-estimated.
- `load_history.sources` reports days per source, part-estimated days and the load difference on days both have. Part-estimated days are not in that comparison.
- On the records already logged to Slack, 11 extra days are usable. Most of the rest have gaps from restarts before phase 152.
- To verify on the live system: press **Read home history** and check `sources`; `load_diff_pct` should be 5 or less once `hourly_day` records exist.
