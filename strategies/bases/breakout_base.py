"""
strategies/bases/breakout_base.py — 突破机制基类

子类只需实现：
- detect_level(symbol, bars) -> (resistance, support)
- confirm_breakout(bar, direction, level) -> bool（可选，默认 True）

入场逻辑（ATR-based stops）：
1. 价格突破 resistance → 做多，突破 support → 做空
2. 止损 = ATR × bo_atr_stop_mult（默认1.5），不再用对面水平
3. 止盈 = R × tp_ratio（默认2.0），目标 RR 2-3R
4. 成交量确认（可选）
"""
from __future__ import annotations

import logging
from typing import Optional

from core.events import Bar, OrderSide, SignalEvent
from strategies.bases.mechanism_base import MechanismBase
from strategies.bases import indicators

logger = logging.getLogger(__name__)


class BreakoutBase(MechanismBase):
    """突破类策略基类"""

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        # ATR-based stop 参数
        self._bo_atr_stop_mult: float = params.get("bo_atr_stop_mult", 1.5)
        self._bo_atr_period: int = params.get("bo_atr_period", 14)
        # 成交量确认
        self._bo_vol_confirm: bool = params.get("bo_vol_confirm", False)
        self._bo_vol_threshold: float = params.get("bo_vol_threshold", 1.2)
        self._bo_vol_period: int = params.get("bo_vol_period", 20)
        # ATR 百分位过滤：仅在波动率高于阈值时交易
        self._bo_min_atr_pct: float = params.get("bo_min_atr_pct", 0.0)
        self._bo_atr_lookback: int = params.get("bo_atr_lookback", 50)

    def detect_level(self, symbol: str, bars: list[Bar]) -> tuple[float, float]:
        """返回 (resistance, support)。子类必须实现。"""
        raise NotImplementedError

    def confirm_breakout(self, bar: Bar, direction: str, level: float) -> bool:
        """二次确认突破有效性。子类可覆写。默认 True。"""
        return True

    def _generate_signal(self, symbol, bar, bars):
        if self.has_position(symbol):
            return None
        if len(bars) < max(3, self._bo_atr_period + 2):
            return None

        resistance, support = self.detect_level(symbol, bars)
        if resistance <= 0 or support <= 0:
            return None

        # 计算 ATR 用于止损
        current_atr = indicators.atr(bars, self._bo_atr_period)
        if current_atr <= 0:
            return None

        # ATR 百分位过滤：低波动环境中突破易失败
        if self._bo_min_atr_pct > 0 and len(bars) > self._bo_atr_period + self._bo_atr_lookback:
            pct = indicators.atr_percentile(bars, self._bo_atr_period, self._bo_atr_lookback)
            if pct < self._bo_min_atr_pct:
                return None

        # 成交量确认（可选）
        if self._bo_vol_confirm:
            if not indicators.volume_spike(bars, self._bo_vol_period, self._bo_vol_threshold):
                return None

        signal = None

        # 多头突破
        if bar.close > resistance:
            if self.confirm_breakout(bar, "long", resistance):
                stop = bar.close - self._bo_atr_stop_mult * current_atr
                tp = self.calc_take_profit(bar.close, stop, OrderSide.BUY)
                signal = SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    stop_loss=stop, take_profit=tp,
                    timeframe=bar.timeframe,
                )

        # 空头突破
        elif bar.close < support:
            if self.confirm_breakout(bar, "short", support):
                stop = bar.close + self._bo_atr_stop_mult * current_atr
                tp = self.calc_take_profit(bar.close, stop, OrderSide.SELL)
                signal = SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    stop_loss=stop, take_profit=tp,
                    timeframe=bar.timeframe,
                )

        return signal
