"""
T9 SwingTrend — MNQ 多空日内趋势跟踪策略

核心逻辑：
  1. 5分钟bar驱动，内部聚合15分钟bar
  2. 15分钟 EMA8/EMA21 判断趋势方向（金叉做多/死叉做空）
  3. 5分钟线 Swing 回踩检测入场
  4. 分批出场：第一目标止盈50% + 移动止损
  5. 日内策略：RTH 内开仓，15:45 ET 强平

状态机：
  IDLE → TREND_CONFIRMED → PULLBACK_DETECTED → POSITIONED → TRAILING

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 params 读取
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import time as dtime
from enum import Enum, auto

import pytz

from core.events import Bar, DataEvent, SignalEvent, OrderSide, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)
ET = pytz.timezone("America/New_York")


class State(Enum):
    IDLE = auto()
    TREND_CONFIRMED = auto()
    PULLBACK_DETECTED = auto()
    POSITIONED = auto()
    TRAILING = auto()


class SwingTrendStrategy(Strategy):
    """MNQ 多空日内趋势跟踪策略（5min bar 驱动 + 15min EMA）。"""

    @property
    def name(self) -> str:
        sym = self.symbols[0].lower() if self.symbols else "mnq"
        return f"swing_trend_{sym}_5min"

    # ------------------------------------------------------------------
    # 初始化
    # ------------------------------------------------------------------

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)

        # 从 params 读配置
        self._ema_fast_period = int(params.get("ema_fast", 8))
        self._ema_slow_period = int(params.get("ema_slow", 21))
        self._swing_lookback = int(params.get("lookback", 2))
        self._swing_confirm = int(params.get("confirm", 1))
        self._max_wait_bars = int(params.get("max_wait_bars", 30))
        self._max_entries_per_dir = int(params.get("max_entries_per_direction", 1))
        self._stop_buffer_ticks = int(params.get("stop_buffer_ticks", 2))
        self._first_target_r = float(params.get("first_target_r", 1.5))
        self._first_exit_pct = float(params.get("first_exit_pct", 0.5))
        self._trailing_swing_bars = int(params.get("trailing_swing_bars", 5))
        self._min_hold_bars = int(params.get("min_hold_bars", 4))
        self._trade_start = dtime(
            *map(int, str(params.get("trade_start", "09:30")).split(":"))
        )
        self._trade_end = dtime(
            *map(int, str(params.get("trade_end", "15:30")).split(":"))
        )
        self._force_close = dtime(
            *map(int, str(params.get("force_close", "15:45")).split(":"))
        )
        self._midday_pause_start = dtime(
            *map(int, str(params.get("midday_pause_start", "12:00")).split(":"))
        )
        self._midday_pause_end = dtime(
            *map(int, str(params.get("midday_pause_end", "14:00")).split(":"))
        )
        self._tick_size = float(params.get("tick_size", 0.25))
        self._timeframe_str = str(params.get("timeframe", "5min"))

        # 开盘偏差过滤
        self._bias_suppress_pct = float(params.get("session_bias_suppress_pct", 0.0))
        self._session_open_price: dict[str, float | None] = {}

        # Per-symbol 状态初始化
        self._state: dict[str, State] = {}
        self._trend_dir: dict[str, int] = {}  # +1 多, -1 空, 0 无
        self._wait_bars: dict[str, int] = {}
        self._entries_long: dict[str, int] = {}
        self._entries_short: dict[str, int] = {}

        # 15m 聚合状态
        self._agg_window: dict[str, int] = {}  # 当前 15m 窗口号
        self._agg_bars: dict[str, list[Bar]] = {}  # 当前窗口内累积的 5m bars
        self._bars_15m: dict[str, deque[Bar]] = {}  # 已完成的 15m bars

        # EMA 状态
        self._ema_fast: dict[str, float | None] = {}
        self._ema_fast_prev: dict[str, float | None] = {}
        self._ema_slow: dict[str, float | None] = {}
        self._ema_slow_prev: dict[str, float | None] = {}
        self._ema_bar_count: dict[str, int] = {}

        # 交易状态
        self._swing_bar: dict[str, Bar | None] = {}
        self._bars_since_entry: dict[str, int] = {}
        self._entry_price: dict[str, float | None] = {}
        self._stop_price: dict[str, float | None] = {}
        self._tp_price: dict[str, float | None] = {}
        self._trailing_stop: dict[str, float | None] = {}
        self._first_target_hit: dict[str, bool] = {}

        for s in self.symbols:
            self._init_symbol_state(s)

    def _init_symbol_state(self, s: str) -> None:
        """初始化单个 symbol 的所有状态。"""
        self._state[s] = State.IDLE
        self._trend_dir[s] = 0
        self._wait_bars[s] = 0
        self._entries_long[s] = 0
        self._entries_short[s] = 0

        self._agg_window[s] = -1
        self._agg_bars[s] = []
        self._bars_15m[s] = deque(maxlen=100)

        self._ema_fast[s] = None
        self._ema_fast_prev[s] = None
        self._ema_slow[s] = None
        self._ema_slow_prev[s] = None
        self._ema_bar_count[s] = 0

        self._swing_bar[s] = None
        self._bars_since_entry[s] = 0
        self._entry_price[s] = None
        self._stop_price[s] = None
        self._tp_price[s] = None
        self._trailing_stop[s] = None
        self._first_target_hit[s] = False
        self._session_open_price[s] = None

    # ------------------------------------------------------------------
    # Strategy 接口实现
    # ------------------------------------------------------------------

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)
        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue
            self._process_bar(symbol, bar)

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """成交回调：区分全平和部分平仓。"""
        super().on_fill(symbol, side, quantity)
        state = self._state.get(symbol, State.IDLE)

        if state == State.POSITIONED:
            # 开仓成交 或 部分平仓（第一目标） → TRAILING
            if self.has_position(symbol):
                self._state[symbol] = State.TRAILING
                pos = self._position.get(symbol, 0)
                # 区分开仓 fill（side 与持仓方向相同）和部分平仓 fill（side 与持仓方向相反）
                is_open_fill = (pos > 0 and side == OrderSide.BUY) or (pos < 0 and side == OrderSide.SELL)
                label = "开仓成交" if is_open_fill else "部分平仓成交"
                logger.info(
                    "[%s] %s %s → TRAILING, 剩余持仓=%s",
                    self.name, symbol, label, pos,
                )
            else:
                # 全平 → IDLE
                self._to_idle(symbol)
                logger.info("[%s] %s 全平 → IDLE", self.name, symbol)
        elif state == State.TRAILING:
            if not self.has_position(symbol):
                self._to_idle(symbol)
                logger.info("[%s] %s 尾仓全平 → IDLE", self.name, symbol)
        elif state in (State.IDLE, State.TREND_CONFIRMED, State.PULLBACK_DETECTED):
            # 正常开仓成交，不改变状态
            pass

    def on_session_start(self, date: str) -> None:
        """每日开盘前：重置所有状态（防御性）。"""
        super().on_session_start(date)
        for s in self.symbols:
            if self._state[s] != State.IDLE:
                logger.info(
                    "[%s] %s session_start 强制 %s → IDLE",
                    self.name, s, self._state[s].name,
                )
            self._state[s] = State.IDLE
            self._trend_dir[s] = 0
            self._wait_bars[s] = 0
            self._entries_long[s] = 0
            self._entries_short[s] = 0
            self._swing_bar[s] = None
            self._bars_since_entry[s] = 0
            self._entry_price[s] = None
            self._stop_price[s] = None
            self._tp_price[s] = None
            self._trailing_stop[s] = None
            self._first_target_hit[s] = False
            self._position[s] = 0
            self._session_open_price[s] = None
            # 注意：不重置 EMA 和 15m 聚合状态（跨日保留）

            # 若 EMA 已预热且存在既有趋势，直接进入 TREND_CONFIRMED
            self._try_reenter_trend(s, source="session_start")

    # ------------------------------------------------------------------
    # 核心处理
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar: Bar) -> None:
        """处理单根 5m bar。"""
        bar_et = bar.timestamp.astimezone(ET)
        bar_time = bar_et.time()

        # EOD 强平
        if bar_time >= self._force_close:
            if self.has_position(symbol):
                logger.info(
                    "[%s] %s EOD强平 time=%s", self.name, symbol, bar_time
                )
                self._emit_close_all(symbol)
            return

        # 捕捉当日开盘价（9:30 ET 后第一根 bar）
        # TODO: 重启时从 DB 恢复真实开盘价（盘中重启会捕捉重启时的 bar.open）
        if self._session_open_price[symbol] is None and bar_et.time() >= dtime(9, 30):
            self._session_open_price[symbol] = bar.open

        # 15m 聚合
        self._aggregate_15m(symbol, bar)

        # 状态机分发
        state = self._state[symbol]
        if state == State.IDLE:
            self._on_idle(symbol, bar)
        elif state == State.TREND_CONFIRMED:
            self._on_trend_confirmed(symbol, bar)
        elif state == State.PULLBACK_DETECTED:
            self._on_pullback_detected(symbol, bar, bar_time)
        elif state == State.POSITIONED:
            self._on_positioned(symbol, bar)
        elif state == State.TRAILING:
            self._on_trailing(symbol, bar)

    # ------------------------------------------------------------------
    # 15m 聚合
    # ------------------------------------------------------------------

    def _aggregate_15m(self, symbol: str, bar: Bar) -> None:
        """将 5m bar 聚合为 15m bar（按时间窗口号划分）。"""
        bar_et = bar.timestamp.astimezone(ET)
        window = (bar_et.hour * 60 + bar_et.minute) // 15

        if self._agg_window[symbol] < 0:
            # 首根 bar，初始化窗口
            self._agg_window[symbol] = window
            self._agg_bars[symbol] = [bar]
            return

        if window != self._agg_window[symbol]:
            # 新窗口 → 完成上一根 15m bar
            self._complete_15m_bar(symbol)
            self._agg_window[symbol] = window
            self._agg_bars[symbol] = [bar]
        else:
            self._agg_bars[symbol].append(bar)

    def _complete_15m_bar(self, symbol: str) -> None:
        """从累积的 5m bars 构建 15m bar 并更新 EMA。"""
        agg = self._agg_bars[symbol]
        if len(agg) < 2:
            # 不完整的 15m bar（<2 根 5m），跳过
            logger.debug(
                "[%s] %s 不完整15m bar（%d根5m），跳过",
                self.name, symbol, len(agg),
            )
            return

        bar_15m = Bar(
            symbol=symbol,
            timestamp=agg[0].timestamp,
            open=agg[0].open,
            high=max(b.high for b in agg),
            low=min(b.low for b in agg),
            close=agg[-1].close,
            volume=sum(b.volume for b in agg),
            timeframe=TimeFrame.MIN15.value,
        )
        self._bars_15m[symbol].append(bar_15m)
        self._update_ema(symbol, bar_15m.close)

    # ------------------------------------------------------------------
    # EMA
    # ------------------------------------------------------------------

    def _update_ema(self, symbol: str, close: float) -> None:
        """增量更新 EMA fast/slow，保存 prev 值用于交叉检测。"""
        self._ema_bar_count[symbol] += 1
        n = self._ema_bar_count[symbol]

        # EMA fast
        self._ema_fast_prev[symbol] = self._ema_fast[symbol]
        if self._ema_fast[symbol] is None:
            self._ema_fast[symbol] = close
        else:
            k = 2.0 / (self._ema_fast_period + 1)
            self._ema_fast[symbol] = close * k + self._ema_fast[symbol] * (1 - k)

        # EMA slow
        self._ema_slow_prev[symbol] = self._ema_slow[symbol]
        if self._ema_slow[symbol] is None:
            self._ema_slow[symbol] = close
        else:
            k = 2.0 / (self._ema_slow_period + 1)
            self._ema_slow[symbol] = close * k + self._ema_slow[symbol] * (1 - k)

    def _ema_ready(self, symbol: str) -> bool:
        """EMA 是否已预热完成（至少 slow_period 根 bar）。"""
        return self._ema_bar_count[symbol] >= self._ema_slow_period

    # ------------------------------------------------------------------
    # 状态机：IDLE
    # ------------------------------------------------------------------

    def _on_idle(self, symbol: str, bar: Bar) -> None:
        """EMA 交叉检测（全时段运行，不限制交易窗口）。"""
        if not self._ema_ready(symbol):
            return

        fast = self._ema_fast[symbol]
        slow = self._ema_slow[symbol]
        fast_prev = self._ema_fast_prev[symbol]
        slow_prev = self._ema_slow_prev[symbol]

        if fast is None or slow is None or fast_prev is None or slow_prev is None:
            return

        # 金叉：EMA fast 从下穿上
        if fast_prev <= slow_prev and fast > slow:
            if self._entries_long[symbol] >= self._max_entries_per_dir:
                logger.info(
                    "[%s] %s 金叉但多头次数已满(%d/%d)",
                    self.name, symbol,
                    self._entries_long[symbol], self._max_entries_per_dir,
                )
                return
            self._trend_dir[symbol] = 1
            self._state[symbol] = State.TREND_CONFIRMED
            self._wait_bars[symbol] = 0
            logger.info(
                "[%s] %s EMA金叉 → TREND_CONFIRMED 方向=多 fast=%.2f slow=%.2f",
                self.name, symbol, fast, slow,
            )

        # 死叉：EMA fast 从上穿下
        elif fast_prev >= slow_prev and fast < slow:
            if self._entries_short[symbol] >= self._max_entries_per_dir:
                logger.info(
                    "[%s] %s 死叉但空头次数已满(%d/%d)",
                    self.name, symbol,
                    self._entries_short[symbol], self._max_entries_per_dir,
                )
                return
            self._trend_dir[symbol] = -1
            self._state[symbol] = State.TREND_CONFIRMED
            self._wait_bars[symbol] = 0
            logger.info(
                "[%s] %s EMA死叉 → TREND_CONFIRMED 方向=空 fast=%.2f slow=%.2f",
                self.name, symbol, fast, slow,
            )

    # ------------------------------------------------------------------
    # 状态机：TREND_CONFIRMED
    # ------------------------------------------------------------------

    def _on_trend_confirmed(self, symbol: str, bar: Bar) -> None:
        """Swing 检测（全时段运行），超时回 IDLE。"""
        self._wait_bars[symbol] += 1

        # 超时检查
        if self._wait_bars[symbol] > self._max_wait_bars:
            logger.info(
                "[%s] %s 等待swing超时(%d bars) → IDLE",
                self.name, symbol, self._wait_bars[symbol],
            )
            self._state[symbol] = State.IDLE
            return

        direction = self._trend_dir[symbol]
        recent = self.bars(symbol)

        if direction == 1:
            # 做多趋势 → 找 swing low
            if self._detect_swing_low(recent):
                self._swing_bar[symbol] = recent[-(self._swing_confirm + 1)]
                self._state[symbol] = State.PULLBACK_DETECTED
                self._wait_bars[symbol] = 0
                logger.info(
                    "[%s] %s swing low detected → PULLBACK_DETECTED, "
                    "swing_low=%.2f",
                    self.name, symbol, self._swing_bar[symbol].low,
                )
        elif direction == -1:
            # 做空趋势 → 找 swing high
            if self._detect_swing_high(recent):
                self._swing_bar[symbol] = recent[-(self._swing_confirm + 1)]
                self._state[symbol] = State.PULLBACK_DETECTED
                self._wait_bars[symbol] = 0
                logger.info(
                    "[%s] %s swing high detected → PULLBACK_DETECTED, "
                    "swing_high=%.2f",
                    self.name, symbol, self._swing_bar[symbol].high,
                )

    # ------------------------------------------------------------------
    # Swing 检测
    # ------------------------------------------------------------------

    def _detect_swing_low(self, bars: list[Bar]) -> bool:
        """检测 swing low：候选 bar 的 low < 前 N 根和后 M 根的 low。"""
        n = self._swing_lookback
        m = self._swing_confirm
        needed = n + 1 + m
        if len(bars) < needed:
            return False

        candidate = bars[-(m + 1)]
        # 检查前 N 根
        for i in range(n):
            if bars[-(m + 1 + n - i)].low <= candidate.low:
                return False
        # 检查后 M 根
        for i in range(m):
            if bars[-(m - i)].low <= candidate.low:
                return False
        return True

    def _detect_swing_high(self, bars: list[Bar]) -> bool:
        """检测 swing high：候选 bar 的 high > 前 N 根和后 M 根的 high。"""
        n = self._swing_lookback
        m = self._swing_confirm
        needed = n + 1 + m
        if len(bars) < needed:
            return False

        candidate = bars[-(m + 1)]
        # 检查前 N 根
        for i in range(n):
            if bars[-(m + 1 + n - i)].high >= candidate.high:
                return False
        # 检查后 M 根
        for i in range(m):
            if bars[-(m - i)].high >= candidate.high:
                return False
        return True

    # ------------------------------------------------------------------
    # 状态机：PULLBACK_DETECTED
    # ------------------------------------------------------------------

    def _is_midday_pause(self, bar_time: dtime) -> bool:
        """是否处于午间暂停时段。"""
        return self._midday_pause_start <= bar_time < self._midday_pause_end

    def _on_pullback_detected(self, symbol: str, bar: Bar, bar_time: dtime) -> None:
        """入场确认（仅交易窗口内、非午间暂停时段执行）。"""
        self._wait_bars[symbol] += 1

        # 超时回 IDLE
        if self._wait_bars[symbol] > self._max_wait_bars:
            logger.info(
                "[%s] %s 等待入场超时 → IDLE", self.name, symbol
            )
            self._state[symbol] = State.IDLE
            return

        # 趋势反转检测：如果 EMA 反向交叉，取消入场
        if self._check_trend_reversal(symbol):
            return

        # 只在交易窗口内入场
        if bar_time < self._trade_start or bar_time >= self._trade_end:
            return

        # 午间暂停：12:00-14:00 不开新仓
        if self._is_midday_pause(bar_time):
            return

        direction = self._trend_dir[symbol]
        swing = self._swing_bar[symbol]
        if swing is None:
            return

        if direction == 1:
            # 做多：收盘 > swing bar 的 high（突破确认）
            if bar.close > swing.high:
                self._enter_long(symbol, bar, swing)
        elif direction == -1:
            # 做空：收盘 < swing bar 的 low（跌破确认）
            if bar.close < swing.low:
                self._enter_short(symbol, bar, swing)

    # ------------------------------------------------------------------
    # 入场
    # ------------------------------------------------------------------

    def _is_session_biased_up(self, symbol: str, close: float) -> bool:
        """当前价格相对开盘偏差超过阈值（上涨方向），压制空头入场。"""
        if self._bias_suppress_pct <= 0:
            return False
        open_price = self._session_open_price.get(symbol)
        if open_price is None or open_price <= 0:
            return False
        bias = (close - open_price) / open_price
        if bias > self._bias_suppress_pct / 100.0:
            logger.info(
                "[%s] %s 开盘偏差+%.2f%% > +%.2f%%，压制空头入场",
                self.name, symbol, bias * 100, self._bias_suppress_pct,
            )
            return True
        return False

    def _is_session_biased_down(self, symbol: str, close: float) -> bool:
        """当前价格相对开盘偏差超过阈值（下跌方向），压制多头入场。"""
        if self._bias_suppress_pct <= 0:
            return False
        open_price = self._session_open_price.get(symbol)
        if open_price is None or open_price <= 0:
            return False
        bias = (close - open_price) / open_price
        if bias < -self._bias_suppress_pct / 100.0:
            logger.info(
                "[%s] %s 开盘偏差%.2f%% < -%.2f%%，压制多头入场",
                self.name, symbol, bias * 100, self._bias_suppress_pct,
            )
            return True
        return False

    def _enter_long(self, symbol: str, bar: Bar, swing: Bar) -> None:
        """做多入场。"""
        if self._is_session_biased_down(symbol, bar.close):
            return
        entry = bar.close
        stop = swing.low - self._stop_buffer_ticks * self._tick_size
        risk = entry - stop
        if risk <= 0:
            logger.warning(
                "[%s] %s 多头risk<=0, entry=%.2f stop=%.2f, 跳过",
                self.name, symbol, entry, stop,
            )
            return
        tp = entry + risk * self._first_target_r

        self._entry_price[symbol] = entry
        self._stop_price[symbol] = stop
        self._tp_price[symbol] = tp
        self._trailing_stop[symbol] = stop
        self._first_target_hit[symbol] = False
        self._bars_since_entry[symbol] = 0
        self._state[symbol] = State.POSITIONED
        self._entries_long[symbol] += 1

        signal = SignalEvent(
            symbol=symbol,
            side=OrderSide.BUY,
            strength=1.0,
            stop_loss=stop,
            take_profit=tp,
            timeframe=self._timeframe_str,
        )
        self.emit_signal(signal)

        logger.info(
            "[%s] %s 做多入场: entry=%.2f stop=%.2f tp=%.2f risk=%.2f",
            self.name, symbol, entry, stop, tp, risk,
        )

    def _enter_short(self, symbol: str, bar: Bar, swing: Bar) -> None:
        """做空入场。"""
        if self._is_session_biased_up(symbol, bar.close):
            return
        entry = bar.close
        stop = swing.high + self._stop_buffer_ticks * self._tick_size
        risk = stop - entry
        if risk <= 0:
            logger.warning(
                "[%s] %s 空头risk<=0, entry=%.2f stop=%.2f, 跳过",
                self.name, symbol, entry, stop,
            )
            return
        tp = entry - risk * self._first_target_r

        self._entry_price[symbol] = entry
        self._stop_price[symbol] = stop
        self._tp_price[symbol] = tp
        self._trailing_stop[symbol] = stop
        self._first_target_hit[symbol] = False
        self._bars_since_entry[symbol] = 0
        self._state[symbol] = State.POSITIONED
        self._entries_short[symbol] += 1

        signal = SignalEvent(
            symbol=symbol,
            side=OrderSide.SELL,
            strength=1.0,
            stop_loss=stop,
            take_profit=tp,
            timeframe=self._timeframe_str,
        )
        self.emit_signal(signal)

        logger.info(
            "[%s] %s 做空入场: entry=%.2f stop=%.2f tp=%.2f risk=%.2f",
            self.name, symbol, entry, stop, tp, risk,
        )

    # ------------------------------------------------------------------
    # 状态机：POSITIONED
    # ------------------------------------------------------------------

    def _on_positioned(self, symbol: str, bar: Bar) -> None:
        """先检查止损（受 min_hold_bars 保护），再检查第一目标。"""
        self._bars_since_entry[symbol] = self._bars_since_entry.get(symbol, 0) + 1

        # 趋势反转检测（不受 min_hold_bars 限制，趋势反转必须立即退出）
        if self._check_trend_reversal(symbol):
            return

        pos = self._position.get(symbol, 0)
        stop = self._stop_price.get(symbol)
        tp = self._tp_price.get(symbol)
        hold_protected = self._bars_since_entry[symbol] <= self._min_hold_bars

        # 止损检查（min_hold_bars 内跳过，防止噪声扫损）
        if not hold_protected and pos > 0 and stop is not None and bar.low <= stop:
            logger.info(
                "[%s] %s 多头止损: low=%.2f <= stop=%.2f",
                self.name, symbol, bar.low, stop,
            )
            self._emit_close_all(symbol)
            return

        if not hold_protected and pos < 0 and stop is not None and bar.high >= stop:
            logger.info(
                "[%s] %s 空头止损: high=%.2f >= stop=%.2f",
                self.name, symbol, bar.high, stop,
            )
            self._emit_close_all(symbol)
            return

        # 第一目标检查（部分平仓）
        if not self._first_target_hit.get(symbol, False) and tp is not None:
            if pos > 0 and bar.high >= tp:
                close_qty = max(1, int(abs(pos) * self._first_exit_pct))
                logger.info(
                    "[%s] %s 多头第一目标: high=%.2f >= tp=%.2f, 平%d手",
                    self.name, symbol, bar.high, tp, close_qty,
                )
                self._first_target_hit[symbol] = True
                signal = SignalEvent(
                    symbol=symbol,
                    side=OrderSide.SELL,
                    strength=1.0,
                    close_qty=close_qty,
                    timeframe=self._timeframe_str,
                )
                self.emit_signal(signal)
                return

            if pos < 0 and bar.low <= tp:
                close_qty = max(1, int(abs(pos) * self._first_exit_pct))
                logger.info(
                    "[%s] %s 空头第一目标: low=%.2f <= tp=%.2f, 平%d手",
                    self.name, symbol, bar.low, tp, close_qty,
                )
                self._first_target_hit[symbol] = True
                signal = SignalEvent(
                    symbol=symbol,
                    side=OrderSide.BUY,
                    strength=1.0,
                    close_qty=close_qty,
                    timeframe=self._timeframe_str,
                )
                self.emit_signal(signal)
                return

    # ------------------------------------------------------------------
    # 状态机：TRAILING
    # ------------------------------------------------------------------

    def _on_trailing(self, symbol: str, bar: Bar) -> None:
        """更新移动止损（只收紧不放松），检查触发。"""
        # 趋势反转检测
        if self._check_trend_reversal(symbol):
            return

        pos = self._position.get(symbol, 0)
        ts = self._trailing_stop.get(symbol)

        if ts is None:
            return

        if pos > 0:
            # 多头：用最近 N 根的最低 low 作为新止损参考
            recent = self.bars(symbol, self._trailing_swing_bars)
            if recent:
                new_ts = min(b.low for b in recent) - self._stop_buffer_ticks * self._tick_size
                if new_ts > ts:
                    self._trailing_stop[symbol] = new_ts
                    ts = new_ts
                    logger.debug(
                        "[%s] %s 多头移动止损收紧: %.2f",
                        self.name, symbol, ts,
                    )

            if bar.low <= ts:
                logger.info(
                    "[%s] %s 多头移动止损触发: low=%.2f <= ts=%.2f",
                    self.name, symbol, bar.low, ts,
                )
                self._emit_close_all(symbol)

        elif pos < 0:
            # 空头：用最近 N 根的最高 high 作为新止损参考
            recent = self.bars(symbol, self._trailing_swing_bars)
            if recent:
                new_ts = max(b.high for b in recent) + self._stop_buffer_ticks * self._tick_size
                if new_ts < ts:
                    self._trailing_stop[symbol] = new_ts
                    ts = new_ts
                    logger.debug(
                        "[%s] %s 空头移动止损收紧: %.2f",
                        self.name, symbol, ts,
                    )

            if bar.high >= ts:
                logger.info(
                    "[%s] %s 空头移动止损触发: high=%.2f >= ts=%.2f",
                    self.name, symbol, bar.high, ts,
                )
                self._emit_close_all(symbol)

    # ------------------------------------------------------------------
    # 趋势反转检测
    # ------------------------------------------------------------------

    def _check_trend_reversal(self, symbol: str) -> bool:
        """检查 EMA 是否反向交叉，如果反转则全平并回到 IDLE。"""
        if not self._ema_ready(symbol):
            return False

        fast = self._ema_fast[symbol]
        slow = self._ema_slow[symbol]
        fast_prev = self._ema_fast_prev[symbol]
        slow_prev = self._ema_slow_prev[symbol]

        if fast is None or slow is None or fast_prev is None or slow_prev is None:
            return False

        direction = self._trend_dir[symbol]
        reversed_ = False

        if direction == 1 and fast_prev >= slow_prev and fast < slow:
            # 多头持仓但发生死叉
            reversed_ = True
        elif direction == -1 and fast_prev <= slow_prev and fast > slow:
            # 空头持仓但发生金叉
            reversed_ = True

        if reversed_:
            logger.info(
                "[%s] %s 趋势反转（EMA交叉）→ 全平回IDLE",
                self.name, symbol,
            )
            if self.has_position(symbol):
                self._emit_close_all(symbol)
            self._to_idle(symbol)
            return True

        return False

    # ------------------------------------------------------------------
    # 平仓 & 状态重置
    # ------------------------------------------------------------------

    def _emit_close_all(self, symbol: str) -> None:
        """全平：不设 close_qty，让 RiskManager 处理。"""
        pos = self._position.get(symbol, 0)
        if pos > 0:
            side = OrderSide.SELL
        elif pos < 0:
            side = OrderSide.BUY
        else:
            return

        signal = SignalEvent(
            symbol=symbol,
            side=side,
            strength=1.0,
            timeframe=self._timeframe_str,
        )
        self.emit_signal(signal)

    def _try_reenter_trend(self, symbol: str, source: str = "") -> None:
        """若 EMA 已预热且存在既有趋势且本方向次数未满，直接进入 TREND_CONFIRMED。

        用于：
        1. session_start 后（避免强趋势日因无新交叉全天 IDLE）
        2. 平仓后（EMA 仍在趋势中则继续追趋势，不等新交叉，实现多次入场）
        """
        if not self._ema_ready(symbol):
            return
        fast = self._ema_fast[symbol]
        slow = self._ema_slow[symbol]
        if fast is None or slow is None or fast == slow:
            return

        prefix = f"[{source}] " if source else ""
        if fast > slow:
            if self._entries_long[symbol] >= self._max_entries_per_dir:
                logger.info(
                    "[%s] %s %sEMA既有上升趋势但多头次数已满(%d/%d)，保持IDLE",
                    self.name, symbol, prefix,
                    self._entries_long[symbol], self._max_entries_per_dir,
                )
                return
            self._trend_dir[symbol] = 1
            self._state[symbol] = State.TREND_CONFIRMED
            logger.info(
                "[%s] %s %sEMA上升趋势(fast=%.2f > slow=%.2f) → TREND_CONFIRMED 方向=多",
                self.name, symbol, prefix, fast, slow,
            )
        else:  # fast < slow
            if self._entries_short[symbol] >= self._max_entries_per_dir:
                logger.info(
                    "[%s] %s %sEMA既有下降趋势但空头次数已满(%d/%d)，保持IDLE",
                    self.name, symbol, prefix,
                    self._entries_short[symbol], self._max_entries_per_dir,
                )
                return
            self._trend_dir[symbol] = -1
            self._state[symbol] = State.TREND_CONFIRMED
            logger.info(
                "[%s] %s %sEMA下降趋势(fast=%.2f < slow=%.2f) → TREND_CONFIRMED 方向=空",
                self.name, symbol, prefix, fast, slow,
            )

    def _to_idle(self, symbol: str) -> None:
        """清除交易相关状态，并自动检查是否可直接重新进入 TREND_CONFIRMED。

        在强趋势日，平仓后若 EMA 仍在趋势中，立即回到 TREND_CONFIRMED 寻找下一次入场，
        不等新的 EMA 交叉，实现同趋势方向的连续多次入场。
        """
        self._state[symbol] = State.IDLE
        self._trend_dir[symbol] = 0
        self._wait_bars[symbol] = 0
        self._swing_bar[symbol] = None
        self._bars_since_entry[symbol] = 0
        self._entry_price[symbol] = None
        self._stop_price[symbol] = None
        self._tp_price[symbol] = None
        self._trailing_stop[symbol] = None
        self._first_target_hit[symbol] = False

        # 平仓后检查趋势：若 EMA 仍在趋势方向且次数未满，直接回 TREND_CONFIRMED
        self._try_reenter_trend(symbol, source="平仓后")
