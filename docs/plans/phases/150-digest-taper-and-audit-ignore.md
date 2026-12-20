# Phase 150: Weekly digest ignores small taper gaps; audit ignores vnResponseTime

Status: Done, merged (cf2e563830452fdd824b69a5a7aa3b72887a6c42, PR #291), released in 2.3.25

## Why

The 20 Dec weekly digest listed 6 of 7 nights as "missed" the charge target. Every one reached 94-96% against 100% with cause `taper` (the battery tapering at the top), a 4-6 point gap. The health check already treats a taper gap of 6 points or less as the battery, not a fault (phase 134), but the digest used a separate 3-point threshold, so the AI insight told the owner they were losing money and to check the 02:00-05:00 window, which is working. The same audit also reported `vnResponseTime` -1 -> 0, changed outside the integration (firmware drift, nothing to act on).

## Change

- `planning/digest.py`: `weekly_charge_shortfalls` skips a night when `likely_cause == "taper"` and the gap is at most `HEALTH_TAPER_TOLERANCE_PCT` (6.0, phase 134). Other causes, and taper gaps above 6 points, still count. `nights` and `worst_pct` are unchanged.
- `planning/settings_audit.py`: `AUDIT_IGNORE_KEYS` gains `vnResponseTime`.
- Tests: `test_charge_shortfalls_ignore_small_taper_gap`, `test_changes_never_flag_vn_response_time`.
