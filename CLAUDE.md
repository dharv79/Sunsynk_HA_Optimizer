# CLAUDE.md

## Maintaining this file

- This file loads in full on every turn: keep it an **index**, under ~1,000 lines. Only durable, load-bearing facts: summary, file map, do-not-break rules, conventions, how to run/test.
- Never add bug write-ups, diagnosis narratives, old-vs-new code, per-commit reasoning or feature history — those go in git history and `docs/`.
- Before adding a paragraph ask: "Does every future turn need this?" If only turns touching one area do, put it in that area's `docs/architecture/<topic>.md` and at most add a row to the topic table.
- When a feature ships, add a dated section ("Feature X (DD/MM/YYYY)") with design, root cause and verification to the relevant topic file. New test file → row in `testing.md`.
- Re-audit every few phases; move anything historical out to `docs/`.

## Project

Home Assistant custom integration (HACS) that optimises a Sunsynk inverter's overnight charging and evening export using solar forecasts, battery SOC and time-of-use (Octopus Flux) tariff windows. Pure Python, no build step: `custom_components/sunsynk_optimizer/` is deployed directly into HA. Talks to the Sunsynk cloud API; reads SolarSynkV3 and optional Octopus Energy sensors.

## File map (`custom_components/sunsynk_optimizer/`)

| File | Role |
|---|---|
| `__init__.py` | Entry setup: builds coordinator → optimizer, forwards platforms |
| `coordinator.py` | `OptimizerState` (single source of truth), `Store` persistence, `update_state`, 13-month log pruning |
| `optimizer.py` + `opt_*.py` | `SunsynkOptimizer`: `optimizer.py` holds construction, config cache, notify and push helpers; behaviour lives in mixins `opt_overnight`, `opt_daytime`, `opt_capture`, `opt_reports`, `opt_monitor`, `opt_events`, `opt_shadow` (shared helpers in `opt_common`; a mixin imports only `opt_common`). Business logic + HA listeners (00:05 free-event notice, 01:55, 02:20, 06:00, 06:05 spare solar, 06:10 tariff check, 06:20 data audit, 18:00 full-charge day (Sun: + weekly summary, scorecard, AI insight) + monthly reports, 22:00, 22:05 Agile shadow, 19:01 no-buy expiry, 02/05/16/19:00 meter snapshots, 16:00 peak export + 17/18:00 re-check, 30-min (incl. daytime import alert), 2-h drift check (+ slot-floor re-apply), SOC change, grid voltage change) |
| `planning/` | HA-free planning maths, a package re-exporting every name from `planning/__init__.py`: `core` (shared maths/cost), `overnight` (target SOC, charge rate, Flux 1, full-charge day), `forecast`, `load`, `peak`, `events`, `kpis`, `reports`, `battery`, `shadow`, `solar`, `hidden_export`, `history`, `redact` |
| `data_logger.py` | Monthly JSONL logging, pairing, adaptive `compute_*` corrections |
| `api.py` | Sunsynk cloud API: RSA login, token refresh, income POST, inverter settings read/write |
| `flux_helpers.py` | `fluxProducts` payload, `merge_entry_data`, peak-price helper |
| `octopus_public.py` | Octopus public API (no key): historic Agile rates for the tariff comparison |
| `open_meteo.py` | Open-Meteo forecast API (no key): hourly panel sunlight for the shadow solar forecast (phase 136); archived forecasts for the backfill (phase 138); ensemble band (phase 140) |
| `sensor.py` / `binary_sensor.py` / `button.py` / `switch.py` / `datetime.py` / `number.py` | Entities (event-driven, no polling) |
| `dashboard_installer.py` | Generates Lovelace YAML |
| `card_resource.py` / `www/*.js` | Serves and registers the bundled flow card and day chart (ApexCharts still comes from HACS) |
| `entity.py` / `diagnostics.py` / `services.yaml` | Shared device info and entity-ID pinning (`pin_entity_id`); HA diagnostics download; service action definitions |
| `tools/backtest.py` (repo root) | Offline HA-free replay of logged nights with alternative parameters |
| `config_flow.py` / `const.py` | Multi-step config/options flow; constants and defaults |

## Do-not-break (reasoning: `docs/architecture/do-not-break.md`)

