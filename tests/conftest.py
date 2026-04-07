"""
tests/conftest.py — 测试框架基础设施

Windows DLL 修复：
  当 Python 通过 bash shell 直接调用（非 conda activate）时，conda 环境的
  DLL 目录不在 PATH 中，导致 numpy/scipy BLAS 库加载失败（0xc06d007f）。
  本文件在会话开始时主动注入 DLL 目录，确保 numpy 矩阵运算可用。

提供：
- MockExecutionHandler  : 模拟经纪商，不连 IB，记录所有订单
- MockDataHandler       : 模拟数据源，注入测试用 K 线序列
- 常用 pytest fixtures

使用方法：
    def test_something(mock_broker, sample_bars):
        # mock_broker 和 sample_bars 自动注入
        ...
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from queue import Queue
from typing import Optional

import pytest


# ---------------------------------------------------------------------------
# Windows DLL 路径修复（仅限 Windows，自动探测 conda 环境 DLL 目录）
# ---------------------------------------------------------------------------
def _fix_windows_dll_paths() -> None:
    """
    在非 conda-activate 环境（如 bash shell 直接调用）下，
    手动将 conda 环境的 DLL 目录加入 Python DLL 搜索路径，
    避免 numpy/scipy BLAS 库加载失败（fatal exception 0xc06d007f）。
    """
    if sys.platform != "win32":
        return

    # Python 3.8+ 提供 os.add_dll_directory()
    if not hasattr(os, "add_dll_directory"):
        return

    # 探测当前 Python 可执行文件所在 conda 环境的 DLL 目录
    py_prefix = sys.prefix  # e.g. C:\ProgramData\anaconda3\envs\quant_trading
    candidate_dirs = [
        os.path.join(py_prefix),
        os.path.join(py_prefix, "Library", "bin"),
        os.path.join(py_prefix, "Library", "mingw-w64", "bin"),
        os.path.join(py_prefix, "Library", "usr", "bin"),
    ]
    for d in candidate_dirs:
        if os.path.isdir(d):
            try:
                os.add_dll_directory(d)
            except OSError:
                pass


_fix_windows_dll_paths()

from core.events import (
    Bar, DataEvent, FillEvent, OrderEvent, OrderSide, TimeFrame,
)
from core.data_handler import DataHandler
from core.execution_handler import ExecutionHandler


# ---------------------------------------------------------------------------
# MockExecutionHandler — 模拟经纪商（不连 IB）
# ---------------------------------------------------------------------------

class MockExecutionHandler(ExecutionHandler):
    """
    测试用模拟执行器。
    - 市价单立即以指定价成交（默认用 K 线收盘价）
    - 记录所有 orders 和 fills，方便断言
    - 无需 IB 连接
    """

    def __init__(self, event_queue: Queue, initial_equity: float = 100_000.0) -> None:
        super().__init__(event_queue)
        self._equity     = initial_equity
        self._positions: dict[str, int] = {}
        self._orders:    list[OrderEvent] = []
        self._fills:     list[FillEvent]  = []
        self._connected  = False
        self._fill_price_override: Optional[float] = None  # 测试时强制指定成交价

    def execute_order(self, order: OrderEvent) -> None:
        self._orders.append(order)
        fill_price = self._fill_price_override or order.limit_price or 5000.0
        commission = 2.05  # 固定手续费（模拟 IB MES 费率）

        fill = FillEvent(
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            fill_price=fill_price,
            commission=commission,
            strategy=order.strategy,
            order_id=f"mock_{len(self._fills):04d}",
        )
        # 更新模拟持仓
        direction = 1 if order.side == OrderSide.BUY else -1
        self._positions[order.symbol] = (
            self._positions.get(order.symbol, 0) + direction * order.quantity
        )
        self._fills.append(fill)
        self._emit_fill(fill)

    def cancel_order(self, order_id: str) -> bool:
        return True  # 模拟总是撤销成功

    def get_account_equity(self) -> float:
        return self._equity

    def get_positions(self) -> dict[str, int]:
        return dict(self._positions)

    def connect(self) -> None:
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    # 测试辅助
    def set_fill_price(self, price: float) -> None:
        self._fill_price_override = price

    def order_count(self) -> int:
        return len(self._orders)

    def fill_count(self) -> int:
        return len(self._fills)

    def last_fill(self) -> Optional[FillEvent]:
        return self._fills[-1] if self._fills else None

    def reset(self) -> None:
        self._orders.clear()
        self._fills.clear()
        self._positions.clear()


# ---------------------------------------------------------------------------
# MockDataHandler — 模拟数据源
# ---------------------------------------------------------------------------

class MockDataHandler(DataHandler):
    """
    测试用数据源。
    接受注入的 Bar 列表，逐根推送 DataEvent。
    """

    def __init__(
        self,
        symbols: list[str],
        bars: list[Bar],
        event_queue: Queue,
        timeframe: str = TimeFrame.MIN1.value,
    ) -> None:
        super().__init__(symbols, timeframe, event_queue)
        self._bars        = bars
        self._index       = 0
        self._bar_history: dict[str, list[Bar]] = {s: [] for s in symbols}

    def stream_next(self) -> bool:
        if self._index >= len(self._bars):
            return False
        bar = self._bars[self._index]
        self._index += 1

        if bar.symbol in self._bar_history:
            self._bar_history[bar.symbol].append(bar)

        event = DataEvent()
        event.add_bar(bar)
        self._push_event(event)
        return True

    def get_latest_bars(self, symbol: str, n: int = 1) -> list[Bar]:
        history = self._bar_history.get(symbol, [])
        return history[-n:]

    def get_latest_bar(self, symbol: str) -> Optional[Bar]:
        history = self._bar_history.get(symbol, [])
        return history[-1] if history else None

    def is_live(self) -> bool:
        return False

    @property
    def total_bars(self) -> int:
        return len(self._bars)

    def remaining(self) -> int:
        return len(self._bars) - self._index


# ---------------------------------------------------------------------------
# 测试数据工厂函数
# ---------------------------------------------------------------------------

def make_bar(
    symbol: str = "MES",
    timestamp: Optional[datetime] = None,
    open: float = 5000.0,
    high: float = 5010.0,
    low: float = 4990.0,
    close: float = 5005.0,
    volume: float = 1000.0,
    timeframe: str = TimeFrame.MIN1.value,
) -> Bar:
    """创建单根测试 K 线"""
    return Bar(
        symbol=symbol,
        timestamp=timestamp or datetime(2025, 1, 2, 9, 31),
        open=open,
        high=high,
        low=low,
        close=close,
        volume=volume,
        timeframe=timeframe,
    )


def make_bar_series(
    symbol: str = "MES",
    n: int = 100,
    start_price: float = 5000.0,
    start_time: Optional[datetime] = None,
    timeframe: str = TimeFrame.MIN1.value,
) -> list[Bar]:
    """
    生成 n 根简单测试 K 线序列（每分钟一根，价格小幅随机游走）
    用于策略逻辑测试，不需要真实市场数据。
    """
    import random
    random.seed(42)  # 固定随机种子，确保测试可重复

    bars = []
    price = start_price
    ts = start_time or datetime(2025, 1, 2, 9, 30)

    for _ in range(n):
        change = random.uniform(-5, 5)
        open_  = price
        close_ = round(price + change, 2)
        high_  = round(max(open_, close_) + random.uniform(0, 3), 2)
        low_   = round(min(open_, close_) - random.uniform(0, 3), 2)
        vol    = random.randint(500, 2000)

        bars.append(Bar(
            symbol=symbol,
            timestamp=ts,
            open=open_,
            high=high_,
            low=low_,
            close=close_,
            volume=float(vol),
            timeframe=timeframe,
        ))
        price = close_
        ts += timedelta(minutes=1)

    return bars


# ---------------------------------------------------------------------------
# pytest fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def event_queue() -> Queue:
    return Queue()


@pytest.fixture
def mock_broker(event_queue: Queue) -> MockExecutionHandler:
    broker = MockExecutionHandler(event_queue)
    broker.connect()
    return broker


@pytest.fixture
def sample_bars() -> list[Bar]:
    """100 根 MES 1分钟K线"""
    return make_bar_series(symbol="MES", n=100)


@pytest.fixture
def mock_data_handler(event_queue: Queue, sample_bars: list[Bar]) -> MockDataHandler:
    return MockDataHandler(
        symbols=["MES"],
        bars=sample_bars,
        event_queue=event_queue,
    )
