# Operational Manual: Institutional Leveraged Execution & Control Plane

> **Standard Operating Procedures (SOP)** for Trading 212 connectivity, multi-provider data feeds, `pullback` / `ml_alpha` / `vwap` execution, risk governance, Web Workbench operations, and Cloud (GitHub Actions + Cloudflare Cron + Cloudflare Tunnel) / Raspberry Pi deployment.

---

## 1. Trading 212 API Configuration & Environment Setup

### 1.1 Environment Variables (`.env`)
Configure credentials and defaults in root `.env` (see [`.env.example`](../.env.example)):

```ini
# Trading 212 Broker Credentials (HTTP Basic Auth: API_KEY:API_SECRET)
TRADING212_API_KEY=your_trading212_api_key_here
TRADING212_API_SECRET=your_trading212_api_secret_here
USE_LIVE=false                      # 'false' = Demo/Practice API; 'true' = Real Money Live API

# Strategy Selection ('pullback' default; 'ml_alpha' and 'vwap' alternatives)
ACTIVE_STRATEGY=pullback

# Quantitative Risk & Session Parameters (overrides Settings defaults)
DEFAULT_ACCOUNT_EQUITY=10000.0
MAX_RISK_PER_TRADE=0.015            # 1.5% capital risk per trade
MAX_POSITION_PCT=0.20               # 20.0% max portfolio allocation per position
MAX_PORTFOLIO_BETA_HEAT=6.0         # Combined beta-weighted leverage limit
DAILY_MAX_DRAWDOWN_PCT=0.02         # 2.0% daily drawdown circuit breaker
SESSION_CLOSE_CUTOFF_UTC=16:20      # Asymmetric session close target (also checks 16:20 Europe/London)
ENTRY_EARNINGS_BLACKOUT_DAYS=2.0    # 48h earnings blackout window

# Leverage Controls (ignored by default long-only 1x 'pullback' strategy)
USE_LEVERAGED_3X=false
ENABLE_CRYPTO_3X=true
ENABLE_COMMODITIES_3X=true
ENABLE_5X_LEVERAGE=false            # Set 'true' to enable 5x promotion on the 9 qualifying universe pairs
PREFER_5X_LEVERAGE=false
MAX_LEVERAGE=3                      # Auto-synced to 5 when ENABLE_5X_LEVERAGE=true without explicit MAX_LEVERAGE

# Workbench HTTP Server & Auth (Fail-closed)
DASHBOARD_HOST=127.0.0.1
DASHBOARD_PORT=8888                 # CI & Pi service explicitly pass --dashboard-port 8080
DASHBOARD_AUTH_TOKEN=               # >= 16 chars; blank auto-generates 0600 data/.dashboard_token
PANIC_FLATTEN_TOKEN=
```

### 1.2 Required Broker API Key Scopes
In Trading 212 (`Settings > API`), enable:
* **Orders (`Read` & `Write`)**: Submit spot entries (`POST /equity/orders/market`) and server-side GTC stops (`POST /equity/orders/stop`), cancel stale resting orders, and inspect open orders.
* **Metadata / Instruments (`Read`)**: Fetch ticker mappings, exchange schedules, minimum trade sizes, and currencies.
* **Account Data / Portfolio (`Read`)**: Read live account cash/equity, unrealized P&L, and open positions.

### 1.3 Broker Quota & Pre-Flight Order Hygiene
* **Inter-Call Pacing**: `RATE_LIMIT_INTER_CALL_DELAY = 1.25s`, plus per-endpoint sliding windows persisted in `.t212_rate_limit.json`.
* **HTTP 429 Handling**: Parses `Retry-After` and backs off automatically without crashing the monitor loop.
* **Pre-Flight Reconciliation**: Every scan cycle starts with `Orchestrator.reconcile_pending_orders()`, canceling resting market orders older than `300s` (or placed outside market hours) and deduplicating `in_flight_tickers`.

---

## 2. Multi-Provider Market Data Waterfall & Candle Cache

### 2.1 Optional Market Data API Keys (`.env`)
```ini
FMP_API_KEY=your_fmp_key            # Daily & 5m/1h intraday + earnings (30/min, 250/day)
TIINGO_API_KEY=your_tiingo_key      # Daily & quotes (50/hr, 500/day)
POLYGON_API_KEY=your_polygon_key    # Daily, 5m/1h intraday & quotes (5/min, 1000/day)
ALPHA_VANTAGE_API_KEY=your_av_key   # Daily & earnings fallback (5/min, 25/day)
FINNHUB_API_KEY=                    # Optional Finnhub token
```

