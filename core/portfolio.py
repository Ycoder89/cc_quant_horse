"""
core/portfolio.py — 组合管理器抽象基类

职责：
1. 接收 FillEvent，更新持仓和现金
2. 追踪每日 PnL 和权益曲线
3. 提供绩效统计接口（供回测报告和监控面板使用）

实现类：
- portfolio/portfolio.py → BasicPortfolio
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from core.events import Bar, FillEvent, OrderSide

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """单个标的的持仓记录"""
    symbol:        str
    quantity:      int    = 0       # 净持仓（正=多头，负=空头）
    avg_price:     float  = 0.0     # 平均持仓成本
    realized_pnl:  float  = 0.0     # 已实现 PnL
    unrealized_pnl: float = 0.0     # 未实现 PnL（需要最新价更新）

    def is_flat(self) -> bool:
        return self.quantity == 0

    def market_value(self, current_price: float, tick_value: float, tick_size: float) -> float:
        """持仓市值（以点值计算）"""
        return self.quantity * (current_price / tick_size) * tick_value


@dataclass
class EquityPoint:
    """权益曲线数据点"""
    timestamp: datetime
    equity:    float
    cash:      float
    daily_pnl: float


class Portfolio(ABC):
    """
    组合管理器抽象基类。

    事件流：
        FillEvent → on_fill() → 更新持仓/现金
        Bar       → on_bar()  → 更新未实现 PnL
    """

    def __init__(self, initial_equity: float, params: dict | None = None) -> None:
        self.initial_equity = initial_equity
        self.params         = params or {}
        self._cash          = initial_equity
        self._positions:    dict[str, Position] = {}
        self._equity_curve: list[EquityPoint]   = []
        self._all_fills:    list[FillEvent]      = []

    # ------------------------------------------------------------------
    # 必须实现的接口
    # ------------------------------------------------------------------

    @abstractmethod
    def on_fill(self, fill: FillEvent) -> None:
        """
        处理成交回报：
        1. 更新对应标的的 Position（数量、平均成本、已实现 PnL）
        2. 扣减/增加现金
        3. 追加到 _all_fills
        """
        ...

    @abstractmethod
    def on_bar(self, bars: dict[str, Bar]) -> None:
        """
        每根 K 线更新未实现 PnL，并记录权益曲线数据点。
        bars: {symbol: Bar}
        """
        ...

    @abstractmethod
    def current_equity(self) -> float:
        """
        当前账户总净值 = 现金 + 所有持仓的未实现市值
        """
        ...

    @abstractmethod
    def get_performance_stats(self) -> dict:
        """
        返回绩效统计指标字典，至少包含：
        {
            "total_return":   float,   # 总收益率
            "sharpe_ratio":   float,   # 夏普比率（年化）
            "max_drawdown":   float,   # 最大回撤
            "win_rate":       float,   # 胜率
            "profit_factor":  float,   # 盈亏比
            "total_trades":   int,
            "avg_trade_pnl":  float,
        }
        """
        ...

    # ------------------------------------------------------------------
    # 可选重写
    # ------------------------------------------------------------------

    def on_session_start(self, date_str: str) -> None:
        """每日开盘前快照（用于日内 PnL 计算）"""
        pass

    def on_session_end(self, date_str: str) -> None:
        """每日收盘后记录日报"""
        pass

    def get_position(self, symbol: str) -> Optional[Position]:
        return self._positions.get(symbol)

    def get_all_positions(self) -> dict[str, Position]:
        return {s: p for s, p in self._positions.items() if not p.is_flat()}

    def get_equity_curve(self) -> list[EquityPoint]:
        return self._equity_curve

    def get_all_fills(self) -> list[FillEvent]:
        return self._all_fills

    # ------------------------------------------------------------------
    # 内部工具方法
    # ------------------------------------------------------------------

    def _record_equity(self, timestamp: datetime, daily_pnl: float = 0.0) -> None:
        """记录当前权益曲线数据点"""
        point = EquityPoint(
            timestamp=timestamp,
            equity=self.current_equity(),
            cash=self._cash,
            daily_pnl=daily_pnl,
        )
        self._equity_curve.append(point)

    def __repr__(self) -> str:
        equity = self.current_equity() if hasattr(self, '_cash') else self.initial_equity
        return (
            f"Portfolio(equity={equity:.2f}, "
            f"positions={list(self._positions.keys())})"
        )
