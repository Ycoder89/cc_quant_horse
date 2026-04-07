"""
core/execution_handler.py — 执行处理器抽象基类

规则（最重要）：
1. 策略层和风控层禁止直接 import ib_insync
2. 所有 IB API 调用必须封装在 IBExecutionHandler 中
3. 回测使用 SimulatedExecutionHandler，接口完全相同
4. 切换回测/实盘只需替换实现类，策略代码零改动

实现类：
- execution/simulated_execution.py → SimulatedExecutionHandler（回测）
- execution/ib_execution.py        → IBExecutionHandler（实盘/纸面）
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from queue import Queue
from typing import Optional

from core.events import FillEvent, OrderEvent

logger = logging.getLogger(__name__)


class ExecutionHandler(ABC):
    """
    经纪商执行层抽象基类。

    职责：
    1. 接收 OrderEvent，提交至经纪商（IB）或模拟撮合
    2. 生成 FillEvent 推送到事件队列
    3. 提供账户信息查询接口（净值、持仓）
    """

    def __init__(self, event_queue: Queue, params: dict | None = None) -> None:
        self.event_queue = event_queue
        self.params      = params or {}

    # ------------------------------------------------------------------
    # 必须实现的接口
    # ------------------------------------------------------------------

    @abstractmethod
    def execute_order(self, order: OrderEvent) -> None:
        """
        提交订单。
        成交后调用 _emit_fill() 将 FillEvent 推送到队列。
        部分成交或拒绝情况下也需要记录日志。
        """
        ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool:
        """撤销指定订单。返回 True 表示撤销成功。"""
        ...

    @abstractmethod
    def get_account_equity(self) -> float:
        """
        获取当前账户净值（USD）。
        回测模式：返回当前模拟账户价值
        实盘模式：从 IB 查询 NetLiquidation
        """
        ...

    @abstractmethod
    def get_positions(self) -> dict[str, int]:
        """
        获取当前持仓。
        返回格式：{symbol: net_quantity}
        正数 = 多头，负数 = 空头，0 = 无仓位
        """
        ...

    @abstractmethod
    def connect(self) -> None:
        """
        建立连接。
        IB 实现：连接 TWS/Gateway
        回测实现：空操作（pass）
        """
        ...

    @abstractmethod
    def disconnect(self) -> None:
        """
        断开连接。
        IB 实现：断开 TWS/Gateway
        回测实现：空操作（pass）
        """
        ...

    @abstractmethod
    def is_connected(self) -> bool:
        """当前是否已连接"""
        ...

    # ------------------------------------------------------------------
    # 可选重写
    # ------------------------------------------------------------------

    def get_open_orders(self) -> list[OrderEvent]:
        """获取当前未成交挂单列表（实盘用）"""
        return []

    def cancel_all_orders(self) -> None:
        """撤销所有未成交挂单"""
        for order in self.get_open_orders():
            self.cancel_order(order.strategy)  # 使用 strategy 字段作为 order_id 示例

    # ------------------------------------------------------------------
    # 内部工具方法
    # ------------------------------------------------------------------

    def _emit_fill(self, fill: FillEvent) -> None:
        """将成交事件推送到事件队列"""
        self.event_queue.put(fill)
        logger.info(
            "[Execution] Fill: %s %s qty=%d @ %.4f commission=%.2f",
            fill.side.value, fill.symbol, fill.quantity,
            fill.fill_price, fill.commission,
        )