### 2.2 Waterfall Cascades & SQLite WAL Storage
* **Daily Candles (`1y`)**: `FMP -> Tiingo -> Polygon.io -> Alpha Vantage` -> keyless `Yahoo Direct Chart -> Stooq CSV -> yfinance`.
* **Intraday `5m` / `1h` Candles (`5d`)**: `FMP -> Polygon.io` -> keyless `Yahoo Chart -> yfinance`.
* **Live Spread / Quotes**: `Polygon.io -> FMP -> Tiingo` -> Yahoo 1m/fast_info -> underlying proxy spread (`4.0x` Milan/exotic, `1.5x` others).
* **SQLite WAL Cache (`data/candles.db`)**: `CandleDatabase` stores OHLCV bars in `WAL` mode (`busy_timeout=15000`). On `5m` queries, bars `< 240s` old return directly from SQLite with zero external HTTP calls; daily queries hit cache immediately when `latest_date >= today_utc` or perform a `5d` delta refresh.

---

## 3. Broker Execution & 100% Pure Trailing Stop Loss (TSL)

### 3.1 Why 0% Take-Profit Limits (`PURE_TSL_MODE = True`)
On Trading 212 Invest spot accounts, placing a limit sell order locks shares and causes subsequent stop orders on the same shares to fail (`400 Bad Request: 'Selling more equities than owned'`). By disabling TP limit orders and protecting 100% of shares with a single server-side `GOOD_TILL_CANCEL` stop, trends run un-capped while broker stop protection stays active 24/7.

### 3.2 Progressive Ratchet & Session-Day Decay Lifecycle

```
Entry Fill (Spot Market Buy Q > 0)
  │
  ├──► 1. Initial Broker GTC Stop (POST /equity/orders/stop)
  │       └── 2.2 * ATR (clamped 2.5% to 8.0% via ETP_MIN_SL_PCT / ETP_MAX_SL_PCT)
  │       └── MIN_HOLD_SECONDS = 120s minimum guard before monitor exit overrides
  │
  ├──► 2. Phase 1: Breakeven Lock (+1.5% Unrealized Gain)
  │       └── Stop moves to entry_price (with TSL_HYSTERESIS_ATR_MULT = 0.5 deadband)
  │
  ├──► 3. Phase 2: Profit Cushion & Runner Immunity (+3.0% Unrealized Gain)
  │       └── Stop locks entry_price * 1.015 (+1.5% profit minimum)
  │       └── Exempts position from Session-Day Time Decay (TSL_DECAY_RUNNER_MULT = 2.00)
  │
  ├──► 4. Phase 3: Chandelier & Session-Day Decay
  │       └── Active trail uses TSL_ATR_MULTIPLIER = 1.8
  │       └── Stagnant positions tighten across exchange days:
  │           day1 2.20 - 0.35 * (session_count - 1), floor 1.15 ATR
  │
  └──► 5. 16:20 Europe/London Asymmetric Close Protocol
          ├── All inverse SHORT ETPs flatten unconditionally (INVERSE_INTRADAY_FLATTEN)
          ├── Positions with earnings <= 24h flatten (EARNINGS_BLACKOUT_EXIT)
          ├── Day 4+ stagnant trades < +1.5% flatten (ZERO_ALPHA_EVACUATION)
          ├── Longs below Breakeven flatten (ASYMMETRIC_SESSION_EXIT)
          └── Breakeven-protected Longs carry overnight
```

---

## 4. Strategy Modes, Leverage & Currency Rules

