"""
strategies/orb.py — 开盘区间突破策略（ORB）

迁移自旧系统 DT_ES_NQ/DT_ES_NQ_orb_backtesting.py 和
GPT_ref_code/strategies/orb.py。

核心逻辑：
  1. 每日开盘后 N 分钟形成"开盘区间"（ORB High / ORB Low）
  2. 价格突破区间边界 + 成交量过滤 → 发出信号
  3. 止损：区间中线或区间内固定比例
  4. 止盈：风险的 1.5 倍（第一目标）
  5. 每日 15:45 后不开新仓

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 策略只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/orb.yaml 读取
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import date, time, timedelta
from typing import Optional

import pytz

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

# 美东时区（交易所本地时间）
ET = pytz.timezone("America/New_York")


class ORBStrategy(Strategy):
    """
    开盘区间突破策略。

    每日状态：
      - orb_high / orb_low: 开盘区间高低点
      - orb_formed: 区间是否已形成
      - signal_fired: 当日是否已发出信号（每日只发一次）
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params  # 从 orb.yaml 解析后的字典

        # 动态 name：orb_{symbol}_{timeframe}（支持多标的时取第一个）
        _sym = (symbols[0] if symbols else "unknown").lower()
        _tf  = p.get("timeframe", "1min")
        self._name = f"orb_{_sym}_{_tf}"

        # ORB 参数
        self._orb_window_min: int        = p.get("orb_window_minutes", 15)
        self._breakout_buffer_pct: float = p.get("breakout_buffer_pct", 0.05)

        # 成交量过滤
        self._vol_filter: bool   = p.get("volume_filter_enabled", True)
        self._vol_lookback: int  = p.get("volume_lookback", 20)
        self._vol_mult: float    = p.get("volume_multiplier", 1.2)

        # 止损止盈
        self._partial_tp_r: float = p.get("partial_tp_risk_ratio", 1.5)
        self._stop_style: str     = p.get("stop_style", "midline_or_fraction")
        self._stop_frac: float    = p.get("stop_fraction_width", 0.5)

        # 方向偏向：long_only_mode=True 时只做多头突破，过滤空头信号（适合单边上涨标的）
        self._long_only: bool = p.get("long_only_mode", False)

        # 交易时间（ET）
        self._market_open: time     = time(9, 30)
        self._no_entry_after: time  = time(15, 45)

        # --- 市场状态过滤 ---
        # regime_daily_map: {date_str: regime_str}，由调用方注入（MarketRegimeClassifier 生成）
        # 含义：当日使用前日的市场状态（prev_day_map 输出）
        # 跳过条件（skip_regimes）：默认跳过 TRENDING_DOWN 和 PANIC
        #   - TRENDING_DOWN + long_only：无可做方向，跳过
        #   - PANIC：市场极度混乱，假突破率极高
        self._regime_daily_map: dict[str, str] = p.get("regime_daily_map", {})
        _default_skip = ["TRENDING_DOWN", "PANIC"] if self._long_only else ["PANIC"]
        self._skip_regimes: list[str] = p.get("skip_regimes", _default_skip)
        self._regime_skip_today: bool = False

        # 每日状态
        self._reset_daily()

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
        super().on_session_start(date_str)
        self._reset_daily()

        # 市场状态过滤
        self._regime_skip_today = False
        if self._regime_daily_map:
            regime = self._regime_daily_map.get(date_str)
            if regime and regime in self._skip_regimes:
                self._regime_skip_today = True
                logger.info(
                    "[ORB] 市场状态过滤: %s 前日状态=%s（在跳过列表%s），今日不开仓",
                    date_str, regime, self._skip_regimes,
                )

        logger.info(
            "[ORB] 新交易日: %s | ORB窗口=%d分钟 | 市场过滤=%s",
            date_str, self._orb_window_min,
            f"跳过({self._regime_daily_map.get(date_str, 'N/A')})" if self._regime_skip_today else "通过",
        )

    # ------------------------------------------------------------------
    # 核心逻辑
    # ------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar) -> None:
        # 转换为美东时间
        bar_et   = bar.timestamp.astimezone(ET)
        bar_time = bar_et.time()

        # 盘前：忽略
        if bar_time < self._market_open:
            return

        # 已发信号：只检查止损/止盈（不受 no_entry_after 时间限制，EOD 前均可触发）
        if self._signal_fired:
            if self.has_position(symbol):
                self._check_exit(symbol, bar)
            return

        # 市场状态过滤：跳过今日开仓（已有持仓时仍检查止损/止盈）
        if self._regime_skip_today:
            if self.has_position(symbol):
                self._check_exit(symbol, bar)
            return

        # 超过不开仓时间：忽略
        if bar_time >= self._no_entry_after:
            return

        # 计算 ORB 窗口结束时间
        orb_end = (
            bar_et.replace(
                hour=self._market_open.hour,
                minute=self._market_open.minute,
                second=0, microsecond=0,
            )
            + timedelta(minutes=self._orb_window_min)
        ).time()

        # 更新成交量缓冲（用于 MA 计算）
        self._vol_buffer.append(bar.volume)

        # ---- 阶段一：建立开盘区间 ----
        if bar_time < orb_end:
            self._orb_high = max(self._orb_high, bar.high) if self._orb_high else bar.high
            self._orb_low  = min(self._orb_low,  bar.low)  if self._orb_low  else bar.low
            return

        # ---- 阶段二：区间形成，开始监听突破 ----
        if not self._orb_formed:
            if not self._orb_high or not self._orb_low:
                return
            orb_range = self._orb_high - self._orb_low
            if orb_range <= 0:
                return
            self._orb_formed = True
            self._orb_range  = orb_range
            self._orb_mid    = self._orb_low + 0.5 * orb_range
            buf = self._breakout_buffer_pct * orb_range
            self._entry_long  = self._orb_high + buf
            self._entry_short = self._orb_low  - buf
            logger.info(
                "[ORB] %s 区间形成! H=%.2f L=%.2f Range=%.2f | 多头入场=%.2f 空头入场=%.2f",
                symbol, self._orb_high, self._orb_low, orb_range,
                self._entry_long, self._entry_short,
            )

        # 成交量过滤
        if self._vol_filter and len(self._vol_buffer) >= self._vol_lookback:
            vol_ma = sum(list(self._vol_buffer)[-self._vol_lookback:]) / self._vol_lookback
            if bar.volume < self._vol_mult * vol_ma:
                # 诊断：如果价格已接近/突破入场价但被量能过滤拦截，记录一下
                c = bar.close
                if c >= self._entry_long or c <= self._entry_short:
                    logger.info("[ORB] 量能过滤拦截! %s close=%.2f | 入场多=%.2f 入场空=%.2f | vol=%d < 阈值%.0f (MA=%.0f×%.1f)",
                                symbol, c, self._entry_long, self._entry_short,
                                int(bar.volume), vol_ma * self._vol_mult, vol_ma, self._vol_mult)
                return

        # 突破判断（使用收盘价）
        c = bar.close
        # 每5分钟记录一次当前价格 vs 入场价（方便监控）
        bar_min = bar.timestamp.astimezone(ET).minute
        if bar_min % 5 == 0:
            logger.info("[ORB] 监听中: %s close=%.2f | 多头入场=%.2f(差%.2f) 空头入场=%.2f(差%.2f)",
                        symbol, c, self._entry_long, self._entry_long - c,
                        self._entry_short, c - self._entry_short)

        signal = self._check_breakout(symbol, bar)
        if signal:
            self.emit_signal(signal)
            self._signal_fired = True

    def _check_breakout(self, symbol: str, bar) -> Optional[SignalEvent]:
        c = bar.close
        r = self._orb_range

        # 多头突破
        if c >= self._entry_long:
            stop = self._calc_stop(c, OrderSide.BUY, r)
            dist = max(c - stop, 1e-9)
            tp1  = c + self._partial_tp_r * dist
            self._open_stop = stop
            self._open_tp   = tp1
            logger.info("[ORB] %s 多头突破 @ %.2f | stop=%.2f tp=%.2f", symbol, c, stop, tp1)
            return SignalEvent(
                symbol      = symbol,
                side        = OrderSide.BUY,
                strength    = 1.0,
                stop_loss   = stop,
                take_profit = tp1,
                timeframe   = TimeFrame.MIN1.value,
            )

        # 空头突破（long_only_mode 时跳过）
        if c <= self._entry_short:
            if self._long_only:
                logger.info("[ORB] %s 空头突破被 long_only_mode 过滤 @ %.2f", symbol, c)
                return None
            stop = self._calc_stop(c, OrderSide.SELL, r)
            dist = max(stop - c, 1e-9)
            tp1  = c - self._partial_tp_r * dist
            self._open_stop = stop
            self._open_tp   = tp1
            logger.info("[ORB] %s 空头突破 @ %.2f | stop=%.2f tp=%.2f", symbol, c, stop, tp1)
            return SignalEvent(
                symbol      = symbol,
                side        = OrderSide.SELL,
                strength    = 1.0,
                stop_loss   = stop,
                take_profit = tp1,
                timeframe   = TimeFrame.MIN1.value,
            )

        return None

    def _check_exit(self, symbol: str, bar) -> None:
        """检查止损/止盈是否触发，触发则发平仓信号"""
        pos = self._position.get(symbol, 0)
        if pos == 0:
            return

        if pos > 0:  # 多头持仓
            if self._open_stop is not None and bar.low <= self._open_stop:
                logger.info("[ORB] 止损触发: %s low=%.2f ≤ stop=%.2f", symbol, bar.low, self._open_stop)
                self._emit_close(symbol, OrderSide.SELL)
            elif self._open_tp is not None and bar.high >= self._open_tp:
                logger.info("[ORB] 止盈触发: %s high=%.2f ≥ tp=%.2f", symbol, bar.high, self._open_tp)
                self._emit_close(symbol, OrderSide.SELL)

        elif pos < 0:  # 空头持仓
            if self._open_stop is not None and bar.high >= self._open_stop:
                logger.info("[ORB] 止损触发: %s high=%.2f ≥ stop=%.2f", symbol, bar.high, self._open_stop)
                self._emit_close(symbol, OrderSide.BUY)
            elif self._open_tp is not None and bar.low <= self._open_tp:
                logger.info("[ORB] 止盈触发: %s low=%.2f ≤ tp=%.2f", symbol, bar.low, self._open_tp)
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
        self._open_stop = None
        self._open_tp   = None
        logger.info("[ORB] 平仓信号: %s %s", side.value, symbol)

    def _calc_stop(self, entry: float, side: OrderSide, orb_range: float) -> float:
        """根据 stop_style 计算止损价"""
        mid = self._orb_mid

        if self._stop_style == "midline_only":
            return mid

        frac_stop = (
            entry - self._stop_frac * orb_range if side == OrderSide.BUY
            else entry + self._stop_frac * orb_range
        )

        if self._stop_style == "fraction_only":
            return frac_stop

        # midline_or_fraction（默认）：取较保守的止损
        if side == OrderSide.BUY:
            return max(mid, frac_stop)
        else:
            return min(mid, frac_stop)

    # ------------------------------------------------------------------
    # 状态重置
    # ------------------------------------------------------------------

    def _reset_daily(self) -> None:
        self._orb_high:     Optional[float] = None
        self._orb_low:      Optional[float] = None
        self._orb_range:    float           = 0.0
        self._orb_mid:      float           = 0.0
        self._entry_long:   float           = 0.0
        self._entry_short:  float           = 0.0
        self._orb_formed:   bool            = False
        self._signal_fired: bool            = False
        self._vol_buffer: deque             = deque(maxlen=self._vol_lookback + 10)
        # 日内止损/止盈追踪
        self._open_stop: Optional[float]    = None
        self._open_tp:   Optional[float]    = None
        # EOD 平仓不触发 on_fill()，每日开盘手动清零持仓状态
        for s in self.symbols:
            self._position[s] = 0
