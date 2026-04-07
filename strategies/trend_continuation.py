"""
strategies/trend_continuation.py — 尾盘趋势延续策略（Power Hour Continuation）

核心逻辑（基于 Phase D4 研究发现）：
  1. 在 entry_time（默认 14:30 ET）时判断当日是否为趋势日
  2. 趋势日判定条件：
     a. 当日振幅 > day_range_atr_mult × 近N日平均振幅（默认 1.0×）
     b. close vs 日内 VWAP 方向一致（多头趋势日: close > VWAP）
  3. 入场条件：
     a. 确认为趋势日（振幅足够）
     b. VWAP 偏离度 > min_vwap_dev（默认 0.1%，偏离太小不确定）
     c. 可选: 价格回踩 VWAP 附近后反弹（pullback_mode）
  4. 方向：close > VWAP → 做多；close < VWAP → 做空（如允许）
  5. 止损：VWAP 反向 stop_atr_mult × 当日ATR
  6. 止盈：EOD 平仓（15:55 ET，由 BacktestEngine 处理）

研究支撑（Phase D4 结论）：
  - 14:30 ET close > VWAP → 70.4% 概率收盘继续涨
  - 14:30 ET close < VWAP → 仅 51.4% 概率继续跌（信号弱 → 默认 long_only）

与其他策略的互补性：
  - 时间互补：ORB 覆盖早盘 9:30-10:30，本策略覆盖尾盘 14:30-15:55
  - 逻辑互补：VWAP 做震荡日均值回归，本策略做趋势日方向延续
  - 状态互补：VWAP 在 RANGING/HIGH_VOL 生效，本策略在 TRENDING 生效

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/trend_continuation.yaml 读取
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import time
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class TrendContinuationStrategy(Strategy):
    """
    尾盘趋势延续策略（日内，不跨日持仓）。

    每日状态（per symbol）：
      - VWAP 增量累积（_cum_pv / _cum_vol）
      - 当日振幅追踪（_day_high / _day_low / _day_open）
      - 历史振幅滚动窗口（_daily_ranges）
      - 信号已发标记（_signal_fired）
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params

        # 动态 name
        _sym = (symbols[0] if symbols else "unknown").lower()
        _tf = p.get("timeframe", "1min")
        self._name = f"trend_cont_{_sym}_{_tf}"
        self._timeframe_str: str = _tf

        # ---- 核心参数 ----
        # 入场时间窗口（ET）
        _entry_str = p.get("entry_time", "14:30")
        _h, _m = map(int, _entry_str.split(":"))
        self._entry_time: time = time(_h, _m)

        # 入场窗口结束时间（在此之后不再入场）
        _deadline_str = p.get("entry_deadline", "15:00")
        _h2, _m2 = map(int, _deadline_str.split(":"))
        self._entry_deadline: time = time(_h2, _m2)

        # 方向过滤
        self._long_only: bool = p.get("long_only", True)

        # 趋势日判定：当日振幅 > day_range_atr_mult × 近N日平均振幅
        self._day_range_atr_mult: float = p.get("day_range_atr_mult", 1.0)
        self._atr_lookback: int = p.get("atr_lookback", 5)

        # VWAP 偏离度最小阈值（太小不确定）
        self._min_vwap_dev: float = p.get("min_vwap_dev", 0.1) / 100.0  # 0.1% → 0.001

        # 止损：VWAP 反向 stop_atr_mult × 当日振幅百分比
        # 注意：日内风控 0.5% risk / $100k = $500 max loss，MES每点$5
        # → 最大止损约 100 点。ATR=1% 时 close×1% = ~60 pts，乘 0.5 = 30 pts → 安全
        self._stop_atr_mult: float = p.get("stop_atr_mult", 0.3)

        # 市场状态过滤（可选）
        self._regime_daily_map: dict[str, str] = p.get("regime_daily_map", {})
        self._regime_skip_regimes: list[str] = p.get(
            "regime_skip_regimes",
            ["RANGING", "PANIC"],  # 趋势策略跳过震荡日和恐慌日
        )
        self._regime_skip_today: bool = False

        # Per-symbol 日内状态
        self._reset_all()

    # ------------------------------------------------------------------
    # Strategy 接口实现
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)
        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue
            self._process_bar(symbol, bar)

    def on_session_start(self, date_str: str) -> None:
        """新交易日开始：保存昨日振幅到滚动窗口，重置日内状态"""
        super().on_session_start(date_str)

        # 1. 保存昨日振幅到滚动窗口（用于趋势日判定的 ATR 基准）
        for s in self.symbols:
            if self._day_open[s] is not None and self._day_high[s] is not None:
                day_range_pct = (self._day_high[s] - self._day_low[s]) / self._day_open[s]
                self._daily_ranges[s].append(day_range_pct)

        # 2. 重置日内状态
        self._reset_daily()

        # 3. 市场状态过滤
        self._regime_skip_today = False
        if self._regime_daily_map:
            regime = self._regime_daily_map.get(date_str)
            if regime and regime in self._regime_skip_regimes:
                self._regime_skip_today = True
                logger.info(
                    "[%s] 市场状态过滤: %s 前日状态=%s，趋势策略不适用",
                    self.name, date_str, regime,
                )

        logger.info(
            "[%s] 新交易日: %s | entry=%s~%s | long_only=%s | 市场状态=%s",
            self.name, date_str,
            self._entry_time.strftime("%H:%M"),
            self._entry_deadline.strftime("%H:%M"),
            self._long_only,
            self._regime_daily_map.get(date_str, "N/A"),
        )

    # ------------------------------------------------------------------
    # 核心逻辑
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 K 线"""
        bar_et = bar.timestamp.astimezone(ET)
        bar_time = bar_et.time()

        # 盘前忽略
        if bar_time < time(9, 30):
            return

        # 1. 持续追踪日内 VWAP 和 高低价
        self._update_intraday(symbol, bar)

        # 2. 有持仓时检查止损
        if self.has_position(symbol):
            self._check_exit(symbol, bar)
            return

        # 3. 今日已发信号
        if self._signal_fired.get(symbol):
            return

        # 4. 不在入场窗口内
        if bar_time < self._entry_time or bar_time >= self._entry_deadline:
            return

        # 5. 市场状态过滤
        if self._regime_skip_today:
            return

        # 6. 尝试入场
        self._check_entry(symbol, bar)

    def _update_intraday(self, symbol: str, bar) -> None:
        """增量更新日内 VWAP 和 高低价"""
        typ = (bar.high + bar.low + bar.close) / 3.0
        self._cum_pv[symbol] += typ * bar.volume
        self._cum_vol[symbol] += bar.volume

        if self._day_open[symbol] is None:
            self._day_open[symbol] = bar.open
        if self._day_high[symbol] is None or bar.high > self._day_high[symbol]:
            self._day_high[symbol] = bar.high
        if self._day_low[symbol] is None or bar.low < self._day_low[symbol]:
            self._day_low[symbol] = bar.low

    def _check_entry(self, symbol: str, bar) -> None:
        """检查入场条件"""
        # ---- VWAP 计算 ----
        if self._cum_vol[symbol] <= 0:
            return
        vwap = self._cum_pv[symbol] / self._cum_vol[symbol]

        # ---- VWAP 偏离度 ----
        vwap_dev = (bar.close - vwap) / vwap
        if abs(vwap_dev) < self._min_vwap_dev:
            logger.debug(
                "[%s] %s VWAP偏离不足: dev=%.3f%% < %.3f%%",
                self.name, symbol, vwap_dev * 100, self._min_vwap_dev * 100,
            )
            return

        # ---- 趋势日判定：当日振幅 vs 近N日平均 ----
        day_open = self._day_open[symbol]
        day_high = self._day_high[symbol]
        day_low = self._day_low[symbol]
        if day_open is None or day_high is None or day_low is None or day_open <= 0:
            return

        current_range_pct = (day_high - day_low) / day_open
        avg_range = self._get_avg_range(symbol)
        if avg_range is None or avg_range <= 0:
            return

        if current_range_pct < self._day_range_atr_mult * avg_range:
            logger.debug(
                "[%s] %s 非趋势日: range=%.3f%% < %.1f × avg=%.3f%%",
                self.name, symbol, current_range_pct * 100,
                self._day_range_atr_mult, avg_range * 100,
            )
            return

        # ---- 方向判断 ----
        if vwap_dev > 0:
            # 价格在 VWAP 上方 → 做多（趋势延续）
            side = OrderSide.BUY
            stop = vwap - current_range_pct * bar.close * self._stop_atr_mult
        elif not self._long_only:
            # 价格在 VWAP 下方 → 做空
            side = OrderSide.SELL
            stop = vwap + current_range_pct * bar.close * self._stop_atr_mult
        else:
            logger.debug("[%s] %s VWAP下方但 long_only 跳过", self.name, symbol)
            return

        # ---- 发出信号 ----
        entry = bar.close
        logger.info(
            "[%s] 入场信号: %s %s | entry=%.2f vwap=%.2f dev=%.2f%% | "
            "range=%.2f%% vs avg=%.2f%% (×%.1f) | stop=%.2f",
            self.name, side.value, symbol, entry, vwap, vwap_dev * 100,
            current_range_pct * 100, avg_range * 100, self._day_range_atr_mult,
            stop,
        )

        signal = SignalEvent(
            symbol=symbol,
            side=side,
            strength=1.0,
            strategy=self.name,
            stop_loss=stop,
            take_profit=None,  # EOD 平仓，不设固定止盈
            timeframe=self._timeframe_str,
        )
        self.emit_signal(signal)
        self._signal_fired[symbol] = True
        self._open_stop[symbol] = stop

    def _check_exit(self, symbol: str, bar) -> None:
        """检查止损"""
        pos = self._position.get(symbol, 0)
        stop = self._open_stop.get(symbol)

        if pos > 0 and stop is not None:
            if bar.low <= stop:
                logger.info(
                    "[%s] 止损触发(多): %s low=%.2f ≤ stop=%.2f",
                    self.name, symbol, bar.low, stop,
                )
                self._emit_close(symbol, OrderSide.SELL)

        elif pos < 0 and stop is not None:
            if bar.high >= stop:
                logger.info(
                    "[%s] 止损触发(空): %s high=%.2f ≥ stop=%.2f",
                    self.name, symbol, bar.high, stop,
                )
                self._emit_close(symbol, OrderSide.BUY)

    def _emit_close(self, symbol: str, side: OrderSide) -> None:
        """发出平仓信号"""
        signal = SignalEvent(
            symbol=symbol,
            side=side,
            strength=1.0,
            strategy=self.name,
            timeframe=self._timeframe_str,
        )
        self.emit_signal(signal)
        self._open_stop[symbol] = None
        logger.info("[%s] 平仓信号: %s %s", self.name, side.value, symbol)

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _get_avg_range(self, symbol: str) -> Optional[float]:
        """获取近N日平均振幅百分比"""
        ranges = self._daily_ranges.get(symbol)
        if not ranges or len(ranges) < 3:
            return None
        return sum(ranges) / len(ranges)

    # ------------------------------------------------------------------
    # 状态重置
    # ------------------------------------------------------------------

    def _reset_all(self) -> None:
        """初始化所有状态"""
        self._daily_ranges: dict[str, deque] = {
            s: deque(maxlen=self._atr_lookback) for s in self.symbols
        }
        self._reset_daily()

    def _reset_daily(self) -> None:
        """重置日内状态"""
        self._signal_fired: dict[str, bool] = {s: False for s in self.symbols}
        self._open_stop: dict[str, Optional[float]] = {s: None for s in self.symbols}
        # VWAP 增量计算
        self._cum_pv: dict[str, float] = {s: 0.0 for s in self.symbols}
        self._cum_vol: dict[str, float] = {s: 0.0 for s in self.symbols}
        # 日内高低价
        self._day_open: dict[str, Optional[float]] = {s: None for s in self.symbols}
        self._day_high: dict[str, Optional[float]] = {s: None for s in self.symbols}
        self._day_low: dict[str, Optional[float]] = {s: None for s in self.symbols}
        # 持仓重置（EOD 平仓不触发 on_fill）
        for s in self.symbols:
            self._position[s] = 0