### 4.1 Registered Strategies
* **`pullback` (Default, 1x Long-Only)**: Scans **22 active assets** in `CORE_1X_UNIVERSE` (16 EUR UCITS ETFs & mega-cap leaders plus 6 EUR-denominated WisdomTree FX ETP pairs). Enters on daily `Close > SMA(150)` and Wilder `RSI(2) <= 15`, enforces `PULLBACK_MAX_SPREAD_PCT = 0.006`, `MIN_ORDER_NOTIONAL = 100.0`, `MAX_OPEN_POSITIONS = 4`, `ENTRY_CLOSE_BLACKOUT_MINUTES = 45`, wide `SWING_CAT_SL_PCT = 0.09` stop cap, and exits cleanly on `Close > SMA(5)` after at least one overnight session or `MAX_SWING_HOLD_DAYS = 10` (`SIMPLE_SWING_EXIT_MODE = True`).
* **`ml_alpha` (Optional, 3x/5x Capable)**: Evaluates 14 zero-lookahead features (`trading_system/ml/features.py`, computed on `5m` bars when `>= 20` 5m bars exist) via `models/ml_alpha_v1.onnx`. Enforces `ML_MAX_VOL_DRAG_CUTOFF = 0.05`, `ML_MIN_CONFIDENCE = 0.58`, `ML_MIN_EDGE_MARGIN = 0.15`, `ML_COOLDOWN_BARS = 3`, and Dual-Track Bear Shield.
* **`vwap` (Selectable Alternative)**: Intraday session VWAP breakout/breakdown requiring `ADX >= 18.0`, VWAP distance in `[0.1%, 3.5%]`, `sma200` & `ema20 > ema50` daily trend alignment, earnings `> 2.0d`, and Dual-Track Bear Shield.
* **`directional_trend` (Legacy Backtest Only)**: Retained in `StrategyRegistry` for `--backtest-strategy` comparisons; blocked from `CONFIG_SCHEMA["ACTIVE_STRATEGY"]`.

### 4.2 Universe, 3x vs 5x Promotion & `GBX` Scaling
* **1x Core Universe (`22` active / `36` mapped)**: Used automatically by `pullback` (or when `USE_LEVERAGED_3X=false`), including **6** active major EUR FX pairs (`EURUSD=X`, `USDEUR=X`, `EURGBP=X`, `GBPEUR=X`, `EURJPY=X`, `EURCHF=X`) and **15** total 1x FX mappings in `CORE_1X_EXECUTION_MAP`.
* **Curated Leveraged Universe (`125` pairs)**: `105 EUR`, `7 GBX`, `6 GBP`, `7 USD` (including **6** `Currency` pairs). Validate mappings against Trading 212 instruments cache with:
  ```bash
  ./venv/bin/python3 scripts/validate_t212_tickers.py
  ```
* **Optional `5x` ETPs (`ENABLE_5X_LEVERAGE=true`)**: **9** pairs support 5x leverage (`QQQ`, `SPY`, `GLD`, `TLT`, `MAGS`, `^FTSE`, `^STOXX50E`, `EURUSD=X`, `EURGBP=X`). Single equities remain 3x UCITS-capped.
* **LSE Pence (`GBX`) Conversion**: `normalize_quote_to_eur()` divides pence quotes by `100` to `GBP` and converts to `EUR` prior to enforcing `<= 20%` position cap.

---

## 5. Risk Management Gates

Before submitting any live order, `RiskManager` & `Orchestrator` enforce:
1. **Daily Drawdown Circuit Breaker (`-2.0%`)**: Halts new entry placement if daily equity falls `>= 2.0%`.
2. **15-Minute Opening Auction Buffer**: Blocks non-crypto orders during the first 15 minutes after exchange open (`08:00-08:15 Europe/London` for LSE/EU, `09:30-09:45 ET` / `14:30-14:45 UTC` for US).
3. **Real-Time Bid-Ask Spread Gate (`<= 1.50%` & Spread/SL `<= 50%`)**.
4. **Stale Overnight Drift Gate (`<= 1.50%`)**: Rejects entry if live quote drifted `> 1.50%` from candidate setup; otherwise recalibrates stop distance to live price.
5. **Stop Invariant Guard**: Verifies `stop_loss < bid` (or current price) on spot entries.
6. **Earnings Blackout Gate (`<= 48h` entry gate, `<= 24h` exit blackout)**.
7. **Direction Integrity & Dual-Track Gate**: Requires inverse ETP for `SHORT` signals; forbids inverse shorting on single equities.
8. **Synthetic Data Gate**: Aborts live execution if candle provider returned synthetic fallback data.
9. **Exchange Session Hours, Loss Cooldown (`3600s`), Sector (`<= 4`) & Beta Heat (`<= 6.0`)**.

---

## 6. Web Workbench & Live Monitor Operations

