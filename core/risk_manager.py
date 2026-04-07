"""
core/risk_manager.py — 风控管理器抽象基类

规则：
1. 所有 OrderEvent 必须经过风控层，禁止绕过
2. 风控层输入 SignalEvent，输出 OrderEvent（含仓位大小）
3. 风控层拦截不合规信号（日内亏损超限、连续亏损等）
4. 风控参数从 config/risk.yaml 读取，代码内零硬编码

实现类：
- risk/risk_manager.py → BasicRiskManager
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from queue import Queue

from core.events import FillEvent, OrderEvent, SignalEvent

logger = logging.getLogger(__name__)


@dataclass
class RiskState:
    """风控状态快照（每日重置）"""
    date:               date  = field(default_factory=date.today)
    daily_pnl:          float = 0.0    # 当日实现 PnL
    daily_trades:       int   = 0      # 当日交易次数
    consecutive_losses: int   = 0      # 连续亏损次数
    open_risk:          float = 0.0    # 当前未平仓风险敞口（估算）

    def reset_for_new_day(self) -> None:
        self.date               = date.today()
        self.daily_pnl          = 0.0
        self.daily_trades       = 0
        self.consecutive_losses = 0
        self.open_risk          = 0.0


class RiskManager(ABC):
    """
    风控管理器抽象基类。

    事件流：
        SignalEvent → on_signal() → [风控检查] → OrderEvent 入队
                                                ↘ 拦截（不入队，记日志）
    成交回报：
        FillEvent → on_fill() → 更新 RiskState
    """

    def __init__(self, event_queue: Queue, params: dict | None = None) -> None:
        self.event_queue = event_queue
        self.params      = params or {}
        self.state       = RiskState()

    # ------------------------------------------------------------------
    # 必须实现的接口
    # ------------------------------------------------------------------

    @abstractmethod
    def on_signal(self, signal: SignalEvent) -> None:
        """
        接收策略信号，执行风控检查，通过后计算仓位并发出 OrderEvent。

        实现步骤（BasicRiskManager 参考）：
        1. is_trading_allowed() 检查
        2. calculate_quantity() 计算手数
        3. 构建 OrderEvent 入队
        """
        ...

    @abstractmethod
    def on_fill(self, fill: FillEvent) -> None:
        """
        接收成交回报，更新风控状态（PnL、连续亏损、日内交易次数）。
        """
        ...

    @abstractmethod
    def calculate_quantity(
        self,
        signal: SignalEvent,
        account_equity: float,
    ) -> int:
        """
        根据信号和账户净值计算合约手数。
        使用固定比例风险法：quantity = (equity × risk_pct) / (entry - stop_loss) / tick_value
        返回 0 表示该信号不满足仓位计算条件（如无止损价）。
        """
        ...

    @abstractmethod
    def is_trading_allowed(self) -> bool:
        """
        当前是否允许开新仓。
        检查项：日内亏损限额、连续亏损次数、日内交易次数上限。
        """
        ...

    # ------------------------------------------------------------------
    # 可选重写
    # ------------------------------------------------------------------

    def on_session_start(self, date_str: str) -> None:
        """每日开盘前重置日内风控状态"""
        self.state.reset_for_new_day()
        logger.info("[RiskManager] 日内状态已重置: %s", date_str)

    def get_state(self) -> RiskState:
        """返回当前风控状态快照（用于监控/报告）"""
        return self.state

    # ------------------------------------------------------------------
    # 内部工具方法
    # ------------------------------------------------------------------

    def _emit_order(self, order: OrderEvent) -> None:
        """将 OrderEvent 推送到事件队列"""
        self.event_queue.put(order)
        logger.info(
            "[RiskManager] Order emitted: %s %s qty=%d",
            order.side.value, order.symbol, order.quantity,
        )

    def _block_signal(self, signal: SignalEvent, reason: str) -> None:
        """拦截信号并记录日志"""
        logger.warning(
            "[RiskManager] Signal BLOCKED [%s]: %s %s — %s",
            signal.strategy, signal.side.value, signal.symbol, reason,
        )
