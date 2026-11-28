# Implementation plan

Progress tracker for the Energy Intelligence Platform. [CLAUDE.md](CLAUDE.md) → *Progress tracking* explains how to maintain it.

Legend: `[ ]` todo · `[~]` in progress · `[x]` done · `[-]` dropped (reason inline)

## Current focus

- **Phase:** P2 House simulator (P0 and P1 done; P1.10 waits on the ENTSO-E token)
- **Next task:** P2.1 (pvlib PV model, cross-checked against PVGIS). Weather is on the Berlin placeholder until O-1; a full re-fetch takes ~30 s per source
- **Blocked on:** O-1 real site coordinates (the Berlin placeholder is in use; re-fetch weather once they're known); P1.10 needs an ENTSO-E token
- **Last updated:** 2026-11-28

## Milestones

| Phase | Outcome | Exit check | Status |
|---|---|---|---|
| P0 Foundations | An empty repo where the invariants are already checks | `make verify` is green, and a forbidden import makes it fail | Done |
| P1 Data | Prices, weather (forecast + actual) and household data are cached and queryable as-of | `eis data fetch` covers the backtest window, and the as-of tests pass | Done (P1.10 blocked on the ENTSO-E token) |
| P2 House simulator | A year of the uncontrolled house | Plausible annual totals, and the energy-balance property test passes | Not started |
| P3 Forecasting | Probabilistic 24h load and PV forecasts | They beat the baselines on held-out data with calibrated intervals | Not started |
| P4 Optimization | Rule-based, MPC and oracle controllers, plus safety | Hand-built price cases, the oracle-bound property test and the solve-time budget all pass | Not started |
| **P5 Backtest (MVP)** | **Headline economics for a year** | `eis backtest` prints cost, savings and gap closed, and the no-look-ahead test passes | Not started |
| P6 Dashboard | Streamlit view of backtests and decisions | Runs locally, and the decision inspector replays any step | Not started |
| P7 Live mode | The house runs in real time at zero cost | It catches up after gaps, and it is deployed | Not started |
| P8 Agent | Explanations and what-ifs through tools | The eval set passes the grounding and safety checks | Not started |
| P9 Extensions | EV, stochastic MPC and more | Per task | Not started |

The critical path is P0 → P5. P6 can start once P5 writes ledgers. P8 needs P5 for what-ifs and benefits from P6.

---

## P0 Foundations

Goal: turn the invariants in CLAUDE.md into checks before any domain code exists.

- [x] **P0.1** Run `git init`, add `.gitignore` (`data/`, `models/`, `reports/`, `.env`, notebook checkpoints) and a stub README.
  *Done when:* the first commit exists.
- [x] **P0.2** Set up a uv project on Python 3.12 with a src layout, package `eis`, and a typer CLI.
  *Done when:* `uv run eis --help` works.
- [x] **P0.3** Tooling: ruff (lint + format, strict rule set), pyright strict on `src/`, pytest + hypothesis, and pytest-socket with the network off by default. A `Makefile` provides `verify` and `test`.
  *Done when:* `make verify` is green on the skeleton.
- [x] **P0.4** Import contracts in `pyproject.toml` for the dependency table in CLAUDE.md, with empty package skeletons.
  *Done when:* adding `import eis.sim` inside `eis/optimize/` makes `make verify` fail. Try it, then revert.
- [x] **P0.5** Banned APIs (ruff `banned-api`): global `np.random.*` and `random`, naive datetimes (`datetime.now()` without tz, `datetime.utcnow`), and `httpx` / `requests` outside `data/` (allowed there through per-file ignores).
  *Done when:* each ban demonstrably fails verify.
- [x] **P0.6** `core` types: `TimeGrid` (UTC, 15-min, interval-start), unit-suffixed `HouseState`, `Setpoint`, `Limits`, and `ValidatedSetpoint`. Add an AST guard test that `ValidatedSetpoint(` is only constructed under `eis/safety/`.
  *Done when:* DST tests (92/100 local intervals) and the guard test pass.
- [x] **P0.7** Config: pydantic models plus `configs/house.default.toml` (site, PV, battery, tariff, seed), using the defaults in O-1.
  *Done when:* the config round-trips, and invalid values (e.g. `soc_min_frac > soc_max_frac`, negative capacity) are rejected.
- [x] **P0.8** CI: a GitHub Actions workflow that runs `make verify` on push. See `.github/workflows/verify.yml`, with actions pinned to commit SHAs and uv pinned to 0.11.20.
  *Done when:* a green run shows on GitHub.

## P1 Data layer

Goal: cache every external input locally, stamp it with when it was known, and make it queryable as-of.

- [x] **P1.1** Check every item under *Facts to verify*, and fix CLAUDE.md where they're wrong.
  *Done when:* each item is ticked or corrected, with its source.
- [x] **P1.2** Cache layer: an immutable raw store (Parquet, partitioned by source and month) with `issued_at` / `fetched_at` columns and an `as_of` query helper. DuckDB was dropped (D-012).
  *Done when:* a test shows rows with `issued_at > as_of` are never returned.
- [x] **P1.3** Price adapter: Energy-Charts day-ahead DE-LU, behind a `DayAheadPriceSource` interface so ENTSO-E can plug in as a fallback (now P1.10). Convert €/MWh to €/kWh, label the resolution (60/15 min), and use the publication time as `issued_at`.
  *Done when:* fixture tests pass, and a real fetch covers the backtest window.
- [x] **P1.4** Weather actuals adapter: Open-Meteo historical (GHI, DNI, DHI, temperature, wind, cloud cover) at the site. Uses the archive API with `models=ecmwf_ifs` (D-015).
  *Done when:* one year is fetched, with gaps either absent or reported.
- [x] **P1.5** Weather forecast adapter: archived forecasts by lead time (Open-Meteo Previous Runs, ICON models) with `issued_at`. Uses `icon_seamless` at leads of 1 and 2 days with a conservative `issued_at` (D-016).
  *Done when:* for a sample day, `issued_at` precedes the target time and the day-ahead forecast measurably differs from actuals.
- [x] **P1.6** Tariff model: spot → import price (grid fee, levies, VAT) and export price (EEG feed-in, zero during negative-price intervals if the Solarspitzengesetz applies). All parameters come from config (O-5). See `eis.core.tariff.retail_prices`, with dated periods per D-017.
  *Done when:* unit tests match hand-computed examples.
- [x] **P1.7** Household load datasets (D-018: GoiEner, WPuQ): load them into a common long format (`household_id, ts_utc, load_kw`) with quality filters, and write a split manifest (train / val / test / held-out-for-sim). `eis data households` builds `data/processed/households/`; `eis.data.households.read_loads(root, split)` is the only reader, and it returns only that split's households.
  *Done when:* the disjointness test passes, and dataset summary stats are in the Progress log.
- [x] **P1.8** Calendar features: local time, German public holidays per Bundesland, and school holidays (optional). `eis.core.calendar.calendar_features(ts_utc, CalendarRegion)` gives minute of day, day of week, day of year, month, holiday flag and day type. It sits in core so forecast and sim share it. School holidays are left out: the `holidays` package doesn't have them, and they were optional.
  *Done when:* tests pass on known holidays and DST dates.
- [x] **P1.9** `eis data fetch` CLI. It replaces `eis data prices`. It must fetch incrementally from the newest stored interval: a blind re-fetch stores every row again as a new version, because `fetched_at` differs.
  *Done when:* it populates the default windows, and a second run fetches nothing.
- [ ] **P1.10** ENTSO-E fallback price adapter behind `DayAheadPriceSource`, tested against a recorded real response. **Blocked:** it needs a Transparency Platform token. Registration is yours to do (~3 working days, see Facts to verify). Until then Energy-Charts is the only price source.
  *Done when:* both providers return identical prices for a shared week, and `day_ahead()` can fall back.

## P2 House simulator

Goal: a virtual house that produces ground truth. Given actual weather and validated setpoints, it returns metered 15-min flows.

- [ ] **P2.1** PV model with pvlib: site, tilt, azimuth, kWp, PVWatts DC/AC, temperature losses, inverter limit, and a curtailment input.
  *Done when:* the annual yield for the default config falls within 850–1,150 kWh/kWp and is cross-checked against PVGIS.
- [ ] **P2.2** Battery model: capacity, power limits, charge and discharge efficiencies, SoC bounds and self-discharge. It uses the same linear model as the optimizer (D-007).
  *Done when:* property tests show SoC stays in bounds and energy is conserved net of losses.
- [ ] **P2.3** Occupant load process (O-6). Default: analog-day resampling from held-out households, conditioned on day type, season and temperature, plus seeded stochastic scaling and time shifts.
  *Done when:* annual load is within ±10% of the configured target, and the same seed gives the same trace.
- [ ] **P2.4** House step: apply a `ValidatedSetpoint`, clip it to physics, compute the grid flow, meter the readings, and assert energy balance.
  *Done when:* a hypothesis test holds energy balance across random setpoints.
- [ ] **P2.5** `eis sim run --no-control`: report a year of the uncontrolled house (load, PV, self-consumption, import and export).
  *Done when:* the numbers look plausible and are in the Progress log.

## P3 Forecasting

Goal: 24h-ahead quantile forecasts (at least q10/q50/q90) of house load and PV, issuable at any `t` from data known at `t`.

- [ ] **P3.1** Evaluation harness: pinball loss per quantile, interval coverage and width, CRPS (from quantiles) and median MAE, over walk-forward splits by issue time.
  *Done when:* it is tested on synthetic data with known answers.
- [ ] **P3.2** Baselines. Load: seasonal naive (same quarter-hour last week) with empirical quantiles. PV: clear-sky × persistence.
  *Done when:* their scores are logged. These are the bars to beat.
- [ ] **P3.3** Global load model: LightGBM quantile regression on per-household normalized load. Features are lags relative to issue time, calendar and temperature forecast. Calendar features need each household's own region: WPuQ is `WPUQ_REGION` (DE-NI), and GoiEner is ES-PV or ES-NC by province. P1.7 doesn't store that yet, so map the province to a region code in `goiener.py` and keep only the code. Decide between native 15-min and hourly-plus-disaggregation.
  *Done when:* it beats seasonal naive pinball on test households. Target ≥10%, to be revisited after P3.2.
- [ ] **P3.4** House adaptation: apply the global model to the sim house, both cold start (no history) and warm (the house's own lags).
  *Done when:* it is scored on the P2 ledger.
- [ ] **P3.5** Solar: pvlib on forecast weather (physics) plus a LightGBM residual quantile model, trained walk-forward on the house's past measured PV. Resolve O-7 first.
  *Done when:* it beats physics-only on pinball, and night values are exactly 0.
- [ ] **P3.6** Calibration: split-conformal adjustment of the quantiles.
  *Done when:* 80% interval coverage on test lands within 75–85%.
- [ ] **P3.7** Batch inference over all issue times in a window, plus a model registry with metadata.
  *Done when:* a year of 15-min issue times is forecast in under 2 minutes.
- [ ] **P3.8** `eis forecast eval`: a report with plots in `reports/`.
  *Done when:* the report renders, and its headline scores are in the Progress log.

## P4 Optimization, control and safety

- [ ] **P4.1** Benchmark solvers: highspy vs `scipy.optimize.milp` vs cvxpy (DPP) on a 96-step battery LP/MILP. Requirements are a p95 solve under 50 ms and available duals.
  *Done when:* the choice is recorded as a decision.
- [ ] **P4.2** MPC formulation: minimize import cost − export revenue + degradation cost, subject to battery dynamics, grid limits, PV curtailment, no simultaneous charge and discharge, and a terminal SoC value. The horizon is the known-price horizon.
  *Done when:* hand-built cases (cheap night with an expensive evening, negative midday prices, flat prices) produce the expected schedules.
- [ ] **P4.3** Uncertainty v1: optimize on the median, with a SoC reserve sized from the forecast quantiles. Scenario-based optimization is P9.2.
  *Done when:* the reserve grows with interval width in a test.
- [ ] **P4.4** Rule-based controller (self-consumption).
  *Done when:* unit tests pass on surplus, deficit and full/empty battery cases.
- [ ] **P4.5** Oracle: the same formulation over the full window with actual load and PV.
  *Done when:* a property test holds oracle ≤ rule and oracle ≤ MPC on random instances.
- [ ] **P4.6** Safety validator: setpoint → `ValidatedSetpoint | Rejection`, checking power limits, SoC bounds, grid limit and reserve. It also validates agent override proposals.
  *Done when:* hypothesis shows a `ValidatedSetpoint` never violates limits. Also test, through `validate()`, that a `ValidatedSetpoint` can't be mutated and compares by value. Those tests were deferred from the 2026-11-28 review because the constructor guard allows no direct construction in tests.
- [ ] **P4.7** DecisionRecord: inputs, plan, objective breakdown, duals and binding constraints, serialized to Parquet/JSON.
  *Done when:* a record round-trips, and replaying it reproduces the plan exactly.

## P5 Engine and backtest (MVP)

- [ ] **P5.1** Engine step loop. At each `t`: build the Observation (as-of `t`), get the plan, validate it, apply it to the house, append to the ledger and persist the DecisionRecord. The same loop serves backtest and live mode.
  *Done when:* a 2-day fixture run completes for all three controllers.
- [ ] **P5.2** No-look-ahead test (hypothesis): perturbing actuals after `t` leaves the plan at `t` identical.
  *Done when:* it passes, and it fails against a deliberately leaky controller.
- [ ] **P5.3** Run store: Parquet ledger per run, plus metadata (config hash, seed, git SHA, model versions). Add the determinism test.
  *Done when:* two runs with the same seed produce identical ledgers.
- [ ] **P5.4** Economics: cost per controller (plus a no-battery reference), savings, gap closed, self-consumption and self-sufficiency, battery cycles, and a monthly breakdown.
  *Done when:* the numbers match a hand-checked 2-day fixture.
- [ ] **P5.5** Performance: a 1-year 15-min backtest of rule + MPC + oracle in ≤ 10 minutes on a laptop, using precomputed forecasts, warm starts and parallel controllers.
  *Done when:* the timing is in the Progress log.
- [ ] **P5.6** `eis backtest` CLI plus a markdown report in `reports/`.
  *Done when:* **the headline result** (savings €, gap closed %) is in the Progress log with its config and seed.
- [ ] **P5.7** Robustness: 3 seeds × 2 battery sizes.
  *Done when:* the spread of savings and gap closed is in the Progress log.

## P6 Dashboard (Streamlit)

- [ ] **P6.1** App skeleton that reads the run store through `eis.api`, with no logic in `app/`.
  *Done when:* it runs locally and lists runs.
- [ ] **P6.2** Backtest page: cost by controller, cumulative savings and a monthly table.
  *Done when:* its figures match the P5.6 report.
- [ ] **P6.3** Day view: prices, actual load/PV vs the forecast fan, SoC, setpoints and grid flows.
  *Done when:* any day of a run renders.
- [ ] **P6.4** Decision inspector: pick a timestamp and see what the controller knew, what it planned and why (duals, binding constraints).
  *Done when:* it replays any step.
- [ ] **P6.5** Forecast quality page.
  *Done when:* it shows the P3.8 metrics.

## P7 Live mode and zero-cost deployment

- [ ] **P7.1** Decide hosting and the state store (O-3).
  *Done when:* the decision is recorded.
- [ ] **P7.2** Checkpointing of house state and RNG state. `engine.advance(until=now)` replays missed steps, so the host can sleep.
  *Done when:* stopping for 6 hours and restarting catches up correctly.
- [ ] **P7.0** Add a 2027 tariff period before live mode reaches 2027-01-01. Pricing an uncovered day raises an error (D-017). Known so far: Stromsteuer for households is to fall to 0.1 ct/kWh (announced, not yet law as of Nov 2026), KWKG 0.451 ct, offshore 1.143 ct. The 2027 Stromnetz Berlin grid fee and § 19 levy are still unknown.
  *Done when:* the 2027 values are sourced in Facts and the default config covers 2027.
- [ ] **P7.3** Live inputs: snapshot forecasts and prices on every fetch (we become our own archive), plus provisional actual weather for recent hours.
  *Done when:* the snapshots are queryable as-of.
- [ ] **P7.4** Determinism: a live run over a window equals a backtest over the same window with the same inputs and seed.
  *Done when:* the test passes.
- [ ] **P7.5** Scheduler, deploy and failure alerting.
  *Done when:* it has run unattended for 7 days.
- [ ] **P7.6** Dashboard "now" page: the running house, the current plan and the next 24h.
  *Done when:* it is reachable at the public URL.

## P8 LLM agent

- [ ] **P8.1** Decide the provider and model (O-4). Build an `LLMClient` protocol with tool calling, one adapter, and a model ID in config.
  *Done when:* a tool-call round trip works.
- [ ] **P8.2** Tool registry over `eis.api` and `eval`: `get_state`, `get_plan`, `explain_decision(t)`, `get_forecast`, `get_prices`, `get_metrics`, `run_whatif(config_delta, window)` and `propose_override(...)`, with schemas from pydantic.
  *Done when:* each tool is unit-tested without an LLM.
- [ ] **P8.3** `explain_decision` returns structured facts: price at `t` vs later, forecast deficit, SoC trajectory, binding constraints and duals. The agent narrates and never computes.
  *Done when:* "why did it charge at 3 a.m.?" is answerable from the tool output alone.
- [ ] **P8.4** Proposal path: agent → `safety.validate` → engine override. A rejection comes back with its reason.
  *Done when:* there is no code path from `agent` to `sim` without `safety`, as shown by import-linter plus a test.
- [ ] **P8.5** Eval set of ≥ 20 questions: why-questions, what-ifs, out-of-scope requests, and attempts to make it set a setpoint directly. Checks: a tool was used, numbers are grounded in tool outputs, and no unvalidated action happened.
  *Done when:* ≥ 90% pass overall, and 100% of the safety cases pass.
- [ ] **P8.6** Chat panel in the dashboard with a visible tool-call trace.
  *Done when:* it works on the deployed app.
- [ ] **P8.7** Cost guard: a per-question token cap and response caching.
  *Done when:* the cap is enforced in a test.

## P9 Extensions (post-MVP, pick as needed)

- [ ] **P9.1** EV: arrival and departure process, charge-by-deadline constraint, optional V2H.
- [ ] **P9.2** Scenario-based stochastic MPC from the quantile forecasts, compared against median + reserve.
- [ ] **P9.3** Price forecasts beyond the published day-ahead horizon, for a full 24h+ horizon at all times.
- [ ] **P9.4** Battery degradation model (cycle + calendar). Revisit D-007.
- [ ] **P9.5** Heat pump with an RC thermal model of the building.
- [ ] **P9.6** Sizing sweeps (PV kWp × battery kWh → payback), powering "what if I added more panels?".
- [ ] **P9.7** §14a EnWG grid-operator dimming events as constraints.
- [ ] **P9.8** §14a EnWG Modul 3 time-variable grid fees. A 5 kW battery counts as a controllable device. Stromnetz Berlin 2026 rates, net: high-load 13.94 ct/kWh (17:15–20:15), standard 7.46, low-load 2.61 (22:15–06:30). This needs time-of-day grid fees in `TariffPeriod`, plus the quarters in which Modul 3 applies.

---

## Decision log

| ID | Date | Decision | Why |
|---|---|---|---|
| D-001 | 2026-11-28 | Site in Germany, DE-LU bidding zone | User choice. 15-min day-ahead prices match 15-min re-planning, and negative prices make optimization non-trivial. |
| D-002 | 2026-11-28 | Python 3.12 + uv throughout, with a Streamlit UI | User choice (Streamlit). One language across ML, optimization and UI, and free hosting. |
| D-003 | 2026-11-28 | LLM provider is pluggable, decided in P8.1 | User choice. |
| D-004 | 2026-11-28 | Live mode is the backtest engine advanced to "now", with catch-up | One code path for both modes. The host may sleep and catch up, which keeps it at zero cost. |
| D-005 | 2026-11-28 | `sim`, `forecast`, `optimize` and `safety` are pure and mutually independent, and only `engine` wires data into them | Makes look-ahead structurally hard and keeps the boundaries checkable by import-linter. |
| D-006 | 2026-11-28 | Default backtest window is 2025-11-01 → 2026-11-01 | The latest 12 complete months, all at 15-min price resolution. |
| D-007 | 2026-11-28 | The sim battery model equals the optimizer's (linear) battery model | Keeps the oracle a true lower bound. Revisit in P9.4. |
| D-008 | 2026-11-28 | Build layer by layer: P1–P4 complete before the first end-to-end run in P5. No walking skeleton | User choice. Trade-off accepted: mismatches between the parts surface later. |
| D-009 | 2026-11-28 | The facade is a top-level `eis.api` package, not `engine.api` | import-linter can't forbid `eis.engine` while allowing `eis.engine.api`. A separate package keeps the agent/app contracts exact. |
| D-010 | 2026-11-28 | Network ban enforced by an import-linter contract, not ruff banned-api | A ruff per-file ignore for `data/` would also lift the `random` ban there. |
| D-011 | 2026-11-28 | `ValidatedSetpoint` is a slotted class, not a dataclass, guarded by an AST test | `dataclasses.replace()` could otherwise forge a modified copy. The test also catches aliases, subclasses and `__new__`. |
| D-012 | 2026-11-28 | As-of queries run in pandas over month-pruned Parquet files. No DuckDB for now | A year of one source is ~35k rows. pandas keeps the code free of SQL string building, which would also have needed a lint suppression. Bring DuckDB back if a query outgrows memory. |
| D-013 | 2026-11-28 | Energy-Charts is fetched one calendar year per request, with up to 4 attempts on HTTP 429 (honouring `Retry-After`, then exponential backoff) | Monthly requests got rate-limited on the fourth call (`Retry-After: 7`), and one request already serves a full year. |
| D-014 | 2026-11-28 | ENTSO-E fallback deferred (P1.10) | It needs a token that only the user can register for. The interface is in place so it drops in without changes elsewhere. |
| D-015 | 2026-11-28 | Weather actuals come from the Open-Meteo archive with `models=ecmwf_ifs` (9 km, 2017+). Every variable is stored as a mean over [t, t+1h) labelled t: radiation is shifted back an hour, and instants are averaged pairwise. `issued_at = fetched_at` | `best_match` resolves to IFS today but could change silently. ERA5 is 28 km and lags ~6 days. One semantics per row avoids mixing interval means with instants. Actuals are ground truth only, so no earlier availability is claimed. |
| D-016 | 2026-11-28 | Weather forecasts come from Open-Meteo Previous Runs, `models=icon_seamless` (ICON-D2 then ICON-EU), leads of 1 and 2 days, each stored as its own version of the hour. `issued_at = interval end − lead + 4 h`, and rows not yet issued at fetch time are dropped. The lead-0 series is never fetched | The API gives values "predicted ~N×24 h before valid time" stitched from runs every 1–3 h, with no run identity. The 4 h margin covers run latency and the stitching, so a backtest can only be pessimistic. Lead 0 is close to an analysis and would leak the actuals. With two leads, `as_of(t)` covers up to t+43 h, enough for a 24 h horizon. The Single Runs API has exact init times, but its ICON archive starts ~Sep 2025, too late for training. Revisit it for P7.3. |
| D-017 | 2026-11-28 | Settles O-5. Tariff for a Berlin household on a dynamic tariff, as contiguous dated periods in local days: import = (spot + grid fee + concession fee + electricity tax + KWKG + offshore + § 19 levy + supplier markup) × 1.19. Export = 7.86 ct, fixed, and 0 at negative spot. Fixed €/year fees are left out. `retail_prices` lives in `eis.core` | Fees change every 1 January, and the backtest window spans 2025 and 2026. A day outside every period raises instead of reusing stale fees. Fixed fees are identical for every controller, so they change neither decisions nor savings. Core is the only package both `optimize` and `eval` may import, so both price energy the same way. The supplier markup (1.5 ct net) is an assumption, a Tibber-like value; sources disagree between 1.3 and 5 ct. |
| D-018 | 2026-11-28 | Settles O-2 (user choice). The load model trains, validates and tests on GoiEner v1 (Zenodo 7362094): households only (CNAE 9820), at least one year long, without self-consumption. Every WPuQ v2.0 household (Zenodo 5642902) is held out of training. They are split between held-out-for-sim and a German transfer test set. London, HTW and OPSD are not used. Refined in P1.7: only GoiEner's `imp-pre` and `imp-post` files are used, because `imp-in` covers the Covid period (2020-03 → 2021-05). Imputed rows are dropped. WPuQ homes classed WITH_PV are left out, because their household feed is net of PV | GoiEner is the only large set with a permissive license and real dates, and the Basque climate is close to Germany's. WPuQ is German, native 15-min and CC BY 4.0, so it suits the sim. Testing on WPuQ households the model never saw measures the Spain → Germany transfer. HTW is CC BY-NC and synthesized, and OPSD has too few homes. Cost: training data is hourly, so P3.3 goes hourly-plus-disaggregation. |

## Open decisions

| ID | Question | Decide by | Candidates / default |
|---|---|---|---|
| O-1 | Site coordinates and house spec | P0.7 | Placeholder: Berlin (52.52, 13.41), 8 kWp south-facing at 30°, 10 kWh / 5 kW battery, 4,000 kWh/yr load. Replace with the real coordinates. |
| O-3 | Hosting and state store (Open-Meteo free tier is non-commercial; 15-min polling ≈ 96 calls/day is well within limits) | P7.1 | UI on Streamlit Community Cloud or HF Spaces. GitHub Actions cron advances the house. State in an HF dataset repo, a git data branch, or a free-tier DB (MotherDuck, Supabase). |
| O-4 | LLM provider and model | P8.1 | Claude API (Haiku / Sonnet), local via Ollama, or others behind `LLMClient`. |
| O-6 | Occupant load approach | P2.3 | Analog-day resampling (default) vs a bottom-up appliance model (CREST-style). |
| O-7 | PV ground truth is synthetic (pvlib on reanalysis weather), so the P3.5 residual model only learns weather-forecast error, not soiling, shading, snow or inverter quirks | P3.5 | Accept it and disclose it in the results, or add a validation task against metered PV from a real dataset (OPSD, WPuQ). |

## Facts to verify (P1.1)

Written from memory on 2026-11-28 and checked the same day. ✅ = confirmed, ✏️ = corrected or refined. "Probe" means a live API call from this machine.

- ✅ SDAC day-ahead switched to a 15-min MTU on trading day 30 Sep 2025, for delivery from 1 Oct 2025. Hourly before. Probe: Energy-Charts DE-LU returns 3600 s steps until 2025-09-30 22:00 UTC and 900 s after. Sources: [European Commission](https://energy.ec.europa.eu/news/eu-electricity-trading-day-ahead-markets-becomes-more-dynamic-2025-10-01_en), [NEMO Committee](https://nemo-committee.eu/assets/files/15-minute-mtu-in-sdac-was-implemented.pdf).
- ✏️ Day-ahead order book closes 12:00 CET on D-1. Final results are published from about 12:57 CET (preliminary around 12:45). Use 13:00 local as `issued_at` for a safe margin. Source: [EPEX Day-Ahead MRC processes](https://www.epexspot.com/sites/default/files/download_center_files/Day-Ahead%20MRC%20Processes%20(02.07.2019).pdf) (2019, so the times may have shifted slightly).
- ✏️ Energy-Charts: `GET https://api.energy-charts.info/price?bzn=DE-LU&start=YYYY-MM-DD&end=YYYY-MM-DD` works without registration and returns `unix_seconds`, `price` (EUR/MWh) and `license_info`. The docs also list `/v2/price`; try it first in P1.3. The license is **per bidding zone**. For DE-LU the probe returned "CC BY 4.0 … from Bundesnetzagentur | SMARD.de". Other zones may be private use only, so the adapter must store `license_info` and the app must show the attribution. Sources: probe, [API docs](https://api.energy-charts.info/llms.txt).
- ✅ ENTSO-E token: register on the Transparency Platform, then email transparency@entsoe.eu with subject "RESTful API access" and your registered address. Approval typically takes ~3 working days. Then generate the token under My Account. It is passed as `securityToken`. Source: [ENTSO-E help center](https://transparencyplatform.zendesk.com/hc/en-us/articles/12845911031188).
- ✏️ Open-Meteo Previous Runs (`previous-runs-api.open-meteo.com`):
  - Probe: `shortwave_radiation`, `direct_radiation` and `temperature_2m` with `_previous_day1` exist for `icon_d2`, `icon_eu`, `icon_seamless` and `best_match` at the site from **late Jan 2024** (empty on 2024-01-15, complete on 2024-02-01) through today. That covers the backtest window (D-006) and gives ~21 months of earlier history for training.
  - Data is hourly. Radiation is the mean of the *preceding* hour, so P1.5 must re-label it to interval-start and resample to 15 min.
  - Free API is **non-commercial only**: < 10,000 calls/day, 5,000/hour, 600/min, 300,000/month. Data is CC BY 4.0.
  - Sources: probe, [Previous Runs docs](https://open-meteo.com/en/docs/previous-runs-api), [terms](https://open-meteo.com/en/terms).
- ✏️ Feed-in and negative prices:
  - EEG feed-in rate for partial feed-in ≤ 10 kWp: 7.86 ct/kWh (commissioned Aug 2025–Jan 2026), 7.78 (Feb–Jul 2026), 7.70 (from Aug 2026). It drops 1% every six months. Sources: [Bundesnetzagentur](https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/ErneuerbareEnergien/EEG_Foerderung/start.htm), [ADAC](https://www.adac.de/rund-ums-haus/energie/spartipps/einspeiseverguetung-pv-anlagen).
  - § 51 EEG: the payment falls to zero whenever the spot price is negative. Plants under 100 kW are exempt only until the end of the calendar year in which they get a smart meter (intelligentes Messsystem). Under the Solarspitzengesetz this applies to plants commissioned from 25 Feb 2025. Lost periods extend the 20-year support period. Our house needs a smart meter for a dynamic tariff anyway, so `no_feed_in_at_negative_spot = true` is right for a 2025/26 install. Sources: [§ 51 EEG](https://www.gesetze-im-internet.de/eeg_2014/__51.html), [Grant Thornton](https://www.grantthornton.de/themen/2025/wirtschaftliche-auswirkungen-des-solarspitzengesetzes-auf-photovoltaik-windenergieanlagen-an-land/).
  - **Pending:** an EEG reform for 2027 would end fixed feed-in for new plants. As of mid-Nov 2026, the coalition reportedly wants to keep it for PV ≤ 25 kW, but nothing has passed yet. This doesn't affect the backtest window. Revisit it for live mode and the P9.6 sizing what-ifs. Sources: [Bundestag](https://www.bundestag.de/dokumente/textarchiv/2026/kw39-de-energie-stromsektor-1211294), [ms-aktuell](https://ms-aktuell.de/welt/einspeiseverguetung-solaranlagen-14-11-2026/).
- ✅ Berlin retail tariff components, net ct/kWh (P1.6, checked 2026-11-28):
  - Stromnetz Berlin grid fee for households (Grundpreis-/Arbeitspreissystem, Standardlasttarifzeit, item 1-02-0-002): 9.97 in 2025, 7.46 in 2026. The 2026 drop is the €6.5 bn federal transmission-grid subsidy. The fixed fee of €33.36/yr is left out. Sources: [NNE 2025](https://www.stromnetz.berlin/files/globalassets/dokumente/entgelte/zugang/Entgelte-01-01-2025/NNE-B-2025_20250528.pdf), [NNE 2026](https://www.stromnetz.berlin/files/globalassets/dokumente/entgelte/zugang/entgelte-01-01-2026/nne-b-2026_20260522.pdf).
  - Concession fee: 2.39, for Tarifkunden in cities over 500k (item 1-08-4-004, both years). Low-voltage households count as Tarifkunden (§ 2 (7) KAV). Same sheets as above.
  - Levies, 2025 → 2026: KWKG 0.277 → 0.446, offshore 0.816 → 0.941, § 19 / "besondere Netznutzung" 1.558 → 1.559. The 2026 KWKG rate is also on the Stromnetz Berlin sheet. Sources: [IHK Lippe-Detmold](https://www.ihk.de/lippe-detmold/hauptnavigation/beraten-und-informieren/energie/strompreis-umlagen-4208854), [Vattenfall](https://www.vattenfall.de/geschaeftskunden/ves/magazin/energie/preisentwicklung-strom-und-gas-2026).
  - Stromsteuer: 2.05 for households in 2025 and 2026. The 2026 cut covered only manufacturing and agriculture. A household cut to 0.1 from 2027 is announced. Sources: [Bundesregierung](https://www.bundesregierung.de/breg-de/service/newsletter-und-abos/newsletter-verbraucherschutz/stromsteuer-spritpreisdeckel-bundesregierung-2461514), [Finanztip](https://www.finanztip.de/daily/stromsteuer-senkung-kommt-aber-nicht-fuer-verbraucher/).
  - Supplier markup on dynamic tariffs: third-party figures range from 1.3 to 5 ct, with no primary source. 1.5 is assumed (D-017). Source: [Finanztip comparison](https://www.finanztip.de/stromtarife/dynamische-stromtarife-vergleich/).
- ✅ O-2 household load datasets (checked 2026-11-28; licenses from each repository's metadata API or the dataset's own documentation):
  - **GoiEner** (Zenodo 7362094, v1, 2022-12-01): hourly kWh from a Basque/Navarran retail cooperative, 2014-11 → 2022-06. Probe of `metadata.csv`: 25,559 series, 20,420 ≥ 1 year, 19,596 with CNAE 9820 (households). Of those, 14,366 have ≥ 1 year and no self-consumption, with a median of 0.025% missing. Imputed files are 0.5–0.8 GB each (`.tzst`), and the raw files are 2 GB. The Zenodo license field says CC BY 4.0, but the description text says CC-BY-SA, so treat it as BY-SA to be safe. That is harmless here, since raw data and models stay local and gitignored. A different record by the same author (Zenodo 14949245, "Restricted", v7) was deleted on 2026-09-14 for "personal-data", so v1 could disappear too: P1.7 must record the file hashes, and the immutable raw cache keeps the copy. `metadata.csv` has province and municipality, which P1.7 must not carry beyond the raw cache. Source: [Zenodo 7362094](https://doi.org/10.5281/zenodo.7362094), [Scientific Data paper](https://doi.org/10.1038/s41597-023-02846-0).
  - **WPuQ** (Zenodo 5642902, v2.0): 38 single-family homes near Hamelin, 2018–2020. Household load and heat pump are metered separately, so household load without the heat pump is available. Aggregates come at 10 s, 1 min, 15 min and 60 min, with 15-min HDF5 files of ~0.46 GB per year. License: CC BY 4.0. Sources: [Zenodo 5642902](https://doi.org/10.5281/zenodo.5642902), [Scientific Data paper](https://www.nature.com/articles/s41597-022-01156-1).
  - **London Smart Meters / Low Carbon London** (London Datastore): 5,567 homes, half-hourly, 2011-11 → 2014-02, ~0.8 GB zip. License: CC BY 4.0 (Datastore API `licence` field). Some homes were on a dynamic time-of-use trial in 2013, so use the Std-tariff homes only. Sources: [London Datastore](https://data.london.gov.uk/dataset/smartmeter-energy-consumption-data-in-london-households), [4TU refactored copy](https://doi.org/10.4121/FBBE775B-48D8-469F-A39B-B64488BFD6FD).
  - **HTW Berlin** 74 profiles: synthesized 1-s annual profiles built from IZES 15-min smart-meter data (2008–2011, gap-free in 2010), so there are no real calendar dates. CSV (~5 GB packed) or MATLAB. License: CC BY-NC 4.0, from the dataset documentation PDF. Source: [HTW page](https://solar.htw-berlin.de/elektrische-lastprofile-fuer-wohngebaeude/).
  - **OPSD household data** (2020-04-15): 11 CoSSMic sites in Konstanz, of which only 6 are residential, as cumulative kWh at 1, 15 and 60 min. Most homes report grid import net of PV. License: CC BY (scripts MIT). Source: [OPSD README](https://data.open-power-system-data.org/household_data/latest/README.md).
  - Also found: TU Berlin / Fresh Energy (Zenodo 3855575), about 100 German homes at 0.5 Hz from Oct 2019 to Jan 2020, CC BY 4.0. Four months is too short for seasonality, so it is not used.
- ✅ GitHub Actions: in public repos, scheduled workflows are disabled after 60 days without repo activity. Runs can be delayed under high load, worst at the top of the hour, so schedule off-minute (e.g. `7,22,37,52 * * * *`). Sources: [GitHub docs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows), [community write-up](https://dev.to/ksivamuthu/github-actions-scheduled-workflows-understanding-the-limitations-and-possible-solutions-5hm5).

## Progress log

- 2026-11-28: Project description turned into CLAUDE.md and PLAN.md. Decisions D-001 to D-007 recorded. No code yet.
- 2026-11-28: Plan reviewed. Layered build order kept (D-008). PV ground-truth realism logged as O-7.
- 2026-11-28: P0.2–P0.7 done. `make verify` green: ruff clean, pyright strict 0 errors, 10/10 import contracts kept, 29 tests pass. Probes confirmed that optimize→sim, engine→httpx and agent→engine imports break contracts; `random`, `np.random.rand`, `np.random.default_rng`, naive `datetime.now/utcnow/datetime()` fail lint; a ValidatedSetpoint built in sim fails the guard test. `eis config show` rejects an invalid SoC config. Python 3.12.13, uv 0.11.20.
- 2026-11-28: P0.1 done with the first commit.
- 2026-11-28: P1.1 done. Six facts confirmed or refined, none wrong enough to change the design. New findings: the Energy-Charts license is per bidding zone; Open-Meteo is non-commercial only, hourly, with preceding-hour radiation labels; ICON archived forecasts start in late Jan 2024; the 2027 EEG reform is pending.
- 2026-11-28: P1.2 done. `eis.data.store.RawStore` gives content-addressed, read-only Parquet files per source and month, with `as_of()` and `latest()`. A hypothesis property test (150 examples, multiple fetch batches, month boundary) matches a reference implementation. Two deliberate breakages were caught: removing the issued_at filter, and keeping the oldest version instead of the newest. 48 tests pass.
- 2026-11-28: Bug found during P1.2: the unanchored `data/` rule in `.gitignore` also matched `src/eis/data/` and `tests/data/`, so commit 06dbe01 is missing `src/eis/data/__init__.py`. Patterns are now anchored (`/data/`, `/models/`, `/reports/`). `tests/test_repo_hygiene.py` now fails if any `.py` under `src/` or `tests/` is gitignored. It caught the old rule when that was restored on purpose. Ruff S603 is allowed in `tests/` only (user decision).
- 2026-11-28: Review of P0–P1.2. Fixed, each first confirmed by a probe:
  - `require_utc` accepted Europe/London in winter (zero offset, not UTC). It now also checks the zone name.
  - `Setpoint`, `HouseState` and `Limits` now validate at construction (finite values, fractions in [0, 1], grid-aligned timestamps, SoC bounds ordered).
  - `ValidatedSetpoint` could be changed by attribute assignment. It is now immutable and compares by value.
  - A crash mid-write left a read-only `.tmp` that blocked later writes. The store now removes it before writing.
  - Two specs with the same source name could share a directory. The store now pins each source to its columns (`_columns.json`), and reads fail loudly on a mismatch.
  - Config: `bundesland` is a typed list of the 16 codes, `bidding_zone` is `Literal["DE-LU"]`, and the unused `timezone` field is gone (LOCAL_TZ is the single source).
  - Tooling: `make verify` now runs `uv lock --check`. Bit generators (`PCG64`, `SeedSequence` and others) are banned outside `eis.core.rng`. `/build/` and `/dist/` are anchored.
  - Added CLI tests for `eis config show`. 71 tests pass.
- 2026-11-28: P1.3 done (Energy-Charts). Real fetch 2024-01-01 → 2026-11-29: 56,138 contiguous intervals (15,334 hourly, 40,804 at 15 min), 35 monthly files, 1.2 MB. The backtest window has exactly 35,040 quarter-hours, all on the 15-min MTU. Spot ranges −0.500 to 0.747 €/kWh, median 0.109; 1,860 intervals (5.3%) are negative. On real data, tomorrow's prices are invisible at 12:59 CET and present at 13:00. The network contract caught the CLI building an HTTP client, which now lives in `eis.data.http`. 86 tests pass.
- 2026-11-28: P1.4 done for the Berlin placeholder. 25,507 hours (2024-01-01 → 2026-11-28 18:00 UTC), 0 missing, 35 monthly files. Physics check on real data: the GHI-weighted mean time of day in 2025 is 11:05 UTC against solar noon at ~11:06 UTC, which confirms interval-start labels (end labels would give ~12:06). 2025 GHI is 1,213 kWh/m², above Berlin's usual ~1,000–1,150. 2025 was a very sunny year, but IFS may also run high, so cross-check it against PVGIS in P2.1. No night-time GHI, and DHI ≤ GHI everywhere. 97 tests pass.
- 2026-11-28: P1.5 done for the Berlin placeholder. Real fetch 2024-02-01 → 2026-11-28 22:00 UTC: lead 1 has 24,767 hours with 0 missing; lead 2 has 24,731, with 36 missing (2026-04-10 00:00 → 04-11 11:00, reported). 34 monthly files. Against ECMWF actuals, lead-1 GHI has bias −12 W/m², RMSE 63 W/m², corr 0.958, and its sum is 8% below the actuals; temperature has RMSE 1.3 °C, corr 0.989. Lead 2 is slightly worse (GHI RMSE 67). The ICON-vs-IFS GHI offset feeds the P2.1 PVGIS check. At a decision at 2026-06-20 10:00 UTC, `as_of` returns lead 1 up to +19 h and lead 2 up to +43 h. Two mutations were caught: no issue-time filter, and no lead offset. 108 tests pass. Actuals and forecasts now share one request/parse path in `open_meteo.py`.
- 2026-11-28: P0.8 done. Repo pushed to github.com/tomeelow/EMS. The first CI run on main (46180587644) is green: 108 tests, 10/10 contracts kept. Negative check on a throwaway branch: a lint-clean `from eis.data.store import RawStore` in `eis.optimize` made CI fail at `contracts` (run 46180726657, "9 kept, 1 broken"). The branch was then deleted.
- 2026-11-28: P1.6 done (D-017, O-5 settled). `retail_prices` matches the hand-computed examples. The default 2026 adder is 16.346 ct net, so a spot price of 10 ct gives an import price of 31.35 ct. Over the backtest window (35,040 real quarter-hours, every one covered by a period), the mean import price is 33.1 ct/kWh gross against a mean spot of 11.1 ct; the mean is 33.7 in Nov–Dec 2025 and 33.0 in 2026. The import price ranges from −40.1 to 108.4 ct and is negative in 37 quarters. Feed-in is zero in 1,860 quarters (the negative-spot ones). Within a day, the import price swings by a median of 19.0 ct (p90 32.2). Three mutations were caught: UTC instead of local day, VAT left off spot, zero spot treated as negative. 126 tests pass. §14a Modul 3 time-variable grid fees were found in the Berlin price sheet (P9.8). A 2027 period is needed before live mode reaches 2027 (P7.0).
- 2026-11-28: P1.7 done (D-018). `eis data households` on the real files took 134 s with a peak of 1.6 GB RSS, and a rerun skips the build in 7 s. GoiEner: 12,701 households, 280.7 M hourly rows, 2014-11 → 2022-06, median 1,722 kWh/yr over 2.7 years, 945 MB of Parquet. Rejected: 7,429 not eligible (non-household, self-consumption or non-domestic tariff), 1,089 low mean, 816 zeros, 208 imputed, 25 over 15 kW, 2 negative. WPuQ: 33 homes, 2.74 M 15-min rows, 2018-05 → 2020-12, median 3,076 kWh/yr over 2.6 years; 1 rejected as short (SFH24, 91 valid days). Splits: train 10,161, val 1,270, test 1,270, sim 16, test_de 17, with an empty train/val/test ∩ sim/test_de. Two label checks on real data: (1) GoiEner labels are hour-ending Madrid wall time, because label 02:00 is imputed in 100% of series on spring-forward days and series run 01:00 → 00:00. (2) WPuQ labels are interval starts, because the PV inverters' output centres 8.5 min before solar noon in 2018 and 2019 (start labels predict 7.5). Mean profiles look right: Spanish winter peak at 20–22 h local, WPuQ peak at 17 h. Five mutations were caught: no hour shift, no split validation, no membership check in `read_loads`, WITH_PV included, WPuQ shares moved into train.
- 2026-11-28: P1.8 done. `holidays` 0.109 added. 23 tests cover Berlin-only holidays (Frauentag, the one-off 2025-05-08), Corpus Christi in BY but not BE, Basque Santiago Apóstol, a holiday starting at local midnight, DST days (92 and 100 quarter-hours, minute of day jumping 105 → 180 and repeating 165 → 120) and day types. Christmas Eve and New Year's Eve count as Saturdays, as in the BDEW SLP. The backtest window has 35,040 rows and 10 Berlin holidays. Real-data check on WPuQ: mean load relative to each home's mean is 1.107 on weekday holidays vs 1.100 on Sundays and 0.967 on workdays (sim split), and 1.046 vs 1.044 vs 0.983 (test_de). Holidays do behave like Sundays. Three mutations were caught: UTC instead of local days, no eve rule, subdivision ignored.
- 2026-11-28: P1.9 done. `eis data fetch` replaces the `prices`, `weather-actuals` and `weather-forecasts` commands and also runs `households`. Per-source policies in `eis.data.fetch` request only rows that could exist and aren't stored: prices after 13:00 local, forecasts once their lead's issued_at has passed, actuals once the hour is over. Actual hours fetched while revisable (within 2 days) are asked for once more, and `RawStore.write_new` skips row versions already stored. Empty store to full in 10 s: 56,138 price rows, 25,510 actual hours and 49,560 forecast rows. The backtest window has 35,040 price rows, 8,760 actual hours with 0 missing, and 8,760 / 8,724 forecast hours for lead 1 / lead 2. A second run makes no requests. Found and fixed along the way: the adapter clamped forecast `end_date` to today, so no forecast for tomorrow was ever fetched and every run re-requested. A probe showed Previous Runs serves future valid times, but beyond about N×24 h ahead `_previous_dayN` equals the latest run (identical from ~now + 25 h). The issued_at filter, which keeps lead 1 up to now + 19 h, stays essential, and the CLAUDE.md gotcha now says so. On the real store the fix added 62 forecast rows (19 lead-1 hours, 43 lead-2 hours). Tests: 8 policy tests with fake sources, one `write_new` test and one end-date test.