1. Read config only via `merge_entry_data(dict(entry.data), dict(entry.options))` — `flux_helpers.py`.
2. `plant_id` (plant API) and `inverter_serial` (entity IDs, settings API `sn`) are different; never swap — `api.py`, `dashboard_installer.s()`.
3. Flux index 0 = import (`direction=1`), index 1 = export (`direction=0`) — `flux_helpers.apply_flux_override`.
4. Mutate state only via `coordinator.update_state` — `coordinator.py`.
5. Push only via `_async_post_with_status` (settings: `_async_write_setting`); gate notification text on its bool — `optimizer.py`.
6. Scheduled callbacks run through `_guarded` — `optimizer.py`.
7. Reload one-shot skipped 16:00–19:00, and always while a free event holds the slots (`_slots_held`); post-event restore keeps an active export pause (`planning.restore_flux2_slot`) — `optimizer.py`.
8. Low-solar decisions use `min(raw, corrected)` forecast — `planning.select_target_soc`.
9. Drain nights require `initial_soc < target_soc` — `data_logger._is_drain_night`.
10. Plan fields read back by `_pair_records` must be in `_IMPORT_PLAN_FIELDS` — `data_logger.py`.
11. Missing cost is `None`, never 0 — `planning.net_cost_gbp`.
12. `daily_cost` is dated per sensor and merged fill-only; never overwrite or misdate — `data_logger.merge_daily_cost_fields`, `optimizer._read_octopus_previous_day_cost`.
13. Other per-day record types dedup at write — `data_logger._write_record` / `_DEDUP_TYPES`.
14. `cost_trigger` stays `None` when no price applies, never 0p — `flux_helpers.tariff_prices_pence`.
15. Shadow mode defaults on (watt trigger drives export-disable) — `CONF_COST_AWARE_EXPORT_SHADOW_MODE`.
16. Monitor mode makes no API writes (except undoing its own writes via `allow_in_monitor`); service writes and Reset baseline are refused — `optimizer.py` early returns, `_monitor_refuses` backstop, `_service_guard`.
17. Test plan button is a pure dry run (no push, log or state) — `async_run_import_plan(dry_run=True)`.
18. Away days filtered by regime for drain/nudge; excluded from charge rate — `data_logger.py`.
19. New decision logic goes in a `planning/` module with a test (`core` imports no sibling module).

## Conventions

- Optional sensors degrade gracefully: blank config → `None`, never raise.
- Notification titles: `🔋 Sunsynk: <sentence case>`; failed push → "⚠️ Sunsynk: … NOT applied".
- Machine-readable JSON lines go to `CONF_DATA_REPORT_TARGET` (debug stream, Slack `#sunsynkdebug`); human text to `CONF_NOTIFY_TARGET`.
- Blocking file I/O via `hass.async_add_executor_job`.
- Transient per-window state (`_shadow_export_stats`, `pending_full_trim_cancel`) is unpersisted by design.
- Version lives in `manifest.json`; release = push `release/<version>` branch (tag containing `bN` → prerelease), via `.github/workflows/release.yml`.

## Run / test

```bash
pip install pytest && python3 -m pytest                          # HA-free unit tests
python3 -m py_compile custom_components/sunsynk_optimizer/*.py  # syntax check
pip install pyflakes && python3 -m pyflakes custom_components/sunsynk_optimizer/*.py  # undefined names (CI runs all three)
```
Real behaviour needs an HA instance; use the **Test plan (dry run)** button. Details: `docs/architecture/testing.md`.

## Topic docs (read only when changing that area)

| Topic | File | Covers |
|---|---|---|
| Code map | `docs/architecture/code-map.md` | Per-module responsibilities, listeners, data flow |
| Data logging | `docs/architecture/data-logging.md` | Record types, dedup, pairing, `compute_*` corrections, home/away split |
| Octopus cost | `docs/architecture/octopus-cost.md` | Octopus sensors, per-sensor dating, daily_cost merge, year-to-date |
| Import plan | `docs/architecture/import-plan.md` | 01:55 plan, target SOC selection, Flux 1 sizing, full-charge-day scoring |
| Export control | `docs/architecture/export-control.md` | 16:00–19:00 export-disable, watt vs cost trigger, shadow mode |
| Free electricity event | `docs/architecture/free-electricity.md` | Manual/auto trigger, sell-before/refill-during design, debug reports and results, saving sessions (removed), timer resume, do-not-break notes |
| Weekly reports | `docs/architecture/weekly-reports.md` | Sunday cost digest, AI Task insight |
| Entities & dashboard | `docs/architecture/entities-dashboard.md` | Sensors, buttons, binary sensors, Lovelace generator |
| Config | `docs/architecture/config.md` | Entry data/options split, ID distinction, options flow, operation modes |
| Testing | `docs/architecture/testing.md` | Test setup, HA iteration, test-file table |
| Do-not-break | `docs/architecture/do-not-break.md` | Reasoning behind each rule above |
| Logic reference | `docs/logic.md` | End-to-end user-facing logic walkthrough |
| Plans | `docs/plans/README.md` | Phase status, locked decisions, binding process; phases in `docs/plans/phases/` |

## Session and reporting rules

- Output only modified functions or blocks; no echoing code/logs/errors, no boilerplate, no intro/outro around edits.
- Don't re-derive established facts or re-open locked decisions (`docs/plans/README.md`).
- Remind the user to run `/compact` after a complex task or before a new substantive one.
- At every stop (phase merged and verified, or "what's left"): show **Remaining phases** — table `Phase | Name | What it does | Status | Size / tokens` in index order (name and a one-sentence description from the phase file; size from the `docs/plans/README.md` index, never guessed), not-done rows only (all rows, titled **Phase status**, only when asked). Status ∈ "Planned, not built" / "In progress" / "On hold" / "Done, merged (<sha>, PR #N)" / "Superseded by …". Size bands: XS <~30k, S ~15-50k, M ~40-90k, L ~90-175k, XL 250k+; estimate for not-built, actual for done. Then: planned build order (one sentence, if any); one line of out-of-plan open items; tokens remaining in the context window; ask which phase next; remind `/compact`. Stop — don't start the next phase until told.
