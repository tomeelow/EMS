# Implementation plan

Progress tracker for the Energy Intelligence Platform. [CLAUDE.md](CLAUDE.md) → *Progress tracking* explains how to maintain it.

Legend: `[ ]` todo · `[~]` in progress · `[x]` done · `[-]` dropped (reason inline)

## Current focus

- **Phase:** P1 Data (P0 done except P0.8)
- **Next task:** P1.1
- **Blocked on:** P0.8 needs a GitHub remote; O-1 real site coordinates before P1.4
- **Last updated:** 2026-11-28

## Milestones

| Phase | Outcome | Exit check | Status |
|---|---|---|---|
| P0 Foundations | An empty repo where the invariants are already checks | `make verify` is green, and a forbidden import makes it fail | Done except P0.8 (CI, needs a remote) |
| P1 Data | Prices, weather (forecast + actual) and household data are cached and queryable as-of | `eis data fetch` covers the backtest window, and the as-of tests pass | Not started |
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
- [ ] **P0.8** CI: a GitHub Actions workflow that runs `make verify` on push. This needs a GitHub remote, so skip it until one exists.
  *Done when:* a green run shows on GitHub.

## P1 Data layer

Goal: cache every external input locally, stamp it with when it was known, and make it queryable as-of.

- [ ] **P1.1** Check every item under *Facts to verify*, and fix CLAUDE.md where they're wrong.
  *Done when:* each item is ticked or corrected, with its source.
- [ ] **P1.2** Cache layer: an immutable raw store (Parquet, partitioned by source and date) with `issued_at` / `fetched_at` columns, DuckDB views, and an `as_of` query helper.
  *Done when:* a test shows rows with `issued_at > as_of` are never returned.
- [ ] **P1.3** Price adapter: Energy-Charts day-ahead DE-LU, with ENTSO-E as a fallback behind the same interface. Convert €/MWh to €/kWh, label the resolution (60/15 min), and use the publication time as `issued_at`.
  *Done when:* fixture tests pass, and a real fetch covers the backtest window.
- [ ] **P1.4** Weather actuals adapter: Open-Meteo historical (GHI, DNI, DHI, temperature, wind, cloud cover) at the site.
  *Done when:* one year is fetched, with gaps either absent or reported.
- [ ] **P1.5** Weather forecast adapter: archived forecasts by lead time (Open-Meteo Previous Runs, ICON models) with `issued_at`.
  *Done when:* for a sample day, `issued_at` precedes the target time and the day-ahead forecast measurably differs from actuals.
- [ ] **P1.6** Tariff model: spot → import price (grid fee, levies, VAT) and export price (EEG feed-in, zero during negative-price intervals if the Solarspitzengesetz applies). All parameters come from config (O-5).
  *Done when:* unit tests match hand-computed examples.
- [ ] **P1.7** Household load datasets (O-2): load them into a common long format (`household_id, ts_utc, load_kw`) with quality filters, and write a split manifest (train / val / test / held-out-for-sim).
  *Done when:* the disjointness test passes, and dataset summary stats are in the Progress log.
- [ ] **P1.8** Calendar features: local time, German public holidays per Bundesland, and school holidays (optional).
  *Done when:* tests pass on known holidays and DST dates.
- [ ] **P1.9** `eis data fetch` CLI.
  *Done when:* it populates the default windows, and a second run fetches nothing.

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
- [ ] **P3.3** Global load model: LightGBM quantile regression on per-household normalized load. Features are lags relative to issue time, calendar and temperature forecast. Decide between native 15-min and hourly-plus-disaggregation.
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
  *Done when:* hypothesis shows a `ValidatedSetpoint` never violates limits.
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

## Open decisions

| ID | Question | Decide by | Candidates / default |
|---|---|---|---|
| O-1 | Site coordinates and house spec | P0.7 | Placeholder: Berlin (52.52, 13.41), 8 kWp south-facing at 30°, 10 kWh / 5 kW battery, 4,000 kWh/yr load. Replace with the real coordinates. |
| O-2 | Training data for the load model | P1.7 | Large: GoiEner (Spain, ~25k customers, hourly) and London Smart Meters (UK, ~5.5k homes, 30-min). German but small: WPuQ (Hamelin), HTW Berlin profiles, OPSD household data. Likely approach: train on a large set and hold out German households for the sim. Licenses need checking. |
| O-3 | Hosting and state store | P7.1 | UI on Streamlit Community Cloud or HF Spaces. GitHub Actions cron advances the house. State in an HF dataset repo, a git data branch, or a free-tier DB (MotherDuck, Supabase). |
| O-4 | LLM provider and model | P8.1 | Claude API (Haiku / Sonnet), local via Ollama, or others behind `LLMClient`. |
| O-5 | Tariff parameters | P1.6 | Grid fee, levies, VAT 19%, the EEG feed-in rate for the install year, and whether the Solarspitzengesetz applies. |
| O-6 | Occupant load approach | P2.3 | Analog-day resampling (default) vs a bottom-up appliance model (CREST-style). |
| O-7 | PV ground truth is synthetic (pvlib on reanalysis weather), so the P3.5 residual model only learns weather-forecast error, not soiling, shading, snow or inverter quirks | P3.5 | Accept it and disclose it in the results, or add a validation task against metered PV from a real dataset (OPSD, WPuQ). |

## Facts to verify (P1.1)

Written from memory on 2026-11-28. Confirm them before building on them.

- [ ] SDAC day-ahead switched to a 15-min MTU on 1 Oct 2025, and was hourly before.
- [ ] Day-ahead results publish at roughly 12:45–13:00 CET.
- [ ] The Energy-Charts API price endpoint for DE-LU, plus its license and required attribution.
- [ ] The ENTSO-E Transparency API token process (fallback source).
- [ ] When Open-Meteo Previous Runs coverage starts, which ICON variables it archives (GHI/DNI/DHI?), and its free-use limits.
- [ ] The current EEG feed-in rate and the Solarspitzengesetz rules for a 2025/26 install.
- [ ] GitHub Actions scheduled workflows are best-effort (they can be delayed) and get disabled after 60 days without repo activity.

## Progress log

- 2026-11-28: Project description turned into CLAUDE.md and PLAN.md. Decisions D-001 to D-007 recorded. No code yet.
- 2026-11-28: Plan reviewed. Layered build order kept (D-008). PV ground-truth realism logged as O-7.
- 2026-11-28: P0.2–P0.7 done. `make verify` green: ruff clean, pyright strict 0 errors, 10/10 import contracts kept, 29 tests pass. Probes confirmed that optimize→sim, engine→httpx and agent→engine imports break contracts; `random`, `np.random.rand`, `np.random.default_rng`, naive `datetime.now/utcnow/datetime()` fail lint; a ValidatedSetpoint built in sim fails the guard test. `eis config show` rejects an invalid SoC config. Python 3.12.13, uv 0.11.20.
- 2026-11-28: P0.1 done with the first commit.
