"""
backtest/engine.py — 回测引擎（事件驱动）

事件循环严格遵守单向流：
    DataEvent → Strategy.on_bar()
              → RiskManager.on_signal()
              → ExecutionHandler.execute_order()
              → Portfolio.on_fill()

支持多策略并行（共享同一数据流和风控层）。
"""
from __future__ import annotations

import logging
from datetime import date
from queue import Empty, Queue
from typing import Optional

from core.events import DataEvent, EventType, FillEvent, OrderEvent, OrderSide, OrderType, SignalEvent
from core.data_handler import DataHandler
from core.strategy import Strategy
from core.risk_manager import RiskManager
from core.execution_handler import ExecutionHandler
from core.portfolio import Portfolio

logger = logging.getLogger(__name__)


class BacktestEngine:
    """
    回测引擎。

    用法：
        engine = BacktestEngine(
            data_handler=handler,
            strategies=[orb],
            risk_manager=rm,
            execution_handler=sim_exec,
            portfolio=portfolio,
        )
        engine.run()
        portfolio.print_summary()
    """

    def __init__(
        self,
        data_handler: DataHandler,
        strategies: list[Strategy],
        risk_manager: RiskManager,
        execution_handler: ExecutionHandler,
        portfolio: Portfolio,
        show_progress: bool = True,
        allow_overnight: bool = False,
    ) -> None:
        self._data        = data_handler
        self._strategies  = strategies
        self._risk        = risk_manager
        self._execution   = execution_handler
        self._portfolio   = portfolio
        self._show_progress   = show_progress
        self._allow_overnight = allow_overnight

        # 所有组件共享同一事件队列
        self._queue: Queue = data_handler.event_queue

        self._bar_count:   int = 0
        self._current_date: Optional[date] = None

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def run(self) -> None:
        """启动回测"""
        logger.info("[BacktestEngine] 开始回测 | 策略: %s | 共 %d 根K线",
                    [s.name for s in self._strategies], self._data.total_bars)

        self._execution.connect()

        # 进度条（可选）
        pbar = None
        if self._show_progress:
            try:
                from tqdm import tqdm
                pbar = tqdm(total=self._data.total_bars, desc="回测进度", unit="bar")
            except ImportError:
                pass

        try:
            while self._data.stream_next():
                self._drain_queue()
                self._bar_count += 1
                if pbar:
                    pbar.update(1)
        finally:
            if pbar:
                pbar.close()
            self._execution.disconnect()

        logger.info("[BacktestEngine] 回测完成 | 处理 %d 根K线", self._bar_count)

    # ------------------------------------------------------------------
    # 事件分发
    # ------------------------------------------------------------------

    def _drain_queue(self) -> None:
        """处理队列中所有待处理事件（单根K线内可能产生多个事件）"""
        while True:
            try:
                event = self._queue.get(block=False)
            except Empty:
                break
            self._dispatch(event)

    def _dispatch(self, event) -> None:
        """根据事件类型分发到对应处理器"""
        if event.type == EventType.DATA:
            self._on_data(event)
        elif event.type == EventType.SIGNAL:
            self._on_signal(event)
        elif event.type == EventType.ORDER:
            self._on_order(event)
        elif event.type == EventType.FILL:
            self._on_fill(event)

    # ------------------------------------------------------------------
    # 事件处理器
    # ------------------------------------------------------------------

    def _on_data(self, event: DataEvent) -> None:
        """DataEvent → 更新执行层价格 → 日期检查 → 策略 on_bar()"""
        # 更新执行层的当前价格和时间戳（用于模拟成交和仓位市值）
        for symbol, bar in event.bars.items():
            if hasattr(self._execution, "update_price"):
                self._execution.update_price(symbol, bar.close, bar.timestamp)

        # 检查是否进入新的交易日
        bar_date = next(iter(event.bars.values())).timestamp.date()
        if bar_date != self._current_date:
            self._on_new_session(str(bar_date))
            self._current_date = bar_date

        # 推送给所有策略（各策略在 on_bar 内部自行调用 _update_bar_buffer）
        for strategy in self._strategies:
            strategy.on_bar(event)

        # 更新 Portfolio 未实现 PnL
        self._portfolio.on_bar(event.bars)

    def _on_signal(self, signal: SignalEvent) -> None:
        """SignalEvent → RiskManager（风控检查 + 仓位计算 → OrderEvent）"""
        self._risk.on_signal(signal)

    def _on_order(self, order: OrderEvent) -> None:
        """OrderEvent → ExecutionHandler（模拟成交 → FillEvent）"""
        self._execution.execute_order(order)

    def _on_fill(self, fill: FillEvent) -> None:
        """FillEvent → Portfolio（更新持仓） + Strategy（更新内部仓位状态）"""
        self._portfolio.on_fill(fill)
        self._risk.on_fill(fill)

        # 通知对应策略成交状态
        # EOD 平仓（strategy="eod_close"）通知所有持仓该标的的策略
        for strategy in self._strategies:
            if fill.strategy == strategy.name:
                strategy.on_fill(fill.symbol, fill.side, fill.quantity)
            elif fill.strategy == "eod_close" and strategy.has_position(fill.symbol):
                strategy.on_fill(fill.symbol, fill.side, fill.quantity)

    def _on_new_session(self, date_str: str) -> None:
        """新交易日开始：先 EOD 强制平仓（日内策略），再重置各层日内状态"""
        logger.debug("[BacktestEngine] 新交易日: %s", date_str)
        if not self._allow_overnight:
            self._force_close_all_positions(date_str)
        self._risk.on_session_start(date_str)
        self._portfolio.on_session_start(date_str)
        for strategy in self._strategies:
            strategy.on_session_start(date_str)

    def _force_close_all_positions(self, date_str: str) -> None:
        """日内交易 EOD 强制平仓（使用前一日最后收盘价，绕过风控）"""
        positions = self._execution.get_positions()
        for symbol, qty in list(positions.items()):
            if qty == 0:
                continue
            side = OrderSide.SELL if qty > 0 else OrderSide.BUY
            close_order = OrderEvent(
                symbol     = symbol,
                side       = side,
                quantity   = abs(qty),
                order_type = OrderType.MARKET,
                strategy   = "eod_close",
            )
            logger.info("[BacktestEngine] EOD 平仓: %s %s qty=%d", date_str, symbol, abs(qty))
            self._execution.execute_order(close_order)
            self._drain_queue()  # 立即处理 FillEvent → portfolio.on_fill()
