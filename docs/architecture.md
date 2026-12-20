# System Architecture: Quantitative 3x & 5x Leveraged Trading Engine

> **Autonomous Quantitative Trading Engine & Control Plane**  
> Engineered for European & UK-listed leveraged Exchange Traded Products (ETPs) on Trading 212 Invest (Spot).  
> Built around a deterministic **5-step quantitative pipeline**: multi-provider dual-horizon (`1y` daily + `5d` `5m`) ingestion with SQLite WAL caching, **`pullback` 1x daily uptrend pullback** default (plus **`ml_alpha`** 5-minute LightGBM/ONNX and **`vwap`** alternatives), `RiskManager` safety gates & `GBX/100` currency normalization, native broker GTC protection, and automated **Cloudflare Cron + GitHub Actions + Cloudflare Tunnel** / **Raspberry Pi 5** runners.

---

## 1. Platform Scale at a Glance

| Dimension | Specification | Engineering Highlight |
|---|---|---|
| **Monitored Universe** | **22 Active 1x / 125 Leveraged Pairs** | `CORE_1X_UNIVERSE`: 22 active 1x assets (36 in `CORE_1X_EXECUTION_MAP`); `CURATED_3X_PAIRS`: 125 pairs (105 EUR, 7 GBX, 6 GBP, 7 USD; 6 `Currency`, 9 with optional `5x` leverage) |
| **Candle Horizon** | **`1y` Daily + `5d` `5m` Intraday** | Dual-horizon ingestion feeding 5-minute intraday features and daily macro structure into `compute_indicators()` |
| **Market Data Feeds** | **Multi-Provider Waterfall** | Thread-safe sliding rate limiters (`FMP`, `Tiingo`, `Polygon.io`, `Alpha Vantage`) + keyless `Yahoo Chart`, `Stooq CSV`, `yfinance` & SQLite WAL delta cache |
| **Active Strategies** | **`pullback` (Default), `ml_alpha`, `vwap`** | `StrategyRegistry` decouples signal generation (`pullback` 1x daily RSI(2) <= 15; `ml_alpha` 14-feature ONNX classifier; `vwap` session trend); `directional_trend` kept for backtest comparisons |
| **Risk Sizing** | **1.5% Capital Risk / ATR Stop** | `MAX_RISK_PER_TRADE=0.015`, `MAX_POSITION_PCT=0.20` equity cap, `MAX_PORTFOLIO_BETA_HEAT=6.0`, `GBX / 100 -> EUR` normalization |
| **Execution Protection** | **Crash-Proof Native Broker GTC Stops** | Immediate server-side `POST /equity/orders/stop` covering 100% of shares; 0 competing TP limit orders (`PURE_TSL_MODE=True`) |
| **Trailing Lifecycle** | **Progressive Ratchet + Time Decay** | `+1.5%` Breakeven lock, `+3.0%` Cushion (`+1.5%`), Chandelier `1.8x ATR`, Session Decay (`2.20 -> 1.15` floor), Runner `2.00`, Day-4 stagnancy exit |
| **Session & DST Rules** | **`Europe/London` GMT/BST Aware** | `Trading212Client.get_market_session_info` (`08:00-16:30` London), 15m opening auction buffer, `16:20` asymmetric close evacuation |
| **Order Hygiene** | **Pre-Flight Queue Reconciliation** | Purges stale market orders (`> 300s` or closed market) and deduplicates `in_flight_tickers` every scan cycle |
| **Control Plane** | **`ConfigBus` & Embedded Workbench** | Multi-threaded HTTP server (`8888` default / `8080` CI & Pi), SSE `/stream`, **95** schema-validated keys, 3 profiles, fail-closed token auth |
| **Cloud & Edge Runners** | **Cloudflare Cron + Tunnel + Pi** | Automated morning (`07:55`) & afternoon (`12:25` London) GitHub Actions splits exposing the live Workbench over 3-tier Cloudflare Tunnel HTTPS (`--interval 15 --monitor-interval 60`), plus 24/7 Pi 5 `systemd` daemon |
| **Verification** | **614 Unit + 201 E2E Tests** | Full Python `unittest` suite, Node.js `workbench.js` DOM harness, and 4-tier opaque-box E2E suite |

