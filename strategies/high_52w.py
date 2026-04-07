"""
strategies/high_52w.py — 52周新高动量策略（P4）

学术依据：George & Hwang (2004) 验证 52 周新高为强动量信号。
  机构在价格突破历史高点时大规模买入确认，后续趋势延续性显著。

核心逻辑（两阶段）：
  阶段一 · 日线信号（每日收盘后触发）：
    1. 接收 1H K线，内部聚合成日线 OHLCV
    2. 日线收盘 > 过去252个交易日收盘最高价（52周新高突破）
    3. ADX ≥ adx_min（趋势确认，防止横盘假突破）
    4. 前一日不是新高（本日首次突破，不追已飞出很远的行情）
    5. 条件满足 → 标记 _pending_entry，等待 1H 入场

  阶段二 · 1H 择机入场（回踩 1H EMA 反弹）：
    - 新高信号触发后，等待 1H 价格回踩 1H EMA
    - 回踩后 1H 收盘回到 EMA 上方 → 入场

  持仓管理（追踪止损）：
    - 初始止损：入场价 − 5日ATR × atr_stop_mult
    - 追踪止损：每日收盘检查 20DMA，若 20DMA > 当前止损 → 上调止损（止损只升不降）
    - 时间止损：持仓超过 max_hold_days 个交易日 → 强制平仓
    - 无固定止盈，依靠追踪止损出场（让盈利跑）

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/high_52w.yaml 读取
  - 不在 on_session_start() 中重置 _position（跨日持仓保留）
"""
from __future__ import annotations

