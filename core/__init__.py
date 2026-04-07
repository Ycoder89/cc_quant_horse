# core/ — 系统核心抽象层
# 本目录只含接口定义（ABC + dataclass），零实现逻辑
# 所有其他模块必须遵守这些接口契约
from core.events import (
    EventType, OrderSide, OrderType,
    Bar, DataEvent, SignalEvent, OrderEvent, FillEvent,
)
from core.data_handler import DataHandler
from core.strategy import Strategy
from core.risk_manager import RiskManager
from core.execution_handler import ExecutionHandler
from core.portfolio import Portfolio

__all__ = [
    "EventType", "OrderSide", "OrderType",
    "Bar", "DataEvent", "SignalEvent", "OrderEvent", "FillEvent",
    "DataHandler", "Strategy", "RiskManager", "ExecutionHandler", "Portfolio",
]