---

## 2. High-Level System Architecture

```mermaid
flowchart TD
    subgraph CLOUD["Automated Cloud Dispatch (Europe/London DST)"]
        CF["Cloudflare Worker Cron\n55 6,7 & 25 11,12 MON-FRI -> 07:55 & 12:25 London"] -->|workflow_dispatch| GHA["GitHub Actions: market_runner.yml\nMorning <= 12:20 / Afternoon <= 16:35 London"]
    end

    subgraph S1["1. Market Check & Pre-Flight Reconciliation"]
        GHA --> T212_AUTH["Trading212Client Auth & Account Cash"]
        T212_AUTH --> CB_GATE{"Daily Drawdown >= 2.0%?"}
        CB_GATE -->|Yes| HALT["Circuit Breaker Trip\nHalt New Entries"]
        CB_GATE -->|No| RECON["Pre-Flight Order Reconciliation\nCancel Stale > 300s & Deduplicate In-Flight"]
        RECON --> S2["2. Multi-Provider Ingestion"]
    end

    subgraph S2["2. Multi-Provider Market Data Waterfall"]
        ROUTER["MultiProviderRouter\nSliding-Window Limits & 429 Cooldowns"]
        ROUTER -->|"Daily"| D_PROV["FMP -> Tiingo -> Polygon.io -> Alpha Vantage"]
        ROUTER -->|"5m / 1h"| I_PROV["FMP -> Polygon.io -> Yahoo Chart -> yfinance"]
        D_PROV & I_PROV --> CDB[("SQLite WAL CandleDatabase\ndata/candles.db\nDelta Fetch")]
        CDB --> S3["3. Quantitative Strategy Screen"]
    end

    subgraph S3["3. Pluggable Strategy & Screener Layer"]
        LSCR["LayaScreener / TechnicalFallbackScreener\nSession-Active Filtering & Decision Funnel"]
        REG["StrategyRegistry\nACTIVE_STRATEGY = 'pullback' (default), 'ml_alpha', or 'vwap'"]
        LSCR --> REG
        REG --> ML_GATE{"Pullback (SMA150 + RSI2 <= 15)\nor ml_alpha ONNX / vwap Gates?"}
        ML_GATE -->|Rejected / Single-Stock Short| CASH_DEF["Cash Defense (NEUTRAL)"]
        ML_GATE -->|Qualified Signal| S4["4. Risk Sizing & Safety Gates"]
    end

    subgraph S4["4. Institutional Risk Sizing & 9 Safety Gates"]
        RM["RiskManager\n1.5% Capital Risk / ATR Dist (<= 20% Equity)"]
        RM --> GATES["Circuit Breaker | Spread < 1.5% | Drift < 1.5% |\n15m Auction Buffer | Stop < Bid | Earnings Blackout |\nDirection Integrity | Non-Synthetic Data | Market Open"]
        GATES --> CARD["DecisionCard Intent"]
    end

    subgraph S5["5. Broker Execution & 100% Pure TSL"]
        CARD --> T212_EXEC["Trading 212 Spot Buy Order (Q > 0)"]
        T212_EXEC --> GSTOP["Native Broker GTC Stop\nPOST /equity/orders/stop (2.2x ATR, 2.5%-8.0%)"]
        GSTOP --> MON["PositionMonitor TSL Engine"]
        MON -->|"+1.5% Gain"| BE["Ratchet Stop to Breakeven"]
        MON -->|"+3.0% Gain"| CUSH["Lock +1.5% Profit Cushion + Runner Immunity"]
        MON -->|"Trailing"| CHAND["Chandelier 1.8x / Session Decay 2.20->1.15 / Runner 2.00"]
        MON -->|"16:20 London"| ASYM_EXIT["Asymmetric Session Close\nFlatten Shorts & Unprotected/Day-4 Longs"]
    end

    subgraph TELEMETRY["Control Workbench & Cloudflare Tunnel"]
        MON --> ATOMIC_STATE[("active_trades.json, trades.jsonl, notifications.jsonl, data/daily_cb_state.json")]
        MON --> DASH_SERVER["Embedded HTTP Server (0.0.0.0:8080 CI / :8888 default)"]
        DASH_SERVER --> SSE_LIVE["SSE /stream (10s Heartbeat) + ConfigBus Epochs"]
        DASH_SERVER -->|"cloudflared HTTP/2 (or localhost.run fallback)"| TUNNEL["Live HTTPS Dashboard URL\nRun Summary + Telegram / Discord"]
    end
```

