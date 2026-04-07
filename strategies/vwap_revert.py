"""
strategies/vwap_revert.py — VWAP 均值回归策略

迁移自旧系统 GPT_ref_code/strategies/vwap_revert.py。

核心逻辑：
  1. 每日从 9:30 ET 开始累积 VWAP（成交量加权平均价）
  2. 计算 close 与 VWAP 的偏差，用滚动标准差归一化为 Z-score
  3. |Z| >= z_entry → 做均值回归：价格过高做空、过低做多
  4. 止损：信号方向反向的 band × stop_band_mult
  5. 止盈：VWAP（均值回归目标）

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/vwap_revert.yaml 读取
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import date, time
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class VWAPRevertStrategy(Strategy):
    """
    VWAP 均值回归策略。

    每日状态：
      - _day_bars: 今日（RTH 开盘后）所有 K 线，用于计算 VWAP 和 Z-score
      - _signals_today: 今日已发出信号次数
      - _last_signal_side: 避免连续同向信号（均值回归策略只做一次方向）
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params

        # 动态 name
        _sym = (symbols[0] if symbols else "unknown").lower()
        _tf  = p.get("timeframe", "1min")
        self._name = f"vwap_revert_{_sym}_{_tf}"

        # 策略参数
        self._z_entry:         float = p.get("z_entry", 2.0)
        self._std_lookback:    int   = p.get("std_lookback", 20)
        self._stop_band_mult:  float = p.get("stop_band_mult", 0.6)
        self._max_signals:     int   = p.get("max_signals_per_day", 2)
        self._min_bars:        int   = p.get("min_bars_required", 25)

        # 交易时间（ET）
        self._market_open:    time = time(9, 30)
        self._no_entry_after: time = time(15, 45)

        # --- 优化过滤参数 ---

        # 交易时段过滤：entry_window_start 前不开新仓（默认 09:30，即不过滤）
        _ews = p.get("entry_window_start", "09:30")
        _h, _m = map(int, _ews.split(":"))
        self._entry_window_start: time = time(_h, _m)

        # VIX 状态过滤：前日 VIX 收盘 > vix_filter_threshold 时当日不开新仓
        # vix_filter_threshold=None 表示禁用；vix_daily_closes 由调用方注入
        # vix_daily_closes 格式：{date_str("YYYY-MM-DD"): prev_day_vix_close(float)}
        # 其中 key 为当天交易日，value 为前一个交易日的 VIX 收盘价
        self._vix_filter_threshold: Optional[float] = p.get("vix_filter_threshold", None)
        self._vix_daily_closes: dict[str, float]    = p.get("vix_daily_closes", {})
        self._vix_filter_active: bool               = False

        # ADX 趋势过滤：前日日线 ADX > adx_filter_threshold 时当日不开新仓
        # （强趋势日均值回归失效；ADX 用日线数据计算，lookback=14）
        # adx_filter_threshold=None 表示禁用；adx_daily_values 由调用方注入
        # adx_daily_values 格式：{date_str("YYYY-MM-DD"): prev_day_adx(float)}
        self._adx_filter_threshold: Optional[float] = p.get("adx_filter_threshold", None)
        self._adx_daily_values: dict[str, float]    = p.get("adx_daily_values", {})
        self._adx_filter_active: bool               = False

        # 市场状态过滤（MarketRegimeClassifier 输出的 prev_day_map）
        # regime_daily_map: {date_str: regime_str}，键为当日，值为前日市场状态
        # skip_regimes: 满足这些状态时当日不开新仓（默认：趋势日 + 恐慌日均值回归失效）
        self._regime_daily_map: dict[str, str] = p.get("regime_daily_map", {})
        self._regime_skip_regimes: list[str]   = p.get(
            "regime_skip_regimes",
            ["TRENDING_UP", "TRENDING_DOWN", "PANIC"],  # 均值回归只在震荡/高波动中有效
        )
        self._regime_skip_today: bool = False

        # 每个标的的日内状态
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
            self._process_bar(symbol, bar)

    def on_session_start(self, date_str: str) -> None:
        """每日开盘前重置日内状态"""
        super().on_session_start(date_str)
        self._reset_all()

        # VIX 过滤：查询今日对应的前日 VIX 收盘价
        self._vix_filter_active = False
        if self._vix_filter_threshold is not None and self._vix_daily_closes:
            prev_vix = self._vix_daily_closes.get(date_str)
            if prev_vix is not None and prev_vix > self._vix_filter_threshold:
                self._vix_filter_active = True
                logger.info(
                    "[%s] VIX过滤激活: %s 前日VIX=%.1f > %.1f，今日跳过开仓",
                    self.name, date_str, prev_vix, self._vix_filter_threshold,
                )

        # ADX 趋势过滤：查询今日对应的前日日线 ADX
        self._adx_filter_active = False
        if self._adx_filter_threshold is not None and self._adx_daily_values:
            prev_adx = self._adx_daily_values.get(date_str)
            if prev_adx is not None and prev_adx > self._adx_filter_threshold:
                self._adx_filter_active = True
                logger.info(
                    "[%s] ADX过滤激活: %s 前日ADX=%.1f > %.1f，今日跳过开仓",
                    self.name, date_str, prev_adx, self._adx_filter_threshold,
                )

        # 市场状态过滤：TRENDING_UP/DOWN/PANIC 时均值回归失效
        self._regime_skip_today = False
        if self._regime_daily_map:
            regime = self._regime_daily_map.get(date_str)
            if regime and regime in self._regime_skip_regimes:
                self._regime_skip_today = True
                logger.info(
                    "[%s] 市场状态过滤: %s 前日状态=%s，均值回归不适用，今日不开仓",
                    self.name, date_str, regime,
                )

        logger.info(
            "[%s] 新交易日: %s | Z=%.1f | VIX过滤=%s | ADX过滤=%s | 市场状态=%s",
            self.name, date_str, self._z_entry,
            "激活" if self._vix_filter_active else "关闭",
            "激活" if self._adx_filter_active else "关闭",
            self._regime_daily_map.get(date_str, "N/A"),
        )

    # ------------------------------------------------------------------
    # 核心逻辑
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 K 线，判断是否发出信号"""
        # 转换到 ET 时区
        bar_et = bar.timestamp.astimezone(ET)
        bar_time_et = bar_et.time()

        # 只处理 RTH（9:30 ET 开盘后）
        if bar_time_et < self._market_open:
            return

        # 增量计算 VWAP（O(1)/bar 而非每次重算全天）
        typ = (bar.high + bar.low + bar.close) / 3.0
        self._cum_pv[symbol]  += typ * bar.volume
        self._cum_vol[symbol] += bar.volume
        self._bar_count_today[symbol] += 1

        vwap = self._cum_pv[symbol] / self._cum_vol[symbol] if self._cum_vol[symbol] > 0 else 0.0
        if vwap <= 0:
            return

        # 增量记录 diff（close - 当前 VWAP），避免 O(n²) 前缀重算
        diff = bar.close - vwap
        self._diffs[symbol].append(diff)

        # 有持仓时检查止损/止盈（不受任何时间/VIX限制，始终检查）
        if self.has_position(symbol):
            self._check_exit(symbol, bar)
            return

        # 15:45 ET 后不开新仓
        if bar_time_et >= self._no_entry_after:
            return

        # 交易时段过滤：entry_window_start 之前不开新仓（默认 09:30 即不过滤）
        if bar_time_et < self._entry_window_start:
            return

        # 今日信号次数达上限
        if self._signals_today.get(symbol, 0) >= self._max_signals:
            return

        # 预热不够，跳过
        if self._bar_count_today[symbol] < self._min_bars:
            return

        # VIX 状态过滤：前日 VIX 过高，今日不开新仓
        if self._vix_filter_active:
            return

        # ADX 趋势过滤：前日趋势过强，均值回归失效，今日不开新仓
        if self._adx_filter_active:
            return

        # 市场状态过滤：强趋势/恐慌日均值回归失效
        if self._regime_skip_today:
            return

        # 计算 Z-score
        all_diffs = self._diffs[symbol]
        recent_diffs = list(all_diffs)[-self._std_lookback:]
        if len(recent_diffs) < 2:
            return

        band = _std(recent_diffs)
        if band < 1e-9:
            return

        z = diff / band

        # 信号判断
        if z >= self._z_entry:
            # 价格显著高于 VWAP → 做空（预期回归）
            entry  = bar.close
            stop   = entry + band * self._stop_band_mult   # 止损在更高位
            tp1    = vwap                                   # 止盈目标：VWAP
            self._emit(symbol, OrderSide.SELL, entry, stop, tp1)

        elif z <= -self._z_entry:
            # 价格显著低于 VWAP → 做多（预期回归）
            entry  = bar.close
            stop   = entry - band * self._stop_band_mult   # 止损在更低位
            tp1    = vwap                                   # 止盈目标：VWAP
            self._emit(symbol, OrderSide.BUY, entry, stop, tp1)

    def _emit(
        self,
        symbol: str,
        side: OrderSide,
        entry: float,
        stop: float,
        tp: float,
    ) -> None:
        signal = SignalEvent(
            symbol      = symbol,
            side        = side,
            strength    = 1.0,
            strategy    = self.name,
            stop_loss   = stop,
            take_profit = tp,
            timeframe   = TimeFrame.MIN1.value,
        )
        self.emit_signal(signal)
        self._open_stop[symbol] = stop
        self._open_tp[symbol]   = tp
        self._signals_today[symbol] = self._signals_today.get(symbol, 0) + 1
        logger.info(
            "[%s] 信号: %s %s | entry≈%.2f stop=%.2f tp=%.2f | 今日第%d次",
            self.name, side.value, symbol, entry, stop, tp,
            self._signals_today[symbol],
        )

    def _check_exit(self, symbol: str, bar) -> None:
        """检查止损/止盈是否触发，触发则发平仓信号"""
        pos  = self._position.get(symbol, 0)
        stop = self._open_stop.get(symbol)
        tp   = self._open_tp.get(symbol)

        if pos > 0:  # 多头持仓：低于止损或高于止盈
            if stop is not None and bar.low <= stop:
                logger.info("[%s] 止损触发: %s low=%.2f ≤ stop=%.2f", self.name, symbol, bar.low, stop)
                self._emit_close(symbol, OrderSide.SELL)
            elif tp is not None and bar.high >= tp:
                logger.info("[%s] 止盈触发: %s high=%.2f ≥ tp=%.2f", self.name, symbol, bar.high, tp)
                self._emit_close(symbol, OrderSide.SELL)

        elif pos < 0:  # 空头持仓：高于止损或低于止盈
            if stop is not None and bar.high >= stop:
                logger.info("[%s] 止损触发: %s high=%.2f ≥ stop=%.2f", self.name, symbol, bar.high, stop)
                self._emit_close(symbol, OrderSide.BUY)
            elif tp is not None and bar.low <= tp:
                logger.info("[%s] 止盈触发: %s low=%.2f ≤ tp=%.2f", self.name, symbol, bar.low, tp)
                self._emit_close(symbol, OrderSide.BUY)

    def _emit_close(self, symbol: str, side: OrderSide) -> None:
        """发出平仓信号（止损/止盈触发）"""
        signal = SignalEvent(
            symbol    = symbol,
            side      = side,
            strength  = 1.0,
            strategy  = self.name,
            timeframe = TimeFrame.MIN1.value,
        )
        self.emit_signal(signal)
        self._open_stop[symbol] = None
        self._open_tp[symbol]   = None
        logger.info("[%s] 平仓信号: %s %s", self.name, side.value, symbol)

    # ------------------------------------------------------------------
    # 状态重置
    # ------------------------------------------------------------------

    def _reset_all(self) -> None:
        """重置所有标的的日内状态（含持仓，因为 EOD 平仓不触发 strategy.on_fill）"""
        self._signals_today:    dict[str, int]            = {s: 0     for s in self.symbols}
        self._open_stop:        dict[str, Optional[float]] = {s: None  for s in self.symbols}
        self._open_tp:          dict[str, Optional[float]] = {s: None  for s in self.symbols}
        # VWAP 增量计算状态
        self._cum_pv:           dict[str, float]  = {s: 0.0 for s in self.symbols}
        self._cum_vol:          dict[str, float]  = {s: 0.0 for s in self.symbols}
        self._bar_count_today:  dict[str, int]    = {s: 0   for s in self.symbols}
        self._diffs:            dict[str, deque]  = {s: deque(maxlen=500) for s in self.symbols}
        # 重置策略内部持仓状态：EOD 平仓由 BacktestEngine/LiveTrader 直接下单，
        # strategy="eod_close"，不会触发本策略的 on_fill()，所以每日开盘手动清零
        for s in self.symbols:
            self._position[s] = 0


def _std(values: list[float]) -> float:
    """计算样本标准差"""
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    variance = sum((x - mean) ** 2 for x in values) / (n - 1)
    return variance ** 0.5
