"""
strategies/trend_momentum.py — 趋势动量策略（多时框架：日线信号 + 1H 择机入场）

核心逻辑（两阶段）：
  阶段一 · 日线信号（每日收盘后触发）：
    1. 接收 1H K线，内部聚合成日线 OHLCV
    2. EMA(fast) 金叉 EMA(slow) + ADX ≥ adx_min + 收盘 > EMA(trend)
    3. 条件满足 → 标记 _pending_entry（等待 1H 入场）

  阶段二 · 1H 择机入场（回踩 1H EMA 反弹）：
    - 日线信号触发后，等待 1H 价格回踩 1H EMA20
    - 回踩后 1H 收盘回到 EMA20 上方 → 入场
    - 取消条件：超过 max_entry_wait_days 或价格跌破取消线

  出场（多级）：
    - 1H 级：止损 / 止盈（日线 ATR 计算，不被 1H 波动扫掉）
    - 日线级：EMA 死叉 / 持仓超过 max_hold_days 天

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/trend_momentum.yaml 读取
  - 不在 on_session_start() 中重置 _position（跨日持仓保留）
"""
from __future__ import annotations

import logging
from datetime import timezone
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class TrendMomentumStrategy(Strategy):
    """
    趋势动量策略（多时框架版本）。

    数据流：1H K线（由 HistoricalDataHandler 推送）
    日线信号：策略内部聚合 1H→日线，计算 EMA/ADX
    入场时机：1H 回踩 EMA20 反弹（比日线收盘价买得更低）
    持仓管理：止损/止盈（日线 ATR），时间止损，EMA 死叉

    关键状态（跨日保留，不在 on_session_start 重置）：
      _daily_accumulator  : 当日 1H 聚合中的 OHLCV
      _daily_bars_history : 已完成的日线 Bar 列表（用于日线指标计算）
      _pending_entry      : symbol → 待入场信号信息
      _pulled_back        : symbol → 是否已触及 1H EMA 回踩
      _open_positions     : symbol → 持仓详情
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params

        # 动态 name
        _n = len(symbols)
        self._name = f"trend_momentum_{_n}stocks_1h"

        # ---- 日线指标参数 ----
        self._ema_fast:        int   = p.get("ema_fast", 8)
        self._ema_slow:        int   = p.get("ema_slow", 21)
        self._ema_trend:       int   = p.get("ema_trend_filter", 50)
        self._adx_period:      int   = p.get("adx_period", 14)
        self._adx_min:         float = p.get("adx_min", 20.0)
        self._min_daily_bars:  int   = p.get("min_daily_bars_required", 60)

        # ---- 出场参数（日线 ATR）----
        self._atr_period:      int   = p.get("atr_period", 14)
        self._atr_stop_mult:   float = p.get("atr_stop_mult", 1.5)
        self._atr_tp_mult:     float = p.get("atr_tp_mult", 3.0)
        self._max_hold_days:   int   = p.get("max_hold_days", 10)

        # ---- 部分止盈 + 追踪止损参数 ----
        # 部分止盈：在 TP1 平掉一半仓位，然后把止损移到保本位
        self._partial_tp_enabled: bool  = p.get("partial_tp_enabled", False)
        self._partial_tp_mult:    float = p.get("partial_tp_mult", 1.5)  # TP1 = entry + mult*ATR
        self._partial_close_pct:  float = p.get("partial_close_pct", 0.5)  # 平仓比例 50%
        # 追踪止损：独立激活（不依赖部分止盈），激活后止损跟随最高价上移
        self._trailing_enabled:   bool  = p.get("trailing_stop_enabled", False)
        # trail_activate_mult: 盈利达到此ATR倍数时激活追踪止损（0 = 入场立刻激活）
        self._trail_activate_mult: float = p.get("trail_activate_mult", 1.0)
        self._trail_atr_mult:     float = p.get("trail_atr_mult", 1.0)  # 追踪距离 = trail_atr_mult*ATR

        # ---- 部分止盈 + 追踪止损运行时状态（每标的独立）----
        # symbol → bool: 是否已触发部分止盈
        self._partial_closed:   dict[str, bool]  = {}
        # symbol → bool: 追踪止损是否已激活
        self._trailing_active:  dict[str, bool]  = {}
        # symbol → float: 持仓期间见过的最高价（用于追踪止损）
        self._peak_price:       dict[str, float] = {}

        # ---- 1H 入场参数 ----
        self._h1_ema_period:       int   = p.get("h1_ema_period", 20)
        self._max_entry_wait_days: int   = p.get("max_entry_wait_days", 2)
        self._signal_cancel_pct:   float = p.get("signal_cancel_pct", 0.02)

        # ---- 组合限制 ----
        self._max_positions: int = p.get("max_open_positions", 5)

        # ---- 市场状态过滤（MarketRegimeClassifier）----
        # regime_daily_map: {date_str: regime_str}，由 run_live.py / run_backtest.py 注入
        # skip_regimes: 这些市场状态下不开新仓（趋势策略在熊市/恐慌时停止买入）
        self._regime_daily_map:   dict[str, str] = p.get("regime_daily_map", {})
        self._regime_skip_regimes: list[str]     = p.get(
            "regime_skip_regimes",
            ["TRENDING_DOWN", "PANIC"],  # 下跌趋势和恐慌：不开多头新仓
        )
        self._regime_skip_today: bool = False

        # ---- 日线聚合状态（每标的独立）----
        # 当日正在积累的 OHLCV
        self._daily_accumulator: dict[str, dict] = {s: {} for s in symbols}
        # 已完成的日线 Bar（字典列表，含 open/high/low/close/volume）
        self._daily_bars_history: dict[str, list] = {s: [] for s in symbols}
        # 每个标的当前追踪的日期字符串（ET，格式 "YYYY-MM-DD"）
        self._current_et_date: dict[str, Optional[str]] = {s: None for s in symbols}

        # ---- 待入场信号 ----
        # symbol → {signal_price, signal_date, atr, days_waiting}
        self._pending_entry: dict[str, dict] = {}
        # symbol → 是否已完成 1H EMA 回踩
        self._pulled_back: dict[str, bool] = {}

        # ---- 跨日持仓 ----
        # symbol → {side, entry_price, stop, tp, entry_date, hold_days}
        self._open_positions: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # Strategy 接口实现
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)   # 更新 1H K线缓冲（供 bars() 方法读取）
        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue
            self._process_bar(symbol, bar)

    def on_session_start(self, date_str: str) -> None:
        """
        每日开盘前触发。
        只重置日交易计数（调用 super()），不清零持仓。
        同时对所有待入场信号推进等待天数。
        """
        super().on_session_start(date_str)  # 仅重置 _trade_count_today

        # 市场状态过滤：TRENDING_DOWN / PANIC 时不开新多头仓
        self._regime_skip_today = False
        if self._regime_daily_map:
            regime = self._regime_daily_map.get(date_str)
            if regime and regime in self._regime_skip_regimes:
                self._regime_skip_today = True
                logger.info(
                    "[TrendMomentum] 市场状态过滤: %s 前日状态=%s，趋势策略今日不开新仓",
                    date_str, regime,
                )

        # 新的一天开始：所有待入场信号等待天数 +1
        for info in self._pending_entry.values():
            info["days_waiting"] = info.get("days_waiting", 0) + 1

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """成交回调：更新 _position；全平时清除持仓记录"""
        super().on_fill(symbol, side, quantity)
        if not self.has_position(symbol):
            # 完全平仓：清除所有状态
            self._open_positions.pop(symbol, None)
            self._partial_closed.pop(symbol, None)
            self._trailing_active.pop(symbol, None)
            self._peak_price.pop(symbol, None)

    # ------------------------------------------------------------------
    # 主处理流程
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 1H K线"""
        try:
            bar_et = bar.timestamp.astimezone(ET)
        except (AttributeError, TypeError):
            # 无时区信息时，假设为 ET 本地时间
            bar_et = bar.timestamp
        bar_date = bar_et.strftime("%Y-%m-%d")

        # 检测新交易日：触发日线分析
        if self._current_et_date.get(symbol) != bar_date:
            self._on_daily_bar_complete(symbol)              # 完成前一日日线
            self._current_et_date[symbol] = bar_date
            self._update_accumulator(symbol, bar, new_day=True)
        else:
            self._update_accumulator(symbol, bar, new_day=False)

        # ---- 出场优先：持仓中检查 1H 止损/止盈 ----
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
            acc["high"]   = max(acc["high"],  bar.high)
            acc["low"]    = min(acc["low"],   bar.low)
            acc["close"]  = bar.close
            acc["volume"] += bar.volume

    def _on_daily_bar_complete(self, symbol: str) -> None:
        """
        前一交易日收盘：
          1. 将聚合好的日线 Bar 存入历史
          2. 若有持仓 → 检查日线出场条件（EMA 死叉 / 时间止损）
          3. 无持仓且无待入场信号 → 运行日线入场信号分析
        """
        acc = self._daily_accumulator.get(symbol, {})
        if not acc:
            return

        # 存入日线历史
        self._daily_bars_history[symbol].append({
            "open":   acc["open"],
            "high":   acc["high"],
            "low":    acc["low"],
            "close":  acc["close"],
            "volume": acc["volume"],
        })

        history = self._daily_bars_history[symbol]

        # 预热未完成
        if len(history) < self._min_daily_bars:
            return

        # 已有持仓 → 检查日线出场
        if self.has_position(symbol):
            self._check_daily_exit(symbol, history)
            return

        # 有待入场信号 → 不重复生成
        if symbol in self._pending_entry:
            return

        # 持仓数已满 → 不新开
        if len(self._open_positions) >= self._max_positions:
            return

        # 市场状态过滤 → 不新开（已有持仓继续正常管理）
        if self._regime_skip_today:
            return

        # 运行日线入场信号分析
        self._check_daily_entry_signal(symbol, history)

    # ------------------------------------------------------------------
    # 日线信号分析
    # ------------------------------------------------------------------

    def _check_daily_entry_signal(self, symbol: str, history: list) -> None:
        """检查日线入场条件（金叉 + ADX + 趋势过滤）"""
        closes = [b["close"] for b in history]
        highs  = [b["high"]  for b in history]
        lows   = [b["low"]   for b in history]

        ema_fast_now  = _ema(closes,       self._ema_fast)
        ema_slow_now  = _ema(closes,       self._ema_slow)
        ema_trend_now = _ema(closes,       self._ema_trend)
        atr_now       = _atr(highs, lows, closes, self._atr_period)
        adx_now       = _adx(highs, lows, closes, self._adx_period)

        ema_fast_prev = _ema(closes[:-1], self._ema_fast)
        ema_slow_prev = _ema(closes[:-1], self._ema_slow)

        golden_cross  = (ema_fast_prev <= ema_slow_prev) and (ema_fast_now > ema_slow_now)
        trend_strong  = adx_now >= self._adx_min
        above_trend   = closes[-1] > ema_trend_now
        atr_valid     = atr_now > 0

        if not (golden_cross and trend_strong and above_trend and atr_valid):
            return

        # 日线信号触发 → 挂单等待 1H 入场
        signal_price = closes[-1]
        self._pending_entry[symbol] = {
            "signal_price": signal_price,
            "signal_date":  self._current_et_date.get(symbol, ""),
            "atr":          atr_now,
            "days_waiting": 0,
        }
        self._pulled_back[symbol] = False

        logger.info(
            "[TrendMomentum] 日线信号触发: %s @ %.2f | "
            "EMA%d=%.2f > EMA%d=%.2f | ADX=%.1f | ATR=%.2f | 等待1H入场...",
            symbol, signal_price,
            self._ema_fast, ema_fast_now, self._ema_slow, ema_slow_now,
            adx_now, atr_now,
        )

    # ------------------------------------------------------------------
    # 1H 入场逻辑（回踩 1H EMA 后反弹）
    # ------------------------------------------------------------------

    def _check_1h_entry(self, symbol: str, bar) -> None:
        """检查 1H 回踩入场条件"""
        info = self._pending_entry.get(symbol)
        if info is None:
            return

        # ---- 市场状态过滤：今日不入场（pending 信号保留，等待好的市场状态）----
        if self._regime_skip_today:
            return

        # ---- 取消条件 1：等待超时 ----
        if info["days_waiting"] > self._max_entry_wait_days:
            logger.info("[TrendMomentum] 信号作废（超时 %d 天）: %s",
                        info["days_waiting"], symbol)
            del self._pending_entry[symbol]
            self._pulled_back.pop(symbol, None)
            return

        # ---- 取消条件 2：价格大幅下跌 ----
        cancel_line = info["signal_price"] * (1 - self._signal_cancel_pct)
        if bar.close < cancel_line:
            logger.info("[TrendMomentum] 信号作废（跌破取消线 %.2f）: %s close=%.2f",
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
                logger.debug("[TrendMomentum] 1H回踩确认: %s close=%.2f < EMA%d=%.2f",
                             symbol, bar.close, self._h1_ema_period, h1_ema)
            return

        # ---- 入场：已回踩且收盘反弹回 EMA 上方 ----
        if not self._pulled_back.get(symbol):
            return

        # 持仓数再次确认（其他标的可能在同一时刻入场）
        if len(self._open_positions) >= self._max_positions:
            logger.debug("[TrendMomentum] 持仓已满，放弃入场: %s", symbol)
            return

        atr   = info["atr"]
        stop  = bar.close - self._atr_stop_mult * atr
        tp    = bar.close + self._atr_tp_mult   * atr

        self._open_positions[symbol] = {
            "side":        OrderSide.BUY,
            "entry_price": bar.close,
            "atr":         atr,
            "stop":        stop,
            "tp":          tp,
            "entry_date":  self._current_et_date.get(symbol, ""),
            "hold_days":   0,
        }
        # 初始化追踪止损状态
        self._partial_closed[symbol]  = False
        self._trailing_active[symbol] = False
        self._peak_price[symbol]      = bar.close

        logger.info(
            "[TrendMomentum] 1H入场: %s @ %.2f | stop=%.2f tp=%.2f | "
            "1H EMA%d=%.2f | 当前持仓: %d/%d",
            symbol, bar.close, stop, tp,
            self._h1_ema_period, h1_ema,
            len(self._open_positions), self._max_positions,
        )

        self.emit_signal(SignalEvent(
            symbol      = symbol,
            side        = OrderSide.BUY,
            strength    = 1.0,
            stop_loss   = stop,
            take_profit = tp,
            timeframe   = TimeFrame.HOUR1.value,
        ))

        del self._pending_entry[symbol]
        self._pulled_back.pop(symbol, None)

    # ------------------------------------------------------------------
    # 1H 出场（止损 / 止盈）
    # ------------------------------------------------------------------

    def _check_1h_exit(self, symbol: str, bar) -> None:
        """
        检查 1H 止损 / 止盈。

        出场优先级（从高到低）：
          1. 止损线被触穿 → 全平（含追踪止损）
          2. 部分止盈（TP1）→ 平掉一半，止损移到保本位，剩余启用追踪止损
          3. 全仓止盈（TP full）→ 全平
        """
        info = self._open_positions.get(symbol)
        if info is None:
            return

        pos = self._position.get(symbol, 0)
        if pos == 0:
            return

        if pos <= 0:
            return  # 当前只做多

        # 更新最高价（追踪止损基准）
        self._peak_price[symbol] = max(self._peak_price.get(symbol, bar.close), bar.high)

        # ---- 追踪止损：独立激活 + 动态上移止损 ----
        if self._trailing_enabled:
            atr          = info.get("atr", 0)
            entry        = info["entry_price"]
            activate_lvl = entry + self._trail_activate_mult * atr
            # 激活条件：价格曾达到激活门槛（trail_activate_mult * ATR 以上）
            if not self._trailing_active.get(symbol) and self._peak_price[symbol] >= activate_lvl:
                self._trailing_active[symbol] = True
                logger.info("[TrendMomentum] 追踪止损激活: %s peak=%.2f ≥ activate=%.2f",
                            symbol, self._peak_price[symbol], activate_lvl)
            if self._trailing_active.get(symbol):
                trail_stop = self._peak_price[symbol] - self._trail_atr_mult * atr
                # 止损只能上移，不能下移
                if trail_stop > info["stop"]:
                    info["stop"] = trail_stop
                    logger.debug("[TrendMomentum] 追踪止损上移: %s stop → %.2f (peak=%.2f)",
                                 symbol, trail_stop, self._peak_price[symbol])

        # ---- 1. 止损线触穿 → 全平 ----
        if bar.low <= info["stop"]:
            reason = "追踪止损" if (self._trailing_enabled and self._partial_closed.get(symbol)) else "止损"
            logger.info("[TrendMomentum] %s: %s low=%.2f ≤ stop=%.2f",
                        reason, symbol, bar.low, info["stop"])
            self._emit_close(symbol, reason)
            return

        # ---- 2. 部分止盈 TP1 → 平一半，移止损至保本 ----
        if self._partial_tp_enabled and not self._partial_closed.get(symbol):
            atr  = info.get("atr", 0)
            tp1  = info["entry_price"] + self._partial_tp_mult * atr
            if bar.high >= tp1:
                close_qty = max(1, pos // 2)
                logger.info(
                    "[TrendMomentum] 部分止盈 TP1: %s high=%.2f ≥ tp1=%.2f | 平仓 %d/%d 手",
                    symbol, bar.high, tp1, close_qty, pos,
                )
                self.emit_signal(SignalEvent(
                    symbol      = symbol,
                    side        = OrderSide.SELL,
                    strength    = 1.0,
                    close_qty   = close_qty,
                    timeframe   = TimeFrame.HOUR1.value,
                ))
                self._partial_closed[symbol] = True
                # 移止损到保本位（entry price）
                info["stop"] = info["entry_price"]
                logger.info("[TrendMomentum] 止损移至保本: %s stop → %.2f",
                            symbol, info["entry_price"])
                return

        # ---- 3. 全仓止盈 TP full ----
        if bar.high >= info["tp"]:
            logger.info("[TrendMomentum] 全仓止盈: %s high=%.2f ≥ tp=%.2f",
                        symbol, bar.high, info["tp"])
            self._emit_close(symbol, "止盈")

    # ------------------------------------------------------------------
    # 日线出场（EMA 死叉 / 时间止损）
    # ------------------------------------------------------------------

    def _check_daily_exit(self, symbol: str, history: list) -> None:
        """
        日线出场检查（每日收盘时触发）。
        持仓天数 +1，检查时间止损和 EMA 死叉。
        """
        info = self._open_positions.get(symbol)
        if info is None:
            return

        info["hold_days"] = info.get("hold_days", 0) + 1
        hold_days = info["hold_days"]

        # 时间止损
        if hold_days >= self._max_hold_days:
            logger.info("[TrendMomentum] 时间止损: %s 持仓 %d 天 ≥ 上限 %d 天",
                        symbol, hold_days, self._max_hold_days)
            self._emit_close(symbol, "时间止损")
            return

        # EMA 死叉（日线快线跌破慢线）
        closes    = [b["close"] for b in history]
        ema_fast  = _ema(closes, self._ema_fast)
        ema_slow  = _ema(closes, self._ema_slow)
        if ema_fast < ema_slow:
            logger.info("[TrendMomentum] EMA死叉平仓: %s EMA%d=%.2f < EMA%d=%.2f | 持仓%d天",
                        symbol, self._ema_fast, ema_fast, self._ema_slow, ema_slow, hold_days)
            self._emit_close(symbol, "EMA死叉")

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------

    def _emit_close(self, symbol: str, reason: str) -> None:
        """发出全仓平仓信号，并立即清除持仓记录防止同一 bar 内重复触发"""
        signal = SignalEvent(
            symbol    = symbol,
            side      = OrderSide.SELL,
            strength  = 1.0,
            strategy  = self.name,
            timeframe = TimeFrame.HOUR1.value,
            # close_qty = None → RiskManager 全平
        )
        self.emit_signal(signal)
        logger.info("[TrendMomentum] 平仓: %s | 原因: %s", symbol, reason)
        # 立即移除持仓记录，防止日线出场和1H出场在同一 bar 内重复发信号
        self._open_positions.pop(symbol, None)
        self._partial_closed.pop(symbol, None)
        self._trailing_active.pop(symbol, None)
        self._peak_price.pop(symbol, None)


# ===========================================================================
# 指标计算工具函数（纯 Python，无外部依赖）
# 计算对象：closes/highs/lows 列表的最新值
# ===========================================================================

def _ema(values: list[float], period: int) -> float:
    """
    计算最新 EMA（指数移动平均）。
    multiplier = 2 / (period + 1)
    数据不足 period 时回落到简单均值。
    """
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
    """
    计算最新 ATR（Wilder 平滑）。
    TR = max(high-low, |high-prev_close|, |low-prev_close|)
    """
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
    """
    计算最新 ADX（Wilder 平滑，范围 0~100）。
    需要至少 2×period+1 根数据。
    """
    n = len(highs)
    if n < 2 * period + 1:
        return 0.0
    plus_dm:  list[float] = []
    minus_dm: list[float] = []
    tr_list:  list[float] = []
    for i in range(1, n):
        up   = highs[i]  - highs[i - 1]
        down = lows[i-1] - lows[i]
        plus_dm.append(up   if (up > down   and up > 0)   else 0.0)
        minus_dm.append(down if (down > up  and down > 0) else 0.0)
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
