# Phase 158: Live smart meter check

Status: Planned, not built (data-sources question 26/12/2026; needs the user to have a live meter reader). Size: S, ~35-50k est.

## Goal

Compare the inverter's grid reading with the real smart meter while it happens, not days later.

## Why (evidence, 26/12/2026)

- Phase 152 found the battery sending out about 170 W whenever it runs the house. Testing a new Grid Trickle Feed value takes at least three settled days of half-hourly data. A live reading would show it the same day.
- The leak varies (middle half 110-192 W), so one fixed setting can only be right on average.

## Needs

A live reader for the smart meter, such as the Octopus Home Mini or an in-home display that publishes to Home Assistant. **First check** that it reports export as well as import, and how often. Without export, this phase does not help.

## Design

- Optional entity option for live grid power. Blank means off, as with every optional sensor.
- Pure `planning.live_grid_offset`: median of meter minus inverter grid power over steady minutes (both readings fresh, no large load change), split by battery running and grid running.
- Feeds the phase 152 diagnosis as a faster source; the half-hourly figure stays the reference. A sensor shows the live offset.
- Suggest a trickle feed only. Writing it automatically would be a separate decision.
- Respect the provider's rate limits: use the existing entity, never poll it from here.

## Acceptance

- Tests: stale readings, load spikes, import-only reader, offset sign.
- Live offset agrees with the half-hourly result within 30 W over a week.
