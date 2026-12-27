# Phase 153: Hold the battery all day and sell the evening reserve at peak

Status: Planned, not built (user request 26/12/2026; user paused the build to see the saving first). Size: M, ~60-90k est.

## Goal

In winter, let the grid run the house 05:00-16:00, use the battery for the 16:00-19:00 house load, and sell the rest at the peak export rate just before 19:00. The evening is then bought at the day rate.

## Why (evidence, 26/12/2026)

- Peak export pays 29.18p. The energy it replaces after 19:00 costs 25.78p, so each kWh gains 3.4p. No extra battery cycling where the evening would have used it anyway.
- A midday top-up costs about 32p per usable kWh (25.78p at 0.807 round trip). Holding from 05:00 avoids it. 27 of 58 logged days had a top-up.

| Option | Saving | Basis |
|---|---|---|
| Sell only what is left before 19:00 | 5-7p a day, about £2 a month | 32 logged evenings (1.8 kWh above a 25% floor on average); 13-day model gives 5p |
| Hold all day and sell | 23p a day, up to £7 a month | 13 winter days, house load known in advance: a ceiling |

Selling alone is not worth building by itself.

## Design

- Pure `planning.reserve_sell_decision` and `planning.day_hold_worth_it` (rule 19), using live tariff prices. Sell only when the peak export price beats the evening import price by at least 1p; a missing price is `None`, never 0.
- **Sell late.** An inverter slot holds the battery at its target, so a 16:00-19:00 slot would leave the house on peak-rate import once the target is reached (open question in `export-control.md`). Check every 5 minutes 16:00-18:55 and push Flux 2 now->19:00 only when the energy above the floor needs the time left. Finishing early costs about 10p per kWh of house load; finishing late costs 3.4p, so err late. 25/12 measured about 2.7 kW battery output.
- **Hold.** Reuse the peak-cover hold (phases 59 and 114) with a 100% requirement. Winter-like days only: skip when forecast solar would not fit, or it is exported at the day rate.
- Options: `reserve_sell_live` (default off) and `reserve_sell_floor_soc` (default 25%, never below Low Batt).
- The export pause, free events, outages and monitor mode win (rules 7 and 16). Trims, the 17:00/18:00 re-check and the pause restore must respect a running sale (`_peak_export_holds_flux2`). Push only via `_async_push_flux2_action`.
- This sells below the peak-cover requirement and Peak minimum SOC that phase 127 protects, but only in the last part of the window. Confirm with the user before going live.
- Leave days with a sale out of the evening SOC nudge and the low-floor review, which would read an empty battery as under-charging.
- Log one `reserve_sell` record a day at 19:00 (projected and, when live, metered kWh and £), plus a scorecard row.

## Data that would help

- Battery wear (answered 27/12/2026 from the invoice and datasheet): £3,000 for two 5.32 kWh modules (4.79 kWh usable each). Warranty 10 years or 16 MWh per module, whichever is first, so 32 MWh in all. Rated life at least 6,000 cycles at 90% depth to 70% capacity, about 57 MWh.
  - `battery_lifetime_kwh` 57,000 gives 5.3p per kWh of wear and leaves today's decisions as they are. 32,000 gives 9.4p and turns midday top-ups off (they stop above about 8p).
  - Judge the hold with wear included: it replaces top-ups and daytime cycling, so it should cycle the battery less.
  - Winter discharge of 11.8 kWh a day (36 days) would reach 32 MWh in about 7.4 years if it held all year.
- Phase 157's longer history, to size the saving outside Nov-Dec. The first run had 3 usable days, so wait for phase 159 and about 30 usable days.

## Order

1. Shadow: log both decisions for two weeks. No inverter writes.
2. Compare the logged £ with the table above. Go live only if the hold adds a clear saving.

## Risks

- Battery near empty from 19:00: little backup in a power cut.
- About 11 hours a day at 100% (see phase 116), so possible extra wear. Include `wear_cost_p` when set.
- The 3.4p margin disappears if Octopus changes prices.

## Acceptance

- Tests: late start time, floor, missing prices, price not worth it, sunny day not held, pause/event/monitor precedence, nudge exclusion.
- Two weeks of shadow records before any live option is recommended.
