# Quantitative Edge & Profitability Guide

> **Systematic Alpha Across 1x Daily Pullback & Optional 3x/5x Leveraged ETPs**  
> *Why the engine defaults to 1x `pullback` (eliminating volatility decay and micro-ratchet churn), plus optional `ml_alpha` 5-minute modeling, Pure TSL math, and friction-adjusted edge auditing on Trading 212.*

---

## Executive Summary: Structural Edge vs. Retail Drag

Retail accounts trading leveraged products typically bleed capital from four structural traps:
1. **CFD Overnight Financing Drag**: Holding margin CFDs incurs 8%–15% annualized swap interest.
2. **Compound Volatility Decay ($-\frac{1}{2} L^2 \sigma^2$)**: Staying exposed during choppy sideways variance mathematically decays daily-rebalanced leveraged ETPs ($9\times$ variance drag at $3\times$, $25\times$ at $5\times$).
3. **Off-Hours Gap Traps**: Holding inverse shorts or unprotected leveraged longs after European ETP markets close (`16:30 Europe/London`) exposes positions to un-stoppable US after-hours macro/earnings gaps.
4. **Commission & Spread Friction vs. Tight Choke**: Over-trading small signals or choking stops at breakeven too early turns positive gross alpha into negative net expectancy after ~45 bps round-trip friction.

| Retail Failure Mode | Quantitative Engine Solution |
|---|---|
| Overnight CFD swap fees | **Spot LSE/EU ETPs ($Q > 0$)** with zero borrow/swap charges |
| Blind chop trading | **Default 1x `pullback`** (no daily leverage reset drag; `Close > SMA(150)`, `RSI(2) <= 15`); optional **`ml_alpha` Vol-Drag Cutoff** (`L^2 * realized_var_20 <= 0.05`) + **`vwap` ADX Gate** ($\ge 18.0$) |
| Unhedged single-stock shorts | **Dual-Track Bear Shield** (inverse ETP shorts limited to broad indices: `QQQ`, `SPY`, `SMH`, `^NDX`, `^GSPC`, `^STOXX50E`, `3USL`, `QQQ3`) |
| Off-hours closing gap blowups | **`16:20 Europe/London` Asymmetric Session Evacuation** + 15m opening auction buffer |
| Order locks (`400 Bad Request`) & capped upside | **100% Pure TSL (`PURE_TSL_MODE=True`)** + native Trading 212 GTC stop (`POST /equity/orders/stop`) |

---

## 1. Volatility Decay & Leverage Mathematics

For leverage multiplier $L$, underlying drift $\mu$, and volatility $\sigma$:

$$g_L \approx L \cdot \mu - \frac{1}{2} L^2 \sigma^2$$

* At $L = 3$, variance drag scales by **$9\times$**; at $L = 5$, by **$25\times$**.
* **`ml_alpha` Defense**: [`trading_system/ml/features.py`](../trading_system/ml/features.py) computes `vol_drag_proxy = (leverage ** 2) * realized_var_20` directly in the live `5m` feature vector. [`MLAlphaStrategy`](../trading_system/strategies/ml_alpha.py) hard-blocks entries when `vol_drag_proxy > 0.05` (`ML_MAX_VOL_DRAG_CUTOFF`) and requires winning class probability `>= 0.58` with `>= 0.15` edge over Cash Defense (`0`).
* **Default 1x Defense (`pullback`)**: By running unleveraged ($L = 1$) across the **22-asset `CORE_1X_UNIVERSE`** (16 EUR UCITS ETFs & mega-cap leaders + 6 EUR-denominated FX ETP pairs), daily leverage variance drag drops by $9\times$ vs $3\times$ and $25\times$ vs $5\times$. It pairs a wide `SWING_CAT_SL_PCT = 0.09` catastrophe stop with clean `Close > SMA(5)` exits (`SIMPLE_SWING_EXIT_MODE = True`), avoiding intraday micro-ratchets and `16:20 UTC` forced churn, while tightening friction caps (`PULLBACK_MAX_SPREAD_PCT = 0.006`, `MIN_ORDER_NOTIONAL = 100.0`, `MAX_OPEN_POSITIONS = 4`).
* **Selective `5x` Promotion**: `USE_LEVERAGED_3X` and `ENABLE_5X_LEVERAGE` stay `false` by default (`MAX_LEVERAGE = 3`). Even when enabled in `ml_alpha` / `vwap` mode across the **9** eligible index/commodity/bond/FX pairs (`QQQ`, `SPY`, `GLD`, `TLT`, `MAGS`, `^FTSE`, `^STOXX50E`, `EURUSD=X`, `EURGBP=X`), `RiskManager` promotes from `3x` to `5x` only on high conviction (`>= 0.85`) and compressed volatility (`realized_vol <= 0.35`), unless `PREFER_5X_LEVERAGE=true`.

---

## 2. Asymmetric Payoff Curve (`PURE_TSL_MODE` + Schmitt Hysteresis)

Instead of competing take-profit limit orders that cap right-tail winners and trigger Trading 212 share locks:

