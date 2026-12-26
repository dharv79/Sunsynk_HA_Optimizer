# Phase 156: Day graph and live picture for another app

Status: Planned, not built (user question 17/12/2026). Size: M, ~60-90k est.

## Goal

Serve the day chart and the power-flow picture as finished images, so another app can show them without copying the card code.

## Before building

The user said the other app won't be connected to Home Assistant. An endpoint in this integration needs Home Assistant, so **first confirm which is wanted**:
- the app can reach Home Assistant over the network: build this phase; or
- the app talks only to the Sunsynk cloud: this phase does not help. It needs the API notes already given, and its own drawing code. Close the phase.

## Design

- Home Assistant HTTP views, both requiring a long-lived access token: `/api/sunsynk_optimizer/day.svg?date=YYYY-MM-DD` and `/api/sunsynk_optimizer/flow.svg`.
- A pure SVG renderer (no Home Assistant imports) with light and dark themes. Day data from recorder history, flow data from current states; blocking reads in the executor.
- A missing sensor shows as a gap, never 0. No serial number, plant ID or location in the image.
- Validate `date`, limit it to the stored history, escape all text, and send no-store for the live picture.

## Saving

None. This is for display.

## Acceptance

- Tests: renderer output for full, partial and empty days; bad dates rejected; no identifiers in the SVG.
- A request without a token is refused.
