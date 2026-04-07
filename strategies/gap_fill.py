"""
strategies/gap_fill.py — 缺口回补策略（Gap Fill）

核心逻辑：
  1. 开盘时，比较当日开盘价（第一根 9:30 K线的 open）vs 昨日收盘价
  2. 如果缺口 >= min_gap_pct：
     - Gap Up（开盘 > 昨收）→ 做空（预期价格回落填补缺口）
     - Gap Down（开盘 < 昨收）→ 做多（预期价格上涨填补缺口）
  3. 可选 5 分钟流动性确认（confirm_bars > 0 时启用）：
     - 检测到缺口后不立即入场，等待 confirm_bars 根 K 线确认
     - 确认条件（Gap Down 做多为例）：
       a. 当前价 > 开盘价（价格已开始回补方向运动）
       b. 确认期内累计成交量 > vol_confirm_mult × 历史均量（流动性足够）
       c. 可选 imbalance 过滤：(close-low)/(high-low) 判断买卖力度
     - confirm_bars=0 时保持原有行为（立即入场，向后兼容）
  4. 止盈：缺口回补 tp_fill_pct 比例（如 75% → 即回补缺口的 75%）
  5. 止损：缺口方向继续延伸 stop_extend_pct 比例（如 50% → 即缺口大小的 50%）
  6. 时间止损：no_new_entry_after 之后强制平仓（由 BacktestEngine EOD 处理）
  7. 最大缺口过滤：gap_pct > max_gap_pct 时跳过（极端跳空，可能是新闻驱动，回补概率低）

统计支撑：
  - 研究表明约 60-70% 的缺口在 3 个交易日内回补
  - 5 分钟确认可过滤假突破，减少追高入场

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/gap_fill.yaml 读取
"""
from __future__ import annotations

