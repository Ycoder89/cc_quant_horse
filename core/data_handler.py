"""
core/data_handler.py — 数据处理器抽象基类

实现类：
- data/historical_handler.py  → HistoricalDataHandler（SQLite，回测用）
- data/ib_live_handler.py     → IBLiveDataHandler（IB 实时，实盘用）

规则：
- 所有数据处理器必须继承此类
- 策略层和回测引擎只依赖此接口，不依赖具体实现
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from queue import Queue
from typing import Iterator, Optional

from core.events import Bar, DataEvent, TimeFrame


class DataHandler(ABC):
    """
    数据处理器抽象基类。

    职责：
    1. 提供历史数据（回测）或实时数据（实盘）
    2. 将数据封装为 DataEvent 推送到事件队列
    3. 对外屏蔽数据来源（SQLite / IB / CSV）
    """

    def __init__(self, symbols: list[str], timeframe: str, event_queue: Queue) -> None:
        self.symbols    = symbols
        self.timeframe  = timeframe
        self.event_queue = event_queue

    # ------------------------------------------------------------------
    # 必须实现的接口
    # ------------------------------------------------------------------

    @abstractmethod
    def stream_next(self) -> bool:
        """
        推送下一个时间步的 DataEvent 到事件队列。
        返回 True 表示还有数据，False 表示数据已耗尽（回测结束）。
        实盘模式下永远返回 True（直到外部停止）。
        """
        ...

    @abstractmethod
    def get_latest_bars(self, symbol: str, n: int = 1) -> list[Bar]:
        """
        获取指定标的最近 n 根 K 线。
        用于策略在 on_bar() 中查询历史数据计算指标。
        """
        ...

    @abstractmethod
    def get_latest_bar(self, symbol: str) -> Optional[Bar]:
        """获取最新一根 K 线（get_latest_bars 的快捷方式）"""
        ...

    @abstractmethod
    def is_live(self) -> bool:
        """
        True  = 实盘/纸面交易模式（数据来自 IB 实时）
        False = 回测模式（数据来自 SQLite）
        """
        ...

    # ------------------------------------------------------------------
    # 可选重写（提供默认实现）
    # ------------------------------------------------------------------

    def get_bar_range(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[Bar]:
        """
        获取指定时间段的所有 K 线。
        默认抛出 NotImplementedError，子类按需实现。
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} 未实现 get_bar_range()"
        )

    def has_data(self, symbol: str) -> bool:
        """检查某标的是否有可用数据"""
        return bool(self.get_latest_bar(symbol))

    def current_timestamp(self) -> Optional[datetime]:
        """返回当前数据时间戳（回测进度追踪用）"""
        for symbol in self.symbols:
            bar = self.get_latest_bar(symbol)
            if bar:
                return bar.timestamp
        return None

    # ------------------------------------------------------------------
    # 内部工具方法
    # ------------------------------------------------------------------

    def _push_event(self, event: DataEvent) -> None:
        """将 DataEvent 推送到事件队列（子类通过此方法发送数据）"""
        self.event_queue.put(event)

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"symbols={self.symbols}, timeframe={self.timeframe}, "
            f"live={self.is_live()})"
        )