import logging
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class High52WStrategy(Strategy):
    """
    52周新高动量策略。

    数据流：1H K线（由 HistoricalDataHandler 推送）
    日线信号：策略内部聚合 1H→日线，检测52周新高 + ADX
    入场时机：1H 回踩 1H EMA20 反弹
    持仓管理：ATR 止损 + 20DMA 追踪止损 + 时间止损

    关键状态（跨日保留，不在 on_session_start 重置）：
      _daily_accumulator  : 当日 1H 聚合中的 OHLCV
      _daily_bars_history : 已完成的日线 Bar 列表
      _pending_entry      : symbol → 待入场信号信息
      _pulled_back        : symbol → 是否已触及 1H EMA 回踩
      _open_positions     : symbol → 持仓详情（含追踪止损）
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params

        _n = len(symbols)
        self._name = f"high_52w_{_n}stocks_1h"

        # ---- 日线信号参数 ----
        self._lookback_days: int   = p.get("lookback_days", 252)   # 52周 = 约252交易日
        self._adx_period:    int   = p.get("adx_period", 14)
        self._adx_min:       float = p.get("adx_min", 20.0)
        self._min_daily_bars: int  = p.get("min_daily_bars_required", 60)

        # ---- 止损参数（5日ATR）----
        self._atr_period:    int   = p.get("atr_period", 5)        # 5日ATR（比TM的14日更灵敏）
        self._atr_stop_mult: float = p.get("atr_stop_mult", 1.5)

        # ---- 追踪止损参数 ----
        self._trailing_ma_period: int = p.get("trailing_ma_period", 20)  # 20DMA 追踪止损

        # ---- 时间止损 ----
        self._max_hold_days: int = p.get("max_hold_days", 20)

        # ---- 1H 入场参数 ----
        self._h1_ema_period:       int   = p.get("h1_ema_period", 20)
        self._max_entry_wait_days: int   = p.get("max_entry_wait_days", 3)
        self._signal_cancel_pct:   float = p.get("signal_cancel_pct", 0.03)  # 3%（比TM的2%宽，新高突破后有更多回踩空间）

        # ---- 组合限制 ----
        self._max_positions: int = p.get("max_open_positions", 5)

        # ---- 日线聚合状态 ----
        self._daily_accumulator:  dict[str, dict]           = {s: {} for s in symbols}
        self._daily_bars_history: dict[str, list]           = {s: [] for s in symbols}
        self._current_et_date:    dict[str, Optional[str]]  = {s: None for s in symbols}

        # ---- 待入场信号 ----
        # symbol → {signal_price, signal_date, atr, days_waiting}
        self._pending_entry: dict[str, dict] = {}
        # symbol → 是否已完成 1H EMA 回踩
        self._pulled_back: dict[str, bool] = {}

        # ---- 跨日持仓 ----
        # symbol → {side, entry_price, stop, entry_date, hold_days}
        self._open_positions: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # Strategy 接口实现
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)   # 更新 K线缓冲（供 bars() 方法读取）
        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue
            self._process_bar(symbol, bar)

    def on_session_start(self, date_str: str) -> None:
        """每日开盘前触发。只重置日交易计数，不清零持仓。"""
        super().on_session_start(date_str)
        # 新的一天：所有待入场信号等待天数 +1
        for info in self._pending_entry.values():
            info["days_waiting"] = info.get("days_waiting", 0) + 1

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """成交回调：更新 _position，平仓时同步清除 _open_positions"""
        super().on_fill(symbol, side, quantity)
        if not self.has_position(symbol):
            self._open_positions.pop(symbol, None)

    # ------------------------------------------------------------------
    # 主处理流程
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 1H K线"""
        try:
            bar_et = bar.timestamp.astimezone(ET)
        except (AttributeError, TypeError):
            bar_et = bar.timestamp
        bar_date = bar_et.strftime("%Y-%m-%d")

        # 检测新交易日 → 触发前一日日线分析
        if self._current_et_date.get(symbol) != bar_date:
            self._on_daily_bar_complete(symbol)
            self._current_et_date[symbol] = bar_date
            self._update_accumulator(symbol, bar, new_day=True)
        else:
            self._update_accumulator(symbol, bar, new_day=False)

        # ---- 出场优先：持仓中检查 1H 止损 ----
        if self.has_position(symbol):
            self._check_1h_exit(symbol, bar)
            return

        # ---- 1H 入场：有待入场信号时检查回踩条件 ----
        if symbol in self._pending_entry:
            self._check_1h_entry(symbol, bar)

    # ------------------------------------------------------------------
    # 日线聚合
    # ------------------------------------------------------------------

    def _update_accumulator(self, symbol: str, bar, new_day: bool) -> None:
        """将 1H K线聚合入当日 OHLCV"""
        if new_day or not self._daily_accumulator.get(symbol):
            self._daily_accumulator[symbol] = {
                "open":   bar.open,
                "high":   bar.high,
                "low":    bar.low,
                "close":  bar.close,
                "volume": bar.volume,
            }
        else:
            acc = self._daily_accumulator[symbol]
            acc["high"]    = max(acc["high"],  bar.high)
            acc["low"]     = min(acc["low"],   bar.low)
            acc["close"]   = bar.close
            acc["volume"] += bar.volume

    def _on_daily_bar_complete(self, symbol: str) -> None:
        """
        前一交易日收盘：
          1. 将聚合好的日线 Bar 存入历史
          2. 若有持仓 → 更新追踪止损 + 检查时间止损
          3. 无持仓且无待入场 → 检查52周新高信号
        """
        acc = self._daily_accumulator.get(symbol, {})
        if not acc:
            return

        self._daily_bars_history[symbol].append({
            "open":   acc["open"],
            "high":   acc["high"],
            "low":    acc["low"],
            "close":  acc["close"],
            "volume": acc["volume"],
        })

        history = self._daily_bars_history[symbol]

        if len(history) < self._min_daily_bars:
            return

        # 已有持仓 → 追踪止损 + 时间止损
        if self.has_position(symbol):
            self._update_trailing_stop(symbol, history)
            self._check_daily_time_stop(symbol)
            return

        # 有待入场信号 → 不重复生成
        if symbol in self._pending_entry:
            return

        # 持仓数已满 → 不新开
        if len(self._open_positions) >= self._max_positions:
            return

        # 检查52周新高信号
        self._check_52w_entry_signal(symbol, history)

    # ------------------------------------------------------------------
    # 日线信号：52周新高
    # ------------------------------------------------------------------

    def _check_52w_entry_signal(self, symbol: str, history: list) -> None:
        """
        检查52周新高入场条件：
          - 本日收盘 > 过去252日（不含今日）的收盘最高价
          - 前一日收盘 ≤ 同期最高价（首次突破，不是追高）
          - ADX ≥ adx_min（趋势确认）
        """
        if len(history) < self._lookback_days + 1:
            # 数据不足252天，无法计算52周高点
            return

        closes = [b["close"] for b in history]
        highs  = [b["high"]  for b in history]
        lows   = [b["low"]   for b in history]

        today_close = closes[-1]
        prev_close  = closes[-2]

        # 52周高点：不含今日的最近252个交易日收盘最高价
        lookback_closes = closes[-self._lookback_days - 1:-1]  # 前252日（不含今日）
        high_52w = max(lookback_closes)

        # 前一个窗口的最高价（用于判断前日是否已是新高）
        prev_lookback_closes = closes[-self._lookback_days - 2:-2]
        prev_high_52w = max(prev_lookback_closes) if len(prev_lookback_closes) >= self._lookback_days else high_52w

        # 条件1：本日收盘突破52周新高
        is_new_high = today_close > high_52w

        # 条件2：前一日不是新高（首次突破，避免追高）
        is_first_breakout = prev_close <= prev_high_52w

        # 条件3：ADX ≥ 阈值（趋势动量确认）
        adx_now = _adx(highs, lows, closes, self._adx_period)
        trend_strong = adx_now >= self._adx_min

        # 条件4：计算ATR（止损用）
        atr_now = _atr(highs, lows, closes, self._atr_period)
        atr_valid = atr_now > 0

        if not (is_new_high and is_first_breakout and trend_strong and atr_valid):
            return

        # 日线信号触发 → 等待 1H 入场
        self._pending_entry[symbol] = {
            "signal_price": today_close,
            "signal_date":  self._current_et_date.get(symbol, ""),
            "atr":          atr_now,
            "days_waiting": 0,
        }
        self._pulled_back[symbol] = False

        logger.info(
            "[High52W] 52周新高突破: %s @ %.2f | 52W高=%.2f | ADX=%.1f | ATR(5)=%.2f | 等待1H入场...",
            symbol, today_close, high_52w, adx_now, atr_now,
        )

    # ------------------------------------------------------------------
    # 1H 入场逻辑（回踩 1H EMA 后反弹）
    # ------------------------------------------------------------------

    def _check_1h_entry(self, symbol: str, bar) -> None:
        """检查 1H 回踩入场条件"""
        info = self._pending_entry.get(symbol)
        if info is None:
            return

        # ---- 取消条件 1：等待超时 ----
        if info["days_waiting"] > self._max_entry_wait_days:
            logger.info("[High52W] 信号作废（超时 %d 天）: %s",
                        info["days_waiting"], symbol)
            del self._pending_entry[symbol]
            self._pulled_back.pop(symbol, None)
            return

        # ---- 取消条件 2：价格大幅下跌（跌破取消线）----
        cancel_line = info["signal_price"] * (1 - self._signal_cancel_pct)
        if bar.close < cancel_line:
            logger.info("[High52W] 信号作废（跌破取消线 %.2f）: %s close=%.2f",
                        cancel_line, symbol, bar.close)
            del self._pending_entry[symbol]
            self._pulled_back.pop(symbol, None)
            return

        # ---- 计算 1H EMA ----
        h1_bars = self.bars(symbol)
        if len(h1_bars) < self._h1_ema_period:
            return
        h1_ema = _ema([b.close for b in h1_bars], self._h1_ema_period)

        # ---- 回踩检测：1H 收盘跌破 EMA ----
        if bar.close < h1_ema:
            if not self._pulled_back.get(symbol):
                self._pulled_back[symbol] = True
                logger.debug("[High52W] 1H回踩确认: %s close=%.2f < EMA%d=%.2f",
                             symbol, bar.close, self._h1_ema_period, h1_ema)
            return

        # ---- 入场：已回踩且收盘反弹回 EMA 上方 ----
        if not self._pulled_back.get(symbol):
            return

        # 持仓数再次确认
        if len(self._open_positions) >= self._max_positions:
            logger.debug("[High52W] 持仓已满，放弃入场: %s", symbol)
            return

        atr  = info["atr"]
        stop = bar.close - self._atr_stop_mult * atr

        self._open_positions[symbol] = {
            "side":        OrderSide.BUY,
            "entry_price": bar.close,
            "stop":        stop,       # 初始止损（后续追踪上调）
            "entry_date":  self._current_et_date.get(symbol, ""),
            "hold_days":   0,
        }

        logger.info(
            "[High52W] 1H入场: %s @ %.2f | 初始止损=%.2f | "
            "1H EMA%d=%.2f | 当前持仓: %d/%d",
            symbol, bar.close, stop,
            self._h1_ema_period, h1_ema,
            len(self._open_positions), self._max_positions,
        )

        self.emit_signal(SignalEvent(
            symbol      = symbol,
            side        = OrderSide.BUY,
            strength    = 1.0,
            stop_loss   = stop,
            take_profit = None,        # 无固定止盈，追踪止损出场
            timeframe   = TimeFrame.HOUR1.value,
        ))

        del self._pending_entry[symbol]
        self._pulled_back.pop(symbol, None)

    # ------------------------------------------------------------------
    # 持仓管理：追踪止损（每日收盘更新）
    # ------------------------------------------------------------------

    def _update_trailing_stop(self, symbol: str, history: list) -> None:
        """
        每日收盘时更新追踪止损。
        追踪规则：若 20DMA > 当前止损 → 上调止损至 20DMA（止损只升不降）
        """
        info = self._open_positions.get(symbol)
        if info is None:
            return

        if len(history) < self._trailing_ma_period:
            return

        closes = [b["close"] for b in history]
        ma20 = sum(closes[-self._trailing_ma_period:]) / self._trailing_ma_period

        current_stop = info["stop"]
        if ma20 > current_stop:
            info["stop"] = ma20
            logger.debug("[High52W] 追踪止损上调: %s 止损 %.2f → %.2f（20DMA）",
                         symbol, current_stop, ma20)

    # ------------------------------------------------------------------
    # 1H 出场（止损触发）
    # ------------------------------------------------------------------

    def _check_1h_exit(self, symbol: str, bar) -> None:
        """检查 1H 止损（包括初始止损和追踪止损后的止损位）"""
        info = self._open_positions.get(symbol)
        if info is None:
            return

        pos = self._position.get(symbol, 0)
        if pos == 0:
            return

        if pos > 0 and bar.low <= info["stop"]:
            logger.info("[High52W] 止损: %s low=%.2f ≤ stop=%.2f",
                        symbol, bar.low, info["stop"])
            self._emit_close(symbol, "止损")

    # ------------------------------------------------------------------
    # 日线出场：时间止损
    # ------------------------------------------------------------------

    def _check_daily_time_stop(self, symbol: str) -> None:
        """持仓超过 max_hold_days → 强制平仓"""
        info = self._open_positions.get(symbol)
        if info is None:
            return

        info["hold_days"] = info.get("hold_days", 0) + 1
        hold_days = info["hold_days"]

        if hold_days >= self._max_hold_days:
            logger.info("[High52W] 时间止损: %s 持仓 %d 天 ≥ 上限 %d 天",
                        symbol, hold_days, self._max_hold_days)
            self._emit_close(symbol, "时间止损")

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------

    def _emit_close(self, symbol: str, reason: str) -> None:
        """发出平仓信号，立即清除持仓记录防止同一 bar 内重复触发"""
        self.emit_signal(SignalEvent(
            symbol    = symbol,
            side      = OrderSide.SELL,
            strength  = 1.0,
            strategy  = self.name,
            timeframe = TimeFrame.HOUR1.value,
        ))
        logger.info("[High52W] 平仓: %s | 原因: %s", symbol, reason)
        self._open_positions.pop(symbol, None)


