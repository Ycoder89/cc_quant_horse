"""
strategies/bases/trend_base.py — 趋势机制基类

子类只需实现：
- detect_trend(symbol, bars) -> 'up' / 'down' / None
- detect_entry(symbol, bar, bars, trend) -> bool

入场逻辑（趋势跟随）：
1. ADX > 阈值确认趋势存在（可选，默认开启）
2. 趋势方向一致时入场
3. Trailing stop 跟随（默认3 ATR，宽止损让趋势运行）
4. 止损触发后允许同日再入场（不限制一天一次）

退出由 mechanism_base._check_sl_tp() 统一管理。
本类通过 _update_exit_levels() 每根 bar 更新 trailing stop。
"""
from __future__ import annotations

import logging
from typing import Optional

from core.events import Bar, OrderSide, SignalEvent
from strategies.bases.mechanism_base import MechanismBase
from strategies.bases import indicators

logger = logging.getLogger(__name__)


class TrendBase(MechanismBase):
    """趋势类策略基类"""

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._trailing_atr_mult: float = params.get("trailing_atr_mult", 3.0)
        self._tr_atr_period: int = params.get("tr_atr_period", 14)
        # ADX 趋势强度过滤
        self._use_adx_filter: bool = params.get("tr_use_adx_filter", True)
        self._adx_threshold: float = params.get("tr_adx_threshold", 20.0)
        self._adx_period: int = params.get("tr_adx_period", 14)
        # Breakeven stop: 价格移动 N×R 后，止损提升至入场价
        self._breakeven_r: float = params.get("tr_breakeven_r", 0.0)  # 0=禁用

    def detect_trend(self, symbol: str, bars: list[Bar]) -> Optional[str]:
        """返回 'up' / 'down' / None。子类必须实现。"""
        raise NotImplementedError

    def detect_entry(self, symbol: str, bar: Bar, bars: list[Bar], trend: str) -> bool:
        """确认入场条件。子类必须实现。"""
        raise NotImplementedError

    def _update_exit_levels(self, symbol: str, bar: Bar, bars: list[Bar]) -> None:
        """每根 bar 更新 trailing stop → 写入 _stop_loss_price 供 _check_sl_tp 使用"""
        current_atr = indicators.atr(bars, self._tr_atr_period) if len(bars) >= self._tr_atr_period + 1 else bar.range
        if self.is_long(symbol):
            new_stop = bar.close - self._trailing_atr_mult * current_atr
            self._stop_loss_price[symbol] = max(
                self._stop_loss_price[symbol], new_stop
            )
            # Breakeven stop: 价格超过入场价 + N×R 后，止损提至入场价
            if self._breakeven_r > 0:
                entry = self._entry_price.get(symbol)
                init_stop = self._initial_stop_price.get(symbol)
                if entry and init_stop:
                    initial_risk = entry - init_stop
                    if initial_risk > 0 and bar.close >= entry + self._breakeven_r * initial_risk:
                        self._stop_loss_price[symbol] = max(
                            self._stop_loss_price[symbol], entry
                        )
        elif self.is_short(symbol):
            new_stop = bar.close + self._trailing_atr_mult * current_atr
            self._stop_loss_price[symbol] = min(
                self._stop_loss_price[symbol], new_stop
            )
            # Breakeven stop (空头)
            if self._breakeven_r > 0:
                entry = self._entry_price.get(symbol)
                init_stop = self._initial_stop_price.get(symbol)
                if entry and init_stop:
                    initial_risk = init_stop - entry
                    if initial_risk > 0 and bar.close <= entry - self._breakeven_r * initial_risk:
                        self._stop_loss_price[symbol] = min(
                            self._stop_loss_price[symbol], entry
                        )

    def _generate_signal(self, symbol, bar, bars):
        if len(bars) < max(10, self._adx_period * 2 + 1):
            return None

        # 已有仓位 → 退出由 mechanism_base 统一管理
        if self.has_position(symbol):
            return None

        trend = self.detect_trend(symbol, bars)
        if trend is None:
            return None

        # ADX 过滤（可选）
        if self._use_adx_filter:
            adx_val = indicators.adx(bars, self._adx_period)
            if adx_val < self._adx_threshold:
                return None

        if not self.detect_entry(symbol, bar, bars, trend):
            return None

        current_atr = indicators.atr(bars, self._tr_atr_period) if len(bars) >= self._tr_atr_period + 1 else bar.range

        if trend == "up":
            stop = bar.close - self._trailing_atr_mult * current_atr
            # 趋势策略不设固定 TP — 由 trailing stop 管理退出，让利润奔跑
            return SignalEvent(
                symbol=symbol, side=OrderSide.BUY, strength=1.0,
                stop_loss=stop, take_profit=None,
                timeframe=bar.timeframe,
            )
        else:  # down
            stop = bar.close + self._trailing_atr_mult * current_atr
            return SignalEvent(
                symbol=symbol, side=OrderSide.SELL, strength=1.0,
                stop_loss=stop, take_profit=None,
                timeframe=bar.timeframe,
            )
