# Phase 154: Prompts to run appliances in the cheap window

Status: Planned, not built (data review 26/12/2026). Size: S, ~30-50k est.

## Goal

Turn the monthly shiftable-load report (phase 102) into something that prompts at the right time.

## Why (evidence, 26/12/2026)

- Day import averaged 8 kWh a day in December. Moving 1 kWh a day into 02:00-05:00 saves about 13p a day in the 13-day model, roughly £4 a month.
- The last phase 102 report valued all recurring blocks at £11.50 a month. That is an upper limit: some of it is cooking, which can't move.
- Most workdays use 1.5-3.3 kWh between 07:00 and 08:00, against 0.3-1.0 kWh at weekends. **Ask the user what runs then** before building; it may just need a timer.

## Design

- Pure `planning.appliance_prompt`: from the phase 102 blocks and tonight's prices, pick loads worth moving tonight. None when nothing recurs or a price is missing.
- Evening notification (option, default off, time configurable, respects quiet hours): usual time, kWh and pence saved.
- Optional switch entities to turn on in the cheap window. Off by default, one start per night, never for an unlisted device. Only for appliances that are safe to run unattended; say so in the option text.
- Fix the phase 102 gap where `fits` is unchecked: the load plus battery charging must fit the supply limit.
- Extend the report to battery-covered loads, using the hourly profile that phase 152 keeps through restarts.

## Data that would help

Energy-monitoring smart plugs on plug-in appliances (washing machine, dishwasher, dryer). Optional list of energy entities: they name the load, give kWh per run and confirm a run really moved. Not for showers, ovens or other hard-wired loads.

## Acceptance

- Tests for selection, no-price, no-recurrence and once-a-night.
- After a month, compare the 02:00-05:00 share of load with the month before.
