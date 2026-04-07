"""
risk/risk_manager.py — 风控管理器实现

继承 core.RiskManager，实现旧系统的三重风控逻辑：
  1. 日内亏损超限 → 停止开仓
  2. 连续亏损次数超限 → 停止开仓
  3. 当日交易次数超限 → 停止开仓

仓位计算使用 risk/position_sizer.py 的 size_by_risk()。
所有参数从 config/risk.yaml 读取。
"""
from __future__ import annotations

import logging
from datetime import date
from queue import Queue

from core.events import FillEvent, OrderEvent, OrderSide, OrderType, SignalEvent
from core.risk_manager import RiskManager, RiskState
from risk.position_sizer import size_by_risk

logger = logging.getLogger(__name__)


class BasicRiskManager(RiskManager):
    """
    基础风控管理器。

    风控检查顺序（任一触发则拦截信号）：
      1. 日内累计亏损 ≥ max_daily_loss × equity
      2. 连续亏损次数 ≥ max_consecutive_losses
      3. 当日交易次数 ≥ max_trades_per_day

    仓位计算：size_by_risk()（固定比例风险法）
    """

    def __init__(
        self,
        event_queue: Queue,
        config: dict,
        execution_handler=None,   # 用于查询实时账户净值
        portfolio=None,           # 内部 Portfolio（优先用于持仓判断，避免跨终端干扰）
    ) -> None:
        super().__init__(event_queue)
        risk_cfg  = config.get("risk", {})
        costs_cfg = config.get("backtest", {})

        self._max_risk_per_trade:      float = risk_cfg.get("max_risk_per_trade", 0.005)
        self._max_daily_loss:          float = risk_cfg.get("max_daily_loss", 0.06)
        self._max_consecutive_losses:  int   = risk_cfg.get("max_consecutive_losses", 2)
        self._max_trades_per_day:      int   = risk_cfg.get("max_trades_per_day", 6)

        # 满仓配置模式（ETF趋势策略用）：直接按账户净值比例分配仓位，跳过 stop_distance 公式
        self._capital_allocation_pct:  float = risk_cfg.get("capital_allocation_pct", 0.0)

        self._commission_per_side:     float = costs_cfg.get("commission_per_contract", 2.05)
        self._slippage_ticks_per_side: int   = costs_cfg.get("slippage_ticks", 1)

        # 合约规格：{symbol: {tick_size, tick_value, min_quantity, max_quantity}}
        self._contract_specs: dict = {}
        for spec in config.get("symbols", {}).get("futures", []):
            self._contract_specs[spec["symbol"]] = spec
        # 从 risk.yaml 的 contract_specs 覆盖（优先级更高）
        for sym, spec in config.get("contract_specs", {}).items():
            self._contract_specs[sym] = spec

        # 执行层引用（查询实时净值）
        self._execution = execution_handler

        # 内部 Portfolio 引用（优先用于持仓判断，多终端场景避免跨终端干扰）
        self._portfolio = portfolio

        # 每日开盘净值快照（用于计算日内亏损）
        self._day_start_equity: float = 0.0

    # ------------------------------------------------------------------
    # RiskManager 接口实现
    # ------------------------------------------------------------------

    def on_signal(self, signal: SignalEvent) -> None:
        """接收策略信号，风控检查通过后发出 OrderEvent"""
        # 优先使用内部 Portfolio 持仓（本终端视角），避免跨终端干扰
        existing_pos = 0
        if self._portfolio:
            pos = self._portfolio.get_position(signal.symbol)
            existing_pos = pos.quantity if pos and not pos.is_flat() else 0
        elif self._execution:
            existing_pos = self._execution.get_positions().get(signal.symbol, 0)

        # ---- 平仓信号：反向信号直接放行，不经过开仓风控 ----
        if existing_pos != 0:
            existing_side = OrderSide.BUY if existing_pos > 0 else OrderSide.SELL
            if signal.side != existing_side:
                # 反向 = 平仓信号（止损/止盈/手动平仓）
                # close_qty 不为 None 时执行部分平仓，否则全平
                raw_close = abs(existing_pos)
                if signal.close_qty is not None:
                    close_qty = min(signal.close_qty, raw_close)  # 不能超过持仓
                else:
                    close_qty = raw_close
                close_order = OrderEvent(
                    symbol     = signal.symbol,
                    side       = signal.side,
                    quantity   = close_qty,
                    order_type = OrderType.MARKET,
                    strategy   = signal.strategy,
                )
                logger.info(
                    "[RiskManager] 平仓信号放行: %s %s qty=%d%s",
                    signal.side.value, signal.symbol, close_qty,
                    f"（部分平仓，剩余 {raw_close - close_qty}）" if close_qty < raw_close else "",
                )
                self._emit_order(close_order)
                return
            else:
                # 同向 = 加仓意图，直接拦截（防止仓位累积）
                self._block_signal(signal, f"已有持仓 {existing_pos} 手，忽略同向信号")
                return

        # ---- 开仓信号：经过完整风控检查 ----
        if not self.is_trading_allowed():
            self._block_signal(signal, self._block_reason())
            return

        equity = self._get_equity()
        qty    = self.calculate_quantity(signal, equity)
        if qty <= 0:
            self._block_signal(signal, f"仓位计算结果为 0（equity={equity:.0f}, stop={signal.stop_loss}）")
            return

        order = OrderEvent(
            symbol     = signal.symbol,
            side       = signal.side,
            quantity   = qty,
            order_type = OrderType.MARKET,
            strategy   = signal.strategy,
        )
        self.state.daily_trades += 1
        self._emit_order(order)

    def on_fill(self, fill: FillEvent) -> None:
        """接收成交回报，更新风控状态"""
        # 计算本次交易的 PnL（简单估算：成交金额方向）
        spec       = self._contract_specs.get(fill.symbol, {})
        tick_value = spec.get("tick_value", 1.25)

        # PnL 由 Portfolio 精确计算，这里只追踪胜负用于连续亏损检查
        # 通过 fill 的方向和价格无法直接得到 PnL，依赖外部调用 record_trade_result()
        pass

    def record_trade_result(self, pnl: float) -> None:
        """
        由 Portfolio.on_fill() 成交后调用，传入本次交易实现 PnL。
        用于更新日内 PnL 和连续亏损计数。
        """
        self.state.daily_pnl += pnl
        if pnl < 0:
            self.state.consecutive_losses += 1
        else:
            self.state.consecutive_losses = 0

        logger.info(
            "[RiskManager] 交易结果: pnl=%.2f | 日内PnL=%.2f | 连续亏损=%d",
            pnl, self.state.daily_pnl, self.state.consecutive_losses,
        )

    def calculate_quantity(self, signal: SignalEvent, account_equity: float) -> int:
        """计算仓位手数。支持两种模式：
        1. capital_allocation_pct > 0：满仓模式，直接按净值百分比分配（ETF趋势策略用）
        2. 默认：固定比例风险法（stop_distance × risk_pct）
        """
        spec = (self._contract_specs.get(signal.symbol)
                or self._contract_specs.get("STOCK_DEFAULT", {}))
        min_qty = spec.get("min_quantity", 1)
        max_qty = spec.get("max_quantity", 10)

        # 名义价值上限（max_notional）：适用于股票，防止高价股单笔超额
        max_notional = spec.get("max_notional", 0)
        if max_notional > 0:
            price = self._get_current_price(signal.symbol)
            if price > 0:
                notional_cap = int(max_notional / price)
                max_qty = min(max_qty, max(1, notional_cap))
                logger.debug(
                    "[RiskManager] notional_cap: %s price=%.2f max_notional=%d → cap=%d",
                    signal.symbol, price, max_notional, notional_cap,
                )

        # ---- 满仓配置模式 ----
        if self._capital_allocation_pct > 0.0:
            price = self._get_current_price(signal.symbol)
            if price <= 0:
                logger.warning("[RiskManager] 满仓模式：无法获取 %s 当前价格", signal.symbol)
                return 0
            qty = int(account_equity * self._capital_allocation_pct / price)
            if qty <= 0:
                return 0
            result = max(min_qty, min(max_qty, qty))
            logger.info(
                "[RiskManager] 满仓模式: %s qty=%d (equity=%.0f × %.0f%% / price=%.2f)",
                signal.symbol, result, account_equity, self._capital_allocation_pct * 100, price,
            )
            return result

        # ---- 固定比例风险法 ----
        if signal.stop_loss is None:
            logger.warning("[RiskManager] 信号无止损价，无法计算仓位: %s", signal.symbol)
            return 0

        # 当前市场价（从信号中推断，实际由执行层的最新价决定）
        # 这里用 stop_loss 反推 stop_distance 只是估算，实际 entry 在执行时确定
        # 策略应在 SignalEvent 中提供合理的 stop_loss
        entry = self._get_current_price(signal.symbol)
        if entry <= 0:
            return 0

        stop_distance = abs(entry - signal.stop_loss)
        if stop_distance <= 0:
            return 0

        tick_size  = spec.get("tick_size", 0.25)
        tick_value = spec.get("tick_value", 1.25)

        return size_by_risk(
            equity                  = account_equity,
            risk_pct                = self._max_risk_per_trade,
            stop_distance           = stop_distance,
            tick_size               = tick_size,
            tick_value              = tick_value,
            commission_per_side     = self._commission_per_side,
            slippage_ticks_per_side = self._slippage_ticks_per_side,
            min_qty                 = min_qty,
            max_qty                 = max_qty,
        )

    def is_trading_allowed(self) -> bool:
        """检查三重风控条件"""
        equity = self._get_equity()
        if self.state.daily_pnl <= -(self._max_daily_loss * equity):
            return False
        if self.state.consecutive_losses >= self._max_consecutive_losses:
            return False
        if self.state.daily_trades >= self._max_trades_per_day:
            return False
        return True

    def on_session_start(self, date_str: str) -> None:
        """每日开盘重置状态，快照当前净值"""
        super().on_session_start(date_str)
        self._day_start_equity = self._get_equity()

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def set_execution_handler(self, execution_handler) -> None:
        """延迟注入执行层（避免循环依赖）"""
        self._execution = execution_handler

    def _get_equity(self) -> float:
        if self._execution is not None:
            return self._execution.get_account_equity()
        return 100_000.0  # 回退默认值

    def _get_current_price(self, symbol: str) -> float:
        """从执行层获取最新价格（SimulatedExecutionHandler 提供）"""
        if self._execution and hasattr(self._execution, "_current_prices"):
            return self._execution._current_prices.get(symbol, 0.0)
        return 0.0

    def _block_reason(self) -> str:
        equity = self._get_equity()
        if self.state.daily_pnl <= -(self._max_daily_loss * equity):
            return f"日内亏损超限 ({self.state.daily_pnl:.2f} ≤ -{self._max_daily_loss*equity:.2f})"
        if self.state.consecutive_losses >= self._max_consecutive_losses:
            return f"连续亏损 {self.state.consecutive_losses} 次"
        if self.state.daily_trades >= self._max_trades_per_day:
            return f"当日交易次数已达上限 ({self.state.daily_trades})"
        return "未知原因"