1. **Initial Native Broker GTC Stop (`ATR_SL_MULTIPLIER = 2.2`)**: Clamped to `2.5%`–`8.0%` (`ETP_MIN_SL_PCT` / `ETP_MAX_SL_PCT`) and submitted immediately (`POST /equity/orders/stop`) covering 100% of shares, with `MIN_HOLD_SECONDS = 120s`.
2. **Phase 1 (+1.5% Unrealized Gain -> Breakeven Lock)**: Moves native stop to `entry_price` with `TSL_HYSTERESIS_ATR_MULT = 0.5` volatility deadband so bid-ask noise does not trigger immediate stop-outs.
3. **Phase 2 (+3.0% Unrealized Gain -> +1.5% Cushion & Runner Immunity)**: Locks minimum `+1.5%` net return on 100% of shares and grants **Tenured Runner Immunity** (`TSL_DECAY_RUNNER_MULT = 2.00`).
4. **Phase 3 (Chandelier Trail & Session-Day Decay)**: Trails winners via `TSL_ATR_MULTIPLIER = 1.8`, while un-tiered positions tighten daily from `TSL_DECAY_DAY1_MULT = 2.20` by `-0.35` ATR/session down to `TSL_DECAY_FLOOR_MULT = 1.15`, exiting on Day 4+ if gain `< 1.5%` (`ZERO_ALPHA_EVACUATION`).

---

## 3. Deterministic 5-Step Execution Pipeline

```mermaid
flowchart LR
    S1["1. Market Check\nPre-Flight Recon & -2% CB"] --> S2["2. Ingest Candles\n1y Daily + 5d 5m (WAL Cache)"]
    S2 --> S3["3. Strategy Screen\npullback 1x Daily (or ml_alpha / vwap)"]
    S3 --> S4["4. Risk Sizing\n1.5% Risk / <= 20% Equity / 9 Gates"]
    S4 --> S5["5. Broker Execution\nSpot Order + GTC Stop + Pure TSL"]
```

1. **Pre-Flight Check & Queue Hygiene**: Purges stale resting market orders (`> 300s` or closed market), enforces daily drawdown circuit breaker (`2.0%`), and pulls live broker equity.
2. **Dual-Horizon Ingestion**: Pulls `1y` daily context + `5d` `5m` intraday bars through `MultiProviderRouter` (`FMP`, `Tiingo`, `Polygon.io`, `Alpha Vantage` + keyless `Yahoo Chart`, `Stooq CSV`, `yfinance`) backed by SQLite WAL `data/candles.db`.
3. **Strategy Screening (`ACTIVE_STRATEGY = 'pullback'`)**: Defaults to 1x daily long-only Uptrend Pullback (`Close > SMA(150)`, Wilder `RSI(2) <= 15`) across `CORE_1X_UNIVERSE` (`ml_alpha` and `vwap` remain selectable via `ACTIVE_STRATEGY` or `--strategy`).
4. **Risk Sizing & 9 Gates**: `1.5%` equity risk per trade (`MAX_RISK_PER_TRADE = 0.015`), `GBX/100 -> EUR` conversion, `20%` position cap, `<= 1.50%` spread & overnight drift limits, `<= 6.0` portfolio beta heat, `48h` earnings blackout, and 15-minute opening auction settlement buffer.
5. **Execution & Session Close**: Submits spot order + native GTC stop (`10s`/`30s` monitor loop) and enforces `16:20 Europe/London` asymmetric evacuation.

---

## 4. Backtesting & Friction-Adjusted Edge Diagnostics

Always evaluate gross vs. **net expectancy after 45 bps round-trip friction** (spread + FX/slippage) using [`BacktestEngine`](../trading_system/backtest/engine.py) and [`scripts/diagnose_strategy.py`](../scripts/diagnose_strategy.py):

```bash
# Backtest default 1x pullback on QQQ over 1 year
./venv/bin/python3 -m trading_system.orchestrator --backtest --backtest-strategy pullback --backtest-symbol QQQ --backtest-period 1y

# Friction-adjusted diagnostic audit (Exit Attribution, MFE/MAE Capture, Early Choke Detection)
./venv/bin/python3 scripts/diagnose_strategy.py --backtest-symbol QQQ --backtest-period 1y --strategy-filter pullback --cost-bps 45.0

# Audit live executed trades from trades.jsonl
./venv/bin/python3 scripts/diagnose_strategy.py --trades trades.jsonl --cost-bps 45.0
```

`diagnose_strategy.py` flags critical edge degradations automatically:
* **`[CRITICAL] Friction Drag`**: Positive gross expectancy turning net-negative after `cost_bps`.
* **`[WARNING] Early-Exit Choke`**: `BREAKEVEN_RATCHET + EVACUATION_1620_UTC > 35%` of exits, or `>= 30%` post-exit `+3%` continuation after breakeven exits.
* **`[CAUTION] Direction Asymmetry`**: Divergent Long vs. Short expectancy indicating overly loose inverse-ETP qualification.

---

## 5. Operational Rules for Capital Preservation

1. **Respect the 15-Minute Opening Auction Buffer**: Opening spreads on European leveraged ETPs regularly exceed `1.50%`; do not bypass opening buffers (`08:00-08:15 Europe/London`, `14:30-14:45 UTC`).
2. **Never Disable `16:20 Europe/London` Evacuation on Shorts**: Inverse daily-rebalanced ETPs suffer acute overnight gap and compounding distortion outside LSE trading hours.
3. **Never Place Competing Broker Limit Orders Manually**: Keep `PURE_TSL_MODE=True` untouched so the broker GTC stop never collides on locked share quantity.
4. **Monitor Rate-Limit Telemetry & Tunnel Dashboard Health**: Watch 429 cooldown counters, active positions, and SSE heartbeat status on the live Cloudflare Tunnel HTTPS link (`https://*.trycloudflare.com` or configured Named Tunnel, posted in Workflow Run Summary / Telegram / Discord) during morning (`07:55-12:20`) and afternoon (`12:25-16:35 Europe/London`) sessions.
5. **Re-Verify After Config Changes via `diagnose_strategy.py`**: Run **Strategy Diagnostics & Edge Audit** (`.github/workflows/strategy_diagnostics.yml`) before modifying risk caps or ADX/ML thresholds on `ConfigBus`.
