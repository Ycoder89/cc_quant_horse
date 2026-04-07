"""
execution/simulated_execution.py — 回测模拟执行处理器

继承 core.ExecutionHandler，无需 IB 连接。
市价单以"当前 K 线收盘价 + 滑点"成交，手续费从 config 读取。

切换实盘只需将此类替换为 IBExecutionHandler，策略代码零改动。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from queue import Queue
from typing import Optional

from core.events import FillEvent, OrderEvent, OrderSide, OrderType
from core.execution_handler import ExecutionHandler

logger = logging.getLogger(__name__)


class SimulatedExecutionHandler(ExecutionHandler):
    """
    回测用模拟执行器。

    成交规则：
    - 市价单：fill_price = 最新 K 线收盘价 ± slippage_ticks × tick_size
    - 限价单：fill_price = limit_price（简化，不检查是否可成交）
    - 手续费：commission_per_contract × quantity（单边）

    所有参数从 config/settings.yaml 的 backtest 节读取。
    """

    def __init__(
        self,
        event_queue: Queue,
        config: dict,
        initial_equity: float = 100_000.0,
    ) -> None:
        super().__init__(event_queue)
        bt_cfg = config.get("backtest", {})
        self._commission_per_contract: float = bt_cfg.get("commission_per_contract", 2.05)
        self._commission_per_share: float    = bt_cfg.get("commission_per_share", 0.005)
        self._commission_min_per_order: float = bt_cfg.get("commission_min_per_order", 1.0)
        self._slippage_ticks: int            = bt_cfg.get("slippage_ticks", 1)

        # 合约规格（用于计算滑点金额）
        self._contract_specs: dict = {
            s["symbol"]: s
            for s in config.get("symbols", {}).get("futures", [])
        }

        self._equity: float               = initial_equity
        self._positions: dict[str, int]   = {}   # symbol → 净持仓量
        self._current_prices: dict[str, float] = {}  # 最新收盘价（由外部更新）
        self._current_timestamp: Optional[datetime] = None  # 当前 K 线时间戳（由外部更新）
        self._order_count: int            = 0
        self._connected: bool             = False

    # ------------------------------------------------------------------
    # ExecutionHandler 接口实现
    # ------------------------------------------------------------------

    def execute_order(self, order: OrderEvent) -> None:
        """模拟成交：市价单立即成交，产生 FillEvent"""
        self._order_count += 1
        spec = self._contract_specs.get(order.symbol, {})
        # 期货用合约规格的 tick_size，股票用 0.01
        if spec:
            tick_size  = spec.get("tick_size", 0.25)
        else:
            tick_size = 0.01  # 股票标准最小变动
        tick_value = spec.get("tick_value", 1.25)

        # 计算成交价
        base_price = self._current_prices.get(order.symbol, 0.0)
        if order.order_type == OrderType.LIMIT and order.limit_price:
            fill_price = order.limit_price
        else:
            slip = self._slippage_ticks * tick_size
            fill_price = (
                base_price + slip if order.side == OrderSide.BUY
                else base_price - slip
            )

        # 区分期货（按合约）和股票（按股数，最低手续费）
        if order.symbol in self._contract_specs:
            commission = self._commission_per_contract * order.quantity
        else:
            commission = max(
                self._commission_per_share * order.quantity,
                self._commission_min_per_order,
            )

        # 更新模拟持仓
        direction = 1 if order.side == OrderSide.BUY else -1
        self._positions[order.symbol] = (
            self._positions.get(order.symbol, 0) + direction * order.quantity
        )

        fill = FillEvent(
            symbol     = order.symbol,
            side       = order.side,
            quantity   = order.quantity,
            fill_price = fill_price,
            commission = commission,
            strategy   = order.strategy,
            order_id   = f"sim_{self._order_count:05d}",
            timestamp  = self._current_timestamp or datetime.now(timezone.utc),
        )
        self._emit_fill(fill)

    def cancel_order(self, order_id: str) -> bool:
        return True  # 回测中取消总是成功

    def get_account_equity(self) -> float:
        return self._equity

    def get_positions(self) -> dict[str, int]:
        return dict(self._positions)

    def connect(self) -> None:
        self._connected = True
        logger.info("[SimulatedExecution] 已就绪（回测模式）")

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    # ------------------------------------------------------------------
    # 回测引擎专用接口
    # ------------------------------------------------------------------

    def update_price(self, symbol: str, price: float, timestamp: Optional[datetime] = None) -> None:
        """每根 K 线到达时，由 BacktestEngine 调用更新最新收盘价和时间戳"""
        self._current_prices[symbol] = price
        if timestamp is not None:
            self._current_timestamp = timestamp

    def update_equity(self, equity: float) -> None:
        """由 Portfolio 回调更新账户净值，供风控层查询"""
        self._equity = equity
