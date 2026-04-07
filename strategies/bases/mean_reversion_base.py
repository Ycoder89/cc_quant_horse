"""
strategies/bases/mean_reversion_base.py — 均值回归机制基类

子类只需实现：
- compute_mean(symbol, bars) -> float
- compute_bands(symbol, bars) -> (upper, lower)

入场模式（mr_entry_mode 参数）：

"reversal"（默认）：
1. 前一根 bar 收盘在布林带外
2. 当前 bar 收盘回到带内（确认反转）
3. RSI 处于极值区间（可选）

"touch"（推荐）：
1. 当前 bar 触及/穿越带边（bar.low <= lower）
2. 看涨 K 线确认（收盘在 bar 上半部）
3. RSI 处于超卖区间（强制）
→ 入场做均值回归
"""
from __future__ import annotations

import logging
from typing import Optional

from core.events import Bar, OrderSide, SignalEvent
from strategies.bases.mechanism_base import MechanismBase
from strategies.bases import indicators

logger = logging.getLogger(__name__)


class MeanReversionBase(MechanismBase):
    """均值回归类策略基类"""

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        # 追踪前一根 bar 的带位关系（reversal 模式用）
        self._prev_close: dict[str, float] = {}
        self._prev_lower: dict[str, float] = {}
        self._prev_upper: dict[str, float] = {}
        # RSI 过滤
        self._rsi_period: int = params.get("mr_rsi_period", 14)
        self._rsi_oversold: float = params.get("mr_rsi_oversold", 35)
        self._rsi_overbought: float = params.get("mr_rsi_overbought", 65)
        self._use_rsi_filter: bool = params.get("mr_use_rsi_filter", True)
        # 入场模式: "reversal" | "touch"
        self._entry_mode: str = params.get("mr_entry_mode", "reversal")
        # touch 模式参数
        self._mr_atr_stop_mult: float = params.get("mr_atr_stop_mult", 2.0)
        self._mr_tp_band_pct: float = params.get("mr_tp_band_pct", 1.0)
        self._mr_candle_pct: float = params.get("mr_candle_pct", 0.4)
        # 趋势对齐过滤：仅在大趋势同向时入场（牛市只买回调）
        self._mr_trend_filter: bool = params.get("mr_trend_filter", False)
        self._mr_trend_sma_period: int = params.get("mr_trend_sma_period", 50)

    def on_session_start(self, date: str) -> None:
        super().on_session_start(date)
        # 不清除 prev 状态（跨日保留连续性）

    def compute_mean(self, symbol: str, bars: list[Bar]) -> float:
        """返回均值（如 VWAP / SMA）。子类必须实现。"""
        raise NotImplementedError

    def compute_bands(self, symbol: str, bars: list[Bar]) -> tuple[float, float]:
        """返回 (upper_band, lower_band)。子类必须实现。"""
        raise NotImplementedError

    def _generate_signal(self, symbol, bar, bars):
        if self.has_position(symbol):
            return None
        if len(bars) < 20:
            return None

        mean = self.compute_mean(symbol, bars)
        upper, lower = self.compute_bands(symbol, bars)

        if mean <= 0 or upper <= lower:
            self._prev_close[symbol] = bar.close
            self._prev_lower[symbol] = lower
            self._prev_upper[symbol] = upper
            return None

        if self._entry_mode == "touch":
            return self._generate_touch_signal(symbol, bar, bars, mean, upper, lower)
        else:
            return self._generate_reversal_signal(symbol, bar, bars, mean, upper, lower)

    def _generate_touch_signal(self, symbol, bar, bars, mean, upper, lower):
        """Touch 模式：bar 触及带边 + 看涨/看跌 K 线 + RSI 极值 → 入场"""
        band_width = upper - lower

        # RSI（touch 模式强制使用）
        closes = [b.close for b in bars]
        rsi_val = None
        if len(closes) > self._rsi_period + 1:
            rsi_val = indicators.rsi(closes, self._rsi_period)

        # 趋势对齐过滤：SMA 上升 → 宏观趋势向上 → 允许买回调
        if self._mr_trend_filter and len(closes) >= self._mr_trend_sma_period + 1:
            sma_vals = indicators.sma(closes, self._mr_trend_sma_period)
            cur_sma = sma_vals[-1]
            prev_sma = sma_vals[-2]
            if cur_sma is not None and prev_sma is not None:
                if cur_sma < prev_sma:
                    return None  # SMA 下降 → 趋势走弱，跳过 MR 入场

        # ATR for stop
        current_atr = indicators.atr(bars, 14)
        if current_atr <= 0:
            return None

        bar_range = bar.high - bar.low

        # ---- 超卖触及 → 做多 ----
        if bar.low <= lower:
            # 看涨 K 线：收盘在 bar 上部（candle_pct 以上）
            if bar_range > 0 and (bar.close - bar.low) / bar_range >= self._mr_candle_pct:
                # RSI 超卖确认
                if rsi_val is not None and rsi_val < self._rsi_oversold:
                    stop = bar.close - self._mr_atr_stop_mult * current_atr
                    tp = bar.close + self._mr_tp_band_pct * band_width
                    return SignalEvent(
                        symbol=symbol, side=OrderSide.BUY, strength=1.0,
                        stop_loss=stop, take_profit=tp,
                        timeframe=bar.timeframe,
                    )

        # ---- 超买触及 → 做空 ----
        elif bar.high >= upper:
            # 看跌 K 线：收盘在 bar 下部
            if bar_range > 0 and (bar.high - bar.close) / bar_range >= self._mr_candle_pct:
                if rsi_val is not None and rsi_val > self._rsi_overbought:
                    stop = bar.close + self._mr_atr_stop_mult * current_atr
                    tp = bar.close - self._mr_tp_band_pct * band_width
                    return SignalEvent(
                        symbol=symbol, side=OrderSide.SELL, strength=1.0,
                        stop_loss=stop, take_profit=tp,
                        timeframe=bar.timeframe,
                    )

        return None

    def _generate_reversal_signal(self, symbol, bar, bars, mean, upper, lower):
        """Reversal 模式（原始逻辑）：前一根 bar 在带外 + 当前 bar 收回带内"""
        prev_c = self._prev_close.get(symbol, 0)
        prev_lo = self._prev_lower.get(symbol, 0)
        prev_hi = self._prev_upper.get(symbol, 0)

        # 更新 prev 状态
        self._prev_close[symbol] = bar.close
        self._prev_lower[symbol] = lower
        self._prev_upper[symbol] = upper

        if prev_c == 0:
            return None

        band_width = upper - lower

        # RSI 过滤（可选）
        rsi_val = None
        if self._use_rsi_filter and len(bars) > self._rsi_period + 1:
            closes = [b.close for b in bars]
            rsi_val = indicators.rsi(closes, self._rsi_period)

        # 超卖反转 → 做多
        if prev_c < prev_lo and bar.close >= lower:
            if rsi_val is None or not self._use_rsi_filter or rsi_val < self._rsi_oversold:
                stop = bar.close - band_width * self._sl_ratio * 0.3
                signal = SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    stop_loss=stop, take_profit=mean,
                    timeframe=bar.timeframe,
                )
                return signal

        # 超买反转 → 做空
        elif prev_c > prev_hi and bar.close <= upper:
            if rsi_val is None or not self._use_rsi_filter or rsi_val > self._rsi_overbought:
                stop = bar.close + band_width * self._sl_ratio * 0.3
                signal = SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    stop_loss=stop, take_profit=mean,
                    timeframe=bar.timeframe,
                )
                return signal

        return None
