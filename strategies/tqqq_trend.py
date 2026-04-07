"""
strategies/tqqq_trend.py — TQQQ 趋势跟踪策略（P7）

核心逻辑：
  信号来源：QQQ 日线收盘 vs N日简单移动平均线（默认200日SMA）
  交易标的：TQQQ（3x 杠杆 QQQ ETF）

  入场：QQQ 收盘 > SMA(N) × (1 + entry_buffer) → 次bar买入 TQQQ
  出场：QQQ 收盘 < SMA(N) × (1 - exit_buffer)  → 次bar卖出 TQQQ

  优势（解决现有策略年化低的根本问题）：
  1. 始终满仓（~95% 资金）：现有策略因每笔仅冒1%风险，大量资金闲置；本策略持有期内100%参与
  2. 3x 杠杆顺势而为：牛市时 TQQQ 收益远超 QQQ，通过趋势过滤避开熊市崩溃（如2022 TQQQ -80%）
  3. 信号简单可靠：200DMA 是机构广泛认可的趋势分界线，减少过拟合风险

  风控：
  - 资金配置模式：不使用"单笔风险%"，而是直接配置账户净值的 capital_allocation_pct（95%）
  - 需配合 risk.yaml 的 risk_etf_trend 节 + --risk-profile etf_trend 参数

数据依赖：
  symbols = ["QQQ", "TQQQ"]
  - QQQ  : 信号来源（日线 close 与 SMA 对比）
  - TQQQ : 实际交易标的

架构规则（必须遵守）：
  - 本文件禁止 import ib_insync
  - 只调用 self.emit_signal()，不操作订单
  - 所有参数从 config/strategies/tqqq_trend.yaml 读取
  - 不在 on_session_start() 中重置持仓（跨日持仓）
"""
from __future__ import annotations

import logging
from typing import Optional

from core.events import DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)

SIGNAL_SYM = "QQQ"    # 趋势判断使用 QQQ
TRADE_SYM  = "TQQQ"   # 实际交易 TQQQ（3x 杠杆）


