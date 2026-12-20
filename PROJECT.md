# Project: Quantitative 3x/5x Leveraged Trading Engine & Live Control Plane

## Architecture

The Trading 212 algorithmic system is an autonomous quantitative trading engine for spot 3x (and optional 5x) leveraged Exchange-Traded Products (ETPs):

- **Data & Indicators Layer** (`trading_system/data/`): `trading212_client.py`, `leveraged_universe.py`, `candle_db.py`, `multi_provider.py`. Dual-horizon OHLCV ingestion (`1y` daily + `5d` `5m` intraday), thread-safe `MultiProviderRouter` waterfalls (`FMP`, `Tiingo`, `Polygon.io`, `Alpha Vantage` + keyless `Yahoo Chart`, `Stooq CSV`, `yfinance`), SQLite WAL delta caching (`data/candles.db`), `Europe/London` / `EURONEXT` / `XETRA` / `BORSA_ITALIANA` DST-aware market session checks, `CORE_1X_UNIVERSE` (**22** active assets, **36** mappings in `CORE_1X_EXECUTION_MAP`), and `CURATED_3X_PAIRS` (**125** curated pairs, **6** `Currency` pairs, **9** with optional `5x` leverage).
- **Strategy Layer** (`trading_system/ml/`, `trading_system/strategies/`): `BaseStrategy` Protocol (`base.py`) and `@StrategyRegistry.register` (`registry.py`). Default active strategy is **`pullback`** (`pullback.py`, long-only 1x daily uptrend pullback: `Close > SMA(150)`, Wilder `RSI(2) <= 15`, `Close > SMA(5)` or 10-session time exit, wide 7–9% catastrophe stop cap, 22-asset `CORE_1X_UNIVERSE` including 6 major EUR FX ETP pairs), alongside **`ml_alpha`** (`ml_alpha.py`, `14`-feature LightGBM -> ONNX opset 12 classifier `models/ml_alpha_v1.onnx`) and **`vwap`** (`vwap.py`). Legacy **`directional_trend`** (`directional_trend.py`) remains registered for backtest comparison only.
- **Screener Layer** (`trading_system/screener/`): `laya_screener.py` (`LayaScreener`, `TechnicalFallbackScreener`) orchestrates parallel screening across active exchange sessions and emits structured Decision Funnel attribution with parameter deep links.
- **Risk & Diagnostics Layer** (`trading_system/agents/`): `risk_manager.py` enforces volatility sizing (`1.5%` capital risk / ATR stop), GBX/100 currency normalization, 20% equity cap, portfolio beta heat `<= 6.0`, and safety gates; `strategy_improvement_agent.py` provides standalone `trades.jsonl` bottleneck auditing (disabled in live orchestrator runtime); `technical_agent.py` is a legacy stub (earlier `debate_engine.py` and `fundamental_agent.py` modules were removed).
- **Execution & Position Monitoring Layer** (`trading_system/orchestrator.py`, `trading_system/execution/position_monitor.py`): Pre-flight order queue reconciliation (stale order purge `> 300s`, duplicate suppression), 15-minute opening auction buffer, real-time spread (`< 1.50%`) and overnight drift (`< 1.50%`) gates, native Trading 212 GTC server stops (`POST /equity/orders/stop`), 100% Pure Trailing Stop Loss (`+1.5%` Breakeven, `+3.0%` Cushion `+1.5%`, Chandelier `TSL_ATR_MULTIPLIER = 1.8`, Session-Day Decay `2.20 - 0.35*(session-1)` floor `1.15`, Runner `2.00`), and `16:20 Europe/London` asymmetric evacuation.
- **Backtesting & Diagnostics Layer** (`trading_system/backtest/engine.py`, `scripts/diagnose_strategy.py`): Multi-strategy historical simulator (`pullback`, `ml_alpha`, `vwap`, `directional_trend`, `both`, `all`) and friction-adjusted (`45.0` bps default) exit/choke diagnostics CLI & GitHub Actions workflow.
- **Control Plane, Cloud Runner & Tunnel Layer** (`trading_system/dashboard/`, `trading_system/config_bus.py`, `cloudflare-cron/`, `.github/workflows/market_runner.yml`): Authenticated Web Workbench (SSE `/stream`, dynamic `ConfigBus` epochs and presets, fail-closed bearer token), Cloudflare Worker Cron dispatching morning (`07:55`) and afternoon (`12:25` `Europe/London`) split workflows, 3-tier HTTPS live dashboard ingress (Cloudflare Named Tunnel -> Cloudflare Quick Tunnel `*.trycloudflare.com` HTTP/2 -> `localhost.run` SSH fallback) publishing URLs to Workflow Run Summary and Telegram/Discord alerts, and Raspberry Pi 5 `systemd` deployment (`scripts/deploy_to_pi.sh`).

