# Concepts

> Shared domain vocabulary for this project — entities, named processes, and operational concepts with project-specific meaning. Glossary only, not a full specification.

## Trading System Domain

### Leveraged ETP
An exchange-traded product providing daily multiplied (e.g. `3x` or `5x`) or inverse (`-3x`, `-5x`) exposure to an underlying benchmark asset, rebalanced daily.
*Avoid: Leveraged CFD, margin trade*

Leveraged ETPs trade as spot equities on European exchanges (primarily LSE and EU venues) in `EUR`, `GBP`, `GBX`, or `USD`. Both long and inverse directions execute as spot purchases ($Q > 0$), eliminating overnight CFD borrowing and financing fees.

### Volatility Drag
The mathematical compounding decay inherent to daily-rebalanced leveraged instruments, where realized variance erodes returns relative to arithmetic multiples of the underlying: $-\frac{1}{2} L^2 \sigma^2$.
*Avoid: Beta slippage, decay fee*

In `ml_alpha`, `vol_drag_proxy = (leverage ** 2) * realized_var_20` enforces an explicit pre-inference cutoff (`ML_MAX_VOL_DRAG_CUTOFF = 0.05`) that forces Cash Defense when variance drag overwhelms short-horizon edge.

### Catastrophic Stop (Initial Broker GTC Stop)
An emergency stop-loss placed outside normal volatility noise (`ATR_SL_MULTIPLIER = 2.2`, clamped within `ETP_MIN_SL_PCT = 2.5%` to `ETP_MAX_SL_PCT = 8.0%`) immediately upon entry fill via Trading 212 `POST /equity/orders/stop`.
*Avoid: Mental stop, client-only stop*

### 100% Pure Trailing Stop Loss (TSL)
An execution mode (`PURE_TSL_MODE = True`) that removes Take Profit (TP) limit orders and partial trims, protecting 100% of shares under one monotonic server-side GTC Stop Order that ratchets upward (`+1.5%` Breakeven, `+3.0%` Cushion `+1.5%`, Chandelier `TSL_ATR_MULTIPLIER = 1.8`).
*Avoid: Partial target trimming, competing TP1/TP2/TP3 limits*

Eliminates broker order contention (`400 Bad Request: 'Selling more equities than owned'`) while preserving full upside participation in right-tail momentum moves.

### Schmitt Hysteresis Ratchet
A volatility-deadband stop-protection guard (`TSL_HYSTERESIS_ATR_MULT = 0.5`) requiring unrealized profit to escape a deadband above Breakeven before ratcheting further, preventing bid-ask bounce stop-outs on leveraged ETPs.
*Avoid: Single-tick ratchet, hair-trigger stop*

### Asymmetric Session Protocol
An end-of-day risk protocol evaluated at `16:20 Europe/London` / `SESSION_CLOSE_CUTOFF_UTC = "16:20"`: inverse short ETPs and un-protected long positions (below Breakeven) are systematically liquidated before LSE/EU market close (`INVERSE_INTRADAY_FLATTEN` / `ASYMMETRIC_SESSION_EXIT`), while Breakeven-protected longs carry overnight.
*Avoid: Universal overnight hold, static UTC-only cutoff*

### Leverage-Scaled ATR Engine
A volatility normalization mechanism multiplying underlying benchmark ATR by instrument leverage (`3x` or `5x`) and clamping stops between `2.5%` and `8.0%` before converting quotes (`GBX / 100` -> `GBP` -> `EUR`) for `1.5%` equity risk sizing (`MAX_RISK_PER_TRADE = 0.015`, `MAX_POSITION_PCT = 0.20`).
*Avoid: Raw 1x underlying stop, fixed percentage stop*

### Session-Day Decay Trailing Stop Envelope & Zero-Alpha Evacuation
A time-decay exit discipline across completed exchange days: un-tiered stops tighten by `TSL_DECAY_STEP_MULT = 0.35` ATR per session from `TSL_DECAY_DAY1_MULT = 2.20` down to `TSL_DECAY_FLOOR_MULT = 1.15`. Stagnant positions (`session_count >= 4`, gain `< 1.5%`, non-runner) are liquidated at `16:20` (`ZERO_ALPHA_EVACUATION`).
*Avoid: Static time-blind stop, perpetual holding*

### Tenured Runner Immunity
A rule exempting strong trend winners (`gain_pct >= 3.0%` or cushion locked) from time-decay tightening, giving them full Chandelier room (`TSL_DECAY_RUNNER_MULT = 2.00`) to compound multi-session trends.
*Avoid: Universal decay choking*

