"""
strategies/swing_revert.py — 布林带 + RSI 均值回归策略

核心逻辑：
  1. 布林带（Bollinger Bands）：period 周期 SMA + N 个标准差上下轨
  2. RSI：相对强弱指数，超卖/超买过滤
  3. 入场：
     - 做多：收盘价 ≤ BB下轨 AND RSI < rsi_oversold（超卖，预期反弹）
     - 做空：收盘价 ≥ BB上轨 AND RSI > rsi_overbought（超买，预期回落）
  4. 止损：entry ± atr_stop_mult × ATR（ATR 动态止损）
  5. 止盈（二选一，由 tp_rr_ratio 决定）：
     - tp_rr_ratio > 0（推荐）：止盈 = entry ± tp_rr_ratio × stop_distance（固定盈亏比）
     - tp_rr_ratio = 0（默认）：止盈 = BB 中轨（均值回归目标）
  6. 趋势过滤（可选，trend_filter_period > 0）：
     - 只做多当价格 > 趋势 MA；只做空当价格 < 趋势 MA

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/swing_revert.yaml 读取
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import time
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class SwingRevertStrategy(Strategy):
    """
    布林带 + RSI 均值回归策略（日内，不跨日持仓）。

    每日状态：
      - _signals_today:   今日已发出信号次数（开仓计数）
      - _open_stop:       当前持仓止损价
      - _open_tp:         当前持仓止盈价
      - _bar_count_today: 今日 K 线计数（预热判断）
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params

        # 动态 name
        _sym = (symbols[0] if symbols else "unknown").lower()
        _tf  = p.get("timeframe", "5min")
        self._name = f"swing_revert_{_sym}_{_tf}"

        # 布林带参数
        self._bb_period: int   = p.get("bb_period", 20)
        self._bb_std:    float = p.get("bb_std", 2.0)

        # RSI 参数
        self._rsi_period:     int   = p.get("rsi_period", 14)
        self._rsi_oversold:   float = p.get("rsi_oversold", 30.0)
        self._rsi_overbought: float = p.get("rsi_overbought", 70.0)

        # ATR 止损参数
        self._atr_period:    int   = p.get("atr_period", 14)
        self._atr_stop_mult: float = p.get("atr_stop_mult", 1.5)

        # 止盈模式：tp_rr_ratio > 0 时用固定盈亏比，否则用 BB 中轨
        self._tp_rr_ratio: float = p.get("tp_rr_ratio", 0.0)

        # 方向约束：long_only=True 时只做多（不做空），适合 SPY 等长期偏多标的
        self._long_only: bool = bool(p.get("long_only", False))

        # 趋势过滤：trend_filter_period > 0 时启用，只顺势交易
        self._trend_period: int = p.get("trend_filter_period", 0)

        # 每日最多信号次数 & 预热
        self._max_signals: int = p.get("max_signals_per_day", 2)
        # min_bars 只控制日内预热（今日 bar 数），不受趋势过滤周期影响
        # 趋势 MA 从跨日的 bar buffer 计算，天然有足够的历史数据
        self._min_bars: int    = p.get("min_bars_required", 30)

        # 交易时间（ET），从 config 读取（支持 5min/15min 灵活切换）
        _start_str = p.get("entry_start", "09:35")
        _end_str   = p.get("no_new_entry_after", "15:45")
        _sh, _sm   = [int(x) for x in _start_str.split(":")]
        _eh, _em   = [int(x) for x in _end_str.split(":")]
        self._entry_start:    time = time(_sh, _sm)
        self._no_entry_after: time = time(_eh, _em)

        # 信号中使用的 timeframe 标签（元数据，不影响执行）
        self._timeframe_str: str = _tf

        # 每个标的的日内状态（调用重置方法初始化）
        self._reset_all()

    # ------------------------------------------------------------------
    # Strategy 接口实现
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    def on_bar(self, event: DataEvent) -> None:
        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue
            # 更新 K 线缓冲（父类方法）
            self._bar_buffer[symbol].append(bar)
            self._process_bar(symbol, bar)

    def on_session_start(self, date_str: str) -> None:
        """每日开盘前重置日内状态（EOD 平仓不触发 on_fill，所以手动清零持仓）"""
        super().on_session_start(date_str)
        self._reset_all()
        logger.info("[%s] 新交易日: %s | BB(%d,%.1f) RSI(%d) ATR止损=%.1f×",
                    self.name, date_str, self._bb_period, self._bb_std,
                    self._rsi_period, self._atr_stop_mult)

    # ------------------------------------------------------------------
    # 核心逻辑
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 K 线，判断是否发出信号"""
        # 转换到 ET 时区
        bar_et      = bar.timestamp.astimezone(ET)
        bar_time_et = bar_et.time()

        self._bar_count_today[symbol] += 1

        # 有持仓时检查止损/止盈（不受时间窗口限制）
        if self.has_position(symbol):
            self._check_exit(symbol, bar)
            return

        # 开盘前 5 分钟跳过（9:35 ET 之前）
        if bar_time_et < self._entry_start:
            return

        # 15:45 ET 后不开新仓
        if bar_time_et >= self._no_entry_after:
            return

        # 今日信号次数达上限
        if self._signals_today.get(symbol, 0) >= self._max_signals:
            return

        # 预热不够：需要足够根 K 线才能计算指标
        needed = max(self._bb_period, self._rsi_period + 1, self._atr_period + 1)
        if self._bar_count_today[symbol] < max(self._min_bars, needed):
            return

        # 取最近 K 线数据
        closes = list(self._bar_buffer[symbol])

        # 计算指标
        bb_upper, bb_mid, bb_lower = _bollinger(closes, self._bb_period, self._bb_std)
        if bb_upper is None:
            return

        rsi = _rsi(closes, self._rsi_period)
        if rsi is None:
            return

        atr = _atr(closes, self._atr_period)
        if atr is None or atr < 1e-9:
            return

        # 趋势过滤：计算趋势 MA（当 trend_filter_period > 0 时）
        # 使用跨日 bar buffer（不受日内 bar_count_today 限制）
        # 若 buffer 数据不足，跳过趋势过滤（不拦截信号，不 return）
        trend_ma: Optional[float] = None
        if self._trend_period > 0:
            trend_ma = _sma(closes, self._trend_period)

        close     = bar.close
        stop_dist = self._atr_stop_mult * atr

        # 做多信号：收盘价 ≤ BB下轨 + RSI 超卖 + 价格 > 趋势MA（顺势）
        if close <= bb_lower and rsi < self._rsi_oversold:
            if trend_ma is not None and close < trend_ma:
                pass  # 趋势向下，跳过做多
            else:
                entry = close
                stop  = entry - stop_dist
                tp    = entry + self._tp_rr_ratio * stop_dist if self._tp_rr_ratio > 0 else bb_mid
                self._emit(symbol, OrderSide.BUY, entry, stop, tp,
                           rsi=rsi, bb_lower=bb_lower, bb_mid=bb_mid)

        # 做空信号：收盘价 ≥ BB上轨 + RSI 超买 + 价格 < 趋势MA（顺势）
        elif close >= bb_upper and rsi > self._rsi_overbought:
            if self._long_only:
                pass  # long_only 模式，跳过做空
            elif trend_ma is not None and close > trend_ma:
                pass  # 趋势向上，跳过做空
            else:
                entry = close
                stop  = entry + stop_dist
                tp    = entry - self._tp_rr_ratio * stop_dist if self._tp_rr_ratio > 0 else bb_mid
                self._emit(symbol, OrderSide.SELL, entry, stop, tp,
                           rsi=rsi, bb_upper=bb_upper, bb_mid=bb_mid)

    def _emit(
        self,
        symbol: str,
        side: OrderSide,
        entry: float,
        stop: float,
        tp: float,
        **log_kwargs,
    ) -> None:
        """发出开仓信号并记录状态"""
        signal = SignalEvent(
            symbol      = symbol,
            side        = side,
            strength    = 1.0,
            strategy    = self.name,
            stop_loss   = stop,
            take_profit = tp,
            timeframe   = self._timeframe_str,
        )
        self.emit_signal(signal)
        self._open_stop[symbol] = stop
        self._open_tp[symbol]   = tp
        self._signals_today[symbol] = self._signals_today.get(symbol, 0) + 1

        log_extra = " ".join(f"{k}={v:.2f}" for k, v in log_kwargs.items())
        logger.info(
            "[%s] 信号: %s %s | entry=%.2f stop=%.2f tp=%.2f | %s | 今日第%d次",
            self.name, side.value, symbol, entry, stop, tp,
            log_extra, self._signals_today[symbol],
        )

    def _check_exit(self, symbol: str, bar) -> None:
        """检查止损/止盈是否触发"""
        pos  = self._position.get(symbol, 0)
        stop = self._open_stop.get(symbol)
        tp   = self._open_tp.get(symbol)

        if pos > 0:  # 多头：low ≤ stop 止损，high ≥ tp 止盈
            if stop is not None and bar.low <= stop:
                logger.info("[%s] 止损触发(多): %s low=%.2f ≤ stop=%.2f",
                            self.name, symbol, bar.low, stop)
                self._emit_close(symbol, OrderSide.SELL)
            elif tp is not None and bar.high >= tp:
                logger.info("[%s] 止盈触发(多): %s high=%.2f ≥ tp=%.2f",
                            self.name, symbol, bar.high, tp)
                self._emit_close(symbol, OrderSide.SELL)

        elif pos < 0:  # 空头：high ≥ stop 止损，low ≤ tp 止盈
            if stop is not None and bar.high >= stop:
                logger.info("[%s] 止损触发(空): %s high=%.2f ≥ stop=%.2f",
                            self.name, symbol, bar.high, stop)
                self._emit_close(symbol, OrderSide.BUY)
            elif tp is not None and bar.low <= tp:
                logger.info("[%s] 止盈触发(空): %s low=%.2f ≤ tp=%.2f",
                            self.name, symbol, bar.low, tp)
                self._emit_close(symbol, OrderSide.BUY)

    def _emit_close(self, symbol: str, side: OrderSide) -> None:
        """发出平仓信号"""
        signal = SignalEvent(
            symbol    = symbol,
            side      = side,
            strength  = 1.0,
            strategy  = self.name,
            timeframe = self._timeframe_str,
        )
        self.emit_signal(signal)
        self._open_stop[symbol] = None
        self._open_tp[symbol]   = None
        logger.info("[%s] 平仓信号: %s %s", self.name, side.value, symbol)

    # ------------------------------------------------------------------
    # 状态重置
    # ------------------------------------------------------------------

    def _reset_all(self) -> None:
        """重置所有标的的日内状态（EOD 强制平仓不触发 on_fill，手动清零）"""
        self._signals_today:   dict[str, int]            = {s: 0    for s in self.symbols}
        self._open_stop:       dict[str, Optional[float]] = {s: None for s in self.symbols}
        self._open_tp:         dict[str, Optional[float]] = {s: None for s in self.symbols}
        self._bar_count_today: dict[str, int]             = {s: 0    for s in self.symbols}
        # EOD 平仓由 BacktestEngine/LiveTrader 直接下单（strategy="eod_close"），
        # 不触发本策略的 on_fill()，所以每日开盘手动清零持仓
        for s in self.symbols:
            self._position[s] = 0


# ---------------------------------------------------------------------------
# 纯函数指标计算（无副作用，便于单独测试）
# ---------------------------------------------------------------------------

def _sma(closes: list, period: int) -> Optional[float]:
    """简单移动平均"""
    if len(closes) < period:
        return None
    return sum(c.close for c in closes[-period:]) / period


def _std_dev(closes: list, period: int, mean: float) -> float:
    """样本标准差"""
    values = [c.close for c in closes[-period:]]
    variance = sum((v - mean) ** 2 for v in values) / period  # 总体标准差（与 TradingView 一致）
    return variance ** 0.5


def _bollinger(
    closes: list,
    period: int,
    num_std: float,
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """
    布林带计算。
    返回 (upper, middle, lower)，数据不足时返回 (None, None, None)。
    """
    if len(closes) < period:
        return None, None, None
    mid = _sma(closes, period)
    if mid is None:
        return None, None, None
    std = _std_dev(closes, period, mid)
    upper  = mid + num_std * std
    lower  = mid - num_std * std
    return upper, mid, lower


def _rsi(closes: list, period: int) -> Optional[float]:
    """
    RSI 计算（Wilder 平滑法）。
    需要至少 period+1 根 K 线。
    """
    if len(closes) < period + 1:
        return None

    # 取最近 period+1 根价格
    prices = [c.close for c in closes[-(period + 1):]]
    gains, losses = [], []
    for i in range(1, len(prices)):
        delta = prices[i] - prices[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    if avg_loss < 1e-10:
        return 100.0

    rs  = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _atr(closes: list, period: int) -> Optional[float]:
    """
    ATR 计算（简单移动平均 True Range）。
    需要至少 period+1 根 K 线。
    """
    if len(closes) < period + 1:
        return None

    bars = closes[-(period + 1):]
    tr_list = []
    for i in range(1, len(bars)):
        high  = bars[i].high
        low   = bars[i].low
        prev_close = bars[i - 1].close
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        tr_list.append(tr)

    return sum(tr_list) / len(tr_list)
