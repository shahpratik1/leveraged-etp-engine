# Quantitative 3x & 5x Leveraged Trading Engine

[![Unit Tests: 614 Passing](https://img.shields.io/badge/Unit_Tests-614%20Passing-emerald?style=for-the-badge&logo=pytest)](https://github.com/shahpratik1/leveraged-etp-engine)
[![E2E Tests: 201/201 Passing](https://img.shields.io/badge/E2E_Tests-201%2F201%20Passing-emerald?style=for-the-badge)](TEST_READY.md)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue?style=for-the-badge&logo=python)](https://python.org)
[![Broker: Trading 212](https://img.shields.io/badge/Broker-Trading%20212%20Spot%20ETPs-indigo?style=for-the-badge)](https://trading212.com)
[![Strategy: Pullback 1x | ML Alpha | VWAP](https://img.shields.io/badge/Strategy-Pullback%20%7C%20ML%20Alpha%20%7C%20VWAP-teal?style=for-the-badge)](docs/strategy-ml-alpha.md)
[![Execution: Native Broker GTC Stop](https://img.shields.io/badge/Execution-Native%20GTC%20Stop%20%2B%20TSL-green?style=for-the-badge)](docs/PROFITABILITY_AND_STRATEGY_GUIDE.md)
[![Live Monitor: Cloudflare Tunnel](https://img.shields.io/badge/Live_Monitor-Cloudflare%20Tunnel-F38020?style=for-the-badge&logo=cloudflare)](.github/workflows/market_runner.yml)

An institutional quantitative algorithmic trading engine engineered for **Trading 212 Invest (Spot)** — defaulting to a long-only **1x daily uptrend `pullback` strategy** (`Close > SMA(150)`, Wilder `RSI(2) <= 15`, `Close > SMA(5)` or 10-session time exit, wide 7–9% catastrophe stop cap `SWING_CAT_SL_PCT=0.09`, **22-asset `CORE_1X_UNIVERSE`** including 6 major EUR-denominated FX ETP pairs), with selectable **`ml_alpha`** (5-minute LightGBM/ONNX) and **`vwap`** strategies for 3x/5x leveraged ETPs across **125 curated pairs**.

Operates a deterministic **5-step quantitative pipeline** with automated **Cloudflare Worker Cron -> GitHub Actions split sessions** (`Europe/London` DST-aware) and an authenticated **live Web Control Workbench** exposed securely over **Cloudflare Tunnel** (`https://*.trycloudflare.com` HTTP/2, optional Named Tunnel, or `localhost.run` SSH fallback) generated automatically by each workflow run.

---

## Live Control Workbench (Cloudflare Tunnel)

* **Dynamic HTTPS Link**: Generated automatically inside [`.github/workflows/market_runner.yml`](.github/workflows/market_runner.yml) at the start of every session and posted to the **GitHub Actions Run Summary**, **Telegram**, and **Discord**.
* **3-Tier Tunnel Reliability**:
  1. **Tier 1 — Named Cloudflare Tunnel (Persistent URL)**: Set `CLOUDFLARE_TUNNEL_TOKEN` and `CLOUDFLARE_TUNNEL_URL` secrets for a stable custom hostname.
  2. **Tier 2 — Cloudflare Quick Tunnel (HTTP/2)**: Runs `cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8080` to emit a fresh `https://*.trycloudflare.com` URL without Azure QUIC UDP stalls.
  3. **Tier 3 — `localhost.run` SSH Fallback**: Falls back to `https://*.lhr.life` if Quick Tunnel creation is rate-limited.
* **Fail-Closed Control Plane**: The workbench streams live updates over SSE (`/stream`), stays read-only until unlocked with your bearer token (`DASHBOARD_AUTH_TOKEN`, `PANIC_FLATTEN_TOKEN`, or session token sent via Telegram), and sets `DASHBOARD_ALLOWED_HOSTS` strictly to the active tunnel host (with `*.trycloudflare.com` allowed natively in `trading_system/dashboard/auth.py`).

---

## System Architecture

```mermaid
flowchart TD
    subgraph CLOUD["Automated Cloud Schedule (Europe/London DST)"]
        CF["Cloudflare Worker Cron\n55 6,7 & 25 11,12 MON-FRI\nFilters to 07:55 & 12:25 London"] -->|workflow_dispatch| GHA["GitHub Actions: market_runner.yml\nMorning 07:50-12:20 / Afternoon 12:20-16:35 London"]
    end

    subgraph S1["1. Market Check & Pre-Flight Reconciliation"]
        GHA --> B1["Trading212Client Auth & Live Cash"]
        B1 --> B3{"Daily Drawdown >= 2.0%?"}
        B3 -->|Yes| HALT["Circuit Breaker Trip\nHalt New Entries"]
        B3 -->|No| RECON["Pre-Flight Order Reconciliation\nPurge Stale Orders > 300s & Deduplicate In-Flight"]
        RECON --> S2["2. Ingest Candles"]
    end

    subgraph S2["2. Multi-Provider Data Ingestion (1y Daily + 5d 5m)"]
        MP["MultiProviderRouter\nSliding Rate Limiter & 429 Cooldown"]
        MP -->|Daily| D1["FMP -> Tiingo -> Polygon -> Alpha Vantage"]
        MP -->|5m / 1h Intraday| I1["FMP -> Polygon -> Yahoo Chart -> yfinance"]
        D1 & I1 --> CDB[("SQLite WAL CandleDatabase\ndata/candles.db (Delta Sync)")]
    end

    subgraph S3["3. Pluggable Strategy Screen (ACTIVE_STRATEGY = 'pullback')"]
        CDB --> STRAT["LayaScreener / TechnicalFallbackScreener\nACTIVE_STRATEGY: pullback (default), ml_alpha, or vwap"]
        STRAT --> MLGATE{"Pullback (SMA150 + RSI2 <= 15)\nor ML Alpha / VWAP Gates?"}
        MLGATE -->|No / Single-Equity Short| CASH["Cash Defense\nAvoid Volatility Decay"]
        MLGATE -->|Actionable Signal| S4["4. Risk Sizing & Safety Gates"]
    end

    subgraph S4["4. RiskManager Sizing & 9 Safety Gates"]
        S4A["Volatility Sizing: 1.5% Equity Risk / ATR Dist\nClamped 20% Max Position Cap"]
        S4B["GBX Pence /100 Normalization -> EUR Base"]
        S4C["9 Gates: Circuit Breaker, 15m Open Buffer,\nSpread < 1.5%, Drift < 1.5%, Stop Invariant, Beta Heat <= 6.0"]
        S4A & S4B & S4C --> CARD["DecisionCard Intent"]
    end

    subgraph S5["5. Broker Execution & 100% Pure TSL"]
        CARD --> ROUTE["Trading 212 Spot Buy Order (Q > 0)"]
        ROUTE --> GSTOP["Native Server GTC Stop Order\nPOST /equity/orders/stop (Initial SL 2.2x ATR, 2.5%-8.0%)"]
        GSTOP --> MON["PositionMonitor TSL Engine"]
        MON -->|"+1.5% Gain"| BE["Ratchet Stop to Breakeven (0% Risk)"]
        MON -->|"+3.0% Gain"| CUSH["Lock +1.5% Profit Cushion"]
        MON -->|"Runner Zone"| ATR["Chandelier Trail (TSL 1.8x / Decay 2.20->1.15, Runner 2.00)"]
        MON -->|"16:20 Europe/London"| ASYM["Asymmetric Session Evacuation\nFlatten Shorts & Non-BE / Day-4 Stagnant Longs"]
    end

    subgraph TELEMETRY["Control Workbench & Cloudflare Tunnel"]
        MON --> LOGS["active_trades.json, trades.jsonl, notifications.jsonl & data/daily_cb_state.json"]
        MON --> DASH["HTTP Control Workbench (0.0.0.0:8080 CI / :8888 default)\nSSE /stream & ConfigBus Epochs"]
        DASH -->|"cloudflared HTTP/2 (or localhost.run fallback)"| TUNNEL["Live HTTPS Dashboard Link\nRun Summary + Telegram / Discord"]
    end
```

---

## Core Quantitative Edge & Safeguards

### 1. Zero CFD Financing Fees & 1x-First Spot Execution
* **Default `pullback` mode (1x Long-Only)**: Scans **22 active assets** in `CORE_1X_UNIVERSE` (16 liquid EUR UCITS ETFs & US/EU mega-cap leaders plus 6 major EUR-denominated WisdomTree FX ETP pairs, drawn from **36** verified mappings in `CORE_1X_EXECUTION_MAP`), avoiding daily-reset leverage volatility drag.
* **Optional Leveraged ETP mode (`ml_alpha` / `vwap` + `USE_LEVERAGED_3X=true`)**: Executes spot equity buy orders ($Q > 0$) on European / UK exchanges across a curated **125-pair universe** (`CURATED_3X_PAIRS` in [`leveraged_universe.py`](trading_system/data/leveraged_universe.py)), including **6** `Currency` pairs and **9** pairs with optional `5x` leverage. Bear exposure routes through **inverse ETPs** (`QQQSm_EQ`, `3USSm_EQ`, `3SESl_EQ`) rather than margin shorts, eliminating overnight CFD borrow and financing costs.
* Currency mix across the 125 pairs: **105 EUR**, **7 GBX**, **6 GBP**, **7 USD** (~84% EUR-native coverage; LSE GBX pence quotes automatically divide by 100 before FX conversion).

### 2. Default Strategy: 1x Daily Uptrend Pullback (`pullback`)
* [`PullbackStrategy`](trading_system/strategies/pullback.py) trades two transparent daily rules (long-only): `Close > SMA(150)` (`PULLBACK_TREND_SMA=150`) and Wilder `RSI(2) <= 15` (`PULLBACK_MAX_RSI2=15.0`), rejecting synthetic data and earnings within `ENTRY_EARNINGS_BLACKOUT_DAYS=2.0`.
* **Simple Swing Exit (`SIMPLE_SWING_EXIT_MODE=True`)**: Wide catastrophe stop (`SWING_CAT_SL_PCT=0.09`), no intraday micro-ratchets or `16:20 UTC` dump, and clean exit when `Close > SMA(5)` after at least one overnight session or `MAX_SWING_HOLD_DAYS=10`.
* **Tighter Cost & Portfolio Caps**: `PULLBACK_MAX_SPREAD_PCT=0.006` (0.60%), `MIN_ORDER_NOTIONAL=100.0` EUR, `MAX_OPEN_POSITIONS=4`, `ENTRY_CLOSE_BLACKOUT_MINUTES=45`, and persistent `data/daily_cb_state.json` circuit-breaker baselines.

### 3. Optional ML Alpha (`ml_alpha`) & VWAP (`vwap`) on 5-Minute Bars
* Replaced legacy daily-only heuristics with a **dual-horizon (`1y` daily + `5d` `5m` intraday) pipeline** used when running `ml_alpha` or `vwap`: [`Trading212Client.get_5m_candles`](trading_system/data/trading212_client.py) feeds intraday bars directly into `compute_indicators()` alongside daily macro context.
* [`MLAlphaStrategy`](trading_system/strategies/ml_alpha.py) evaluates **14 zero-lookahead features** (`vol_drag_proxy`, Kaufman ER 10/20, variance ratio, ATR percentile rank, EMA spread/slope Z-score, signed DMI strength, volume Z-score, range expansion, gap ratio, and `lse_time_remaining` to 16:20 cutoff) via ONNX Runtime (`models/ml_alpha_v1.onnx`, verified at load via SHA-256 `feature_hash`).
* **Built-in Decay Shield**: Immediately vetoes entries when leveraged realized variance drag `vol_drag_proxy > 0.05` (`L^2 * realized_var_20`), enforces `ML_MIN_CONFIDENCE >= 0.58`, requires margin over Cash Defense `ML_MIN_EDGE_MARGIN >= 0.15`, and applies `ML_COOLDOWN_BARS = 3`.

### 4. Dual-Track Bear Regime Shield (`ml_alpha` & `vwap`)
* Both leveraged-capable strategies (`ml_alpha` and `vwap`) permit `SHORT` signals via inverse ETPs **only on broad market indices** (`QQQ`, `SPY`, `SMH`, `^NDX`, `^GSPC`, `^STOXX50E`, `3USL`, `QQQ3`).
* Bearish signals on individual stocks automatically route to **Cash Defense (`NEUTRAL`)**, avoiding single-stock short squeezes and wide exotic spreads.

### 5. 100% Pure Trailing Stop Loss & Native Broker GTC Protection
* `PURE_TSL_MODE = True` eliminates take-profit limit orders (preventing `400 Bad Request: Selling more equities than owned` share locks).
* Initial protective stop is placed immediately after fill (`POST /equity/orders/stop`) at `2.2 * ATR` (clamped `2.5%` to `8.0%` via `ETP_MIN_SL_PCT` / `ETP_MAX_SL_PCT`).
* **Monotonic Ratchet & Session-Day Decay**:
  * **+1.5% Unrealized Gain**: Ratchets stop to **Breakeven** (with `TSL_HYSTERESIS_ATR_MULT = 0.5` spread guard).
  * **+3.0% Unrealized Gain**: Locks **+1.5% Profit Cushion** and grants **Tenured Runner Immunity** (`TSL_DECAY_RUNNER_MULT = 2.00`).
  * **Chandelier & Time Decay**: Uses `TSL_ATR_MULTIPLIER = 1.8`, while un-tiered positions tighten `2.20 - 0.35 * (session_count - 1)` down to floor `1.15` across exchange days and exit on Day 4+ if `< +1.5%` (`ZERO_ALPHA_EVACUATION`).

### 5. `Europe/London` DST-Aware Session & Opening Auction Guards
* Market open/close checks in [`Trading212Client.get_market_session_info`](trading_system/data/trading212_client.py), `market_runner.yml`, and `cloudflare-cron/` use `Europe/London` timezone math to handle GMT/BST DST transitions cleanly.
* Enforces a **15-minute opening auction settlement buffer** after exchange open, a **1.50% bid-ask spread cap**, **1.50% overnight drift limit**, **1.5% risk per trade** (`MAX_RISK_PER_TRADE = 0.015`), **20% position cap**, **beta heat <= 6.0**, and **16:20 `Europe/London` / `SESSION_CLOSE_CUTOFF_UTC` asymmetric close**.

### 6. Multi-Provider Waterfall & Strategy Diagnostics
* Thread-safe [`MultiProviderRouter`](trading_system/data/multi_provider.py) with sliding-window quotas and automatic HTTP 429 cooldowns:
  * **Daily candles**: `FMP -> Tiingo -> Polygon.io -> Alpha Vantage` (+ keyless `Yahoo Chart -> Stooq CSV -> yfinance`)
  * **5m / 1h intraday**: `FMP -> Polygon.io` (+ keyless `Yahoo Chart -> yfinance`)
  * **Quotes**: `Polygon.io -> FMP -> Tiingo` (+ Yahoo 1m/proxy spread)
* [`scripts/diagnose_strategy.py`](scripts/diagnose_strategy.py) and [`.github/workflows/strategy_diagnostics.yml`](.github/workflows/strategy_diagnostics.yml) audit gross vs. net return after `45.0 bps` default round-trip friction, exit attribution, MFE/MAE capture efficiency, and early-choke bottlenecks.

---

## Quickstart

### Option A: Automated Cloud Runner + Cloudflare Tunnel *(Recommended)*

1. **Automated Scheduling (Cloudflare Worker Cron -> GitHub Actions)**:
   * Configure repository secrets (`TRADING212_API_KEY`, `TRADING212_API_SECRET`, plus optional `CLOUDFLARE_TUNNEL_TOKEN` / `CLOUDFLARE_TUNNEL_URL`, `DASHBOARD_AUTH_TOKEN`, market-data, and alert keys).
   * Deploy [`cloudflare-cron/`](cloudflare-cron/README.md) with `GITHUB_PAT`. It runs at `55 6,7 * * MON-FRI` and `25 11,12 * * MON-FRI` UTC and dispatches `market_runner.yml` strictly at **07:55** (morning split -> `12:20 Europe/London` cutoff) and **12:25** (afternoon split -> `16:35 Europe/London` close) so every job stays inside GitHub Actions' 360-minute limit (`timeout-minutes: 355`).
2. **Manual Dispatch (`workflow_dispatch`)**:
   * Open **Actions -> [Trading 212 Market Hours Live Runner](.github/workflows/market_runner.yml) -> Run workflow**.
   * Inputs: `strategy` (`pullback` default, `ml_alpha`, or `vwap`), `use_live` (`false` Demo or `true` Live), `duration_minutes` (`270` auto-calculates session-capped duration in `Europe/London`).
3. **Open Live Workbench**:
   * Copy the generated `https://*.trycloudflare.com` (or Named Tunnel / `*.lhr.life` fallback) link from the **Workflow Run Summary**, **Telegram**, or **Discord** alert. Unlock write actions with your `DASHBOARD_AUTH_TOKEN` or session token sent via Telegram.

---

### Option B: Local CLI Runner & Interactive Workbench

```bash
# 1. Clone and install runtime dependencies
git clone https://github.com/shahpratik1/leveraged-etp-engine.git
cd leveraged-etp-engine
python3 -m venv venv && ./venv/bin/pip install -r trading_system/requirements.txt

# 2. Configure credentials
cp .env.example .env
# Edit .env with TRADING212_API_KEY, TRADING212_API_SECRET, USE_LIVE=false

# 3. Paper-trade / dry-run check with default pullback strategy
./venv/bin/python3 -m trading_system.orchestrator --strategy pullback --dry-run

# 4. Run full trading engine + interactive Workbench (default port 8888, or --dashboard-port 8080)
./venv/bin/python3 -m trading_system.orchestrator --strategy pullback --interval 15 --monitor-interval 60 --dashboard-port 8080
```

When running locally or on a Raspberry Pi (`scripts/deploy_to_pi.sh`), open `http://localhost:8080/` and unlock mutating ConfigBus/Panic actions with the bearer token from `DASHBOARD_AUTH_TOKEN`, `PANIC_FLATTEN_TOKEN`, or the auto-generated `0600` file `data/.dashboard_token`.

---

### Option C: Historical Backtesting & Strategy Diagnostics

```bash
# 1. Backtest default 1x Pullback on QQQ over 1 year
./venv/bin/python3 -m trading_system.orchestrator --backtest --backtest-strategy pullback --backtest-symbol QQQ --backtest-period 1y

# 2. Compare ml_alpha vs vwap (or 'all' strategies including pullback and legacy directional_trend)
./venv/bin/python3 -m trading_system.orchestrator --backtest --backtest-strategy both --backtest-symbol QQQ --backtest-period 1y

# 3. Run friction-adjusted (45 bps) edge & exit attribution diagnostics
./venv/bin/python3 scripts/diagnose_strategy.py --backtest-symbol QQQ --backtest-period 1y --strategy-filter pullback --cost-bps 45.0

# 4. Audit live closed trades from trades.jsonl
./venv/bin/python3 scripts/diagnose_strategy.py --trades trades.jsonl --cost-bps 45.0
```

You can also trigger diagnostics in the cloud via **Actions -> [Strategy Diagnostics & Edge Audit](.github/workflows/strategy_diagnostics.yml)** to view full attribution tables in the GitHub Actions job summary and download JSON artifacts.

---

## Machine Learning Alpha (`ml_alpha`) Training & Export

Install optional offline training libraries (`lightgbm`, `scikit-learn`, `onnxmltools`, `onnx`):

```bash
./venv/bin/pip install -r requirements-ml.txt

# Export synthetic purged walk-forward ONNX model (bit-for-bit parity verified < 1e-5 vs LightGBM)
./venv/bin/python3 scripts/train_ml_alpha.py --synthetic --output models/ml_alpha_v1.onnx
```

Runtime active strategy defaults to `ACTIVE_STRATEGY=pullback`. Because `ACTIVE_STRATEGY` is `reload_mode="restart_required"`, switching between `pullback`, `ml_alpha`, and `vwap` via ConfigBus (`POST /api/config` or Simple Mode Quick Controls) stages `pending_restart_keys` until engine restart (or CLI `--strategy ml_alpha`).

---

## Environment Configuration (`.env`)

```ini
# Trading 212 API Credentials (HTTP Basic Auth: API_KEY:API_SECRET)
TRADING212_API_KEY=your_trading212_api_key_here
TRADING212_API_SECRET=your_trading212_api_secret_here
USE_LIVE=false                      # 'false' for Practice/Demo; 'true' for Real Money

# Strategy Selection (pullback default; ml_alpha and vwap supported)
ACTIVE_STRATEGY=pullback

# Optional Multi-Provider Market Data Keys (Auto-Waterfall Failover)
FMP_API_KEY=
TIINGO_API_KEY=
POLYGON_API_KEY=
ALPHA_VANTAGE_API_KEY=
FINNHUB_API_KEY=

# Optional Notifications
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
DISCORD_WEBHOOK_URL=

# Web Workbench Auth & Binding (Auth is fail-closed; blank auto-generates data/.dashboard_token)
DASHBOARD_HOST=127.0.0.1
DASHBOARD_PORT=8888
DASHBOARD_AUTH_TOKEN=
PANIC_FLATTEN_TOKEN=
```

---

## Curated Leveraged ETP Universe (`CURATED_3X_PAIRS`)

The engine tracks **22 active 1x assets** in `CORE_1X_UNIVERSE` (36 total mappings in `CORE_1X_EXECUTION_MAP`) when running default **`pullback`**, and **125 curated underlyings** in `CURATED_3X_PAIRS` when running leveraged **`ml_alpha` / `vwap`** (`105 EUR`, `7 GBX`, `6 GBP`, `7 USD`; **6** `Currency` pairs including `EURUSD=X`, `EURGBP=X`, `EURJPY=X`, `EURCHF=X`, `USDJPY=X`, `GBPUSD=X`):

| Underlying Asset | Category | 3x Long ETP | 3x Inverse Short ETP | Optional 5x ETP (`ENABLE_5X_LEVERAGE=true`) | Listing Ccy |
|---|---|---|---|---|---|
| **QQQ** (Nasdaq 100) | Index | `QQQ3m_EQ` | `QQQSm_EQ` | `5QQEl_EQ` / `SQQEl_EQ` | EUR |
| **SPY** (S&P 500) | Index | `3USLm_EQ` | `3USSm_EQ` | `5SPEl_EQ` / `SSPEl_EQ` | EUR |
| **SOXX / SMH** (Semiconductors) | Sector / Index | `3SEMl_EQ` | `3SESl_EQ` | *3x Capped* | EUR / GBX |
| **DAX / FTSE / ESTX50** | Global Index | `3DALL_EQ` / `3UKLl_EQ` / `3EULl_EQ` | `3DASS_EQ` / `3UKSl_EQ` / `3EUSl_EQ` | `5DAX` / `5UKL` / `5EUL` via `has_5x` pairs | EUR / GBX |
| **NVDA / TSLA / AAPL / MSFT** | Tech Equities | `3LVEl_EQ` / `3LTEl_EQ` / `3APEl_EQ` / `3LMEl_EQ` | `3SVEl_EQ` / `3STEl_EQ` / `SALEl_EQ` / `3SMEl_EQ` | *3x Capped (UCITS); cash defense on SHORT* | EUR |
| **GLD** (Gold) | Commodity | `3GLEl_EQ` | `3GSL_EQ` | `GLD5a_EQ` | EUR / USD |
| **SLV / WTI / NGAS** | Commodities | `3SILl_EQ` / `3OILl_EQ` / `3NGLl_EQ` | `3SSIL_EQ` / `3OISl_EQ` / `3NGSl_EQ` | *3x Capped* | EUR / GBP |
| **TLT** (20+ Yr US Treasury) | Fixed Income | `3TYLm_EQ` | `3TYSm_EQ` | `TLT5d_EQ` / `5STLd_EQ` | EUR |
| **BTC / ETH** | Crypto Thematic | `BTC3EURs_EQ` / `ETH3EURs_EQ` | *Long-focused / asset-specific* | *3x Capped* | EUR |

*Note: `USE_LEVERAGED_3X` and `ENABLE_5X_LEVERAGE` default to `false` (`MAX_LEVERAGE = 3`). In optional leveraged mode with `ENABLE_5X_LEVERAGE=true`, the **9** `long_5x_ticker`-enabled universe pairs (`QQQ`, `SPY`, `GLD`, `TLT`, `MAGS`, `^FTSE`, `^STOXX50E`, `EURUSD=X`, `EURGBP=X`) can promote to 5x execution.*

---

## Testing & Verification

The repository includes **614 unit and integration tests** (including a Node.js functional DOM harness for `workbench.js`) plus **201 opaque-box E2E tests** across 4 tiers:

```bash
# Complete unit & integration test suite
./venv/bin/python3 -m unittest discover -s tests -p "test_*.py" -b

# Opaque-box E2E test suite (201 tests across Tiers 1-4)
./run_e2e_tests.sh

# Targeted suites
./venv/bin/python3 -m unittest tests/test_pullback_system.py tests/test_ml_alpha.py tests/test_5m_strategy_pipeline.py
./venv/bin/python3 -m unittest tests/test_default_strategy_and_runner_workflow.py tests/test_workbench_assets.py
./venv/bin/python3 -m unittest tests/test_diagnose_strategy.py tests/test_config_bus.py
```

---

## Documentation Index

* **[Live Architecture Blueprint](docs/architecture.md)**: Full 5-step pipeline, 5m ingestion + SQLite WAL cache, risk gates, Pure TSL lifecycle, dashboard control plane, and cloud/Pi deployment topologies.
* **[Strategy Guide: ML Alpha (5m) & VWAP](docs/strategy-ml-alpha.md)**: Detailed formulation of the optional `ml_alpha` ONNX classifier, 14 features, triple-barrier labeling, `vwap` strategy, and `diagnose_strategy.py`.
* **[Quantitative Edge & Profitability Guide](docs/PROFITABILITY_AND_STRATEGY_GUIDE.md)**: Volatility drag ($-\frac{1}{2}L^2\sigma^2$), Schmitt hysteresis TSL ratchet math, and friction-adjusted edge governance.
* **[Operating Manual & SOP](docs/operating-manual.md)**: Trading 212 API scopes, rate limits, ConfigBus controls, GitHub Actions + Cloudflare Tunnel workflow, and Raspberry Pi operations.
* **[Cloudflare Worker Cron Setup](cloudflare-cron/README.md)**: `Europe/London` GMT/BST cron scheduler triggering automated morning & afternoon sessions.
* **[Legacy Strategy Reference: Directional Trend](docs/strategy-directional-trend.md)**: Historical documentation for `directional_trend` (retired from default runtime `ACTIVE_STRATEGY`; retained for backtest comparison).
* **[Project Inventory & Contracts](PROJECT.md)** | **[Domain Glossary](CONCEPTS.md)** | **[E2E Infrastructure](TEST_INFRA.md)** | **[E2E Readiness Report](TEST_READY.md)**

---

## License & Risk Disclaimer

Distributed under the [MIT License](LICENSE).

*Disclaimer: This software is intended for algorithmic research, education, and automated execution testing. Leveraged Exchange-Traded Products (ETPs) carry substantial risk of loss from intraday volatility compounding and off-hours market gaps. Never deploy capital you cannot afford to lose.*
