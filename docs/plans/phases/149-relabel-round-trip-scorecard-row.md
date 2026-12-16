# Phase 149: Relabel the round-trip scorecard row

Status: Done, merged (634e6dc5288492c59aa9d1420a46ba4819e920bc, PR #288), released in 2.3.24

## Why

The `round_trip` row's `delta_gbp` is the measured round-trip gain minus the gain at the 0.85 default. The other rows use `delta_gbp` for what switching a feature on would save, so the monthly line read like a go-live saving (and a negative value like "harmful").

## Change

The row carries `delta_basis` ("vs 0.85 default"), and `scorecard_summary` appends it to the £ figure when present, e.g. `£-0.35 vs 0.85 default`. Verdict logic is unchanged. The row note says the delta is not a go-live saving.

## Tests

`tests/test_round_trip.py::test_scorecard_round_trip_line` checks the summary text.
