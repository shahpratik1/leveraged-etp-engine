"""Simple Daily Uptrend Pullback Strategy (Long-Only, 1x Core).

Buys strong liquid ETFs and leaders during short-term oversold pullbacks inside
an established primary uptrend (Close > SMA150 and 2-period RSI <= 15), and exits
cleanly once price closes back above SMA(5) or hits a wide catastrophe stop.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from trading_system.config import settings
from trading_system.strategies.base import (
    BaseStrategy,
    StrategySignal,
    read_config_value,
    safe_float as _safe_float,
)
from trading_system.strategies.registry import StrategyRegistry

if TYPE_CHECKING:
    from trading_system.config_bus import ConfigSnapshot

logger = logging.getLogger(__name__)


@StrategyRegistry.register("pullback")
class PullbackStrategy(BaseStrategy):
    """Long-only daily uptrend pullback strategy (Connors RSI(2) style)."""

    def __init__(
        self,
        name: str = "pullback",
        max_rsi2: Optional[float] = None,
        trend_sma: Optional[int] = None,
        earnings_blackout_days: Optional[float] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(name=name, **kwargs)
        self._explicit_max_rsi2 = max_rsi2 is not None
        self._explicit_trend_sma = trend_sma is not None
        self._explicit_blackout = earnings_blackout_days is not None

        self.max_rsi2 = (
            float(max_rsi2)
            if max_rsi2 is not None
            else float(getattr(settings, "PULLBACK_MAX_RSI2", 15.0))
        )
        self.trend_sma = (
            int(trend_sma)
            if trend_sma is not None
            else int(getattr(settings, "PULLBACK_TREND_SMA", 150))
        )
        self.earnings_blackout_days = (
            float(earnings_blackout_days)
            if earnings_blackout_days is not None
            else float(getattr(settings, "ENTRY_EARNINGS_BLACKOUT_DAYS", 2.0))
        )

    def _resolve_params(
        self, config_snapshot: Optional[ConfigSnapshot] = None
    ) -> Dict[str, Any]:
        """Resolve thresholds from ConfigSnapshot or settings, respecting constructor overrides."""
        src = config_snapshot if config_snapshot is not None else settings
        epoch_id = (
            read_config_value(config_snapshot, "config_epoch_id", None)
            if config_snapshot is not None
            else None
        )
        max_rsi2 = (
            self.max_rsi2
            if self._explicit_max_rsi2
            else float(read_config_value(src, "PULLBACK_MAX_RSI2", self.max_rsi2))
        )
        trend_sma = (
            self.trend_sma
            if self._explicit_trend_sma
            else int(read_config_value(src, "PULLBACK_TREND_SMA", self.trend_sma))
        )
        blackout = (
            self.earnings_blackout_days
            if self._explicit_blackout
            else float(read_config_value(src, "ENTRY_EARNINGS_BLACKOUT_DAYS", self.earnings_blackout_days))
        )
        base_conv = float(read_config_value(src, "STRATEGY_BASE_CONVICTION", 0.70))
        max_conv = float(read_config_value(src, "DIRECTIONAL_MAX_CONVICTION", 0.95))
        return {
            "config_epoch_id": epoch_id,
            "max_rsi2": max_rsi2,
            "trend_sma": trend_sma,
            "earnings_blackout_days": blackout,
            "base_conviction": base_conv,
            "max_conviction": max(base_conv, max_conv),
        }

    @staticmethod
    def _neutral_signal(
        ticker: str,
        strategy_name: str,
        rationale: str,
        metrics: Dict[str, Any],
        bull_evidence: List[str],
        bear_evidence: List[str],
        catalyst_risk: float,
        gate_rejections: List[Dict[str, Any]],
        epoch_id: Optional[str],
    ) -> StrategySignal:
        return StrategySignal(
            symbol=ticker,
            direction="NEUTRAL",
            conviction=0.0,
            setup_quality="unfavorable",
            strategy_name=strategy_name,
            rationale=rationale,
            metrics=metrics,
            bull_evidence=bull_evidence,
            bear_evidence=bear_evidence,
            catalyst_risk=catalyst_risk,
            timeframe="1d",
            gate_rejections=gate_rejections,
            config_epoch_id=epoch_id,
        )

    def evaluate_candidate(
        self,
        ticker: str,
        metrics: Dict[str, Any],
        config_snapshot: Optional[ConfigSnapshot] = None,
    ) -> StrategySignal:
        """Evaluate daily uptrend + RSI(2) pullback rules for a single asset (Long-Only)."""
        params = self._resolve_params(config_snapshot)
        epoch_id = params["config_epoch_id"]
        res_metrics = dict(metrics) if isinstance(metrics, dict) else {}
        bull_evidence: List[str] = []
        bear_evidence: List[str] = []
        gate_rejections: List[Dict[str, Any]] = []

        close_px = _safe_float(res_metrics.get("close"), None)
        is_synthetic = bool(res_metrics.get("is_synthetic", False))
        earnings_days = _safe_float(res_metrics.get("earnings_in_days"), None)
        catalyst_risk = float(_safe_float(res_metrics.get("catalyst_risk"), 0.0) or 0.0)

        if is_synthetic or close_px is None or close_px <= 0.0:
            reason = "Synthetic data rejected" if is_synthetic else "Missing or invalid close price"
            gate_rejections.append({
                "gate_id": "data_gate",
                "param_keys": [],
                "observed": close_px,
                "threshold": "> 0 (non-synthetic)",
                "label": "Market Data Integrity Gate",
                "reason": reason,
            })
            return self._neutral_signal(
                ticker, self.name, f"Pullback rejected on {ticker}: {reason}.",
                res_metrics, bull_evidence, [reason], catalyst_risk, gate_rejections, epoch_id,
            )

        if earnings_days is not None and 0.0 <= earnings_days <= params["earnings_blackout_days"]:
            reason = f"Upcoming earnings in {earnings_days:.1f}d <= {params['earnings_blackout_days']:.1f}d blackout"
            bear_evidence.append(reason)
            gate_rejections.append({
                "gate_id": "earnings_gate",
                "param_keys": ["ENTRY_EARNINGS_BLACKOUT_DAYS"],
                "observed": earnings_days,
                "threshold": params["earnings_blackout_days"],
                "label": "Earnings Blackout Gate",
                "reason": reason,
            })
            return self._neutral_signal(
                ticker, self.name, f"Pullback skipped on {ticker}: {reason}.",
                res_metrics, bull_evidence, bear_evidence, catalyst_risk, gate_rejections, epoch_id,
            )

        trend_key = f"sma{params['trend_sma']}"
        trend_sma_val = _safe_float(res_metrics.get(trend_key), None)
        if trend_sma_val is None:
            trend_sma_val = _safe_float(res_metrics.get("sma150"), None)
        if trend_sma_val is None:
            trend_sma_val = _safe_float(res_metrics.get("sma200"), None)

        if trend_sma_val is None or trend_sma_val <= 0.0:
            reason = f"Missing {trend_key}/sma150 trend baseline"
            gate_rejections.append({
                "gate_id": "trend_gate",
                "param_keys": ["PULLBACK_TREND_SMA"],
                "observed": trend_sma_val,
                "threshold": "> 0",
                "label": "Primary Uptrend Gate",
                "reason": reason,
            })
            return self._neutral_signal(
                ticker, self.name, f"Pullback rejected on {ticker}: {reason}.",
                res_metrics, bull_evidence, [reason], catalyst_risk, gate_rejections, epoch_id,
            )

        if close_px <= trend_sma_val:
            reason = f"Close {close_px:.2f} <= {trend_key.upper()} {trend_sma_val:.2f} (not in primary uptrend)"
            bear_evidence.append(reason)
            gate_rejections.append({
                "gate_id": "trend_gate",
                "param_keys": ["PULLBACK_TREND_SMA"],
                "observed": close_px,
                "threshold": trend_sma_val,
                "label": "Primary Uptrend Gate",
                "reason": reason,
            })
            return self._neutral_signal(
                ticker, self.name, f"Cash Defense on {ticker}: {reason}.",
                res_metrics, bull_evidence, bear_evidence, catalyst_risk, gate_rejections, epoch_id,
            )

        bull_evidence.append(
            f"Primary uptrend intact: Close {close_px:.2f} > {trend_key.upper()} {trend_sma_val:.2f}."
        )

        rsi2 = _safe_float(res_metrics.get("rsi2"), None)
        if rsi2 is None:
            rsi2 = _safe_float(res_metrics.get("rsi3"), None)

        if rsi2 is None or rsi2 > params["max_rsi2"]:
            reason = (
                f"RSI(2) {rsi2:.1f} > {params['max_rsi2']:.1f} (no oversold pullback)"
                if rsi2 is not None
                else "Missing RSI(2) value"
            )
            bear_evidence.append(reason)
            gate_rejections.append({
                "gate_id": "rsi2_gate",
                "param_keys": ["PULLBACK_MAX_RSI2"],
                "observed": rsi2,
                "threshold": params["max_rsi2"],
                "label": "RSI(2) Oversold Pullback Gate",
                "reason": reason,
            })
            return self._neutral_signal(
                ticker, self.name, f"Waiting for pullback on {ticker}: {reason}.",
                res_metrics, bull_evidence, bear_evidence, catalyst_risk, gate_rejections, epoch_id,
            )

        # Deeper oversold pullback -> higher conviction in [base_conviction, max_conviction]
        max_rsi = max(1.0, params["max_rsi2"])
        depth = max(0.0, min(1.0, (max_rsi - rsi2) / max_rsi))
        base_c = max(0.70, params["base_conviction"])
        max_c = max(base_c, params["max_conviction"])
        conviction = round(base_c + depth * (max_c - base_c), 3)
        setup_quality = "exceptional" if rsi2 <= 8.0 else "favorable"

        bull_evidence.append(
            f"Short-term oversold pullback: RSI(2)={rsi2:.1f} <= {params['max_rsi2']:.1f}."
        )
        res_metrics["pullback_trend_sma"] = trend_sma_val
        res_metrics["pullback_rsi2"] = rsi2
        res_metrics["timeframe"] = "1d"

        return StrategySignal(
            symbol=ticker,
            direction="LONG",
            conviction=conviction,
            setup_quality=setup_quality,
            strategy_name=self.name,
            rationale=(
                f"Daily Uptrend Pullback LONG on {ticker}: Close {close_px:.2f} > "
                f"{trend_key.upper()} {trend_sma_val:.2f} with RSI(2)={rsi2:.1f}."
            ),
            metrics=res_metrics,
            bull_evidence=bull_evidence,
            bear_evidence=bear_evidence,
            catalyst_risk=catalyst_risk,
            timeframe="1d",
            gate_rejections=gate_rejections,
            config_epoch_id=epoch_id,
        )

    def filter_universe(
        self,
        universe_metrics: Dict[str, Dict[str, Any]],
        top_n: int = 5,
        config_snapshot: Optional[ConfigSnapshot] = None,
    ) -> List[StrategySignal]:
        """Evaluate universe and return top LONG pullback candidates ranked by conviction and lowest RSI(2)."""
        actionable: List[StrategySignal] = []
        for ticker, metrics in universe_metrics.items():
            sig = self.evaluate_candidate(ticker, metrics, config_snapshot=config_snapshot)
            if sig.is_actionable and sig.direction == "LONG":
                actionable.append(sig)

        actionable.sort(
            key=lambda s: (
                s.conviction,
                -(float(_safe_float(s.metrics.get("pullback_rsi2"), 99.0) or 99.0)),
            ),
            reverse=True,
        )
        return actionable[: max(1, int(top_n))]
