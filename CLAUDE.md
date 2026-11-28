# Energy Intelligence Platform (`eis`)

Forecasts, optimizes and explains the energy use of one simulated household in Germany (DE-LU bidding zone). The house has rooftop PV and a home battery, with an EV as a later extension. Probabilistic 24h forecasts of load and PV feed a cost-minimizing optimizer, which re-plans every 15 minutes against real day-ahead prices. The virtual house has realistic physics, real local weather and randomized occupants. It runs either as a fast backtest (a year in minutes) or live in real time. An LLM agent explains decisions and runs what-ifs by calling the system's tools. It never makes numerical or control decisions. The headline result is the savings against a rule-based controller and how much of the gap to a perfect-foresight optimum we close. Everything runs at zero infrastructure cost.

## Progress tracking

[PLAN.md](PLAN.md) is the single source of truth for what is done and what comes next.

- **Start of session:** read the *Current focus* block in PLAN.md, then the task you're picking up.
- **Finishing a task:** a task counts as done only when its *Done when* check passes. In the same change, tick it `[x]`, update *Current focus*, and add one line to the *Progress log*. When the result is numeric (scores, costs, timings), put the number in the log line.
- **Commits** name task IDs: `P3.3: global load model with quantile heads`.
- **Changing the plan** is fine. Record why: a new row in the *Decision log*, or a line in the *Progress log* for re-scoping. Never delete a task silently. Mark it `[-]` and give the reason.
- **Unsure about a design choice?** Add it to *Open decisions* and ask, rather than guessing silently.

## Definition of done

1. `make verify` is green, and you report what it printed.
2. The task's *Done when* check was actually run, and it passed.
3. For behaviour changes, the relevant CLI was run on real or sample data and the output was looked at.
4. PLAN.md is updated in the same change.

## Commands

Rows marked *(planned)* don't exist yet. Their task is in brackets.

| Command | What it does |
|---|---|
| `make verify` | Lockfile check, format check, lint, typecheck, import contracts and tests. Run it before claiming anything is done. CI runs it on every push (`.github/workflows/verify.yml`). |
| `make test` | pytest only, with the network disabled and warnings as errors |
| `make format` | Auto-format and apply safe lint fixes |
| `uv run eis config show [path]` | Validate a scenario config and print it |
| `uv run eis data prices --start YYYY-MM-DD --end YYYY-MM-DD` | Fetch DE-LU day-ahead prices into `data/` |
| `uv run eis data weather-actuals --start … --end …` | Fetch actual weather at the config's site into `data/` |
| `uv run eis data weather-forecasts --start … --end …` | Fetch archived ICON forecasts (leads of 1 and 2 days) at the config's site. P1.9 merges these `data` commands into `eis data fetch` |
| `uv run eis data households [--rebuild]` | Download GoiEner and WPuQ (~3 GB, pinned checksums), then build long-format household load and the split manifest (~2 min; skipped when current) |
| *(planned, P1.9)* `uv run eis data fetch --start … --end …` | Populates the local data cache (idempotent) |
| *(planned, P5.6)* `uv run eis backtest --start … --end … --controllers rule,mpc,oracle` | Headline economics |
| *(planned, P7.2)* `uv run eis live advance` | Catches the live house up to now |
| *(planned, P6.1)* `uv run streamlit run src/eis/app/main.py` | Dashboard |

## Stack

Python 3.12 · uv · ruff (lint + format) · pyright (strict) · pytest + hypothesis + pytest-socket · import-linter · pydantic v2 (config) · pandas at boundaries and numpy in hot loops · pandera (frame schemas) · Parquet (pyarrow) · PyTables + zstandard (reading the WPuQ and GoiEner archives) · pvlib · LightGBM · HiGHS · typer · Streamlit. The LLM provider is pluggable and gets decided in P8.1.

## Architecture

```
src/eis/
  core/      domain types, units, 15-min time grid, config models
  data/      external adapters (prices, weather, datasets), immutable raw cache, as-of queries
  sim/       the virtual house: PV, battery, EV physics, occupant load. Produces ground truth
  forecast/  probabilistic load and PV forecasters, training, model registry
  optimize/  MPC optimizer, rule-based controller, perfect-foresight oracle
  safety/    validates every setpoint and every agent proposal against limits
  engine/    the clock: one step loop for backtest AND live, builds Observations,
             persists ledgers and DecisionRecords
  api/       the read/what-if facade over engine and eval that agent and app use
  eval/      cost accounting, savings, gap-to-optimum, forecast scores, reports
  agent/     LLM agent: tool registry, provider adapters, prompts
  app/       Streamlit dashboard. Thin: no business logic
  cli.py     typer entry point (may import anything)
```