class TQQQTrendStrategy(Strategy):
    """
    TQQQ 趋势跟踪策略。

    数据流：日线 K 线（QQQ + TQQQ 两标的，来自同一 DataEvent）
    信号：QQQ 收盘 > SMA(N) → 持有 TQQQ；穿越 SMA 以下 → 清仓
    仓位：通过 capital_allocation_pct 满仓配置（默认 95% 账户净值）

    关键状态（跨日保留）：
      _qqq_closes    : QQQ 日线收盘价列表（SMA 计算用）
      _position_info : 持仓信息 {entry_price, entry_date}
    """

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)

        p = params
        self._name = "tqqq_trend_qqq200d"

        # ---- 信号参数 ----
        self._sma_period:    int   = p.get("sma_period", 200)       # 趋势均线周期
        self._entry_buffer:  float = p.get("entry_buffer", 0.0)     # 入场缓冲（避免频繁切换）
        self._exit_buffer:   float = p.get("exit_buffer", 0.0)      # 出场缓冲
        self._min_data_bars: int   = p.get("min_daily_bars_required", self._sma_period + 10)

        # ---- 仓位计算参数（用于无 capital_allocation_pct 时的 fallback）----
        # 与 risk_etf_trend 中的 capital_allocation_pct 配合使用
        # stop_loss 设置为入场价的 5%（极宽，实际不触发）仅供回落到 size_by_risk 时使用
        self._fallback_stop_pct: float = p.get("fallback_stop_pct", 0.95)  # 止损在入场价的 5%

        # ---- 历史数据 ----
        self._qqq_closes: list[float] = []

        # ---- 持仓状态 ----
        self._position_info: Optional[dict] = None  # {entry_price, entry_date}

    # ------------------------------------------------------------------
    # Strategy 接口
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    def on_bar(self, event: DataEvent) -> None:
        qqq_bar  = event.bars.get(SIGNAL_SYM)
        tqqq_bar = event.bars.get(TRADE_SYM)

        # 更新 QQQ 收盘价历史
        if qqq_bar is not None:
            self._qqq_closes.append(qqq_bar.close)

        # 预热不足 → 跳过
        if len(self._qqq_closes) < self._min_data_bars:
            return

        if tqqq_bar is None:
            return

        # ---- 计算 SMA ----
        sma = sum(self._qqq_closes[-self._sma_period:]) / self._sma_period
        qqq_close = self._qqq_closes[-1]

        # ---- 趋势判断 ----
        entry_line = sma * (1.0 + self._entry_buffer)
        exit_line  = sma * (1.0 - self._exit_buffer)

        is_uptrend   = qqq_close > entry_line
        is_downtrend = qqq_close < exit_line

        # ---- 持仓检查 ----
        in_position = self.has_position(TRADE_SYM)

        if is_uptrend and not in_position:
            self._enter(tqqq_bar, sma, qqq_close)
        elif is_downtrend and in_position:
            self._exit(tqqq_bar, sma, qqq_close, "SMA下穿")

    def on_session_start(self, date_str: str) -> None:
        """每日开盘前触发。不重置持仓。"""
        super().on_session_start(date_str)

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """成交回调：平仓时清除持仓记录"""
        super().on_fill(symbol, side, quantity)
        if symbol == TRADE_SYM and side == OrderSide.SELL and not self.has_position(TRADE_SYM):
            self._position_info = None
            logger.info("[TQQQTrend] TQQQ 平仓完成")

    # ------------------------------------------------------------------
    # 内部：入场 / 出场
    # ------------------------------------------------------------------

    def _enter(self, tqqq_bar, sma: float, qqq_close: float) -> None:
        """发出买入 TQQQ 信号"""
        entry_price = tqqq_bar.close

        # 止损：用于 size_by_risk fallback（实际通过 capital_allocation_pct 计算仓位）
        # 设置为入场价的 5%（极宽，基本等同于"标的归零才触发"）
        stop_price = round(entry_price * (1.0 - self._fallback_stop_pct), 4)

        self._position_info = {
            "entry_price": entry_price,
            "entry_date":  getattr(tqqq_bar, "timestamp", None),
        }

        signal = SignalEvent(
            symbol      = TRADE_SYM,
            side        = OrderSide.BUY,
            strength    = 1.0,
            strategy    = self._name,
            stop_loss   = stop_price,
            take_profit = None,
            timeframe   = TimeFrame.DAILY.value,
        )
        self.emit_signal(signal)

        logger.info(
            "[TQQQTrend] 入场信号: QQQ=%.2f > SMA%d=%.2f | TQQQ入场=%.2f | 止损=%.2f",
            qqq_close, self._sma_period, sma, entry_price, stop_price,
        )

    def _exit(self, tqqq_bar, sma: float, qqq_close: float, reason: str) -> None:
        """发出卖出 TQQQ 信号"""
        entry_price = (self._position_info or {}).get("entry_price", 0.0)
        exit_price  = tqqq_bar.close
        pnl_pct     = (exit_price - entry_price) / entry_price * 100 if entry_price > 0 else 0.0

        signal = SignalEvent(
            symbol      = TRADE_SYM,
            side        = OrderSide.SELL,
            strength    = 1.0,
            strategy    = self._name,
            stop_loss   = None,
            take_profit = None,
            timeframe   = TimeFrame.DAILY.value,
        )
        self.emit_signal(signal)
        self._position_info = None  # 立即清除，防止重复出场

        logger.info(
            "[TQQQTrend] 出场信号 [%s]: QQQ=%.2f < SMA%d=%.2f | TQQQ=%.2f (入场=%.2f, 单次PnL=%.1f%%)",
            reason, qqq_close, self._sma_period, sma, exit_price, entry_price, pnl_pct,
        )
