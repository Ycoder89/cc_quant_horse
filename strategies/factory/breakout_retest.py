"""#16 突破回踩 — 突破关键水平后回踩确认"""
from __future__ import annotations
from core.events import Bar, OrderSide, SignalEvent
from strategies.bases.mechanism_base import MechanismBase
from strategies.bases import indicators
from typing import Optional


class BreakoutRetestStrategy(MechanismBase):
    strategy_id = "breakout_retest"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._lookback = params.get("lookback", 20)
        self._retest_tolerance = params.get("retest_tolerance", 0.003)
        self._breakout_detected: dict[str, Optional[tuple]] = {s: None for s in symbols}
        self._signal_fired: dict[str, bool] = {s: False for s in symbols}

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"breakout_retest_{sym}_5min"

    def on_session_start(self, date):
        super().on_session_start(date)
        for s in self.symbols:
            self._breakout_detected[s] = None
            self._signal_fired[s] = False

    def _generate_signal(self, symbol, bar, bars):
        if self._signal_fired.get(symbol, False):
            return None
        if len(bars) < self._lookback + 5:
            return None

        recent = bars[-(self._lookback + 5):-5]
        resistance = max(b.high for b in recent)
        support = min(b.low for b in recent)

        # 检测是否已有突破
        bd = self._breakout_detected.get(symbol)
        if bd is None:
            # 检测新突破
            if bar.close > resistance:
                self._breakout_detected[symbol] = ("long", resistance)
            elif bar.close < support:
                self._breakout_detected[symbol] = ("short", support)
            return None

        direction, level = bd
        # 等待回踩
        tol = level * self._retest_tolerance
        if direction == "long":
            if abs(bar.low - level) <= tol and bar.close > level:
                self._signal_fired[symbol] = True
                stop = level - indicators.atr(bars, 14)
                tp = self.calc_take_profit(bar.close, stop, OrderSide.BUY)
                return SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    stop_loss=stop, take_profit=tp, timeframe=bar.timeframe,
                )
        else:
            if abs(bar.high - level) <= tol and bar.close < level:
                self._signal_fired[symbol] = True
                stop = level + indicators.atr(bars, 14)
                tp = self.calc_take_profit(bar.close, stop, OrderSide.SELL)
                return SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    stop_loss=stop, take_profit=tp, timeframe=bar.timeframe,
                )
        return None