`sim`, `forecast`, `optimize` and `safety` are pure. Data comes in as arguments and results go out, with no network or data-cache access. The only file I/O allowed is the forecast model registry. `engine` is the one place that wires data into them, which keeps look-ahead structurally hard.

Allowed `eis.*` imports. These are enforced by the import-linter contracts in `pyproject.toml`, which run in `make verify`. Change the table and the contracts together.

| Package | May import |
|---|---|
| `core` | nothing |
| `data` | `core` |
| `sim`, `forecast`, `optimize`, `safety` | `core` only. These four are mutually independent |
| `engine` | `core`, `data`, `sim`, `forecast`, `optimize`, `safety` |
| `eval` | `core` |
| `api` | anything except `agent`, `app`, `cli` |
| `agent` | `core`, `safety`, `eval`, `api` |
| `app` | `core`, `eval`, `api`, `agent` |

Only `data` may import network clients (`httpx`, `requests`, `urllib3`, `aiohttp`).

If a change needs an arrow that isn't in this table, stop and say so. Don't route around it with a shared util, a lazy import or a re-export.

## Invariants

These rules keep the results honest. Each one gets a mechanical check, and the check is the real rule. Until the check exists, its task in PLAN.md is open, so don't treat the rule as enforced. When a check lands, replace the task ID below with its file path.

1. **No look-ahead.** At decision time `t`, the controller and forecasters see only data with `issued_at ≤ t` (forecasts, prices) or `measured_at ≤ t` (meter readings). The house runs on actual weather, while the controller only ever gets forecasts. Checks:
   - `RawStore.as_of()` takes a required `as_of`, checked by a property test (`tests/data/test_store.py`). `RawStore.latest()` exists only for ground truth (sim inputs, evaluation)
   - the four pure packages can't reach data or each other (import-linter contracts in `pyproject.toml`)
   - perturbing any actual after `t` never changes the plan at `t` (hypothesis test, P5.2)
2. **Only validated actions reach the house.** `sim` applies only `ValidatedSetpoint`, and only `safety.validate()` constructs one. This covers every controller and every agent proposal. Check: type signature plus `tests/test_constructor_guard.py`.
3. **The agent never decides numbers.** It calls tools, and every number in its answers must appear in a tool result. Actions it proposes go through `safety`. Check: grounding check in the agent eval (P8.5).
4. **Sim households are held out.** Households used to generate the house's occupant load are excluded from load-model training. Checks: `SplitManifest` refuses a WPuQ household in train/val and a GoiEner one in sim, and `read_loads` returns only the requested split (`tests/data/test_households.py`).
5. **Energy balance holds every step:** `pv_kw + grid_kw = load_kw + battery_kw (+ ev_kw)`. Check: an assertion in sim plus a hypothesis test (P2.4).
6. **The oracle is a lower bound:** `cost_oracle ≤ cost_mpc` and `cost_oracle ≤ cost_rule` on every window. A violation means a modelling bug, not a good result. Check: property test (P4.5).
7. **Reproducible:** the same config and seed give an identical ledger. All randomness goes through an explicit `np.random.Generator` made by `eis.core.rng.make_rng`, never global `np.random` or `random`. Checks: ruff TID251 and NPY002 (config in `pyproject.toml`), plus a determinism test (P5.3).
8. **Network I/O only in `data/`, and never in tests.** Checks: the "network clients only in data" import contract, and pytest-socket (`tests/test_no_network.py`). Adapters are tested against recorded fixtures.

## Conventions