# ===========================================================================
# 指标计算工具函数（纯 Python，无外部依赖）
# ===========================================================================

def _ema(values: list[float], period: int) -> float:
    """计算最新 EMA（指数移动平均）"""
    if not values:
        return 0.0
    if len(values) < period:
        return sum(values) / len(values)
    k   = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for price in values[period:]:
        ema = price * k + ema * (1 - k)
    return ema


def _atr(highs: list[float], lows: list[float], closes: list[float], period: int) -> float:
    """计算最新 ATR（Wilder 平滑）"""
    if len(highs) < period + 1:
        return 0.0
    tr_values: list[float] = []
    for i in range(1, len(highs)):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr_values.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(tr_values) < period:
        return 0.0
    atr = sum(tr_values[:period]) / period
    k   = 1.0 / period
    for tr in tr_values[period:]:
        atr = tr * k + atr * (1 - k)
    return atr


def _adx(highs: list[float], lows: list[float], closes: list[float], period: int) -> float:
    """计算最新 ADX（Wilder 平滑，范围 0~100）"""
    n = len(highs)
    if n < 2 * period + 1:
        return 0.0
    plus_dm:  list[float] = []
    minus_dm: list[float] = []
    tr_list:  list[float] = []
    for i in range(1, n):
        up   = highs[i]   - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up   if (up > down  and up > 0)   else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr_list.append(max(h - l, abs(h - pc), abs(l - pc)))

    atr14 = sum(tr_list[:period])
    pdm14 = sum(plus_dm[:period])
    ndm14 = sum(minus_dm[:period])
    k     = 1.0 / period
    dx_list: list[float] = []

    for i in range(period, len(tr_list)):
        atr14 = atr14 - atr14 * k + tr_list[i]
        pdm14 = pdm14 - pdm14 * k + plus_dm[i]
        ndm14 = ndm14 - ndm14 * k + minus_dm[i]
        pdi   = 100.0 * pdm14 / atr14 if atr14 > 0 else 0.0
        ndi   = 100.0 * ndm14 / atr14 if atr14 > 0 else 0.0
        dx    = 100.0 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) > 0 else 0.0
        dx_list.append(dx)

    if len(dx_list) < period:
        return 0.0
    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = adx * (1 - k) + dx * k
    return adx