---

## Feature & Evolution Inventory

| # | Feature | Description | Milestone | Source |
|---|---|---|---|---|
| 1 | `MarketDataProvider.get_quote` | Live & synthetic quote retrieval with currency metadata and fallback | M1 | `trading212_client.py` |
| 2 | Live ETP Pricing in Position Sizing | Query derivative `trading212_ticker` quote & currency before share sizing | M1 | `risk_manager.py` |
| 3 | LSE GBX Pence Normalization | Divide `GBX` pence by 100 to `GBP` and convert to `EUR` with 20% cap | M1 | `leveraged_universe.py` |
| 4 | Live Broker Equity in Dashboard | Anchor dashboard equity to `client.get_account_cash().total` & live PnL | M1 | `server.py` |
| 5 | Extended Technical Indicators | Donchian, Bollinger Bands, Keltner, DMI `+/-DI`, ATR spikes, Kaufman ER | M2 | `trading212_client.py`, `ml/features.py` |
| 6 | Progressive & Pure TSL Engine | Remove TP limits; native GTC stop + BE (`+1.5%`), Cushion (`+3.0%`), Chandelier & Session Decay | M2-M4 | `position_monitor.py` |
| 7 | Opaque-Box E2E Suite (201 Tests) | 4-tier requirement-driven E2E suite (`tests/e2e/runner.py`) | M4 | `tests/e2e/` |
| 8 | Pluggable Strategy Registry | `BaseStrategy` Protocol & `@StrategyRegistry.register` decoupling | M5 | `trading_system/strategies/` |
| 9 | Pre-Flight Order Reconciliation | Purge stale resting orders (`> 300s` or closed market) & block duplicates | M5 | `orchestrator.py` |
| 10 | Multi-Provider Waterfall | Rate-limited failover across FMP, Tiingo, Polygon, Alpha Vantage, Yahoo, Stooq | M6 | `multi_provider.py` |
| 11 | Dynamic `ConfigBus` & Workbench | Epoch snapshots, `balanced`/`conservative`/`momentum_strict` presets, SSE `/stream`, fail-closed auth | M6 | `config_bus.py`, `dashboard/` |
| 12 | `vwap` & Strategy Diagnostics CLI | Intraday session VWAP strategy (`vwap.py`) + 45 bps friction & choke audit (`diagnose_strategy.py`) | M7 | `strategy_diagnostics.yml` |
| 13 | `ml_alpha` 5m ONNX Engine | 14-feature LightGBM + ONNX opset 12 pipeline fed by `5m` bars (`--strategy ml_alpha`) | M7 | `trading_system/ml/`, `scripts/train_ml_alpha.py` |
| 14 | `Europe/London` DST Cloud Cron | Cloudflare Worker cron (`07:55` & `12:25 Europe/London`) + split GitHub Actions sessions | M8 | `cloudflare-cron/`, `market_runner.yml` |
| 15 | 3-Tier Cloudflare Tunnel Ingress | Named Tunnel -> Quick Tunnel (`*.trycloudflare.com` HTTP/2) -> `localhost.run` fallback with Run Summary & Telegram/Discord alerts | M8 | `.github/workflows/market_runner.yml`, `auth.py` |
| 16 | 1x Daily Uptrend Pullback Default | Default `ACTIVE_STRATEGY="pullback"`, `CORE_1X_UNIVERSE`, `data/daily_cb_state.json`, `--interval 15 --monitor-interval 60` | M9 | `pullback.py`, `market_runner.yml` |