### 6.1 Local / Pi Authenticated Control Workbench
* Open `http://localhost:8888/` locally (or `http://localhost:8080/` when `--dashboard-port 8080` is passed).
* **Routes**: `/` (HTML Workbench UI), `/api/data` (`/data.json`), `/api/schema/config`, `/api/config`, SSE `/stream` (`/api/stream`, `/events` with 10s heartbeat).
* **Authentication (Fail-Closed)**: Mutating `POST` routes (`/api/config/preview`, `/api/config`, `/api/params`, `/api/positions/*/re-epoch`, `/api/panic`, `/api/resume`) require Bearer token authentication (`DASHBOARD_AUTH_TOKEN` -> `PANIC_FLATTEN_TOKEN` -> auto-generated `0600` file `data/.dashboard_token`). Unlock from the header **Locked (Read-Only)** button or send `Authorization: Bearer <token>`.
* **View Modes & Profiles**: Switch between **Simple Mode** (`pullback`/`ml_alpha`/`vwap`, Risk tiers `0.75%`/`1.5%`/`2.0%`) and **Advanced Mode** (**95** schema parameters, Decision Funnel deep links, profiles `balanced`, `conservative`, `momentum_strict`). Note changing `ACTIVE_STRATEGY` marks `pending_restart_keys` until engine restart (`reload_mode="restart_required"`).

### 6.2 GitHub Actions Live Cloudflare Tunnel Access
* Every `market_runner.yml` execution installs `cloudflared`, binds the Workbench server to `0.0.0.0:8080`, and attempts 3 ingress tiers:
  1. **Named Cloudflare Tunnel** (optional secrets `CLOUDFLARE_TUNNEL_TOKEN` + `CLOUDFLARE_TUNNEL_URL` for a fixed custom hostname).
  2. **Cloudflare Quick Tunnel (HTTP/2)** emitting an ephemeral `https://*.trycloudflare.com` URL (`*.trycloudflare.com` is permitted in `trading_system/dashboard/auth.py`).
  3. **`localhost.run` SSH Fallback** emitting `https://*.lhr.life` if Quick Tunnels are throttled (`DASHBOARD_ALLOWED_HOSTS` is set to the active tunnel host).
* Open the link from the **GitHub Actions Run Summary**, **Telegram**, or **Discord** alert. On public repositories, session unlock tokens are sent only over Telegram (or configure `DASHBOARD_AUTH_TOKEN`).

---

## 7. Production Deployment Topologies

### Option A: Cloudflare Worker Cron + GitHub Actions Split Sessions *(Recommended)*
1. Configure GitHub repository secrets (`TRADING212_API_KEY`, `TRADING212_API_SECRET`, plus optional market-data and `TELEGRAM_*` / `DISCORD_WEBHOOK_URL`).
2. Deploy [`cloudflare-cron/`](../cloudflare-cron/README.md) with `GITHUB_PAT`. It dispatches `market_runner.yml` automatically at **07:55** and **12:25 `Europe/London`** (Mon-Fri, GMT/BST aware).
3. For manual triggers: **Actions -> Trading 212 Market Hours Live Runner -> Run workflow** (`strategy`: `pullback`/`ml_alpha`/`vwap`, `use_live`: `false`/`true`, `duration_minutes`: `270` auto-cuts off at `12:20` or `16:35 Europe/London`).
4. For cloud backtests & edge audits: **Actions -> Strategy Diagnostics & Edge Audit -> Run workflow**.

### Option B: 24/7 Raspberry Pi 5 Linux Daemon
```bash
# 1. Configure target host/user (or pass user@host arg) & rsync code + restart systemd
PI_USER=pi PI_HOSTS="pi@trading212-pi.local" ./scripts/deploy_to_pi.sh

# 2. Inspect daemon & logs on your Pi host
ssh <pi-user>@<pi-host> "sudo systemctl status trading-bot"
ssh <pi-user>@<pi-host> "tail -f /home/<pi-user>/leveraged-etp-engine/trading_bot.log"

# 3. Pull live state files to local machine
./scripts/fetch_live_state.sh
```

### Option C: Local CLI Runner & Diagnostics
```bash
# Dry-run paper simulation (default pullback)
./venv/bin/python3 -m trading_system.orchestrator --strategy pullback --dry-run

# Live engine + Workbench on port 8080
./venv/bin/python3 -m trading_system.orchestrator --strategy pullback --interval 15 --monitor-interval 60 --dashboard-port 8080

# Friction-adjusted strategy audit (45 bps default)
./venv/bin/python3 scripts/diagnose_strategy.py --backtest-symbol QQQ --backtest-period 1y --strategy-filter pullback
```
