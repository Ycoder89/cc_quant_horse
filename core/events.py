"""
core/events.py — 系统统一数据对象和事件定义

规则：
- 所有模块只通过这些对象传递数据，禁止直接传递 pd.DataFrame 或 dict
- 事件流向：DataEvent → SignalEvent → OrderEvent → FillEvent
- 新增字段请在此处修改，保持向下兼容
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class EventType(Enum):
    DATA   = "DATA"
    SIGNAL = "SIGNAL"
    ORDER  = "ORDER"
    FILL   = "FILL"


class OrderSide(Enum):
    BUY  = "BUY"
    SELL = "SELL"


class OrderType(Enum):
    MARKET = "MARKET"
    LIMIT  = "LIMIT"
    STOP   = "STOP"


class TimeFrame(Enum):
    """标准时间周期，统一命名，避免 '1 min' / '1min' / '1m' 混用"""
    MIN1   = "1min"
    MIN5   = "5min"
    MIN15  = "15min"
    MIN30  = "30min"
    HOUR1  = "1hour"
    DAILY  = "daily"


# ---------------------------------------------------------------------------
# 基础数据对象
# ---------------------------------------------------------------------------

@dataclass
class Bar:
    """
    单根 K 线。系统内唯一的 OHLCV 数据载体。
    策略层只接受 Bar，禁止直接操作 pd.DataFrame。
    """
    symbol:    str
    timestamp: datetime
    open:      float
    high:      float
    low:       float
    close:     float
    volume:    float
    timeframe: str = TimeFrame.MIN1.value   # 默认 1 分钟

    @property
    def range(self) -> float:
        """K线高低幅度"""
        return self.high - self.low

    @property
    def body(self) -> float:
        """K线实体幅度（收盘 - 开盘，有正负）"""
        return self.close - self.open

    def __repr__(self) -> str:
        return (
            f"Bar({self.symbol} {self.timeframe} "
            f"{self.timestamp:%Y-%m-%d %H:%M} "
            f"O={self.open} H={self.high} L={self.low} C={self.close} V={self.volume})"
        )


# ---------------------------------------------------------------------------
# 事件对象
# ---------------------------------------------------------------------------

@dataclass
class DataEvent:
    """
    数据层 → 策略层
    每次推送一批同时刻的 K 线（支持多标的）。
    """
    type: EventType = field(default=EventType.DATA, init=False)
    bars: dict[str, Bar] = field(default_factory=dict)

    def add_bar(self, bar: Bar) -> None:
        self.bars[bar.symbol] = bar


@dataclass
class SignalEvent:
    """
    策略层 → 风控层
    策略通过 emit_signal() 发出，不直接操作订单。
    """
    type:      EventType  = field(default=EventType.SIGNAL, init=False)
    symbol:    str        = ""
    side:      OrderSide  = OrderSide.BUY
    strength:  float      = 1.0          # 0.0 ~ 1.0，用于仓位比例计算
    strategy:  str        = ""           # 策略唯一名称，用于日志追踪
    stop_loss:   Optional[float] = None   # 止损价，风控层用于计算仓位大小
    take_profit: Optional[float] = None  # 止盈价（可选）
    close_qty:   Optional[int]  = None   # 部分平仓手数（None = 全平，>0 = 指定手数）
    timeframe:   str        = TimeFrame.MIN1.value
    timestamp:   datetime   = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class OrderEvent:
    """
    风控层 → 执行层
    经过风控校验和仓位计算后的下单请求。
    """
    type:        EventType  = field(default=EventType.ORDER, init=False)
    symbol:      str        = ""
    side:        OrderSide  = OrderSide.BUY
    quantity:    int        = 0           # 合约手数（已由风控层计算）
    order_type:  OrderType  = OrderType.MARKET
    limit_price: Optional[float] = None
    stop_price:  Optional[float] = None
    strategy:    str        = ""          # 追溯来源策略
    timestamp:   datetime   = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class FillEvent:
    """
    执行层 → 组合管理层
    订单成交回报。
    """
    type:       EventType  = field(default=EventType.FILL, init=False)
    symbol:     str        = ""
    side:       OrderSide  = OrderSide.BUY
    quantity:   int        = 0
    fill_price: float      = 0.0
    commission: float      = 0.0
    strategy:   str        = ""
    order_id:   str        = ""
    timestamp:  datetime   = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def net_cost(self) -> float:
        """成交总成本（含手续费，买入为正，卖出为负）"""
        sign = 1 if self.side == OrderSide.BUY else -1
        return sign * self.quantity * self.fill_price + self.commission
