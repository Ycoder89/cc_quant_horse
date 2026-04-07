"""
strategies/vix_reversion.py — VIX 恐慌回归策略

核心逻辑：
  1. VIX 日线收盘涨幅 ≥ vix_spike_pct（默认20%）
     AND VIX 当日收盘 ≥ 20日均线 × vix_ma_mult（默认1.3）
     AND VIX ≥ min_vix_level（默认20）
  2. 次日买入 SPY（恐慌顶部做多，等待均值回归）
  3. 出场（三重退出机制）：
     a. VIX 日线收盘回到 20日均线以下 → 平仓（恐慌消退）
     b. SPY 收盘跌破止损价 (entry × (1 - stop_pct)) → 平仓
     c. 时间止损：持仓超过 max_hold_days 天 → 强制平仓

数据依赖：
  - symbols = ["SPY", "VIX"]（两个标的均从 stocks_data.db 读取）
  - VIX 仅作信号源，不参与交易；SPY 是实际交易标的

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/vix_reversion.yaml 读取
  - 不在 on_session_start() 中重置持仓状态（跨日持仓保留）
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

TRADE_SYM  = "SPY"   # 实际交易标的
SIGNAL_SYM = "VIX"   # 信号来源标的


class VIXReversionStrategy(Strategy):
    """
    VIX 恐慌回归策略（日线）。

    数据流：日线 K 线（SPY + VIX 两标的，来自同一 DataEvent）
    信号：VIX 大幅跳升超过阈值 → 次日买入 SPY
    出场：VIX 回落至20日均线 / SPY 止损 / 时间止损

    关键状态（跨日保留，不在 on_session_start 重置）：
      _vix_history    : VIX 日线历史（计算均线用）
      _spy_history    : SPY 日线历史（监控止损用）
      _pending_entry  : True = 信号已触发，等待下一根 bar 入场
      _entry_wait     : 入场等待天数计数
      _position_info  : 持仓信息 {entry_price, stop, hold_days}
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params
        self._name = "vix_reversion_spy_daily"

        # ---- VIX 信号参数 ----
        self._vix_spike_pct:  float = p.get("vix_spike_pct",  0.20)   # VIX日涨幅阈值
        self._vix_ma_period:  int   = p.get("vix_ma_period",  20)     # 均线周期
        self._vix_ma_mult:    float = p.get("vix_ma_mult",    1.30)   # 需高于均线×倍数
        self._min_vix_level:  float = p.get("min_vix_level",  20.0)   # VIX绝对水平下限
        self._min_daily_bars: int   = p.get("min_daily_bars_required", 25)

        # ---- 入场等待 ----
        self._max_entry_wait: int = p.get("max_entry_wait_days", 3)

        # ---- 出场参数 ----
        self._stop_pct:       float = p.get("stop_pct",        0.03)   # SPY止损（0=禁用）
        self._max_hold_days:  int   = p.get("max_hold_days",   40)     # 时间止损
        # VIX 出场模式（两选一）：
        #   exit_vix_level > 0  → VIX 绝对值降到此水平出场（推荐：20，回到"正常"水平）
        #   exit_vix_level <= 0 → 原逻辑：VIX < 20日均线时出场
        self._exit_vix_level: float = p.get("exit_vix_level", 0.0)

        # ---- 历史数据 ----
        self._vix_history: list[dict] = []   # 已完成日线 bar
        self._spy_history: list[dict] = []

        # ---- 信号/持仓状态 ----
        self._pending_entry: bool  = False
        self._entry_wait:    int   = 0
        self._position_info: Optional[dict] = None  # {entry_price, stop, hold_days}

    # ------------------------------------------------------------------
    # Strategy 接口
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    def on_bar(self, event: DataEvent) -> None:
        vix_bar = event.bars.get(SIGNAL_SYM)
        spy_bar = event.bars.get(TRADE_SYM)

        # 更新历史
        if vix_bar is not None:
            self._vix_history.append({
                "open": vix_bar.open, "high": vix_bar.high,
                "low":  vix_bar.low,  "close": vix_bar.close,
            })
        if spy_bar is not None:
            self._spy_history.append({
                "open": spy_bar.open, "high": spy_bar.high,
                "low":  spy_bar.low,  "close": spy_bar.close,
            })

        # 预热不足 → 跳过
        if len(self._vix_history) < self._min_daily_bars:
            return
        if not self._spy_history:
            return

        vix_now = self._vix_history[-1]["close"]
        spy_now = self._spy_history[-1]["close"]
        bar_ts  = spy_bar.timestamp if spy_bar else datetime.now(timezone.utc)

        # 优先级：有持仓 > 待入场 > 检查新信号
        if self.has_position(TRADE_SYM) and self._position_info:
            self._check_exit(vix_now, spy_now, bar_ts)
        elif self._pending_entry:
            self._try_enter(spy_now, bar_ts)
        else:
            self._check_vix_signal(vix_now)

    def on_session_start(self, date_str: str) -> None:
        """
        每日开盘前触发（日线数据下每根bar前都会触发）。
        只递增持仓天数，不重置任何持仓状态。
        """
        super().on_session_start(date_str)
        if self._position_info is not None:
            self._position_info["hold_days"] = self._position_info.get("hold_days", 0) + 1

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """成交回调：平仓时清除持仓信息"""
        super().on_fill(symbol, side, quantity)
        if symbol == TRADE_SYM and side == OrderSide.SELL and not self.has_position(TRADE_SYM):
            self._position_info = None
            logger.info("[VIXReversion] %s 平仓完成", TRADE_SYM)

    # ------------------------------------------------------------------
    # 核心信号逻辑
    # ------------------------------------------------------------------

    def _check_vix_signal(self, vix_close: float) -> None:
        """判断 VIX 是否满足恐慌入场条件"""
        if len(self._vix_history) < 2:
            return

        prev_vix   = self._vix_history[-2]["close"]
        if prev_vix <= 0:
            return
        vix_change = (vix_close - prev_vix) / prev_vix

        vix_closes = [b["close"] for b in self._vix_history]
        vix_ma20   = sum(vix_closes[-self._vix_ma_period:]) / self._vix_ma_period

        spike_ok = vix_change >= self._vix_spike_pct
        ma_ok    = vix_close  >= vix_ma20 * self._vix_ma_mult
        lvl_ok   = vix_close  >= self._min_vix_level

        if spike_ok and ma_ok and lvl_ok:
            self._pending_entry = True
            self._entry_wait    = 0
            logger.info(
                "[VIXReversion] 恐慌信号: VIX=%.2f (+%.1f%%), MA20=%.2f (×%.2f) → 次日买SPY",
                vix_close, vix_change * 100, vix_ma20, vix_close / vix_ma20,
            )

    def _try_enter(self, spy_close: float, bar_ts: datetime) -> None:
        """信号已触发，尝试发出买入信号"""
        self._entry_wait += 1

        if self._entry_wait > self._max_entry_wait:
            logger.info(
                "[VIXReversion] 入场等待超时（%d天），信号取消", self._entry_wait
            )
            self._pending_entry = False
            return

        # 止损价（stop_pct=0 时用 20% 极宽止损仅用于仓位计算，实际不触发）
        effective_stop_pct = self._stop_pct if self._stop_pct > 0 else 0.20
        stop_price = round(spy_close * (1.0 - effective_stop_pct), 4)

        self._position_info = {
            "entry_price": spy_close,
            "stop":        stop_price,
            "hold_days":   0,
        }

        signal = SignalEvent(
            symbol      = TRADE_SYM,
            side        = OrderSide.BUY,
            strength    = 1.0,
            strategy    = self._name,
            stop_loss   = stop_price,
            timeframe   = TimeFrame.DAILY.value,
            timestamp   = bar_ts,
        )
        self.emit_signal(signal)
        self._pending_entry = False

        logger.info(
            "[VIXReversion] 入场 → 买入SPY: spy=%.2f, stop=%.2f (-%0.1f%%)",
            spy_close, stop_price, self._stop_pct * 100,
        )

    def _check_exit(self, vix_close: float, spy_close: float, bar_ts: datetime) -> None:
        """检查三重出场条件"""
        info  = self._position_info
        hold  = info.get("hold_days", 0)
        stop  = info["stop"]

        vix_closes = [b["close"] for b in self._vix_history]
        vix_ma20   = sum(vix_closes[-self._vix_ma_period:]) / self._vix_ma_period

        reason = None
        # 止损（stop_pct=0 时禁用）
        if self._stop_pct > 0 and spy_close <= stop:
            reason = f"止损 SPY={spy_close:.2f} ≤ stop={stop:.2f}"
        # VIX 出场：绝对水平 or 相对均线
        elif self._exit_vix_level > 0 and vix_close <= self._exit_vix_level:
            reason = f"VIX回归绝对水平 VIX={vix_close:.2f} ≤ {self._exit_vix_level}"
        elif self._exit_vix_level <= 0 and vix_close <= vix_ma20:
            reason = f"VIX回归均线 VIX={vix_close:.2f} ≤ MA20={vix_ma20:.2f}"
        elif hold >= self._max_hold_days:
            reason = f"时间止损 持仓{hold}天"

        if reason:
            signal = SignalEvent(
                symbol    = TRADE_SYM,
                side      = OrderSide.SELL,
                strength  = 1.0,
                strategy  = self._name,
                timeframe = TimeFrame.DAILY.value,
                timestamp = bar_ts,
            )
            self.emit_signal(signal)
            logger.info("[VIXReversion] 出场: %s", reason)
