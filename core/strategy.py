"""
core/strategy.py — 策略抽象基类

规则（不可违反）：
1. 所有策略必须继承此类
2. 策略文件中禁止 import ib_insync（grep 检查）
3. 策略只负责：给定数据 → 产出信号
4. 策略不知道：订单如何执行、仓位大小、经纪商类型
5. 策略通过 emit_signal() 发出信号，不直接操作订单
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections import deque
from queue import Queue
from typing import Optional

from core.events import Bar, DataEvent, SignalEvent, OrderSide

logger = logging.getLogger(__name__)


class Strategy(ABC):
    """
    策略抽象基类。

    子类实现示例：
        class ORBStrategy(Strategy):
            @property
            def name(self) -> str:
                return "orb_mes_5min"

            def on_bar(self, event: DataEvent) -> None:
                bar = event.bars.get("MES")
                if bar is None:
                    return
                # ... 信号逻辑 ...
                self.emit_signal(SignalEvent(
                    symbol="MES",
                    side=OrderSide.BUY,
                    strength=1.0,
                    strategy=self.name,
                    stop_loss=bar.low - 2 * bar.range,
                ))
    """

    def __init__(
        self,
        symbols: list[str],
        event_queue: Queue,
        params: dict | None = None,
    ) -> None:
        self.symbols     = symbols
        self.event_queue = event_queue
        self.params      = params or {}

        # 每个标的维护一个 K 线历史缓冲（deque 自动淘汰旧数据）
        self._bar_buffer: dict[str, deque[Bar]] = {
            s: deque(maxlen=self.params.get("bar_buffer_size", 500))
            for s in symbols
        }

        # 策略内部状态（子类可自由扩展）
        self._position: dict[str, int] = {s: 0 for s in symbols}  # 当前持仓方向
        self._trade_count_today: int = 0
        self._warmup_mode: bool = False  # 预热模式：True 时 emit_signal() 静默跳过

    # ------------------------------------------------------------------
    # 必须实现的接口
    # ------------------------------------------------------------------

    @property
    @abstractmethod
    def name(self) -> str:
        """策略唯一名称，用于日志、配置识别、信号追踪"""
        ...

    @abstractmethod
    def on_bar(self, event: DataEvent) -> None:
        """
        每根 K 线到达时触发。
        子类在此实现信号逻辑，通过 self.emit_signal() 发出信号。
        禁止在此方法内直接调用下单接口。
        """
        ...

    # ------------------------------------------------------------------
    # 可选重写（提供默认实现）
    # ------------------------------------------------------------------

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        """
        成交回调（可选）。
        用于策略内部追踪持仓状态（如判断是否已有仓位）。
        子类按需重写。
        """
        direction = 1 if side == OrderSide.BUY else -1
        self._position[symbol] = self._position.get(symbol, 0) + direction * quantity

    def on_session_start(self, date: str) -> None:
        """每日开盘前触发（可选）。用于重置日内状态。"""
        self._trade_count_today = 0

    def on_session_end(self, date: str) -> None:
        """每日收盘后触发（可选）。用于清理状态、记录日志。"""
        pass

    def reset(self) -> None:
        """重置策略状态（回测多轮运行时使用）"""
        for symbol in self.symbols:
            self._bar_buffer[symbol].clear()
            self._position[symbol] = 0
        self._trade_count_today = 0

    # ------------------------------------------------------------------
    # 内部工具方法（子类使用）
    # ------------------------------------------------------------------

    def emit_signal(self, signal: SignalEvent) -> None:
        """发出交易信号到事件队列。策略只能通过此方法触发订单流程。

        预热模式（_warmup_mode=True）时静默跳过，避免产生虚拟信号。
        """
        if self._warmup_mode:
            return
        signal.strategy = self.name
        self.event_queue.put(signal)
        logger.info(
            "[%s] Signal: %s %s strength=%.2f sl=%s",
            self.name, signal.side.value, signal.symbol,
            signal.strength, signal.stop_loss,
        )

    def bars(self, symbol: str, n: int | None = None) -> list[Bar]:
        """
        获取某标的的历史 K 线缓冲。
        n=None 返回全部，n=20 返回最近 20 根。
        """
        buf = list(self._bar_buffer.get(symbol, []))
        return buf[-n:] if n else buf

    def latest_bar(self, symbol: str) -> Optional[Bar]:
        """获取最新一根 K 线"""
        buf = self._bar_buffer.get(symbol)
        return buf[-1] if buf else None

    def _update_bar_buffer(self, event: DataEvent) -> None:
        """将本次 DataEvent 的 K 线存入缓冲（在 on_bar 开头调用）"""
        for symbol, bar in event.bars.items():
            if symbol in self._bar_buffer:
                self._bar_buffer[symbol].append(bar)

    def has_position(self, symbol: str) -> bool:
        """当前是否持有该标的仓位"""
        return self._position.get(symbol, 0) != 0

    def is_long(self, symbol: str) -> bool:
        return self._position.get(symbol, 0) > 0

    def is_short(self, symbol: str) -> bool:
        return self._position.get(symbol, 0) < 0

    def __repr__(self) -> str:
        return f"Strategy(name={self.name}, symbols={self.symbols})"
