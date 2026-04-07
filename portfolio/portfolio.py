"""
portfolio/portfolio.py — 组合管理器实现

继承 core.Portfolio，追踪持仓、现金、PnL 和权益曲线。
每根 K 线调用 on_bar() 更新未实现 PnL 并记录权益曲线快照。
成交时调用 on_fill() 更新持仓和现金，并通知风控层交易结果。
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Optional

from core.events import Bar, FillEvent, OrderSide
from core.portfolio import Portfolio, Position, EquityPoint

logger = logging.getLogger(__name__)


class BasicPortfolio(Portfolio):
    """
    基础组合管理器。

    持仓 PnL 计算方式（期货）：
        unrealized_pnl = (current_price - avg_price) / tick_size × tick_value × quantity
    """

    def __init__(
        self,
        initial_equity: float,
        config: dict,
        risk_manager=None,          # 注入风控层，用于通知交易结果
        execution_handler=None,     # 注入执行层，用于同步净值
    ) -> None:
        super().__init__(initial_equity)
        self._risk_manager   = risk_manager
        self._execution      = execution_handler

        # 合约规格（用于未实现 PnL 计算）
        self._contract_specs: dict = {}
        for spec in config.get("symbols", {}).get("futures", []):
            self._contract_specs[spec["symbol"]] = spec
        for sym, spec in config.get("contract_specs", {}).items():
            self._contract_specs[sym] = spec

        # 日内追踪
        self._day_start_equity: float = initial_equity
        self._realized_pnl_total: float = 0.0
        # Bug E 修复：暴露最近一笔平仓 realized_pnl（供 trader.py 写入 CSV）
        self.last_realized_pnl: float = 0.0

    # ------------------------------------------------------------------
    # Portfolio 接口实现
    # ------------------------------------------------------------------

    def on_fill(self, fill: FillEvent) -> None:
        """处理成交：更新持仓、现金，通知风控层"""
        self._all_fills.append(fill)

        symbol = fill.symbol
        if symbol not in self._positions:
            self._positions[symbol] = Position(symbol=symbol)

        pos    = self._positions[symbol]
        spec   = self._contract_specs.get(symbol) or self._contract_specs.get("STOCK_DEFAULT", {})
        tick_size  = spec.get("tick_size", 0.25)
        tick_value = spec.get("tick_value", 1.25)

        realized_pnl = 0.0

        if fill.side == OrderSide.BUY:
            if pos.quantity < 0:
                # 空头平仓：计算实现 PnL
                close_qty    = min(fill.quantity, abs(pos.quantity))
                realized_pnl = (
                    (pos.avg_price - fill.fill_price) / tick_size
                    * tick_value * close_qty
                )
                pos.realized_pnl += realized_pnl
                pos.quantity     += close_qty
                # 剩余数量开多
                remaining = fill.quantity - close_qty
                if remaining > 0:
                    pos.avg_price = fill.fill_price
                    pos.quantity += remaining
            else:
                # 加多仓：加权平均成本
                total_qty       = pos.quantity + fill.quantity
                pos.avg_price   = (
                    (pos.avg_price * pos.quantity + fill.fill_price * fill.quantity)
                    / total_qty if total_qty > 0 else fill.fill_price
                )
                pos.quantity    = total_qty

        else:  # SELL
            if pos.quantity > 0:
                # 多头平仓：计算实现 PnL
                close_qty    = min(fill.quantity, pos.quantity)
                realized_pnl = (
                    (fill.fill_price - pos.avg_price) / tick_size
                    * tick_value * close_qty
                )
                pos.realized_pnl += realized_pnl
                pos.quantity     -= close_qty
                # 剩余数量开空
                remaining = fill.quantity - close_qty
                if remaining > 0:
                    pos.avg_price = fill.fill_price
                    pos.quantity -= remaining
            else:
                # 加空仓
                total_qty     = abs(pos.quantity) + fill.quantity
                pos.avg_price = (
                    (pos.avg_price * abs(pos.quantity) + fill.fill_price * fill.quantity)
                    / total_qty if total_qty > 0 else fill.fill_price
                )
                pos.quantity -= fill.quantity

        # 平仓后重置未实现 PnL（否则 current_equity 会重复计算）
        if pos.quantity == 0:
            pos.unrealized_pnl = 0.0

        # 扣除手续费
        self._cash -= fill.commission
        self._realized_pnl_total += realized_pnl
        self.last_realized_pnl = realized_pnl  # Bug E: 供 trader.py 读取写入 CSV

        # 同步净值到执行层（风控层查询用）
        if self._execution and hasattr(self._execution, "update_equity"):
            self._execution.update_equity(self.current_equity())

        # 通知风控层交易结果（平仓时才有 PnL）
        if realized_pnl != 0 and self._risk_manager:
            self._risk_manager.record_trade_result(realized_pnl - fill.commission)

        logger.debug(
            "[Portfolio] Fill: %s %s %d @ %.2f | realized_pnl=%.2f | equity=%.2f",
            fill.side.value, symbol, fill.quantity, fill.fill_price,
            realized_pnl, self.current_equity(),
        )

    def on_bar(self, bars: dict[str, Bar]) -> None:
        """每根 K 线更新未实现 PnL，记录权益曲线快照"""
        for symbol, bar in bars.items():
            if symbol not in self._positions:
                continue
            pos  = self._positions[symbol]
            spec = self._contract_specs.get(symbol) or self._contract_specs.get("STOCK_DEFAULT", {})
            tick_size  = spec.get("tick_size", 0.25)
            tick_value = spec.get("tick_value", 1.25)

            if pos.quantity != 0:
                pnl_ticks = (
                    (bar.close - pos.avg_price) / tick_size
                    if pos.quantity > 0
                    else (pos.avg_price - bar.close) / tick_size
                )
                pos.unrealized_pnl = pnl_ticks * tick_value * abs(pos.quantity)

        # 记录权益曲线（每根 K 线一个快照）
        ts = next(iter(bars.values())).timestamp if bars else datetime.now(timezone.utc)
        self._record_equity(ts, daily_pnl=self.current_equity() - self._day_start_equity)

    def current_equity(self) -> float:
        """现金余额 + 已实现 PnL + 未实现 PnL"""
        unrealized = sum(
            p.unrealized_pnl for p in self._positions.values()
        )
        return self._cash + self._realized_pnl_total + unrealized

    def get_performance_stats(self) -> dict:
        """计算回测绩效指标"""
        if not self._equity_curve:
            return {}

        import numpy as np
        equities = [p.equity for p in self._equity_curve]
        returns  = np.diff(equities) / np.array(equities[:-1])

        # 最大回撤
        peak = equities[0]
        max_dd = 0.0
        for eq in equities:
            peak   = max(peak, eq)
            max_dd = max(max_dd, (peak - eq) / peak if peak > 0 else 0)

        # 夏普（年化，假设 252 交易日 × 390 分钟）
        if len(returns) > 1 and returns.std() > 0:
            sharpe = (returns.mean() / returns.std()) * math.sqrt(252 * 390)
        else:
            sharpe = 0.0

        # 逐笔配对计算胜率和盈亏比
        # 每个标的：开仓 fill 记录入场价，平仓 fill 计算该笔 PnL
        trade_pnls = self._compute_trade_pnls()
        total_trades = len(trade_pnls)
        wins = sum(1 for pnl in trade_pnls if pnl > 0)
        losses = sum(1 for pnl in trade_pnls if pnl < 0)
        win_rate = wins / total_trades if total_trades > 0 else 0.0

        avg_win = (sum(p for p in trade_pnls if p > 0) / wins) if wins > 0 else 0.0
        avg_loss = abs(sum(p for p in trade_pnls if p < 0) / losses) if losses > 0 else 0.0
        profit_factor = avg_win / avg_loss if avg_loss > 0 else 0.0

        return {
            "total_return":  (equities[-1] - equities[0]) / equities[0] if equities[0] else 0,
            "sharpe_ratio":  round(sharpe, 3),
            "max_drawdown":  round(max_dd, 4),
            "final_equity":  round(equities[-1], 2),
            "total_trades":  total_trades,
            "total_fills":   len(self._all_fills),
            "win_rate":      round(win_rate, 4),
            "profit_factor": round(profit_factor, 3),
            "avg_trade_pnl": round(sum(trade_pnls) / total_trades, 2) if total_trades > 0 else 0.0,
        }

    def _compute_trade_pnls(self) -> list[float]:
        """
        逐笔配对 fills，计算每笔完整交易的 PnL。
        开仓 fill 记录方向和价格，遇到反向 fill 视为平仓并计算盈亏。
        """
        # 每个标的维护一个"未平仓"队列
        open_entries: dict[str, list[tuple[OrderSide, float, int]]] = {}
        trade_pnls: list[float] = []

        for fill in self._all_fills:
            sym = fill.symbol
            spec = self._contract_specs.get(sym) or self._contract_specs.get("STOCK_DEFAULT", {})
            tick_size = spec.get("tick_size", 0.25)
            tick_value = spec.get("tick_value", 1.25)

            if sym not in open_entries:
                open_entries[sym] = []

            entries = open_entries[sym]

            if entries and entries[0][0] != fill.side:
                # 反向 fill = 平仓
                remaining = fill.quantity
                while remaining > 0 and entries:
                    entry_side, entry_price, entry_qty = entries[0]
                    close_qty = min(remaining, entry_qty)

                    if entry_side == OrderSide.BUY:
                        pnl = (fill.fill_price - entry_price) / tick_size * tick_value * close_qty
                    else:
                        pnl = (entry_price - fill.fill_price) / tick_size * tick_value * close_qty

                    pnl -= fill.commission * (close_qty / fill.quantity)
                    trade_pnls.append(pnl)

                    if close_qty >= entry_qty:
                        entries.pop(0)
                    else:
                        entries[0] = (entry_side, entry_price, entry_qty - close_qty)
                    remaining -= close_qty

                # 剩余部分视为新的反向开仓
                if remaining > 0:
                    entries.append((fill.side, fill.fill_price, remaining))
            else:
                # 同向 fill = 加仓或开仓
                entries.append((fill.side, fill.fill_price, fill.quantity))

        return trade_pnls

    def on_session_start(self, date_str: str) -> None:
        self._day_start_equity = self.current_equity()

    def get_internal_positions(self) -> dict[str, int]:
        """获取内部持仓快照 {symbol: net_quantity}，用于对账"""
        result: dict[str, int] = {}
        for symbol, pos in self._positions.items():
            if pos.quantity != 0:
                result[symbol] = pos.quantity
        return result

    def reconcile_positions(self, broker_positions: dict[str, int]) -> list[str]:
        """
        对比内部持仓与经纪商实际持仓。

        Args:
            broker_positions: 经纪商返回的 {symbol: net_quantity}

        Returns:
            差异描述列表（空列表=一致）
        """
        internal = self.get_internal_positions()
        discrepancies: list[str] = []

        all_symbols = set(internal.keys()) | set(broker_positions.keys())
        for sym in sorted(all_symbols):
            internal_qty = internal.get(sym, 0)
            broker_qty = broker_positions.get(sym, 0)
            if internal_qty != broker_qty:
                discrepancies.append(
                    f"{sym}: 内部={internal_qty}, IB={broker_qty}, 差异={internal_qty - broker_qty}"
                )

        return discrepancies

    def force_sync_position(self, symbol: str, target_qty: int) -> None:
        """强制将内部持仓同步至目标数量（对账自动修复专用）。

        仅修改 Position.quantity，不影响 PnL 或 cash。
        当 target_qty=0 时清零持仓。
        """
        if symbol not in self._positions:
            if target_qty == 0:
                return  # 本来就没有，无需操作
            self._positions[symbol] = Position(symbol=symbol)

        pos = self._positions[symbol]
        old_qty = pos.quantity
        pos.quantity = target_qty
        if target_qty == 0:
            pos.unrealized_pnl = 0.0
        logger.info(
            "[Portfolio] 强制同步: %s qty=%d → %d（对账修复）",
            symbol, old_qty, target_qty,
        )

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def set_risk_manager(self, rm) -> None:
        self._risk_manager = rm

    def set_execution_handler(self, ex) -> None:
        self._execution = ex

    def print_summary(self) -> None:
        stats = self.get_performance_stats()
        print(f"\n{'='*55}")
        print(f"  回测结果摘要")
        print(f"{'='*55}")
        print(f"  初始净值:   ${self.initial_equity:>12,.2f}")
        print(f"  最终净值:   ${stats.get('final_equity', 0):>12,.2f}")
        print(f"  总收益率:   {stats.get('total_return', 0)*100:>11.2f}%")
        print(f"  夏普比率:   {stats.get('sharpe_ratio', 0):>12.3f}")
        print(f"  最大回撤:   {stats.get('max_drawdown', 0)*100:>11.2f}%")
        print(f"  胜率:       {stats.get('win_rate', 0)*100:>11.2f}%")
        print(f"  盈亏比:     {stats.get('profit_factor', 0):>12.3f}")
        print(f"  平均盈亏:   ${stats.get('avg_trade_pnl', 0):>12.2f}")
        print(f"  完整交易数: {stats.get('total_trades', 0):>12}")
        print(f"  总成交笔数: {stats.get('total_fills', 0):>12}")
        print(f"{'='*55}\n")
