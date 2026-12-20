# TEST_INFRA.md — Test Architecture & Verification Infrastructure

## 1. Test Philosophy & Tiers

Verification across the Trading 212 Leveraged Quantitative Engine spans two complementary layers:

1. **Unit & Integration Test Suite (`tests/test_*.py`)**:
   - **46 test modules** (`614` tests) validating every strategy (`pullback`, `ml_alpha`, `vwap`, `directional_trend`), `5m` candle caching & delta SQLite persistence, `MultiProviderRouter` sliding-window rate limits, `RiskManager` safety gates, `ConfigBus` epochs & schema rules, `PositionMonitor` Pure TSL & session decay, `Europe/London` DST session splitting, Cloudflare Tunnel workflow wiring, `scripts/diagnose_strategy.py`, dashboard bearer/Host auth, and the **Node.js functional DOM harness** (`tests/test_workbench_assets.py`).
2. **Opaque-Box E2E Test Suite (`tests/e2e/`)**:
   - **Hermetic & Offline Safe**: Zero live broker calls or external API dependencies; deterministic synthetic & mock contracts validate end-to-end financial invariants (`GBX / 100 -> EUR`, 20% position cap, Pure TSL ratchets, multi-regime backtesting).
   - **Tiered Structure (201 E2E Tests)**:
     - **Tier 1 (`test_tier1_feature_coverage.py`)**: 90 happy-path tests across core F01–F18 contracts.
     - **Tier 2 (`test_tier2_boundary_corner.py`)**: 90 boundary & corner tests (zero prices, extreme ATR spikes, pence boundaries, cap limits).
     - **Tier 3 (`test_tier3_cross_feature.py`)**: 15 cross-feature & subsystem interaction tests.
     - **Tier 4 (`test_tier4_real_world_scenarios.py`)**: 6 full-workflow trading scenarios on curated leveraged ETPs.

---

## 2. Test Directory Layout

```
tests/
├── test_*.py                          # 46 unit & integration suites (strategy, ML, TSL, CI, Tunnel, Auth, Node DOM)
└── e2e/
    ├── __init__.py
    ├── runner.py                      # Opaque-box 4-tier E2E runner
    ├── test_tier1_feature_coverage.py # 90 happy-path tests
    ├── test_tier2_boundary_corner.py  # 90 boundary tests
    ├── test_tier3_cross_feature.py    # 15 cross-feature tests
    └── test_tier4_real_world_scenarios.py # 6 end-to-end scenarios
run_e2e_tests.sh                       # Project-root E2E execution wrapper
```

---

## 3. Execution Commands

```bash
# Run complete unit & integration suite
./venv/bin/python3 -m unittest discover -s tests -p "test_*.py" -b

# Run opaque-box E2E suite (201 tests via shell wrapper or Python runner)
./run_e2e_tests.sh
./venv/bin/python3 tests/e2e/runner.py --verbose

# Run selective E2E tiers
./venv/bin/python3 tests/e2e/runner.py --tier 1
./venv/bin/python3 tests/e2e/runner.py --tier 2
./venv/bin/python3 tests/e2e/runner.py --tier 3
./venv/bin/python3 tests/e2e/runner.py --tier 4

# Run targeted post-M4 feature & CI verification suites
./venv/bin/python3 -m unittest tests/test_ml_alpha.py tests/test_5m_strategy_pipeline.py
./venv/bin/python3 -m unittest tests/test_default_strategy_and_runner_workflow.py tests/test_workbench_assets.py
./venv/bin/python3 -m unittest tests/test_diagnose_strategy.py tests/test_config_bus.py tests/test_dashboard_auth.py
```

---

## 4. Major Unit & Integration Test Suites (`tests/test_*.py`)

| Area | Representative Test Modules | Verified Coverage |
|---|---|---|
| **Strategies & 5m ML Pipeline** | `test_ml_alpha.py`, `test_5m_strategy_pipeline.py`, `test_vwap_strategy.py`, `test_directional_trend_strategy.py`, `test_strategy_registry.py`, `test_strategies_base.py` | 14 features, ONNX inference/hash checks, triple-barrier labeling, `5m` DB fast-path, Dual-Track Bear Shield, `vwap` gates |
| **Data & Universe** | `test_5x_leveraged_universe.py`, `test_worldwide_thematic_expansion.py`, `test_multi_provider.py`, `test_candle_db.py`, `test_currency_penny_display.py`, `test_trading212_telemetry.py` | 22 active `CORE_1X_UNIVERSE` (36 `CORE_1X_EXECUTION_MAP`), 125 `CURATED_3X_PAIRS` (6 `Currency`, 9 optional 5x pairs), GBX/100 normalization, `MultiProviderRouter` cooldowns, SQLite WAL delta cache, `Europe/London` / `EURONEXT` / `XETRA` / `BORSA_ITALIANA` sessions |
| **Risk, Execution & TSL** | `test_live_execution_safeguards.py`, `test_pure_tsl_monitor.py`, `test_milestone_tsl_hysteresis.py`, `test_session_decay_tsl.py`, `test_asymmetric_session.py`, `test_overnight_loss_prevention.py`, `test_order_reconciliation.py`, `test_spread_and_churn_safeguards.py` | Circuit breaker, 15m open buffer, spread/drift gates, native broker GTC stops, BE/Cushion/Decay/Zero-Alpha evacuation, stale order cancel |
| **Control Plane & Auth** | `test_config_bus.py`, `test_control_gateway_api.py`, `test_dashboard_auth.py`, `test_dashboard_sse.py`, `test_embedded_dashboard.py`, `test_workbench_assets.py`, `test_orchestrator_control_plane.py` | Schema keys, CAS epochs, bearer auth, CSP headers, `*.trycloudflare.com` Host validation, SSE streams, Node.js workbench DOM |
| **CI Workflows & Diagnostics** | `test_default_strategy_and_runner_workflow.py`, `test_diagnose_strategy.py`, `test_backtest_engine.py`, `test_strategy_improvement_agent.py`, `test_pullback_system.py` | `pullback` default, `Europe/London` DST split duration math, Cloudflare Cron Worker DST check, Cloudflare Tunnel workflow wiring, 45 bps friction audits |

*(Note: Running `test_get_5m_candles_caches_and_preserves_dates` in `test_5m_strategy_pipeline.py` uses real wall-clock timestamps rounded down to 5-minute intervals against a `< 4 minute` DB fast-path threshold, which can hit the boundary if invoked during minute `:04` / `:09` / `:14` etc. of an hour.)*
