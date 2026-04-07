"""
strategies/vrs.py — 波动率状态切换策略（Volatility Regime Switching, VRS）

核心逻辑：
  根据1H ATR% 在历史滚动窗口中的分位数位置，将市场状态分为三种：
    State 0（低波动）→ 通道突破 + 趋势跟踪
    State 1（中波动）→ RSI 均值回归
    State 2（高波动）→ K 线幅度反转（逆势入场）

  趋势过滤（long_only）：只在 close > EMA(trend_ema_period) 时做多

状态判断：
  - ATR% = ATR(atr_period) / close × 100（衡量每根K线的相对波动幅度）
  - rolling 窗口(vol_state_lookback)内历史 ATR% 的 33/66 分位数作为动态阈值
  - ATR% < 33rd → State 0（低波动）
  - 33rd ≤ ATR% < 66th → State 1（中波动）
  - ATR% ≥ 66th → State 2（高波动）

参数来源：
  config/strategies/vrs.yaml → symbol_params[symbol][state0/1/2]
  每 6 个月刷新：python research/run_vrs_tune.py --mode main

架构规则（不可违反）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()
  - 所有参数从 YAML 读取，代码零硬编码
  - 回测和实盘共用同一套代码（只换 DataHandler + ExecutionHandler）
"""
from __future__ import annotations

