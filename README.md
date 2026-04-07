# Canary MVP

Canary is a macro factor dashboard that turns prediction market prices into tradeable signals. It ingests live data from **Polymarket** and **Kalshi**, classifies markets into macro factor buckets (Fed Policy, Inflation, Recession, etc.), computes composite signals per factor, and maps those signals to specific assets (VNQ, HYG, CLF).

The core thesis: prediction market macro contracts Granger-cause volatility indices with a 1-5 day lag. Canary surfaces those signals before they hit traditional markets.

---

## How It Works (End to End)

```
Polymarket API + Kalshi API
        |
        v
  pull_markets.py        -- fetch ~2000 active macro markets
        |
        v
  all_markets.csv        -- raw market inventory
        |
        v
  GPT-4o-mini classifier -- batch-classify into 14 macro buckets
        |
        v
  all_markets_classified.csv  -- markets with "bucket" column
        |
        v
  factor_engine.py       -- fetch live prices, compute expected values,
        |                    aggregate into factor signals
        v
  dashboard_data.json    -- cached factor signals + market data
        |
        v
  server.py              -- HTTP server with dashboard UI
```

### Step 1: Market Ingestion (`pull_markets.py`)

Pulls all active macro-relevant markets from two prediction market exchanges:

- **Polymarket** (Gamma API): Fetches events tagged with commodities, forex, fed-rates, treasuries, oil, trade-war, inflation, macro-indicators, gdp, housing, etc. Paginates through all results.
- **Kalshi** (Public API): Fetches from Economics categories (Growth, Inflation, Oil, Jobs, Fed, Housing, GDP) and Financials categories (Agriculture, Metals, Indices, Treasuries, Forex). Uses series -> events -> markets traversal.

Each market is tagged with a **market type** to determine how to compute its expected value later:

| Type | Description | Example |
|------|-------------|---------|
| `binary` | Simple yes/no (2 outcomes) | "Will there be a recession in 2026?" |
| `bracket_range` | Mutually exclusive ranges (3+ outcomes, probs sum to ~1) | "CPI: <3%", "3-4%", "4%+" |
| `bracket_cumulative` | Independent thresholds (3+ outcomes, probs sum > 1) | "Above 3%", "Above 4%", "Above 5%" |
| `bracket_point` | Discrete point estimates | "Exactly 3.1%", "Between 3.1-3.2%" |

**Detection logic:** For Polymarket, if outcome probabilities sum > 1.5 it's cumulative, otherwise range. For Kalshi, it counts "Above"/"Exactly"/"Between" prefixes to determine the type.

### Step 2: Classification (GPT-4o-mini)

Each market gets classified into one of **14 macro factor buckets** (or "skip" for non-macro):

**Directional buckets** (signal direction maps directly to asset impact):
- Employment, Recession, Inflation, Oil, Financial Stability, GDP, Housing, Commodities

**Policy buckets** (impact depends on the specific asset):
- Fed Policy, Tariff/Trade, Treasuries, Equity Indices, Forex, Geopolitical

Markets that aren't macro-relevant (crypto price targets, celebrity net worth, sports) are classified as "skip" and excluded.

Classification runs in batches of 40 markets per API call using GPT-4o-mini at temperature 0, with 55 disambiguation rules to handle edge cases (e.g., "oil infrastructure strike" -> Employment, not Oil; "sanctions on Iran" -> Geopolitical, not Tariff/Trade).

### Step 3: Price Fetching & Expected Value Computation (`factor_engine.py`, `bracket_parser.py`)

This is the core of the system. For each bucketed market, we fetch live prices and compute a normalized value.

**Binary markets** are straightforward -- the price (0 to 1) is the implied probability.

**Bracket markets** are where it gets interesting. Instead of showing "62% chance CPI is 3-4%", we compute an **implied expected value** -- the market's best guess at the actual number:

#### Range Bracket EV

For brackets like "<3%", "3-4%", "4%+":

```
E[X] = sum(probability_i * midpoint_i)
```

Each bracket's midpoint is the center of its range. Open-ended brackets (like "<3%" or "4%+") get their bounds refined using the typical width of neighboring brackets.

Example: If the market has brackets [<3%, 3-4%, 4%+] with probabilities [0.1, 0.7, 0.2]:
- Midpoints: [2.5, 3.5, 4.5] (open ends estimated from bracket width of 1.0)
- E[X] = 0.1 * 2.5 + 0.7 * 3.5 + 0.2 * 4.5 = **3.60%**