import logging
from datetime import time
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class GapFillStrategy(Strategy):
    """
    缺口回补策略（日内，不跨日持仓）。

    每日状态（per symbol）：
      - _prev_close:      昨日收盘价（从 bar buffer 取最后一根 bar 的 close）
      - _gap_checked:     今日是否已做过缺口检测（只检测一次）
      - _signal_fired:    今日是否已发出信号
      - _open_stop:       当前持仓止损价
      - _open_tp:         当前持仓止盈价
      - _gap_fill_target: 缺口完整填补目标价（用于日志追踪）
      - _pending_gap:     待确认的缺口信息（confirm_bars > 0 时使用）
      - _confirm_count:   确认期已经过的 bar 数
      - _confirm_vol:     确认期累计成交量
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params

        # 动态 name
        _sym = (symbols[0] if symbols else "unknown").lower()
        _tf  = p.get("timeframe", "5min")
        self._name = f"gap_fill_{_sym}_{_tf}"
        self._timeframe_str: str = _tf

        # 缺口判断参数
        self._min_gap_pct: float = p.get("min_gap_pct", 0.3) / 100.0  # 0.3% → 0.003
        self._max_gap_pct: float = p.get("max_gap_pct", 3.0)  / 100.0  # 3.0% → 0.03（过大缺口跳过）

        # 方向过滤：long_only_mode=True 只做缺口向下的多头回补，跳过 Gap Up 做空
        self._long_only: bool = p.get("long_only_mode", False)

        # 止盈：回补缺口的百分比（0.75 → 回补 75%）
        self._tp_fill_pct: float    = p.get("tp_fill_pct", 75.0)  / 100.0

        # 止损：缺口方向继续延伸的百分比（0.5 → 再延伸缺口大小的 50%）
        self._stop_extend_pct: float = p.get("stop_extend_pct", 50.0) / 100.0

        # 交易时间
        _no_entry_str = p.get("no_new_entry_after", "15:00")
        _h, _m = [int(x) for x in _no_entry_str.split(":")]
        self._no_entry_after: time = time(_h, _m)

        # 多日持仓模式：True 时不在 on_session_start 中清空持仓/止损止盈状态
        # 适合跨日等待缺口回补的策略；False（默认）= 日内策略，EOD 强平后重置
        self._allow_overnight: bool = p.get("allow_overnight", False)

        # ---- 5 分钟流动性确认参数（新增）----
        # confirm_bars: 检测到缺口后等待多少根 K 线再确认入场
        #   0 = 禁用确认（原有行为：立即入场）
        #   >0 = 等待确认期（如 5min K线 + confirm_bars=1 → 等1根=5分钟确认）
        self._confirm_bars: int = p.get("confirm_bars", 0)

        # vol_confirm_mult: 确认期成交量 > vol_confirm_mult × 历史均量才入场
        #   0 = 不检查成交量
        self._vol_confirm_mult: float = p.get("vol_confirm_mult", 0.0)

        # imbalance 过滤阈值：(close-low)/(high-low) 用于判断买卖力度
        #   Gap Down 做多时要求 imbalance > 阈值（买盘主导）
        #   Gap Up 做空时要求 imbalance < (1-阈值)（卖盘主导）
        #   0 = 不检查 imbalance
        self._imbalance_threshold: float = p.get("imbalance_threshold", 0.0)

        # 历史均量滚动窗口（用于成交量确认）
        from collections import deque
        self._vol_lookback: int = p.get("vol_lookback", 20)
        self._hist_volumes: dict[str, deque] = {
            s: deque(maxlen=self._vol_lookback) for s in symbols
        }

        # Per-symbol 状态（部分跨日保留，见 _reset_daily）
        self._prev_close:      dict[str, Optional[float]] = {s: None  for s in symbols}
        self._gap_checked:     dict[str, bool]            = {s: False for s in symbols}
        self._signal_fired:    dict[str, bool]            = {s: False for s in symbols}
        self._open_stop:       dict[str, Optional[float]] = {s: None  for s in symbols}
        self._open_tp:         dict[str, Optional[float]] = {s: None  for s in symbols}
        self._gap_fill_target: dict[str, Optional[float]] = {s: None  for s in symbols}

        # 确认期状态（新增）
        self._pending_gap:     dict[str, Optional[dict]]  = {s: None  for s in symbols}
        self._confirm_count:   dict[str, int]             = {s: 0     for s in symbols}
        self._confirm_vol:     dict[str, float]           = {s: 0.0   for s in symbols}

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
        """新交易日开始：先保存昨日收盘价，再重置日内状态"""
        super().on_session_start(date_str)
        # 1. 从 bar buffer 取昨日最后一根 K 线的收盘价
        #    此时 buffer 中还是昨日的数据（今日第一根 bar 还未推入）
        for s in self.symbols:
            buf = list(self._bar_buffer[s])
            if buf:
                self._prev_close[s] = buf[-1].close
            else:
                self._prev_close[s] = None
        # 2. 重置日内状态
        self._reset_daily()
        logger.info(
            "[%s] 新交易日: %s | min_gap=%.1f%% max_gap=%.1f%% tp_fill=%.0f%% stop_ext=%.0f%%",
            self.name, date_str,
            self._min_gap_pct * 100, self._max_gap_pct * 100,
            self._tp_fill_pct * 100, self._stop_extend_pct * 100,
        )

    # ------------------------------------------------------------------
    # 核心逻辑
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 K 线"""
        bar_et   = bar.timestamp.astimezone(ET)
        bar_time = bar_et.time()

        # 盘前忽略
        if bar_time < time(9, 30):
            return

        # 记录每根 bar 的成交量到历史窗口（用于确认期成交量对比）
        if bar.volume > 0:
            self._hist_volumes[symbol].append(bar.volume)

        # 有持仓时检查止损/止盈
        if self.has_position(symbol):
            self._check_exit(symbol, bar)
            return

        # 今日已发信号
        if self._signal_fired.get(symbol):
            return

        # 超过不开仓时间
        if bar_time >= self._no_entry_after:
            # 超时 → 取消待确认的缺口
            if self._pending_gap.get(symbol):
                logger.info("[%s] %s 确认期超时，取消待确认缺口", self.name, symbol)
                self._pending_gap[symbol] = None
            return

        # 没有昨日收盘价（第一个交易日）
        if self._prev_close.get(symbol) is None:
            return

        # 有待确认缺口 → 检查确认条件
        if self._pending_gap.get(symbol) is not None:
            self._check_confirmation(symbol, bar)
            return

        # 在今日第一根 9:30 K 线上检测缺口（只检测一次）
        if not self._gap_checked.get(symbol):
            self._gap_checked[symbol] = True
            self._check_gap_and_enter(symbol, bar)

    def _check_gap_and_enter(self, symbol: str, bar) -> None:
        """检测缺口，立即入场或进入确认等待期"""
        prev_close  = self._prev_close[symbol]
        open_price  = bar.open  # 今日开盘价（第一根 9:30 K线的开盘价）

        gap         = open_price - prev_close
        gap_pct     = gap / prev_close

        # 缺口太小：不操作
        if abs(gap_pct) < self._min_gap_pct:
            logger.info(
                "[%s] %s 缺口过小跳过: open=%.2f prev_close=%.2f gap=%.2f%%（需 ≥ %.1f%%）",
                self.name, symbol, open_price, prev_close, gap_pct * 100, self._min_gap_pct * 100,
            )
            return

        # 缺口太大：可能是新闻/财报驱动，回补概率低，跳过
        if abs(gap_pct) > self._max_gap_pct:
            logger.info(
                "[%s] %s 缺口过大跳过: open=%.2f prev_close=%.2f gap=%.2f%%（上限 %.1f%%）",
                self.name, symbol, open_price, prev_close, gap_pct * 100, self._max_gap_pct * 100,
            )
            return

        # 方向过滤
        if gap_pct > 0 and self._long_only:
            logger.info("[%s] %s Gap Up 被 long_only_mode 过滤 (%.2f%%)", self.name, symbol, gap_pct * 100)
            return

        gap_size = abs(gap)

        # 计算止损止盈（无论立即入场还是延迟入场都需要）
        if gap_pct > 0:
            side       = OrderSide.SELL
            tp_price   = open_price - gap_size * self._tp_fill_pct
            stop_price = open_price + gap_size * self._stop_extend_pct
            fill_target = prev_close
            direction_str = "缺口向上（Gap Up）→ 做空"
        else:
            side       = OrderSide.BUY
            tp_price   = open_price + gap_size * self._tp_fill_pct
            stop_price = open_price - gap_size * self._stop_extend_pct
            fill_target = prev_close
            direction_str = "缺口向下（Gap Down）→ 做多"

        rr_ratio = self._tp_fill_pct / self._stop_extend_pct

        # ---- 确认模式 vs 立即入场 ----
        if self._confirm_bars > 0:
            # 进入确认等待期：不立即入场
            self._pending_gap[symbol] = {
                "side": side,
                "open_price": open_price,
                "gap_pct": gap_pct,
                "gap_size": gap_size,
                "tp_price": tp_price,
                "stop_price": stop_price,
                "fill_target": fill_target,
                "direction_str": direction_str,
                "rr_ratio": rr_ratio,
            }
            self._confirm_count[symbol] = 0
            self._confirm_vol[symbol] = 0.0
            logger.info(
                "[%s] %s %s | gap=%.2f%% | 进入确认等待（需 %d 根bar确认）",
                self.name, symbol, direction_str, gap_pct * 100, self._confirm_bars,
            )
        else:
            # 立即入场（原有行为）
            self._fire_entry(symbol, bar.close, side, stop_price, tp_price,
                             fill_target, direction_str, gap_pct, rr_ratio)

    def _check_confirmation(self, symbol: str, bar) -> None:
        """确认期：检查流动性确认条件是否满足"""
        pending = self._pending_gap[symbol]
        if pending is None:
            return

        self._confirm_count[symbol] += 1
        self._confirm_vol[symbol] += bar.volume

        # 还没到确认期末尾，继续等待
        if self._confirm_count[symbol] < self._confirm_bars:
            return

        # ---- 确认期结束，检查条件 ----
        side = pending["side"]
        open_price = pending["open_price"]
        confirmed = True
        reject_reason = ""

        # 条件 1：价格已开始回补方向运动
        if side == OrderSide.BUY:
            # Gap Down 做多：当前价应 > 开盘价（价格开始上涨回补）
            if bar.close <= open_price:
                confirmed = False
                reject_reason = f"价格未回升: close={bar.close:.2f} <= open={open_price:.2f}"
        else:
            # Gap Up 做空：当前价应 < 开盘价（价格开始下跌回补）
            if bar.close >= open_price:
                confirmed = False
                reject_reason = f"价格未回落: close={bar.close:.2f} >= open={open_price:.2f}"

        # 条件 2：成交量确认（如果启用）
        if confirmed and self._vol_confirm_mult > 0:
            hist_vols = list(self._hist_volumes[symbol])
            if len(hist_vols) >= 5:
                # 排除确认期本身的 bar，取之前的历史均量
                pre_confirm = hist_vols[:-self._confirm_bars] if len(hist_vols) > self._confirm_bars else hist_vols
                avg_vol = sum(pre_confirm) / max(len(pre_confirm), 1)
                if avg_vol > 0:
                    vol_ratio = self._confirm_vol[symbol] / self._confirm_bars / avg_vol
                    if vol_ratio < self._vol_confirm_mult:
                        confirmed = False
                        reject_reason = f"成交量不足: ratio={vol_ratio:.2f} < {self._vol_confirm_mult:.1f}"

        # 条件 3：Imbalance 过滤（如果启用）
        if confirmed and self._imbalance_threshold > 0 and (bar.high - bar.low) > 0:
            imbalance = (bar.close - bar.low) / (bar.high - bar.low)
            if side == OrderSide.BUY and imbalance < self._imbalance_threshold:
                confirmed = False
                reject_reason = f"买盘不足: imbalance={imbalance:.2f} < {self._imbalance_threshold:.2f}"
            elif side == OrderSide.SELL and imbalance > (1 - self._imbalance_threshold):
                confirmed = False
                reject_reason = f"卖盘不足: imbalance={imbalance:.2f} > {1 - self._imbalance_threshold:.2f}"

        # ---- 确认结果 ----
        self._pending_gap[symbol] = None  # 无论通过与否，确认期结束

        if confirmed:
            logger.info(
                "[%s] %s 流动性确认通过 | %d 根bar后入场",
                self.name, symbol, self._confirm_bars,
            )
            # 用当前 bar 价格入场（而非开盘价）
            self._fire_entry(
                symbol, bar.close, side,
                pending["stop_price"], pending["tp_price"],
                pending["fill_target"], pending["direction_str"],
                pending["gap_pct"], pending["rr_ratio"],
            )
        else:
            logger.info(
                "[%s] %s 流动性确认失败，放弃入场: %s",
                self.name, symbol, reject_reason,
            )

    def _fire_entry(self, symbol: str, entry_price: float, side: OrderSide,
                    stop_price: float, tp_price: float, fill_target: float,
                    direction_str: str, gap_pct: float, rr_ratio: float) -> None:
        """发出入场信号（立即入场或确认后入场共用）"""
        logger.info(
            "[%s] %s %s | gap=%.2f%% | entry=%.2f tp=%.2f stop=%.2f | R:R=%.2f",
            self.name, symbol, direction_str,
            gap_pct * 100, entry_price, tp_price, stop_price, rr_ratio,
        )

        # 保存止损止盈
        self._open_stop[symbol]       = stop_price
        self._open_tp[symbol]         = tp_price
        self._gap_fill_target[symbol] = fill_target

        signal = SignalEvent(
            symbol      = symbol,
            side        = side,
            strength    = 1.0,
            strategy    = self.name,
            stop_loss   = stop_price,
            take_profit = tp_price,
            timeframe   = self._timeframe_str,
        )
        self.emit_signal(signal)
        self._signal_fired[symbol] = True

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

    def _reset_daily(self) -> None:
        """重置日内状态（注意：_prev_close 在此方法调用前已保存，不在此重置）

        日内模式（allow_overnight=False）：完全重置，EOD 强平不触发 on_fill()
        多日模式（allow_overnight=True）：只重置缺口检测标志，保留持仓/止损止盈状态
        """
        # 每日必须重置：允许检测新缺口（若未持仓）
        self._gap_checked  = {s: False for s in self.symbols}
        self._signal_fired = {s: False for s in self.symbols}

        # 确认期状态每日重置
        self._pending_gap   = {s: None for s in self.symbols}
        self._confirm_count = {s: 0    for s in self.symbols}
        self._confirm_vol   = {s: 0.0  for s in self.symbols}

        if not self._allow_overnight:
            # 日内模式：EOD 强平后，策略不会收到 on_fill() 通知，手动清零
            self._open_stop       = {s: None for s in self.symbols}
            self._open_tp         = {s: None for s in self.symbols}
            self._gap_fill_target = {s: None for s in self.symbols}
            for s in self.symbols:
                self._position[s] = 0
        # 多日模式：_open_stop / _open_tp / _position 跨日保留，等待触发后自然清零
