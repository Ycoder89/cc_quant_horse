"""
strategies/bases/liquidity_base.py — 流动性猎杀机制基类

子类只需实现：
- detect_liquidity_level(symbol, bars) -> list[float]
- detect_sweep(bar, level, direction) -> bool
"""
from __future__ import annotations

import logging
from typing import Optional

from core.events import Bar, OrderSide, SignalEvent
from strategies.bases.mechanism_base import MechanismBase

logger = logging.getLogger(__name__)


class LiquidityBase(MechanismBase):
    """流动性猎杀类策略基类"""

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._sweep_fired: dict[str, bool] = {s: False for s in symbols}
        self._sweep_buffer: int = params.get("sweep_buffer_bars", 3)

    def on_session_start(self, date: str) -> None:
        super().on_session_start(date)
        for s in self.symbols:
            self._sweep_fired[s] = False

    def detect_liquidity_level(self, symbol: str, bars: list[Bar]) -> list[float]:
        """返回关键流动性水平列表。子类必须实现。"""
        raise NotImplementedError

    def detect_sweep(self, bar: Bar, level: float, direction: str) -> bool:
        """检测是否发生 sweep（突破后回收）。子类必须实现。"""
        raise NotImplementedError

    def _generate_signal(self, symbol, bar, bars):
        if self._sweep_fired.get(symbol, False):
            return None
        if len(bars) < 5:
            return None

        levels = self.detect_liquidity_level(symbol, bars)
        if not levels:
            return None

        for level in levels:
            # 向上 sweep（假突破高点）→ 做空
            if bar.high > level and self.detect_sweep(bar, level, "up"):
                self._sweep_fired[symbol] = True
                stop = bar.high + (bar.high - bar.low) * self._sl_ratio
                tp = self.calc_take_profit(bar.close, stop, OrderSide.SELL)
                return SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    stop_loss=stop, take_profit=tp,
                    timeframe=bar.timeframe,
                )
            # 向下 sweep（假突破低点）→ 做多
            if bar.low < level and self.detect_sweep(bar, level, "down"):
                self._sweep_fired[symbol] = True
                stop = bar.low - (bar.high - bar.low) * self._sl_ratio
                tp = self.calc_take_profit(bar.close, stop, OrderSide.BUY)
                return SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    stop_loss=stop, take_profit=tp,
                    timeframe=bar.timeframe,
                )
        return None