#### Cumulative Bracket EV

For "Above X" style thresholds (e.g., "Above 2%", "Above 3%", "Above 4%"):

```
E[X] = lowest_threshold + sum(probability_i * step_size)
```

Where step_size is the average gap between consecutive thresholds.

Example: [Above 2%, Above 3%, Above 4%] with probs [0.8, 0.6, 0.3], step = 1.0:
- E[X] = 2.0 + (0.8 + 0.6 + 0.3) * 1.0 = **3.70%**

#### Point Estimate EV

For "Exactly X" style markets:

```
E[X] = sum(probability_i * point_value_i)
```

#### Daily Change

For bracket markets, daily change is computed by reconstructing yesterday's EV from previous prices and comparing:

```
daily_change = current_ev - previous_ev
daily_change_pct = (daily_change / previous_ev) * 100
```

This lets us say "the market-implied CPI expectation moved from 3.60% to 3.70% today (+2.8%)" instead of just showing raw probability shifts.

### Step 4: Signal Aggregation (`factor_engine.py`)

Each factor bucket's constituent markets are aggregated into a single composite signal:

1. **Cap outliers**: Individual market % changes are capped at +/-100% to prevent penny contracts from dominating.
2. **Volume-weighted average**: Each market's daily change % is weighted by its trading volume. High-volume markets (more liquidity, more informed) get more influence.
3. **Direction consensus**: A factor is "up" only if BOTH the majority of markets moved up AND the volume-weighted average is positive. This prevents a single large-move contract from overriding consensus.

```
avg_change_pct = sum(capped_change_pct_i * max(volume_i, 1)) / sum(max(volume_i, 1))
direction = "up"   if n_up > n_down AND avg_change_pct > 0
            "down" if n_down > n_up AND avg_change_pct < 0
            "flat" otherwise
```

### Step 5: Asset Mapping (`asset_config.py`)

Factor signals are mapped to three tradeable assets with defined relationships:

| Asset | Factor | Relationship | Why |
|-------|--------|-------------|-----|
| **VNQ** (REITs) | Housing | Direct | Rising home values drive REIT revenues |
| | Fed Policy | Inverse | Rate hikes raise borrowing costs, compress REIT valuations |
| | Treasuries | Inverse | Higher yields make REIT dividends less attractive |
| **HYG** (Junk Bonds) | Recession | Inverse | Recession probability widens credit spreads |
| | Fed Policy | Direct | Rate cuts lower borrowing costs, tighten spreads |
| | Financial Stability | Inverse | Systemic risk widens spreads |
| | Employment | Direct | Strong labor market reduces default risk |
| **CLF** (Steel) | Tariff/Trade | Complex | Protects from imports but trade war hurts demand |
| | Recession | Inverse | Kills industrial demand for steel |
| | Employment | Direct | Healthy industrial economy signal |
| | GDP | Direct | Growth drives infrastructure spending |

### Step 6: Dashboard (`server.py`)

A Python HTTP server (stdlib, no frameworks) serves two views:

- **Factors view** (`/`): Grid of factor cards sorted by absolute change %, showing direction, constituent market count, and top movers. Click a card to expand and see all constituent markets with prices.
- **Assets view** (`/assets`): VNQ, HYG, CLF tabs showing which factors affect each asset, the current signal direction, relationship type, and a plain-English impact summary.

**API endpoints:**
- `GET /api/factors` -- full dashboard JSON
- `GET /api/factors/{name}` -- single factor detail
- `POST /api/refresh` -- trigger background data refresh

---

## Research Validation

Signals we've statistically validated so far:

- PM macro contracts Granger-cause volatility indices (1-5 day lag)
- Fed/Employment/Recession PMs lead vol with strong statistical significance
- CLF has significant tariff beta (p=0.04)
- HYG's fed_policy factor is significant in >30% of walk-forward windows

Still testing: VNQ beta, HYG->price Granger causality, oil vol forecasting.

---

## Running It

```bash
# 1. Pull markets from Polymarket + Kalshi
python pull_markets.py

# 2. Classify markets into factor buckets (requires OPENAI_API_KEY)
python classify_markets.py

# 3. Start the dashboard (fetches live prices on first load)
python server.py
# Open http://localhost:8000
```

Refresh data from the dashboard by clicking the refresh button (hits `POST /api/refresh`).