---

## Milestones

| # | Name | Scope | Status |
|---|---|---|---|
| M1-M4 | Core Sizing, Multi-Regime Indicators, E2E Suite (201) & Pure TSL | Currency normalization, 20% cap, Pure TSL GTC stops, Raspberry Pi deploy, 201/201 E2E pass | COMPLETED |
| M5 | Pluggable Strategy Engine & Pre-Flight Order Governance | `BaseStrategy` / `StrategyRegistry`, `DirectionalTrendStrategy`, Dual-Track Bear Shield, order reconciliation | COMPLETED |
| M6 | Multi-Provider Waterfall, `ConfigBus` & Web Workbench | `MultiProviderRouter`, SQLite WAL `CandleDatabase`, `ConfigBus` epochs, authenticated Workbench UI | COMPLETED |
| M7 | 5m Intraday Pipeline, `ml_alpha` ONNX Default & Diagnostics | Retired `debate_engine`/`fundamental_agent` stubs & `directional_trend` default; shipped `ml_alpha` 5m ONNX + `diagnose_strategy.py` | COMPLETED |
| M8 | `Europe/London` DST Sessions & Cloudflare Tunnel | Aligned split sessions to GMT/BST with Cloudflare Worker cron dispatch and 3-tier HTTPS Cloudflare Tunnel dashboard access | COMPLETED |
| M9 | 1x Daily Uptrend Pullback Default | Switched default `ACTIVE_STRATEGY` to `pullback`, added `CORE_1X_UNIVERSE`, `data/daily_cb_state.json` persistence, and removed GitHub Pages completely | COMPLETED |

---

## Interface Contracts

### 1. `MarketDataProvider.get_daily_candles` & `get_5m_candles`
- Fetches `1y` daily context (`get_daily_candles`) and `5d` `5m` intraday bars (`get_5m_candles`, DB fast-path `< 240s` age).
- `compute_indicators(..., intraday_data=bars_5m)` populates `"timeframe": "5m"` when `>= 20` 5m bars exist (falling back to `"1h"` then `"1d"`).

### 2. Currency Normalization & Position Sizing
- `LeveragedUniverse.normalize_quote_to_eur(ticker, price, currency)`: converts `GBX` pence (`currency == "GBX"` or `ticker in GBX_TICKERS`) by dividing by 100 to `GBP` and multiplying by EUR/GBP FX.
- Default sizing budget: `MAX_RISK_PER_TRADE = 0.015` (1.5% risk per trade), `MAX_POSITION_PCT = 0.20` (20% notional equity cap), `MAX_PORTFOLIO_BETA_HEAT = 6.0`, `MAX_SECTOR_POSITIONS = 4`.

### 3. `ml_alpha` ONNX Inference Contract
- `FEATURE_NAMES` (`14` ordered scalar features) verified at model load via SHA-256 `feature_hash` (`eb050b642946c55b6884ba22e702dc7ad844ed43353f409b27d679674dfb1aaa`).
- ONNX Runtime (`CPUExecutionProvider`, `zipmap=False`, opset `12`) returns `(1, 3)` probabilities `[p_cash, p_long, p_short]` with fail-safe `[1.0, 0.0, 0.0]` on latency `> 25ms` or runtime error.
- Trade gates: `vol_drag_proxy <= 0.05`, winning class probability `>= 0.58`, margin over `p_cash >= 0.15`, `cooldown_bars >= 3`, and `SHORT` restricted to broad indices (`QQQ`, `SPY`, `SMH`, `^NDX`, `^GSPC`, `^STOXX50E`, `3USL`, `QQQ3`).