import logging
from collections import deque
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class VolatilityRegimeSwitchingStrategy(Strategy):
    """
    波动率状态切换策略（VRS）。

    数据流：1H K线（stocks_data.db）
    多标的：每只标的独立计算状态 + 独立持仓管理
    方向：long_only（close > EMA50 时才入场）

    关键状态（跨 bar 保持，不在 on_session_start 重置）：
      _atr_pct_history    : symbol → deque，滚动 ATR% 历史（用于分位数计算）
      _open_positions     : symbol → 持仓详情
      _bars_in_trade      : symbol → 当前持仓 K 线数
      _rsi_buf            : symbol → RSI 计算所需的收盘价缓冲
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)
        p = params

        n = len(symbols)
        self._name = f"vrs_{n}stocks_1h"

        # ── 状态分类参数 ──────────────────────────────────────────────────────
        self._vol_state_lookback: int   = p.get("vol_state_lookback", 315)
        self._atr_period:         int   = p.get("atr_period", 5)
        self._trend_ema_period:   int   = p.get("trend_ema_period", 50)

        # 预热所需最少 K 线数（能计算分位数阈值）
        self._min_bars_required:  int   = p.get("min_bars_required",
                                                  self._vol_state_lookback + 20)

        # ── 资金管理 ──────────────────────────────────────────────────────────
        self._risk_per_trade_pct: float = p.get("risk_per_trade_pct", 0.02)
        self._max_positions:      int   = p.get("max_open_positions", 3)

        # ── 每标的参数（从 YAML symbol_params 读取）──────────────────────────
        # symbol_params[symbol] = {
        #   "state0": {n_entry, n_exit, atr_multiplier, rr_ratio, max_bars_in_trade},
        #   "state1": {rsi_period, rsi_low, rsi_high, atr_multiplier, rr_ratio, max_bars_in_trade},
        #   "state2": {entry_threshold, exit_threshold, atr_multiplier, rr_ratio, max_bars_in_trade},
        # }
        raw_sym_params: dict = p.get("symbol_params", {})
        # 用默认参数填充缺失字段
        default_s0 = p.get("default_state0", {})
        default_s1 = p.get("default_state1", {})
        default_s2 = p.get("default_state2", {})
        self._sym_params: dict[str, dict] = {}
        for sym in symbols:
            raw = raw_sym_params.get(sym, {}) or {}
            sym_p: dict = {}
            for state_key, default in (
                ("state0", _DEFAULT_STATE0),
                ("state1", _DEFAULT_STATE1),
                ("state2", _DEFAULT_STATE2),
            ):
                raw_state = raw.get(state_key, {})
                if raw_state is None:
                    # YAML 中显式设为 null（~）→ 该 state 禁用
                    sym_p[state_key] = None
                else:
                    extra = p.get(f"default_{state_key}", {})
                    sym_p[state_key] = {**default, **extra, **(raw_state or {})}
            self._sym_params[sym] = sym_p

        # ── 滚动 ATR% 历史（状态分类用）──────────────────────────────────────
        self._atr_pct_history: dict[str, deque] = {
            s: deque(maxlen=self._vol_state_lookback + 50)
            for s in symbols
        }

        # ── 持仓管理 ──────────────────────────────────────────────────────────
        # symbol → {side, entry_price, stop, tp, state, params, bars_in_trade}
        self._open_positions: dict[str, dict] = {}

        # ── RSI 计算缓冲（各标的独立）────────────────────────────────────────
        # 每个标的最多存 rsi_period+50 根收盘价（足够计算RSI）
        _max_rsi = max(
            self._sym_params[s]["state1"].get("rsi_period", 7) + 30
            for s in symbols
        )
        self._rsi_buf: dict[str, deque] = {
            s: deque(maxlen=_max_rsi + 10) for s in symbols
        }

        # ── 当前 ET 日期（检测新交易日）──────────────────────────────────────
        self._current_et_date: dict[str, Optional[str]] = {s: None for s in symbols}

    # ─────────────────────────────────────────────────────────────────────────
    # Strategy 接口
    # ─────────────────────────────────────────────────────────────────────────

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
        """每日开盘前触发。只重置交易计数，不清零持仓（跨日波段）。"""
        super().on_session_start(date_str)

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """成交回调：全平后清除持仓记录。"""
        super().on_fill(symbol, side, quantity)
        if not self.has_position(symbol):
            self._open_positions.pop(symbol, None)

    # ─────────────────────────────────────────────────────────────────────────
    # 主处理流程
    # ─────────────────────────────────────────────────────────────────────────

    def _process_bar(self, symbol: str, bar) -> None:
        """处理单根 1H K 线。"""
        # 更新 RSI 缓冲
        self._rsi_buf[symbol].append(bar.close)

        # 获取 bar buffer（含本根 bar）
        h1_bars = self.bars(symbol)

        # ── 出场优先：持仓中不等预热，直接检查止损/止盈/时间止损 ─────────────
        # 使用入场时记录的 state（info["state"]），不依赖当前市场分类
        if self.has_position(symbol):
            self._check_exit(symbol, bar, h1_bars)
            return

        # ── 入场需要足够历史数据 ──────────────────────────────────────────────
        if len(h1_bars) < self._min_bars_required:
            return

        # 计算当前 ATR% 并推入滚动历史
        atr_val = _atr([b.high for b in h1_bars], [b.low for b in h1_bars],
                       [b.close for b in h1_bars], self._atr_period)
        if bar.close > 0 and atr_val > 0:
            self._atr_pct_history[symbol].append(atr_val / bar.close * 100)

        if len(self._atr_pct_history[symbol]) < 100:  # 最少100根才能算分位数
            return

        # 计算状态阈值
        sorted_atr_pct = sorted(self._atr_pct_history[symbol])
        n = len(sorted_atr_pct)
        lo_thresh = sorted_atr_pct[int(n * 0.33)]
        hi_thresh = sorted_atr_pct[int(n * 0.66)]
        cur_atr_pct = self._atr_pct_history[symbol][-1]

        if cur_atr_pct < lo_thresh:
            state = 0
        elif cur_atr_pct < hi_thresh:
            state = 1
        else:
            state = 2

        # 趋势过滤（long_only）
        closes = [b.close for b in h1_bars]
        ema50 = _ema(closes, self._trend_ema_period)
        can_go_long = bar.close > ema50

        # ── 入场检查 ─────────────────────────────────────────────────────────
        if not can_go_long:
            return
        if len(self._open_positions) >= self._max_positions:
            return

        sym_p = self._sym_params[symbol]
        if state == 0 and sym_p.get("state0") is not None:
            self._try_enter_state0(symbol, bar, h1_bars, atr_val)
        elif state == 1 and sym_p.get("state1") is not None:
            self._try_enter_state1(symbol, bar, atr_val)
        elif state == 2 and sym_p.get("state2") is not None:
            self._try_enter_state2(symbol, bar, atr_val)

    # ─────────────────────────────────────────────────────────────────────────
    # State 0：低波动 — 通道突破（趋势跟踪）
    # ─────────────────────────────────────────────────────────────────────────

    def _try_enter_state0(self, symbol: str, bar, h1_bars, atr_val: float) -> None:
        """State 0 入场：收盘突破过去 n_entry 根的最高价。"""
        p = self._sym_params[symbol]["state0"]
        n_entry = p.get("n_entry", 20)
        if len(h1_bars) < n_entry + 1:
            return

        recent_high = max(b.high for b in h1_bars[-(n_entry + 1):-1])
        if bar.close <= recent_high:
            return

        risk = atr_val * p.get("atr_multiplier", 2.0)
        if risk <= 0:
            return

        ep    = bar.close
        stop  = ep - risk
        tp    = ep + risk * p.get("rr_ratio", 2.5)

        self._open_positions[symbol] = {
            "state": 0, "entry_price": ep,
            "stop": stop, "tp": tp,
            "bars_in_trade": 0,
            "params": p,
        }
        logger.info("[VRS] State0 入场(突破): %s @ %.2f | stop=%.2f tp=%.2f",
                    symbol, ep, stop, tp)
        self.emit_signal(SignalEvent(
            symbol=symbol, side=OrderSide.BUY, strength=1.0,
            stop_loss=stop, take_profit=tp,
            timeframe=TimeFrame.HOUR1.value,
        ))

    # ─────────────────────────────────────────────────────────────────────────
    # State 1：中波动 — RSI 均值回归
    # ─────────────────────────────────────────────────────────────────────────

    def _try_enter_state1(self, symbol: str, bar, atr_val: float) -> None:
        """State 1 入场：RSI 超卖（< rsi_low）时买入。"""
        p = self._sym_params[symbol]["state1"]
        rsi_period = p.get("rsi_period", 7)
        rsi_low    = p.get("rsi_low", 25)

        rsi_vals = list(self._rsi_buf[symbol])
        if len(rsi_vals) < rsi_period + 2:
            return

        rsi = _rsi(rsi_vals, rsi_period)
        if rsi >= rsi_low:
            return

        risk = atr_val * p.get("atr_multiplier", 2.0)
        if risk <= 0:
            return

        ep   = bar.close
        stop = ep - risk
        tp   = ep + risk * p.get("rr_ratio", 1.5)

        self._open_positions[symbol] = {
            "state": 1, "entry_price": ep,
            "stop": stop, "tp": tp,
            "bars_in_trade": 0,
            "params": p,
        }
        logger.info("[VRS] State1 入场(RSI超卖 %.1f): %s @ %.2f | stop=%.2f tp=%.2f",
                    rsi, symbol, ep, stop, tp)
        self.emit_signal(SignalEvent(
            symbol=symbol, side=OrderSide.BUY, strength=1.0,
            stop_loss=stop, take_profit=tp,
            timeframe=TimeFrame.HOUR1.value,
        ))

    # ─────────────────────────────────────────────────────────────────────────
    # State 2：高波动 — K 线幅度反转（逆势）
    # ─────────────────────────────────────────────────────────────────────────

    def _try_enter_state2(self, symbol: str, bar, atr_val: float) -> None:
        """State 2 入场：K线收盘跌幅超过 entry_threshold 时逆势买入。"""
        p = self._sym_params[symbol]["state2"]
        entry_threshold = p.get("entry_threshold", -0.008)  # 负值

        if bar.open <= 0:
            return
        bar_return = (bar.close / bar.open) - 1
        if bar_return >= entry_threshold:  # 跌幅不够，不入场
            return

        risk = atr_val * p.get("atr_multiplier", 3.0)
        if risk <= 0:
            return

        ep   = bar.close
        stop = ep - risk
        tp   = ep + risk * p.get("rr_ratio", 1.5)

        self._open_positions[symbol] = {
            "state": 2, "entry_price": ep,
            "stop": stop, "tp": tp,
            "bars_in_trade": 0,
            "params": p,
        }
        logger.info("[VRS] State2 入场(K线反转 %.2f%%): %s @ %.2f | stop=%.2f tp=%.2f",
                    bar_return * 100, symbol, ep, stop, tp)
        self.emit_signal(SignalEvent(
            symbol=symbol, side=OrderSide.BUY, strength=1.0,
            stop_loss=stop, take_profit=tp,
            timeframe=TimeFrame.HOUR1.value,
        ))

    # ─────────────────────────────────────────────────────────────────────────
    # 出场逻辑（三种 State 共用）
    # ─────────────────────────────────────────────────────────────────────────

    def _check_exit(self, symbol: str, bar, h1_bars) -> None:
        """
        持仓出场检查（使用入场时记录的 state，不依赖当前市场分类）。
        优先级：
          1. 止损（ATR stop）
          2. 止盈（TP）
          3. 时间止损（max_bars_in_trade）
          4. State 0 专属：通道跌破出场（low ≤ n_exit 周期最低价）
          5. State 1 专属：RSI 超买出场（RSI > rsi_high）
          6. State 2 专属：涨幅达到 exit_threshold 出场
        """
        info = self._open_positions.get(symbol)
        if info is None:
            return

        info["bars_in_trade"] = info.get("bars_in_trade", 0) + 1
        bars_in = info["bars_in_trade"]
        p       = info["params"]
        stop    = info["stop"]
        tp      = info["tp"]
        state   = info["state"]

        # ── 1. 止损 ──────────────────────────────────────────────────────────
        if bar.low <= stop:
            logger.info("[VRS] 止损: %s low=%.2f ≤ stop=%.2f (state%d)",
                        symbol, bar.low, stop, state)
            self._emit_close(symbol, "止损")
            return

        # ── 2. 止盈 ──────────────────────────────────────────────────────────
        if bar.high >= tp:
            logger.info("[VRS] 止盈: %s high=%.2f ≥ tp=%.2f (state%d)",
                        symbol, bar.high, tp, state)
            self._emit_close(symbol, "止盈")
            return

        # ── 3. 时间止损 ──────────────────────────────────────────────────────
        max_bars = p.get("max_bars_in_trade", 13)
        if bars_in >= max_bars:
            logger.info("[VRS] 时间止损: %s %d bars ≥ %d (state%d)",
                        symbol, bars_in, max_bars, state)
            self._emit_close(symbol, "时间止损")
            return

        # ── 4. State 0 通道跌破出场 ──────────────────────────────────────────
        if state == 0:
            n_exit = p.get("n_exit", 3)
            if len(h1_bars) >= n_exit + 1:
                recent_low = min(b.low for b in h1_bars[-(n_exit + 1):-1])
                if bar.low <= recent_low:
                    logger.info("[VRS] State0 通道出场: %s low=%.2f ≤ channel_low=%.2f",
                                symbol, bar.low, recent_low)
                    self._emit_close(symbol, "通道出场")
            else:
                # State 发生切换（进入时是 State0，现在不是）→ 时间到了再出场，不强制平仓
                pass
            return

        # ── 5. State 1 RSI 超买出场 ──────────────────────────────────────────
        if state == 1:
            rsi_period = p.get("rsi_period", 7)
            rsi_high   = p.get("rsi_high", 75)
            rsi_vals   = list(self._rsi_buf[symbol])
            if len(rsi_vals) >= rsi_period + 2:
                rsi = _rsi(rsi_vals, rsi_period)
                if rsi > rsi_high:
                    logger.info("[VRS] State1 RSI超买出场: %s RSI=%.1f > %.1f",
                                symbol, rsi, rsi_high)
                    self._emit_close(symbol, "RSI超买")
            return

        # ── 6. State 2 涨幅出场 ──────────────────────────────────────────────
        if state == 2:
            exit_threshold = p.get("exit_threshold", 0.008)
            gain = (bar.close / info["entry_price"]) - 1
            if gain > exit_threshold:
                logger.info("[VRS] State2 涨幅出场: %s gain=%.2f%% > %.2f%%",
                            symbol, gain * 100, exit_threshold * 100)
                self._emit_close(symbol, "涨幅出场")

    # ─────────────────────────────────────────────────────────────────────────
    # 工具
    # ─────────────────────────────────────────────────────────────────────────

    def _emit_close(self, symbol: str, reason: str) -> None:
        """发出全仓平仓信号，立即清除持仓记录防止同一 bar 重复触发。"""
        self.emit_signal(SignalEvent(
            symbol=symbol, side=OrderSide.SELL, strength=1.0,
            timeframe=TimeFrame.HOUR1.value,
        ))
        logger.info("[VRS] 平仓: %s | 原因: %s", symbol, reason)
        self._open_positions.pop(symbol, None)


# =============================================================================
# 默认参数（当 YAML 中没有对应 symbol 或 state 配置时使用）
# =============================================================================
_DEFAULT_STATE0 = {
    "n_entry": 20, "n_exit": 3,
    "atr_multiplier": 2.0, "rr_ratio": 2.5, "max_bars_in_trade": 13,
}
_DEFAULT_STATE1 = {
    "rsi_period": 7, "rsi_low": 25, "rsi_high": 75,
    "atr_multiplier": 2.0, "rr_ratio": 1.5, "max_bars_in_trade": 13,
}
_DEFAULT_STATE2 = {
    "entry_threshold": -0.008, "exit_threshold": 0.008,
    "atr_multiplier": 3.0, "rr_ratio": 1.5, "max_bars_in_trade": 7,
}


# =============================================================================
# 指标工具函数（纯 Python，无外部依赖，与 trend_momentum.py 风格一致）
# =============================================================================

def _ema(values: list[float], period: int) -> float:
    """最新 EMA（数据不足时回落到简单均值）。"""
    if not values:
        return 0.0
    if len(values) < period:
        return sum(values) / len(values)
    k   = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1 - k)
    return ema


def _atr(highs: list[float], lows: list[float], closes: list[float],
         period: int) -> float:
    """最新 ATR（Wilder 平滑）。"""
    if len(highs) < period + 1:
        return 0.0
    tr_vals = []
    for i in range(1, len(highs)):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr_vals.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(tr_vals) < period:
        return 0.0
    atr = sum(tr_vals[:period]) / period
    k = 1.0 / period
    for tr in tr_vals[period:]:
        atr = tr * k + atr * (1 - k)
    return atr


def _rsi(closes: list[float], period: int) -> float:
    """
    最新 RSI（Wilder 平滑）。
    closes 中最后一个值为当前收盘，需要至少 period+2 个值。
    """
    if len(closes) < period + 2:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))
    if len(gains) < period:
        return 50.0
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    k = 1.0 / period
    for i in range(period, len(gains)):
        avg_gain = avg_gain * (1 - k) + gains[i] * k
        avg_loss = avg_loss * (1 - k) + losses[i] * k
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1 + rs))