### 1x Daily Uptrend Pullback (`pullback`)
The default long-only swing strategy (`ACTIVE_STRATEGY = "pullback"`, `USE_LEVERAGED_3X = False`) operating across **22 active assets** in `CORE_1X_UNIVERSE` (16 liquid EUR UCITS ETFs & US/EU mega-caps plus 6 major EUR-denominated WisdomTree FX ETP pairs; **36** total mappings in `CORE_1X_EXECUTION_MAP`). Enters when `Close > SMA(150)` and Wilder `RSI(2) <= 15` (with `PULLBACK_MAX_SPREAD_PCT = 0.006`, `MIN_ORDER_NOTIONAL = 100.0`, `MAX_OPEN_POSITIONS = 4`, `ENTRY_CLOSE_BLACKOUT_MINUTES = 45`, and synthetic/earnings vetoes). Under `SIMPLE_SWING_EXIT_MODE = True`, it uses a wide catastrophe stop (`SWING_CAT_SL_PCT = 0.09`), skips intraday micro-ratchets and `16:20 UTC` evacuation, and exits on `Close > SMA(5)` after at least one overnight session or `MAX_SWING_HOLD_DAYS = 10`.
*Avoid: Tight intraday stops, micro-ratchet whipsaws, daily-reset 3x chop decay*

### Pluggable Strategy Engine & Dual-Track Bear Shield
Decouples signal generation behind `BaseStrategy` and `StrategyRegistry`, allowing configuration-driven switching between **`pullback`** (default 1x daily long-only uptrend pullback), **`ml_alpha`** (optional `5m` 14-feature LightGBM/ONNX classifier), and **`vwap`** (optional intraday VWAP session trend; legacy `directional_trend` is retained for backtests only). Both leveraged-capable strategies (`ml_alpha` and `vwap`) confine `SHORT` inverse-ETP entries to broad indices (`QQQ`, `SPY`, `SMH`, `^NDX`, `^GSPC`, `^STOXX50E`, `3USL`, `QQQ3`) and route bearish single stocks to Cash Defense.
*Avoid: Single-stock leveraged shorting, monolithic hardcoded screeners*

### Triple-Barrier Labeling & Purged Walk-Forward CV
Offline `ml_alpha` target construction (`trading_system/ml/labeling.py`) using path-ordered stop-loss first, profit target, and vertical `16:20` cutoff barriers (`CASH_DEFENSE = 0`, `LONG = 1`, `SHORT = 2`), trained across 5 purged walk-forward splits with gap removal to prevent temporal lookahead leakage into ONNX inference.
*Avoid: Fixed-horizon return classification, unpurged random K-fold splits*

### Multi-Provider Waterfall Router
A thread-safe market data ingestion layer (`trading_system/data/multi_provider.py`) with per-vendor sliding-window quotas and automatic HTTP 429 cooldowns cascading across `FMP`, `Tiingo`, `Polygon.io`, and `Alpha Vantage` (daily), `FMP -> Polygon.io` (5m/1h intraday), and keyless fallbacks (`Yahoo Direct Chart`, `Stooq CSV`, `yfinance`) backed by SQLite WAL `data/candles.db` incremental delta sync.
*Avoid: Single-provider hard failure, unthrottled polling*

### Pre-Flight Order Queue Reconciliation
Cycle-start broker hygiene (`Orchestrator.reconcile_pending_orders()`) inspecting resting orders (`get_orders()`), canceling stale market orders (`> 300s` old or placed outside continuous hours), and deduplicating `in_flight_tickers`.
*Avoid: Blind order submission*

### Config Epoch & Decision Funnel Attribution
Each scan cycle pins an immutable generation snapshot (`config_epoch_id` in `ConfigBus`), preventing mid-scan setting drift while preserving open trades' entry parameters (`TrackedPosition`). Each cycle also emits structured Decision Funnel stage counts and gate rejections linked to tunable `CONFIG_SCHEMA` keys (`param_keys`).
*Avoid: Mutable mid-cycle global state, opaque zero-trade logs*

### Cloudflare Worker DST Cron & Split Session Runner
A serverless edge dispatcher (`cloudflare-cron/src/index.js`) triggered at UTC candidate minutes (`55 6,7 * * MON-FRI` and `25 11,12 * * MON-FRI`) that filters strictly on `Europe/London` wall-clock (`07:55` and `12:25`) to launch morning (`07:50-12:20`) and afternoon (`12:20-16:35`) `market_runner.yml` sessions safely under GitHub Actions' 360-minute limit.
*Avoid: Unreliable GitHub `schedule:` triggers, fixed non-DST UTC crons*

### Cloudflare Tunnel Live Dashboard Ingress
A 3-tier ingress pipeline in `.github/workflows/market_runner.yml` exposing the live interactive Control Workbench (`0.0.0.0:8080`) over HTTPS: (1) persistent Named Cloudflare Tunnel (`CLOUDFLARE_TUNNEL_TOKEN` + `CLOUDFLARE_TUNNEL_URL`), (2) ephemeral Cloudflare Quick Tunnel (`cloudflared tunnel --protocol http2` -> `https://*.trycloudflare.com`), and (3) automatic `localhost.run` SSH HTTPS fallback (`https://*.lhr.life`), while keeping mutating controls locked behind fail-closed bearer token authentication.
*Avoid: Unauthenticated public control endpoints, static `gh-pages` branch polling*