### 4. 100% Pure Trailing Stop Loss & Session Close Protocol
- Initial stop: `2.2 * ATR` (clamped `2.5%`-`8.0%` via `ETP_MIN_SL_PCT`/`ETP_MAX_SL_PCT`) submitted immediately as a single Trading 212 `GOOD_TILL_CANCEL` stop protecting 100% of shares (`PURE_TSL_MODE = True`).
- Progressive ratchets: `+1.5%` gain -> Breakeven lock (`TSL_HYSTERESIS_ATR_MULT = 0.5`), `+3.0%` gain -> `+1.5%` Profit Cushion + Tenured Runner immunity (`TSL_DECAY_RUNNER_MULT = 2.00`), ATR Chandelier trail (`TSL_ATR_MULTIPLIER = 1.8`), Session-Day Decay (`2.20 - 0.35*(session-1)`, floor `1.15`), Day 4+ stagnancy exit (`< +1.5%`).
- Asymmetric close cutoff: `SESSION_CLOSE_CUTOFF_UTC = "16:20"` / `16:20 Europe/London` flattens intraday shorts and non-breakeven longs while allowing breakeven-protected longs to hold overnight.

### 5. Live Dashboard Cloudflare Tunnel Ingress
- `.github/workflows/market_runner.yml` prepares a fail-closed bearer token (`DASHBOARD_AUTH_TOKEN` -> `PANIC_FLATTEN_TOKEN` -> ephemeral `data/.dashboard_token`), binds the embedded server to `0.0.0.0:8080`, and provisions HTTPS access via Named Cloudflare Tunnel -> Quick Tunnel (`cloudflared --protocol http2` `*.trycloudflare.com`) -> `localhost.run` SSH fallback (`DASHBOARD_ALLOWED_HOSTS` set dynamically).
- Public repository guard prints session tokens only to Telegram alerts (never in public workflow Run Summaries).

---

## Code Layout

- `trading_system/data/`: `multi_provider.py`, `trading212_client.py`, `leveraged_universe.py` (22 active `CORE_1X_UNIVERSE` / 36 `CORE_1X_EXECUTION_MAP` / 125 `CURATED_3X_PAIRS`), `candle_db.py` (SQLite WAL).
- `trading_system/ml/`: `features.py` (14 features + schema hash), `labeling.py` (triple-barrier + purged walk-forward splits), `onnx_runner.py`.
- `trading_system/strategies/`: `base.py`, `registry.py`, `pullback.py` (default), `ml_alpha.py`, `vwap.py`, `directional_trend.py` (legacy backtest only).
- `trading_system/screener/`: `laya_screener.py` (`LayaScreener`, `TechnicalFallbackScreener`).
- `trading_system/agents/`: `risk_manager.py`, `strategy_improvement_agent.py` (standalone audit), `technical_agent.py` (legacy stub).
- `trading_system/execution/`: `position_monitor.py` (Pure TSL, session decay, asymmetric close, broker GTC stop sync).
- `trading_system/backtest/`: `engine.py` (historical simulator across `pullback`, `ml_alpha`, `vwap`, `directional_trend`, `both`, `all`).
- `trading_system/config.py`, `config_schema.py`, `config_bus.py`: **95** schema-validated settings, epoch snapshots, 3 built-in profiles (`balanced`, `conservative`, `momentum_strict`).
- `trading_system/dashboard/`: `server.py`, `auth.py`, `assets/workbench.js`, `assets/styles.css`.
- `trading_system/orchestrator.py`: 5-step execution loop, pre-flight reconciliation, `5m` + `1d` ingestion, read-model streaming.
- `scripts/`: `diagnose_strategy.py`, `train_ml_alpha.py`, `validate_t212_tickers.py`, `deploy_to_pi.sh`, `fetch_live_state.sh`, `setup_pi.sh`, `trading-bot.service`, `backtest.py`.
- `cloudflare-cron/` & `.github/`: `cloudflare-cron/src/index.js`, `wrangler.json` (root & nested), `.github/workflows/market_runner.yml`, `.github/workflows/strategy_diagnostics.yml`, `.github/dependabot.yml`.
- `tests/`: 46 unit/integration modules (`tests/test_*.py`, `614` tests including Node workbench DOM suite) + `tests/e2e/` (`201` opaque-box tests).
