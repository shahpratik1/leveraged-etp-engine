# Strategy Guide: `ml_alpha` (Default 5m ONNX) & `vwap` Session Trend

> **Active Runtime Strategies in `CONFIG_SCHEMA["ACTIVE_STRATEGY"]`**  
> Default: **`ml_alpha`** (`ACTIVE_STRATEGY = "ml_alpha"`) · Selectable Alternative: **`vwap`**  
> *(Legacy `directional_trend` was retired from runtime configuration in favor of `ml_alpha` & 5m bars; see [strategy-directional-trend.md](strategy-directional-trend.md) for historical backtest reference.)*

---

## 1. Why the Engine Switched to `ml_alpha` on 5-Minute Bars

Prior daily-only rule strategies struggled during intraday chop and reacted slowly to afternoon US macro reversals before the `16:20 Europe/London` session cutoff:
1. **5-Minute Intraday Resolution**: [`Orchestrator.ingest_universe_data`](../trading_system/orchestrator.py) fetches both `1y` daily candles and `5d` `5m` bars (`MarketDataProvider.get_5m_candles`), setting `timeframe = "5m"` whenever `>= 20` intraday 5-minute bars are available (`1h` -> `1d` fallback).
2. **Cost-Aware Triple-Barrier Training**: Rather than arbitrary up/down next-bar labels, targets are generated using path-ordered stop-first, profit-target, and `16:20` session-cutoff barriers incorporating round-trip friction (`roundtrip_cost = 0.003`).
3. **Explicit Variance Drag Veto**: `ml_alpha` refuses entries mathematically when leveraged realized variance exceeds safe thresholds (`vol_drag_proxy > 0.05`).

---

## 2. `ml_alpha` Architecture (`trading_system/strategies/ml_alpha.py` & `trading_system/ml/`)

### 2.1 Zero-Lookahead Feature Vector (`14` Features in `features.py`)

`FEATURE_NAMES` computes a causal 14-dimensional feature vector verified against `models/ml_alpha_v1.meta.json` via SHA-256 `feature_hash` (`eb050b642946c55b6884ba22e702dc7ad844ed43353f409b27d679674dfb1aaa`):

| Feature Group | Features | Purpose |
|---|---|---|
| **Volatility & Drag** | `vol_drag_proxy`, `atr_pct_rank_60` | Leveraged drag `(leverage^2) * realized_var_20` & normalized ATR regime percentile |
| **Efficiency & Random Walk** | `kaufman_er_10`, `kaufman_er_20`, `variance_ratio_5` | Separates clean directional trend from mean-reverting chop |
| **Trend & Momentum** | `ema_spread_atr`, `ema20_slope_z`, `ret_10`, `donchian_pos_20`, `signed_dmi_strength` | Normalized EMA alignment, return thrust, Donchian breakout position, `+DI/-DI` polarity |
| **Microstructure & Session** | `vol_zscore_20`, `range_expansion`, `gap_ratio`, `lse_time_remaining` | Volume anomaly, bar expansion, overnight gap ratio, fraction remaining before `16:20` cutoff |

### 2.2 Signal Qualification Gate Sequence

[`MLAlphaStrategy.evaluate_candidate`](../trading_system/strategies/ml_alpha.py) applies deterministic safety gates around the ONNX Runtime (`CPUExecutionProvider`, `zipmap=False`, opset `12`, latency cap `25ms`, fail-safe `[1.0, 0.0, 0.0]`):

1. **Volatility Drag Shield**: Rejects if `vol_drag_proxy > ML_MAX_VOL_DRAG_CUTOFF` (`0.05`).
2. **ONNX Inference**: Produces class probabilities `[p_cash, p_long, p_short]`.
3. **Confidence & Cash-Edge Thresholds**: Requires `max(p_long, p_short) >= ML_MIN_CONFIDENCE` (`0.58`) **and** `(p_winner - p_cash) >= ML_MIN_EDGE_MARGIN` (`0.15`).
4. **Bar Cooldown**: Prevents churn via `ML_COOLDOWN_BARS = 3` using `metrics["bar_index"]`.
5. **Dual-Track Bear Shield**: `SHORT` predictions execute **only** on broad market indices (`QQQ`, `SPY`, `SMH`, `^NDX`, `^GSPC`, `^STOXX50E`, `3USL`, `QQQ3`); single-stock bearish predictions return `NEUTRAL` (Cash Defense).
6. **Setup Quality**: `LONG` / `SHORT` conviction `>= 0.70` tags `"exceptional"`, otherwise `"favorable"`.

### 2.3 Training & Parity Export (`scripts/train_ml_alpha.py`)

* **Model Artifact (`origin/main`)**: `models/ml_alpha_v1.onnx` (`2,195` synthetic training samples across `QQQ, SPY, SMH, NVDA, AAPL`, 5 purged walk-forward folds, CV mean accuracy `64.75%`, macro F1 `0.635`).
* **Retraining CLI**:
  ```bash
  ./venv/bin/pip install -r requirements-ml.txt
  ./venv/bin/python3 scripts/train_ml_alpha.py --synthetic --output models/ml_alpha_v1.onnx
  ```
* Export checks `LightGBM` vs `ONNX Runtime` numerical parity within `< 1e-5` across up to 200 validation rows before writing `.onnx` and `.meta.json`.

---

## 3. Alternative Strategy: `vwap` (`trading_system/strategies/vwap.py`)

`VWAPStrategy` provides an interpretable intraday trend-following rule set selectable via `--strategy vwap`, workflow input `strategy: vwap`, or `ACTIVE_STRATEGY=vwap` on `ConfigBus` (requires restart):

* **Earnings & Trend Strength Gates**: Requires `earnings_in_days > ENTRY_EARNINGS_BLACKOUT_DAYS` (`2.0`) and `ADX >= MIN_ADX_TREND` (`18.0`).
* **Long Breakout**: `close > vwap` and `vwap_dist_pct` inside `[0.1%, 3.5%]` (`MIN_VWAP_DIST_PCT` .. `MAX_VWAP_DIST_PCT`), plus daily trend / counter-trend filter (`sma200`, `ema20 > ema50`, `close > ema20`). Base conviction `0.70`, boosted `+0.05` each for `+DI > -DI`, `ADX >= 25`, and ideal VWAP band (`0.5%–2.0%`), capped at `0.95`.
* **Short Breakdown (Broad Indices Only)**: `close < vwap` and `vwap_dist_pct <= -0.1%` on `DEFAULT_BROAD_INDICES`; single equities route to Cash Defense (`SINGLE_EQUITY_CASH_DEFENSE`).

---

## 4. Comparing Strategies & Auditing Friction (`diagnose_strategy.py`)

```bash
# Side-by-side backtest comparison (ml_alpha vs vwap)
./venv/bin/python3 -m trading_system.orchestrator --backtest --backtest-strategy both --backtest-symbol QQQ --backtest-period 1y

# Run Strategy Diagnostics CLI (backtest mode or live trades.jsonl mode)
./venv/bin/python3 scripts/diagnose_strategy.py --backtest-symbol QQQ --backtest-period 1y --strategy-filter ml_alpha --cost-bps 45.0
./venv/bin/python3 scripts/diagnose_strategy.py --trades trades.jsonl --cost-bps 45.0
```