---

## 3. Subsystem Deep Dive

### 3.1 Multi-Provider Market Data Waterfall & SQLite WAL Persistence

* **`trading_system/data/multi_provider.py` (`MultiProviderRouter`)**:
  * Provider quotas & automatic 429 cooldowns: `fmp` (`30/m, 250/d`, 120s cooldown), `tiingo` (`50/h, 500/d`, 180s), `polygon` (`5/m, 1000/d`, 65s), `alpha_vantage` (`5/m, 25/d`, 65s), `yahoo_chart` (`60/m, 2000/h`, 60s), `stooq` (`30/m`, 60s).
  * Separate task cascades:
    * Daily candles: `fmp -> tiingo -> polygon -> alpha_vantage`
    * Intraday `5m` / `1h` candles: `fmp -> polygon`
    * Quotes: `polygon -> fmp -> tiingo`
    * Earnings calendar: `fmp -> alpha_vantage`
* **`trading_system/data/candle_db.py` (`CandleDatabase`)**:
  * SQLite at `settings.CANDLE_DB_PATH` (default `data/candles.db`) using `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `busy_timeout=15000`, and `candles(symbol, timeframe, date, ...)` `WITHOUT ROWID`.
  * Serves `5m` fast-path (`< 240s` age, `limit=300`) and daily delta sync (`5d` delta if `>= 30` rows already persisted) before calling external providers or keyless fallbacks (`Yahoo Chart`, `Stooq CSV`, `yfinance`).
* **`trading_system/data/trading212_client.py` (`Trading212Client` & `MarketDataProvider`)**:
  * Enforces per-endpoint broker cooldown tracking persisted to `.t212_rate_limit.json` and caches exchange instruments in `.t212_instruments_cache.json`.
  * Implements `ZoneInfo("Europe/London")` session logic (`get_market_session_info`: `08:00-16:30 Europe/London` for LSE/EU instruments, plus dedicated schedules for `US`, `XETRA`, `EURONEXT`, `BORSA_ITALIANA`, `TSE`, `KRX`, `NSE`, and 24/7 `CRYPTO`).
  * `compute_indicators(..., intraday_data=bars_5m)` prioritizes `timeframe="5m"` whenever `>= 20` intraday 5-minute bars are available.

---

### 3.2 Leveraged Asset Universe & Currency Normalization

* **`trading_system/data/leveraged_universe.py`**:
  * Defines **`CORE_1X_UNIVERSE` (`22` active assets)** and **`CORE_1X_EXECUTION_MAP` (`36` verified 1x mappings)** — 16 EUR UCITS ETFs & US/EU mega-cap stocks plus 6 active major EUR-denominated WisdomTree FX ETP pairs (15 total 1x FX mappings usable via `WATCHLIST`).
  * Defines **`CURATED_3X_PAIRS` (`125` curated pairs)** across US Mega-Tech, Broad & Sector Indices, Global Benchmarks, Commodities/Energy, Fixed Income, Quantum/Frontier Tech, Crypto Thematics, and **6** `Currency` pairs. Currency mix: **105 EUR**, **7 GBX**, **6 GBP**, **7 USD**.
  * Supports **9 `long_5x_ticker`-enabled pairs** (`QQQ` -> `5QQEl_EQ`/`SQQEl_EQ`, `SPY` -> `5SPEl_EQ`/`SSPEl_EQ`, `GLD` -> `GLD5a_EQ`, `TLT` -> `TLT5d_EQ`/`5STLd_EQ`, `MAGS` -> `MAG7m_EQ`, `^FTSE` -> `5UKXl_EQ`, `^STOXX50E` -> `5SX5m_EQ`, `EURUSD=X` -> `5CH6d_EQ`/`EUS5m_EQ`, `EURGBP=X` -> `GBE5m_EQ`/`EGB5m_EQ`). By default `USE_LEVERAGED_3X=False` and `ENABLE_5X_LEVERAGE=False` (`MAX_LEVERAGE=3`).
  * **LSE Pence Normalization**: `normalize_quote_to_eur()` converts `GBX` pence quotes (`/ 100` -> `GBP`) to `EUR` prior to sizing.
  * **Spot Long Accounting**: Every order on Trading 212 Invest buys shares ($Q > 0$); inverse short ETPs appreciate when underlyings decline (`P&L = (P_live - P_entry) * Q`).

---

### 3.3 Pluggable Strategy Engine & ML Alpha Architecture

* **`trading_system/strategies/`**:
  * `BaseStrategy` (`base.py`) & `@StrategyRegistry.register` (`registry.py`) expose unified `StrategySignal` outputs consumed by `LayaScreener` and `Orchestrator`.
  * **`PullbackStrategy` (`pullback.py`, Default `ACTIVE_STRATEGY = "pullback"`, 1x Long-Only)**:
    * Two transparent daily rules: `Close > SMA(150)` (`PULLBACK_TREND_SMA = 150`) and Wilder `RSI(2) <= 15` (`PULLBACK_MAX_RSI2 = 15.0`), rejecting synthetic data and earnings within `ENTRY_EARNINGS_BLACKOUT_DAYS = 2.0`.
    * Runs exclusively at **1x** across `CORE_1X_UNIVERSE` (even if `USE_LEVERAGED_3X = True`), with `PULLBACK_MAX_SPREAD_PCT = 0.006`, `MIN_ORDER_NOTIONAL = 100.0`, `MAX_OPEN_POSITIONS = 4`, `ENTRY_CLOSE_BLACKOUT_MINUTES = 45`, wide catastrophe stop (`SWING_CAT_SL_PCT = 0.09`), and `SIMPLE_SWING_EXIT_MODE = True` (skips micro-ratchets and `16:20 UTC` dump; exits on `Close > SMA(5)` after at least one overnight session or `MAX_SWING_HOLD_DAYS = 10`).
  * **`MLAlphaStrategy` (`ml_alpha.py`, Optional `ACTIVE_STRATEGY = "ml_alpha"`)**:
    * Loads LightGBM-exported ONNX model (`models/ml_alpha_v1.onnx` + `.meta.json`) via [`ONNXRunner`](trading_system/ml/onnx_runner.py), verifying SHA-256 `feature_hash` compatibility across **`14` features** (`trading_system/ml/features.py`) and enforcing `< 25ms` CPU inference with `[1.0, 0.0, 0.0]` (`CASH_DEFENSE`) fail-safe.
    * Gate sequence: `vol_drag_proxy <= 0.05` (`L^2 * realized_var_20`) -> ONNX `[p_cash, p_long, p_short]` -> `p_winner >= 0.58` & `(p_winner - p_cash) >= 0.15` -> `cooldown_bars >= 3` -> `LONG` (`exceptional >= 0.70`, else `favorable`) or `SHORT` (**broad index ETPs only** via Dual-Track Bear Shield; single stocks return Cash Defense).
    * Offline training (`trading_system/ml/labeling.py` & [`scripts/train_ml_alpha.py`](scripts/train_ml_alpha.py)) uses path-ordered **triple-barrier labeling** (stop first, then profit target, then `16:20` session cutoff) and **purged walk-forward cross-validation**.
  * **`VWAPStrategy` (`vwap.py`, Selectable Alternative)**:
    * Intraday session VWAP breakout/breakdown gated by `ENTRY_EARNINGS_BLACKOUT_DAYS = 2.0`, `MIN_ADX_TREND = 18.0`, VWAP distance band (`0.1%` to `3.5%`), daily trend hierarchy (`sma200`, `ema20 > ema50`, `close > ema20`), and Dual-Track Bear Shield for index shorts.
  * **`DirectionalTrendStrategy` (`directional_trend.py`, Legacy Backtest Only)**:
    * Still registered in `StrategyRegistry` for `--backtest-strategy directional_trend` / `all` benchmark runs; excluded from `CONFIG_SCHEMA["ACTIVE_STRATEGY"]` (`allowed_values = ("pullback", "ml_alpha", "vwap")`).

---

### 3.4 Risk Sizing, Screening & Diagnostics Layer

* **`trading_system/screener/laya_screener.py`**:
  * Screens exchange-active universe pairs in parallel thread workers (`SCREENER_TOP_N = 15`, `SCREENER_MAX_PER_CATEGORY = 2`, fallback screener floor `FALLBACK_SCREENER_MIN_ADX = 20.0`), recording structured Decision Funnel attribution and gate `param_keys` deep links.
* **`trading_system/agents/risk_manager.py`**:
  * **Volatility Sizing**: Allocates risk budget `MAX_RISK_PER_TRADE = 0.015` (1.5% of account equity) divided by leverage-scaled ATR stop distance (`ATR_SL_MULTIPLIER = 2.2`, ETP clamp `2.5%` to `8.0%`), capped by `MAX_POSITION_PCT = 0.20` (20% equity).
  * **Safety Gates**: Checks `TRADE_LOSS_COOLDOWN_SECONDS` (3600s), daily drawdown circuit breaker (`DAILY_MAX_DRAWDOWN_PCT = 0.02`), real-time spread (`MAX_BID_ASK_SPREAD_PCT = 0.0150` & `MAX_SPREAD_TO_STOP_RATIO = 0.50`), overnight quote drift (`<= 1.50%`), stop invariant (`stop < bid`), 15-minute opening auction buffer (`Orchestrator.execute_trade`), earnings blackout (`ENTRY_EARNINGS_BLACKOUT_DAYS = 2.0`), duplicate/opposing position protection, synthetic data veto, exchange open state, sector cap (`MAX_SECTOR_POSITIONS = 4`), and portfolio beta heat (`MAX_PORTFOLIO_BETA_HEAT = 6.0`).
* **Deliberation Status Note**: Legacy `debate_engine.py` and `fundamental_agent.py` modules were pruned (`technical_agent.py` remains a minimal stub, and `Orchestrator` disables runtime `improvement_agent` auto-mutation via `self.improvement_agent = None`). Meta-audit analysis runs deterministically offline or in CI via [`scripts/diagnose_strategy.py`](scripts/diagnose_strategy.py) or `StrategyImprovementAgent` (`strategy_improvement_agent.py`).

---

### 3.5 Execution, Pure TSL & Session Lifecycle

* **`trading_system/orchestrator.py` & `trading_system/execution/position_monitor.py`**:
  * **Pre-Flight Queue Reconciliation**: At cycle start, `reconcile_pending_orders()` queries Trading 212 open orders, cancels stale resting market orders (`> 300s` or closed market), and suppresses duplicate tickers in `in_flight_tickers`.
  * **100% Pure TSL (`PURE_TSL_MODE = True`)**: No TP limit orders are submitted alongside stops, avoiding broker share locks (`400 Bad Request`). Every entry places a single server-side `GOOD_TILL_CANCEL` Stop (`POST /equity/orders/stop`) covering 100% of shares.
  * **Progressive Ratchet & Time Decay**:
    1. **Initial Protection**: `2.2 * ATR` (clamped `2.5%` to `8.0%`), `MIN_HOLD_SECONDS = 120.0`.
    2. **+1.5% Gain**: Breakeven lock (`entry_price`) guarded by `TSL_HYSTERESIS_ATR_MULT = 0.5`.
    3. **+3.0% Gain**: Profit cushion lock (`+1.5%`) + **Tenured Runner Immunity** (`TSL_DECAY_RUNNER_MULT = 2.00`).
    4. **Chandelier & Session-Day Decay**: `TSL_ATR_MULTIPLIER = 1.8`; non-runner positions tighten `TSL_DECAY_DAY1_MULT (2.20) - TSL_DECAY_STEP_MULT (0.35) * (session_count - 1)` down to floor `1.15`.
    5. **Asymmetric Session Close (`16:20 Europe/London` / `SESSION_CLOSE_CUTOFF_UTC = "16:20"`)**: Flattens all inverse shorts (`INVERSE_INTRADAY_FLATTEN`), imminent earnings holds (`EARNINGS_BLACKOUT_EXIT`), Day 4+ stagnant positions `< +1.5%` (`ZERO_ALPHA_EVACUATION`), and non-breakeven longs (`ASYMMETRIC_SESSION_EXIT`). Breakeven-protected longs carry overnight.

---

### 3.6 Control Workbench, ConfigBus & Cloudflare Tunnel Ingress

* **`trading_system/config_schema.py` & `trading_system/config_bus.py`**:
  * Exposes **95** schema-validated keys across **8 groups** (`strategy`, `screener`, `risk`, `exit_tsl`, `session`, `leverage`, `providers`, `runtime`), **`5`** `ML_ALPHA_DYNAMIC_SCHEMAS`, and **3 built-in profiles** (`balanced`, `conservative`, `momentum_strict`).
  * Precedence: `Settings` defaults `< .env < os.environ < data/config_overrides.json`, persisted atomically with compare-and-swap `config_epoch_id` history (`data/config_epochs.jsonl`, cap 500).
  * Runtime changes classify as `hot_reload` or `restart_required` (e.g., `ACTIVE_STRATEGY`, `ML_MODEL_PATH`). `abort_stale_scan` aborts in-flight scans when an epoch commits mid-cycle.
* **`trading_system/dashboard/server.py`, `auth.py`, `assets/workbench.js`**:
  * **Interactive Mode (Local, Pi, & Cloud Tunnel)**: HTTP server (`8888` default, `0.0.0.0:8080` in CI) with CSP headers, fail-closed bearer token auth (`DASHBOARD_AUTH_TOKEN -> PANIC_FLATTEN_TOKEN -> data/.dashboard_token`), SSE live streams (`/stream`, `/api/stream`, `/events` with 10s heartbeat & 32-subscriber cap), `GET /api/data` / `/api/config` / `/api/schema/config`, and authenticated `POST` mutation endpoints (`/api/config/preview`, `/api/config`, `/api/params`, `/api/positions/*/re-epoch`, `/api/panic`, `/api/resume`).
  * **GitHub Actions 3-Tier Cloudflare Tunnel**: Each workflow run installs `cloudflared`, connects via Tier 1 Named Tunnel (`CLOUDFLARE_TUNNEL_TOKEN` + `CLOUDFLARE_TUNNEL_URL`), Tier 2 Quick Tunnel (`--protocol http2` -> `https://*.trycloudflare.com`), or Tier 3 `localhost.run` SSH fallback (`https://*.lhr.life`), configures `DASHBOARD_ALLOWED_HOSTS`, publishes the URL in Run Summary + Telegram/Discord, and keeps session tokens off public Run Summaries.

---

## 4. Production Deployment Topologies

1. **Automated Cloud Split Sessions (`cloudflare-cron/` + `.github/workflows/market_runner.yml`)**:
   * Cloudflare Worker executes at `07:55` and `12:25 Europe/London` (Mon-Fri, automatic GMT/BST DST filter) and dispatches `market_runner.yml` on `main`.
   * Morning run cuts off at `12:20 Europe/London`; afternoon run cuts off at `16:35 Europe/London` (355-minute job limit).
   * Syncs `active_trades.json`, `trades.jsonl`, `notifications.jsonl`, and `data/daily_cb_state.json` to `main` (up to 3 fetch/reset retries) and publishes the live Cloudflare Tunnel URL in the Workflow Run Summary and Telegram/Discord alerts.
2. **24/7 Raspberry Pi 5 Linux Daemon (`scripts/deploy_to_pi.sh` + `scripts/trading-bot.service`)**:
   * Deploys via `rsync` to a configured Raspberry Pi host (`$PI_USER@$PI_HOST`, default `~/leveraged-etp-engine`), preserves runtime `.json`/`.jsonl`/`.env`/`data/` state, and runs `--interval 5 --monitor-interval 10 --dashboard-port 8080 --dashboard-host ::` under `systemd`.
3. **Cloud Strategy Diagnostics & Local CLI (`.github/workflows/strategy_diagnostics.yml`, `scripts/diagnose_strategy.py`)**:
   * Run manual backtests, live-trade friction audits (45 bps default), or synthetic/real training (`scripts/train_ml_alpha.py`).