- **Time:** use tz-aware UTC everywhere internally. Convert to `Europe/Berlin` only for display and calendar features. The grid is 15 minutes, and a timestamp labels the interval it *starts*: `t` means `[t, t+15min)`. DST days have 92 or 100 local intervals, so never assume 96 per local day.
- **Units go in names:** `_kw` (mean power over the interval), `_kwh`, `_eur`, `_eur_per_kwh`, `_frac` (0–1). `energy_kwh = power_kw * 0.25`. No bare `power`, `price` or `soc`.
- **Signs:** `grid_kw > 0` is import and `< 0` is export. `battery_kw > 0` is charging. `pv_kw` and `load_kw` are always ≥ 0.
- **Prices:** day-ahead spot is `spot_eur_per_kwh`, converted from €/MWh in the adapter. What the household pays and earns is `import_eur_per_kwh` / `export_eur_per_kwh` from `eis.core.tariff.retail_prices`, which `optimize` and `eval` both use. Never optimize against raw spot.
- **Config:** pydantic models live in `core/config.py` and scenarios in `configs/*.toml`. Physical and tariff parameters are never literals in code.
- **Data:** raw downloads under `data/raw/<source>/` are immutable and gitignored, and derived data goes under `data/processed/`. Every stored forecast or price row carries `issued_at` and `fetched_at`.
- **Models:** artefacts live under `models/<name>/<version>/` with a `metadata.json` (training window, features, data hash, metrics). They are gitignored.
- **Notebooks:** for exploration only, in `notebooks/`. Nothing in `src/` imports them.
- **Comments** explain *why*. A comment stating a rule should become a check instead.

## Germany-specific gotchas

- Day-ahead (SDAC) prices are 15-min since Oct 2025 and hourly before that. Adapters label the resolution, and anything spanning the switch must handle both.
- Prices for the next day publish around 13:00 local (final results ~12:57 CET). Before that, the known-price horizon ends at midnight, so the optimizer horizon must not assume 24h of known prices. Stamp day-ahead prices `issued_at` = 13:00 local on D-1.
- Open-Meteo radiation values are hourly means of the *preceding* hour, while temperature, wind and cloud cover are instants. `eis.data.open_meteo.interval_means` converts both to means over [t, t+1h), which a real-data solar-noon check confirmed. Don't resample raw Open-Meteo values any other way.
- Open-Meteo Previous Runs (`_previous_dayN`) gives values predicted about N×24 h before valid time, with no run identity. The adapter stamps a conservative `issued_at` and never requests the unsuffixed lead-0 series, which is close to an analysis (D-016, `tests/data/test_open_meteo_forecasts.py`).
- The Open-Meteo archive rejects `end_date` after today, and it includes today's not-yet-happened hours. The adapter clamps the first and drops the second.
- Licenses: Energy-Charts prices are licensed per bidding zone (DE-LU: CC BY 4.0 via SMARD), so store `license_info` and show the attribution. Open-Meteo is CC BY 4.0 and its free API is non-commercial only.
- Negative prices are common on sunny weekends. The optimizer needs PV curtailment, and it must not "burn" energy by charging and discharging in the same interval.
- Public holidays differ by Bundesland, so use the `holidays` package with `subdiv`.
- Energy-Charts rate-limits bursts (HTTP 429, `Retry-After: 7`), so fetch a year per request. Its `end` parameter is inclusive, and the adapter drops that last point.
- Household datasets (P1.7). GoiEner timestamps are naive Europe/Madrid wall time labelling the hour's *end*; its metadata's `Z` suffix is wrong. WPuQ indexes are Unix seconds labelling the 15-min interval's *start*. WPuQ WITH_PV household feeds are net of PV. Read household load only through `eis.data.households.read_loads`.
- Sources for these facts are in PLAN.md → *Facts to verify* (checked 2026-11-28).

## Glossary

- **Observation**: everything the controller is allowed to know at time `t`. The engine builds it.
- **As-of query**: data as it was known at a given moment.
- **MPC**: model predictive control. Plan the horizon, apply the first 15-min step, then re-plan.
- **Rule-based controller**: the baseline. It charges from PV surplus, discharges to cover load and ignores prices.
- **Oracle**: the same optimizer with perfect knowledge of actual load and PV over the whole window. It is unachievable and serves as the ceiling.
- **Gap closed**: `(cost_rule − cost_mpc) / (cost_rule − cost_oracle)`. This is the headline metric, alongside absolute savings in €.
- **DecisionRecord**: a persisted plan with its full inputs (observation, forecasts, prices, limits) and outputs (setpoints, objective breakdown, duals, binding constraints). Any decision can be replayed and explained from it.
- **Ledger**: the per-step record of a run (actual flows, setpoints, SoC, prices, cost).
