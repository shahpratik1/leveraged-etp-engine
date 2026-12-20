"""Focused test suite for the 1x daily Uptrend Pullback system."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from trading_system.agents.risk_manager import DecisionCard, RiskManager
from trading_system.backtest.engine import BacktestEngine
from trading_system.config import settings
from trading_system.config_bus import ConfigBus, ConfigSnapshot
from trading_system.data.leveraged_universe import (
    CORE_1X_EXECUTION_MAP,
    CORE_1X_UNIVERSE,
    resolve_1x_execution_ticker,
    resolve_1x_underlying,
)
from trading_system.data.trading212_client import (
    AccountCash,
    MarketDataProvider,
    Position,
    Trading212Client,
)
from trading_system.execution.position_monitor import PositionMonitor, TrackedPosition
from trading_system.notifications.notifier import Notifier
from trading_system.orchestrator import Orchestrator
from trading_system.screener.laya_screener import (
    LayaScreener,
    TechnicalFallbackScreener,
    simulate_screener_gate_impact,
)
from trading_system.strategies.pullback import PullbackStrategy
from trading_system.strategies.registry import StrategyRegistry


def _make_pullback_candles(count: int = 210) -> list[dict]:
    """Generate deterministic uptrend candles with sharp 2-day pullback dips and rebounds."""
    candles = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    price = 100.0
    for i in range(count):
        dt = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        if i in (165, 166, 190, 191):
            delta = -2.2
        elif i in (167, 168, 192, 193):
            delta = 2.6
        else:
            delta = 0.28
        o = round(price, 2)
        c = round(max(10.0, price + delta), 2)
        h = round(max(o, c) + 0.5, 2)
        l = round(min(o, c) - 0.5, 2)
        candles.append(
            {
                "date": dt,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 2_000_000.0,
            }
        )
        price = c
    return candles


class TestPullbackSystem(unittest.TestCase):
    """End-to-end verification of 1x daily Uptrend Pullback strategy & execution safeguards."""

    def test_pullback_strategy_entry_gates_and_long_only(self) -> None:
        strat = StrategyRegistry.get("pullback")
        self.assertIsInstance(strat, PullbackStrategy)
        snap = ConfigSnapshot()

        sig_exc = strat.evaluate_candidate(
            "VUSA.AS",
            {"close": 100.0, "sma150": 90.0, "rsi2": 4.2, "atr": 1.8},
            config_snapshot=snap,
        )
        self.assertTrue(sig_exc.is_actionable)
        self.assertEqual(sig_exc.direction, "LONG")
        self.assertEqual(sig_exc.setup_quality, "exceptional")
        self.assertEqual(sig_exc.strategy_name, "pullback")

        sig_fav = strat.evaluate_candidate(
            "AAPL",
            {"close": 230.0, "sma150": 210.0, "rsi2": 12.0, "atr": 3.5},
            config_snapshot=snap,
        )
        self.assertTrue(sig_fav.is_actionable)
        self.assertEqual(sig_fav.direction, "LONG")
        self.assertEqual(sig_fav.setup_quality, "favorable")

        sig_downtrend = strat.evaluate_candidate(
            "AAPL",
            {"close": 180.0, "sma150": 210.0, "rsi2": 5.0, "atr": 3.5},
            config_snapshot=snap,
        )
        self.assertFalse(sig_downtrend.is_actionable)
        self.assertEqual(sig_downtrend.direction, "NEUTRAL")
        self.assertTrue(
            any("PULLBACK_TREND_SMA" in r.get("param_keys", []) for r in (sig_downtrend.gate_rejections or []))
        )

        sig_not_oversold = strat.evaluate_candidate(
            "AAPL",
            {"close": 230.0, "sma150": 210.0, "rsi2": 45.0, "atr": 3.5},
            config_snapshot=snap,
        )
        self.assertFalse(sig_not_oversold.is_actionable)
        self.assertEqual(sig_not_oversold.direction, "NEUTRAL")

        sig_synth = strat.evaluate_candidate(
            "AAPL",
            {"close": 230.0, "sma150": 210.0, "rsi2": 4.0, "is_synthetic": True},
            config_snapshot=snap,
        )
        self.assertFalse(sig_synth.is_actionable)

        sig_earnings = strat.evaluate_candidate(
            "AAPL",
            {"close": 230.0, "sma150": 210.0, "rsi2": 4.0, "earnings_in_days": 1.0},
            config_snapshot=snap,
        )
        self.assertFalse(sig_earnings.is_actionable)

    def test_core_1x_universe_and_market_hours(self) -> None:
        self.assertEqual(len(CORE_1X_UNIVERSE), 22)
        self.assertEqual(resolve_1x_execution_ticker("META"), "FB_US_EQ")
        self.assertEqual(resolve_1x_execution_ticker("EURUSD=X"), "XBJQd_EQ")
        self.assertEqual(resolve_1x_execution_ticker("USDEUR=X"), "EUUSm_EQ")
        self.assertEqual(resolve_1x_execution_ticker("EURGBP=X"), "GBEUm_EQ")
        self.assertEqual(resolve_1x_execution_ticker("GBPEUR=X"), "EUGBm_EQ")
        self.assertEqual(resolve_1x_execution_ticker("EURJPY=X"), "JPEUm_EQ")
        self.assertEqual(resolve_1x_execution_ticker("EURCHF=X"), "CHEUm_EQ")
        self.assertEqual(resolve_1x_execution_ticker("USDJPY=X"), "SJPYl_EQ")
        self.assertEqual(resolve_1x_execution_ticker("GBPUSD=X"), "LGBPl_EQ")
        self.assertEqual(resolve_1x_underlying("XBJQd_EQ"), "EURUSD=X")
        self.assertEqual(resolve_1x_underlying("EUUSm_EQ"), "USDEUR=X")
        self.assertEqual(resolve_1x_execution_ticker("SPY"), "VUSAa_EQ")
        self.assertEqual(resolve_1x_execution_ticker("QQQ"), "SXRVd_EQ")
        self.assertEqual(resolve_1x_execution_ticker("VUSA.AS"), "VUSAa_EQ")
        self.assertEqual(resolve_1x_execution_ticker("4GLD.DE"), "4GLDd_EQ")
        self.assertEqual(resolve_1x_underlying("FB_US_EQ"), "META")
        self.assertEqual(resolve_1x_underlying("VUSAa_EQ"), "VUSA.AS")
        self.assertIn("VUSA.AS", CORE_1X_EXECUTION_MAP)

        self.assertEqual(
            Trading212Client.get_market_session_info("VUSAa_EQ")["exchange"],
            "EURONEXT",
        )
        self.assertEqual(
            Trading212Client.get_market_session_info("ASML.AS")["exchange"],
            "EURONEXT",
        )
        self.assertEqual(
            Trading212Client.get_market_session_info("SXRVd_EQ")["exchange"],
            "XETRA",
        )
        self.assertEqual(
            Trading212Client.get_market_session_info("SAP.DE")["exchange"],
            "XETRA",
        )
        self.assertEqual(
            Trading212Client.get_market_session_info("EUUSm_EQ")["exchange"],
            "BORSA_ITALIANA",
        )
        for etf in ("VUSA.AS", "SXRV.DE", "EUNL.DE", "4GLD.DE", "EURUSD=X", "USDEUR=X", "EURGBP=X", "EURJPY=X", "EURCHF=X"):
            self.assertIn(etf, MarketDataProvider._NON_EQUITY_SYMBOLS)
        rm = RiskManager()
        self.assertFalse(rm._is_leveraged_etp_ticker("XBJQd_EQ"))
        self.assertFalse(rm._is_leveraged_etp_ticker("EUUSm_EQ"))
        self.assertTrue(rm._is_leveraged_etp_ticker("USE3m_EQ"))
        self.assertTrue(rm._is_leveraged_etp_ticker("5CH6d_EQ"))
        from trading_system.data.leveraged_universe import USD_TICKERS
        for usd_fx in ("LGBPl_EQ", "SGBPl_EQ", "LJPYl_EQ", "SJPYl_EQ", "LJP3l_EQ", "SJP3l_EQ"):
            self.assertIn(usd_fx, USD_TICKERS)

    def test_compute_indicators_populates_sma150_and_wilder_rsi2(self) -> None:
        candles = _make_pullback_candles(169)  # Ends right after a 2-day sharp pullback (indices 165, 166)
        df = pd.DataFrame(candles[:167])
        metrics = MarketDataProvider.compute_indicators(df, symbol="VUSA.AS")
        self.assertIsNotNone(metrics)
        self.assertIn("sma150", metrics)
        self.assertIn("rsi2", metrics)
        expected_sma150 = round(sum(c["close"] for c in candles[17:167]) / 150.0, 2)
        self.assertAlmostEqual(metrics["sma150"], expected_sma150, places=2)
        self.assertLess(metrics["rsi2"], 15.0)
        self.assertGreater(metrics["close"], metrics["sma150"])

    def test_screener_passes_low_adx_high_vol_pullback_dip(self) -> None:
        snap = ConfigSnapshot()
        metrics = {
            "close": 105.0,
            "sma150": 95.0,
            "sma5": 108.0,
            "rsi2": 8.0,
            "adx": 11.0,
            "realized_vol": 0.78,
            "atr_spike_ratio": 1.65,
            "atr": 2.1,
            "earnings_in_days": None,
        }
        screener = LayaScreener(strategy_name="pullback")
        res = screener.scan_universe({"VUSA.AS": metrics}, config_snapshot=snap)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].strategy_type, "pullback")

        fb = TechnicalFallbackScreener(strategy=PullbackStrategy())
        fb_res = fb.scan_universe({"VUSA.AS": metrics}, config_snapshot=snap)
        self.assertEqual(len(fb_res), 1)

        sim = simulate_screener_gate_impact({"VUSA.AS": metrics}, snap)
        self.assertEqual(sim["passed_count"], 1)

    def test_risk_manager_pullback_stops_spread_notional_and_live_synthetic_veto(self) -> None:
        rm = RiskManager()
        snap = ConfigSnapshot()
        debate = MagicMock(
            consensus_decision="BUY_ENTRY",
            conviction_score=0.88,
            synthesis="Pullback dip verified",
            winning_side="bull",
        )

        # Wide catastrophe stop for pullback (~7%-9%), never 3% spot stop
        sl_wide = rm.calculate_stop_loss(
            entry_price=100.0, atr=3.5, direction="LONG", ticker="VUSAa_EQ",
            config_snapshot=snap, leverage=1, strategy_type="pullback",
        )
        self.assertAlmostEqual(sl_wide, 91.0, places=2)

        with patch(
            "trading_system.data.trading212_client.MarketDataProvider.get_quote",
            return_value={"price": 100.0, "currency": "EUR", "is_synthetic": False},
        ), patch(
            "trading_system.data.trading212_client.MarketDataProvider.is_ticker_synthetic",
            return_value=False,
        ):
            card = rm.generate_decision_card(
                ticker="VUSA.AS",
                trading212_ticker="VUSAa_EQ",
                direction="LONG",
                metrics={"close": 100.0, "atr": 3.5, "realized_vol": 0.16},
                debate_outcome=debate,
                account_equity=5000.0,
                strategy_type="pullback",
                config_snapshot=snap,
            )

        self.assertEqual(card.decision, "BUY_ENTRY")
        self.assertEqual(card.leverage, 1)
        self.assertAlmostEqual(card.stop_distance_pct, 0.09, places=3)

        # Rejects > 0.6% spread for pullback while allowing 0.4%
        ok_wide, msg_wide = rm.validate_trade(
            card, account_cash=5000.0, existing_positions=[], spread_pct=0.008,
            account_equity=5000.0, config_snapshot=snap,
        )
        self.assertFalse(ok_wide)
        self.assertIn("spread", msg_wide.lower())

        ok_tight, _ = rm.validate_trade(
            card, account_cash=5000.0, existing_positions=[], spread_pct=0.004,
            account_equity=5000.0, config_snapshot=snap,
        )
        self.assertTrue(ok_tight)

        # MAX_OPEN_POSITIONS = 4 rejects a 5th concurrent position
        four_pos = [
            Position(ticker=f"P{i}_EQ", quantity=1.0, average_price=100.0, current_price=100.0, ppl=0.0, max_buy=10.0, max_sell=1.0)
            for i in range(4)
        ]
        ok_max, msg_max = rm.validate_trade(
            card, account_cash=5000.0, existing_positions=four_pos, spread_pct=0.002,
            account_equity=5000.0, config_snapshot=snap,
        )
        self.assertFalse(ok_max)
        self.assertIn("Max concurrent open positions", msg_max)

        # MIN_ORDER_NOTIONAL = 100.0 blocks small dust order
        small_card = DecisionCard(**{**card.__dict__, "position_notional": 55.0})
        ok_min, msg_min = rm.validate_trade(
            small_card, account_cash=5000.0, existing_positions=[], spread_pct=0.002,
            account_equity=5000.0, config_snapshot=snap,
        )
        self.assertFalse(ok_min)
        self.assertIn("minimum", msg_min.lower())

        # USE_LIVE=True vetoes synthetic quotes
        with patch.object(settings, "USE_LIVE", True), patch(
            "trading_system.data.trading212_client.MarketDataProvider.get_quote",
            return_value={"price": 100.0, "currency": "EUR", "is_synthetic": True},
        ):
            synth_card = rm.generate_decision_card(
                ticker="VUSA.AS",
                trading212_ticker="VUSAa_EQ",
                direction="LONG",
                metrics={"close": 100.0, "atr": 3.5},
                debate_outcome=debate,
                account_equity=5000.0,
                strategy_type="pullback",
                config_snapshot=snap,
            )
            self.assertEqual(synth_card.decision, "DO_NOT_TRADE")
            self.assertTrue(synth_card.is_synthetic)

    def test_position_monitor_simple_swing_skips_1620_ratchets_and_exits_sma5(self) -> None:
        mock_t212 = MagicMock(spec=Trading212Client)
        mock_t212.place_market_order.return_value = {"id": "sell-1"}
        mock_t212.get_orders.return_value = []
        mock_t212.rate_limit_delay = 0.0
        notifier = Notifier(enable_desktop=False)
        rm = RiskManager()

        with tempfile.TemporaryDirectory() as tmpdir:
            bus = ConfigBus(data_dir=tmpdir, ignore_process_env=True)
            mon = PositionMonitor(
                t212_client=mock_t212,
                notifier=notifier,
                risk_manager=rm,
                state_file=str(Path(tmpdir) / "active_trades.json"),
                dry_run=True,
                config_bus=bus,
            )
            today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            card = DecisionCard(
                ticker="SPY",
                trading212_ticker="VUSAa_EQ",
                direction="LONG",
                decision="BUY_ENTRY",
                entry_price=100.0,
                stop_loss=91.0,
                trailing_stop_loss=91.0,
                stop_distance_pct=0.09,
                take_profit_1=110.0,
                take_profit_2=120.0,
                take_profit_3=130.0,
                position_size_shares=10.0,
                position_notional=1000.0,
                risk_amount=90.0,
                risk_pct_of_equity=0.018,
                conviction_score=0.88,
                rationale="Pullback test",
                strategy_type="pullback",
                leverage=1,
            )
            pos = mon.register_new_trade(card, atr=2.0, fill_price=100.0, config_snapshot=bus.active_snapshot())
            self.assertEqual(pos.strategy_type, "pullback")

            # 1. Monitor tick must NOT micro-ratchet stop even at +4% favorable move
            tick_evs = mon.monitor_tick({"VUSAa_EQ": 104.0})
            self.assertEqual(tick_evs, [])
            self.assertEqual(mon.positions["VUSAa_EQ"].trailing_stop_loss, 91.0)
            self.assertEqual(mon.positions["VUSAa_EQ"].stop_loss, 91.0)

            # 2. 16:20 UTC Asymmetric Session check must NOT flatten pullback overnight
            cutoff_time = datetime(2026, 10, 15, 16, 20, 0, tzinfo=timezone.utc)
            close_evs = mon.evaluate_asymmetric_session(current_time=cutoff_time, current_prices={"VUSAa_EQ": 102.0})
            self.assertEqual(close_evs, [])
            self.assertIn("VUSAa_EQ", mon.positions)
            self.assertTrue(mon.positions["VUSAa_EQ"].is_overnight_eligible)

            # 3. Rollover increments session_count without compressing SL to BE even on session 4
            mon.positions["VUSAa_EQ"].session_count = 3
            mon.positions["VUSAa_EQ"].last_session_date = "2020-01-01"
            roll_evs = mon.apply_daily_rollover_stops()
            self.assertEqual(roll_evs, [])
            self.assertEqual(mon.positions["VUSAa_EQ"].trailing_stop_loss, 91.0)

            # 4. Same-day entry must NOT trigger SMA5 exit prematurely
            mon.positions["VUSAa_EQ"].session_count = 1
            mon.positions["VUSAa_EQ"].entry_time = f"{today_str}T09:00:00+00:00"
            same_day = mon.evaluate_active_trade_signals({"SPY": {"close": 602.0, "sma5": 598.0}})
            self.assertEqual(same_day, [])
            self.assertIn("VUSAa_EQ", mon.positions)

            # 5. Next session close > SMA(5) exits 100% cleanly (cross-scale SPY metrics)
            mon.positions["VUSAa_EQ"].session_count = 2
            next_day = mon.evaluate_active_trade_signals({"SPY": {"close": 602.0, "sma5": 598.0}})
            self.assertEqual(len(next_day), 1)
            self.assertEqual(next_day[0]["event"], "SMA5_PULLBACK_EXIT")
            self.assertNotIn("VUSAa_EQ", mon.positions)

    def test_orchestrator_pullback_universe_cb_persistence_and_close_blackout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bus = ConfigBus(data_dir=tmp, ignore_process_env=True)
            fake_t212 = MagicMock(spec=Trading212Client)
            fake_t212.rate_limit_delay = 0.0
            fake_t212.get_account_cash.return_value = AccountCash(
                free=5000.0,
                total=5000.0,
                invested=0.0,
                blocked=0.0,
                result=0.0,
                ppl_result=0.0,
            )
            fake_t212.get_portfolio.return_value = []
            fake_t212.is_market_open.return_value = True
            fake_t212.is_underlying_session_open.return_value = (True, "Open")

            orch = Orchestrator(
                dry_run=False,
                enable_dashboard=False,
                notifier=Notifier(enable_desktop=False),
                t212_client=fake_t212,
                config_bus=bus,
                data_dir=tmp,
            )
            try:
                self.assertEqual(tuple(orch.universe), CORE_1X_UNIVERSE)

                card = DecisionCard(
                    ticker="VUSA.AS",
                    trading212_ticker="VUSAa_EQ",
                    direction="LONG",
                    decision="BUY_ENTRY",
                    entry_price=95.0,
                    stop_loss=86.45,
                    trailing_stop_loss=86.45,
                    stop_distance_pct=0.09,
                    take_profit_1=105.0,
                    take_profit_2=115.0,
                    take_profit_3=125.0,
                    position_size_shares=10.0,
                    position_notional=950.0,
                    risk_amount=85.5,
                    risk_pct_of_equity=0.017,
                    conviction_score=0.90,
                    rationale="Pullback test",
                    strategy_type="pullback",
                    leverage=1,
                )

                # Close blackout: 20 minutes before 16:30 close blocks entry and persists daily_cb_state.json
                fixed_now = datetime(2026, 12, 18, 16, 10, 0, tzinfo=timezone.utc)
                with patch(
                    "trading_system.orchestrator.MarketDataProvider.get_bid_ask_spread",
                    return_value={"spread_pct": 0.002},
                ), patch(
                    "trading_system.orchestrator.MarketDataProvider.is_ticker_synthetic",
                    return_value=False,
                ), patch(
                    "trading_system.orchestrator.Trading212Client.get_market_session_info",
                    return_value={
                        "exchange": "EURONEXT",
                        "open_time_utc": "08:00",
                        "close_time_utc": "16:30",
                        "current_time_utc": "16:10",
                        "is_open": True,
                    },
                ), patch("trading_system.orchestrator.datetime") as mock_dt:
                    mock_dt.now.return_value = fixed_now
                    mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
                    ok = orch.execute_trade(card, config_snapshot=bus.active_snapshot())

                    self.assertFalse(ok)
                    fake_t212.place_market_order.assert_not_called()
                    cb_file = tmp / "daily_cb_state.json"
                    self.assertTrue(cb_file.exists())
                    payload = json.loads(cb_file.read_text(encoding="utf-8"))
                    self.assertEqual(payload["session_start_equity"], 5000.0)

                    # Restarted Orchestrator on the same UTC day restores session_start_equity from disk
                    orch2 = Orchestrator(
                        dry_run=False,
                        enable_dashboard=False,
                        notifier=Notifier(enable_desktop=False),
                        t212_client=fake_t212,
                        config_bus=ConfigBus(data_dir=tmp, ignore_process_env=True),
                        data_dir=tmp,
                    )
                    try:
                        self.assertEqual(orch2.session_start_equity, 5000.0)
                    finally:
                        orch2.shutdown()
            finally:
                orch.shutdown()

    def test_backtest_engine_pullback_mode_runs_at_1x_with_sma5_exit(self) -> None:
        candles = _make_pullback_candles(210)
        snap = ConfigSnapshot()
        engine = BacktestEngine(
            initial_capital=10000.0,
            leverage=3,  # Explicitly verify pullback forces 1x internally
            max_risk_per_trade=0.02,
            max_position_pct=0.25,
            max_hold_days=10,
        )
        res = engine.run("AAPL", candles, strategy_filter="pullback", config_snapshot=snap)
        self.assertEqual(res.total_trades, 2)
        for tr in res.trades:
            self.assertEqual(tr.strategy, "pullback")
            self.assertEqual(tr.direction, "LONG")
            self.assertIn(tr.exit_reason, ("SMA5_EXIT", "CAT_SL", "MAX_HOLD", "END_OF_DATA"))
            self.assertFalse(tr.tp1_hit)
        self.assertGreater(res.total_return_pct, 0.0)

    def test_review_regressions_fixed(self) -> None:
        from trading_system.config_schema import CONFIG_SCHEMA, SCHEMA_BY_KEY
        from trading_system.data.leveraged_universe import LeveragedUniverse

        # 1. No duplicate CONFIG_SCHEMA entries
        self.assertEqual(len(CONFIG_SCHEMA), len(SCHEMA_BY_KEY))

        # 2. 1x US equities & ASMLa_EQ never misclassified as leveraged ETPs
        rm = RiskManager()
        self.assertFalse(rm._is_leveraged_etp_ticker("IBM_US_EQ"))
        self.assertFalse(rm._is_leveraged_etp_ticker("WDC_US_EQ"))
        self.assertFalse(rm._is_leveraged_etp_ticker("ASMLa_EQ"))
        self.assertTrue(rm._is_leveraged_etp_ticker("NVD3l_EQ"))

        # 3. Fractional 1x EUR/USD high-priced stock does not clamp up to 1.0 share over cap
        shares, notional, _ = rm.calculate_position_size(
            account_equity=2000.0,
            entry_price=700.0,
            stop_loss=637.0,
            ticker="ASMLa_EQ",
            currency="EUR",
            leverage=1,
            config_snapshot=ConfigSnapshot(),
        )
        self.assertLess(shares, 1.0)
        self.assertGreater(shares, 0.0)
        self.assertLessEqual(notional, 2000.0 * 0.20 + 0.01)

        # 4. Category parity & underlying consistency + JPM US session
        univ = LeveragedUniverse()
        for sym in ("ASML.AS", "NVDA", "AMZN", "META", "AVGO", "TSM", "LLY", "V"):
            t212 = resolve_1x_execution_ticker(sym)
            self.assertIsNotNone(t212)
            self.assertEqual(univ.get_category_for_symbol(sym), univ.get_category_for_symbol(t212))
            self.assertEqual(univ.resolve_underlying(sym), univ.resolve_underlying(t212))
        self.assertEqual(Trading212Client.get_market_session_info("JPM")["exchange"], "US")

        # 5. compute_indicators sets sma150=0.0 when < 150 bars exist
        short_df = pd.DataFrame(_make_pullback_candles(60))
        short_metrics = MarketDataProvider.compute_indicators(short_df, symbol="VUSA.AS")
        self.assertEqual(short_metrics["sma150"], 0.0)

        # 6. Rollover session_count change persists to active_trades.json for pullback
        mock_t212 = MagicMock(spec=Trading212Client)
        mock_t212.rate_limit_delay = 0.0
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = str(Path(tmpdir) / "active_trades.json")
            bus = ConfigBus(data_dir=tmpdir, ignore_process_env=True)
            mon = PositionMonitor(
                t212_client=mock_t212,
                notifier=Notifier(enable_desktop=False),
                risk_manager=rm,
                state_file=state_path,
                dry_run=True,
                config_bus=bus,
            )
            card = DecisionCard(
                ticker="SPY", trading212_ticker="VUSAa_EQ", direction="LONG", decision="BUY_ENTRY",
                entry_price=100.0, stop_loss=91.0, trailing_stop_loss=91.0, stop_distance_pct=0.09,
                take_profit_1=110.0, take_profit_2=120.0, take_profit_3=130.0,
                position_size_shares=10.0, position_notional=1000.0, risk_amount=90.0,
                risk_pct_of_equity=0.018, conviction_score=0.9, rationale="Rollover persist",
                strategy_type="pullback", leverage=1,
            )
            pos = mon.register_new_trade(card, fill_price=100.0, config_snapshot=bus.active_snapshot())
            pos.last_session_date = "2020-01-01"

            class _FixedWednesday(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime(2026, 10, 14, 10, 0, tzinfo=tz or timezone.utc)

            with patch("trading_system.execution.position_monitor.datetime", _FixedWednesday):
                mon.apply_daily_rollover_stops()
            reloaded = PositionMonitor(
                t212_client=mock_t212,
                notifier=Notifier(enable_desktop=False),
                risk_manager=rm,
                state_file=state_path,
                dry_run=True,
                config_bus=bus,
            )
            self.assertEqual(reloaded.positions["VUSAa_EQ"].session_count, 2)

        # 7. CLI --strategy override reaches Orchestrator ConfigBus (--strategy vwap & --strategy=vwap)
        import sys
        from trading_system import orchestrator as orch_mod

        fake_orch = MagicMock()
        with patch.object(settings, "ACTIVE_STRATEGY", settings.ACTIVE_STRATEGY):
            for cli_argv in (
                ["orchestrator", "--once", "--dry-run", "--no-dashboard", "--strategy", "vwap"],
                ["orchestrator", "--once", "--dry-run", "--no-dashboard", "--strategy=vwap"],
            ):
                with tempfile.TemporaryDirectory() as tmpdir, patch.object(
                    sys, "argv", cli_argv
                ), patch.object(
                    orch_mod, "ConfigBus", return_value=ConfigBus(data_dir=tmpdir, ignore_process_env=True)
                ):
                    with patch.object(orch_mod, "Orchestrator", return_value=fake_orch) as mock_orch_cls:
                        orch_mod.main()
                        passed_bus = mock_orch_cls.call_args.kwargs.get("config_bus")
                        self.assertIsNotNone(passed_bus)
                        self.assertEqual(passed_bus.active_snapshot().ACTIVE_STRATEGY, "vwap")

        # 8. Production-mode ConfigBus(data_dir=Path("data")) keeps root state/log paths
        with tempfile.TemporaryDirectory() as tmpdir:
            root_tmp = Path(tmpdir)
            (root_tmp / "data").mkdir(parents=True, exist_ok=True)
            prev_cwd = os.getcwd()
            os.chdir(root_tmp)
            try:
                prod_bus = ConfigBus(data_dir=Path("data"), ignore_process_env=True)
                expected_active = str((root_tmp / "active_trades.json").resolve())
                expected_trades = (root_tmp / "trades.jsonl").resolve()
                expected_notifs = str((root_tmp / "notifications.jsonl").resolve())
                with patch.object(orch_mod, "_is_unittest_process", return_value=False), patch.object(
                    settings, "TRADING212_API_KEY", ""
                ), patch.object(
                    settings, "ACTIVE_TRADES_PATH", expected_active
                ), patch.object(
                    settings, "TRADES_LOG_PATH", str(expected_trades)
                ), patch.object(
                    settings, "NOTIFICATIONS_LOG_PATH", expected_notifs
                ):
                    prod_orch = Orchestrator(
                        dry_run=True,
                        enable_dashboard=False,
                        t212_client=mock_t212,
                        config_bus=prod_bus,
                    )
                    try:
                        self.assertEqual(
                            Path(prod_orch.position_monitor.state_file).resolve(),
                            Path(expected_active).resolve(),
                        )
                        self.assertEqual(Path(prod_orch.trades_log).resolve(), expected_trades)
                        self.assertEqual(
                            Path(prod_orch.notifier.log_file).resolve(),
                            Path(expected_notifs).resolve(),
                        )
                    finally:
                        prod_orch._scan_executor.shutdown(wait=False)
            finally:
                os.chdir(prev_cwd)

            # Custom bus dir (data_dir=None arg) isolates; MagicMock/non-path bus falls back safely to temp dir
            custom_bus = ConfigBus(data_dir=root_tmp / "custom_bus", ignore_process_env=True)
            custom_orch = Orchestrator(
                dry_run=True,
                enable_dashboard=False,
                t212_client=mock_t212,
                config_bus=custom_bus,
            )
            try:
                self.assertEqual(
                    Path(custom_orch.position_monitor.state_file).resolve(),
                    (root_tmp / "custom_bus" / "active_trades.json").resolve(),
                )
            finally:
                custom_orch._scan_executor.shutdown(wait=False)

            mock_bus = MagicMock()
            mock_bus.active_snapshot.return_value = ConfigSnapshot()
            mock_bus.get_quarantine_warnings.return_value = []
            os.chdir(root_tmp)
            try:
                mock_orch = Orchestrator(
                    dry_run=True,
                    enable_dashboard=False,
                    t212_client=mock_t212,
                    config_bus=mock_bus,
                )
                try:
                    self.assertTrue(mock_orch._owns_temp_data_dir)
                    self.assertFalse((root_tmp / "MagicMock").exists())
                finally:
                    mock_orch._scan_executor.shutdown(wait=False)
                    if mock_orch._owns_temp_data_dir and mock_orch.data_dir.exists():
                        import shutil
                        shutil.rmtree(mock_orch.data_dir, ignore_errors=True)
            finally:
                os.chdir(prev_cwd)

        # 9. Offline synthetic flag propagation across get_daily_candles -> get_quote, proxy spread, and live risk veto
        saved_cache = dict(MarketDataProvider._CANDLE_CACHE)
        saved_synth = set(MarketDataProvider.SYNTHETIC_TICKERS)
        saved_last_synth = MarketDataProvider.LAST_FETCH_WAS_SYNTHETIC
        try:
            MarketDataProvider._CANDLE_CACHE.clear()
            MarketDataProvider.SYNTHETIC_TICKERS.clear()
            MarketDataProvider.LAST_FETCH_WAS_SYNTHETIC = False

            fake_router = MagicMock()
            fake_router.get_daily_candles_cascade.return_value = None
            fake_router.get_quote_cascade.return_value = None
            fake_cdb = MagicMock()
            fake_cdb.get_candle_count.return_value = 0
            fake_cdb.get_latest_date.return_value = None
            fake_cdb.get_candles.return_value = []

            with patch(
                "trading_system.data.multi_provider.MultiProviderRouter.get_instance",
                return_value=fake_router,
            ), patch(
                "trading_system.data.candle_db.CandleDatabase.get_instance",
                return_value=fake_cdb,
            ), patch.object(
                MarketDataProvider, "_fetch_yahoo_chart_data", return_value=None
            ), patch.object(
                MarketDataProvider, "_fetch_stooq_data", return_value=None
            ), patch(
                "trading_system.data.trading212_client.yf", None
            ), patch(
                "urllib.request.urlopen", side_effect=OSError("offline")
            ):
                candles = MarketDataProvider.get_daily_candles("ZZZSYN", period="1y", force_refresh=True)
                self.assertTrue(len(candles) > 0)
                self.assertTrue(MarketDataProvider.is_ticker_synthetic("ZZZSYN"))

                cached_synth_quote = MarketDataProvider.get_quote("ZZZSYN")
                self.assertTrue(cached_synth_quote["is_synthetic"])

                proxy_spread = MarketDataProvider.get_bid_ask_spread("3USLl_EQ")
                self.assertTrue(proxy_spread["is_synthetic"])
                self.assertGreater(proxy_spread["spread_pct"], 0.0025)
                self.assertAlmostEqual(proxy_spread["spread_pct"], round(0.0025 * 1.5, 4), places=4)
                self.assertTrue(MarketDataProvider.get_quote("3USLl_EQ")["is_synthetic"])
                self.assertTrue(MarketDataProvider.get_quote("")["is_synthetic"])

                # CandleDatabase quote hit path propagates SYNTHETIC_TICKERS state
                fake_cdb.get_candles.return_value = [{"close": 212.5}]
                MarketDataProvider.SYNTHETIC_TICKERS.add("ZZZDB")
                db_synth_quote = MarketDataProvider.get_quote("ZZZDB")
                self.assertEqual(db_synth_quote["price"], 212.5)
                self.assertTrue(db_synth_quote["is_synthetic"])
                MarketDataProvider.SYNTHETIC_TICKERS.discard("ZZZDB")
                db_real_quote = MarketDataProvider.get_quote("ZZZDB")
                self.assertEqual(db_real_quote["price"], 212.5)
                self.assertFalse(db_real_quote["is_synthetic"])

            # Verify live risk manager vetoes when underlying ticker is marked synthetic
            MarketDataProvider.SYNTHETIC_TICKERS.add("ZZZLIVE")
            mock_non_synth_quote = {
                "symbol": "VUSAa_EQ",
                "price": 100.0,
                "currency": "EUR",
                "bid": 99.9,
                "ask": 100.1,
                "close": 100.0,
                "is_synthetic": False,
            }
            debate_mock = MagicMock(
                consensus_decision="BUY_ENTRY",
                conviction_score=0.88,
                synthesis="Synthetic ticker check",
                winning_side="bull",
            )
            with patch.object(settings, "USE_LIVE", True), patch.object(
                MarketDataProvider, "get_quote", return_value=mock_non_synth_quote
            ), patch.object(
                MarketDataProvider,
                "get_bid_ask_spread",
                return_value={"bid": 99.9, "ask": 100.1, "mid": 100.0, "spread_pct": 0.002, "is_synthetic": False},
            ):
                veto_card = rm.generate_decision_card(
                    ticker="ZZZLIVE",
                    trading212_ticker="VUSAa_EQ",
                    direction="LONG",
                    metrics={"close": 100.0, "atr": 2.0, "realized_vol": 0.16},
                    debate_outcome=debate_mock,
                    account_equity=5000.0,
                    strategy_type="pullback",
                    config_snapshot=ConfigSnapshot(),
                )
                self.assertEqual(veto_card.decision, "DO_NOT_TRADE")
                self.assertTrue(veto_card.is_synthetic)

                # Direct validate_trade also enforces USE_LIVE even when config_snapshot is passed
                synth_entry_card = DecisionCard(
                    ticker="VUSA.AS",
                    trading212_ticker="VUSAa_EQ",
                    direction="LONG",
                    decision="BUY_ENTRY",
                    entry_price=100.0,
                    stop_loss=91.0,
                    trailing_stop_loss=91.0,
                    stop_distance_pct=0.09,
                    take_profit_1=110.0,
                    take_profit_2=120.0,
                    take_profit_3=130.0,
                    position_size_shares=10.0,
                    position_notional=1000.0,
                    risk_amount=90.0,
                    risk_pct_of_equity=0.018,
                    conviction_score=0.9,
                    rationale="Synthetic validate_trade check",
                    strategy_type="pullback",
                    leverage=1,
                    is_synthetic=True,
                )
                ok_val, msg_val = rm.validate_trade(
                    synth_entry_card,
                    account_cash=5000.0,
                    existing_positions=[],
                    spread_pct=0.002,
                    account_equity=5000.0,
                    config_snapshot=ConfigSnapshot(),
                )
                self.assertFalse(ok_val)
                self.assertIn("synthetic", msg_val.lower())
        finally:
            MarketDataProvider._CANDLE_CACHE.clear()
            MarketDataProvider._CANDLE_CACHE.update(saved_cache)
            MarketDataProvider.SYNTHETIC_TICKERS.clear()
            MarketDataProvider.SYNTHETIC_TICKERS.update(saved_synth)
            MarketDataProvider.LAST_FETCH_WAS_SYNTHETIC = saved_last_synth


if __name__ == "__main__":
    unittest.main()
