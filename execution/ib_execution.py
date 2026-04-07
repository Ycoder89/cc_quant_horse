"""
execution/ib_execution.py — IB 实盘/纸面执行处理器

继承 core.ExecutionHandler，所有 ib_insync 调用隔离在此模块。
策略层、风控层、Portfolio 不感知此模块的存在。

切换回测/实盘：
    回测 → SimulatedExecutionHandler
    实盘 → IBExecutionHandler（本文件）
    策略代码零改动。

支持：
  - 市价单（MKT）、限价单（LMT）、止损单（STP）
  - 成交回调：execDetailsEvent → FillEvent → 事件队列
  - 账户净值查询：NetLiquidation
  - 实时持仓查询：IB positions()
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from queue import Queue
from typing import Optional

from core.events import FillEvent, OrderEvent, OrderSide, OrderType
from core.execution_handler import ExecutionHandler
from execution.ib_connection import IBConnectionManager

logger = logging.getLogger(__name__)


class IBExecutionHandler(ExecutionHandler):
    """
    IB 实盘/纸面执行处理器。

    关键设计：
    - ib_insync 在后台线程运行 asyncio 事件循环
    - execDetailsEvent 回调在后台线程触发，通过 Queue 安全传递 FillEvent
    - _current_prices 由 LiveTrader 每根 K 线更新（供风控层查询当前价格）
    """

    def __init__(self, event_queue: Queue, config: dict) -> None:
        super().__init__(event_queue)

        ib_cfg = config.get("ib", {})
        self._host      = ib_cfg.get("host", "127.0.0.1")
        self._port      = ib_cfg.get("port", 7497)
        self._client_id = ib_cfg.get("client_id", 1)
        self._timeout   = ib_cfg.get("timeout", 30)

        # 合约规格：{symbol: {tick_size, tick_value, exchange, ...}}
        # 同时加载期货、股票/ETF、指数，避免任何标的 fallback 到 exchange="CME"
        _symbols_cfg = config.get("symbols", {})
        self._contract_specs: dict = {
            s["symbol"]: s
            for s in (_symbols_cfg.get("futures", []) + _symbols_cfg.get("etf", [])
                      + _symbols_cfg.get("indices", []))
        }

        # 手续费估算（IB 回报含精确手续费，此为回退值）
        bt_cfg = config.get("backtest", {})
        self._commission_per_contract: float = bt_cfg.get("commission_per_contract", 2.05)

        self._connection = IBConnectionManager.get_instance()
        self._open_orders: dict[int, OrderEvent] = {}  # ib_order_id → OrderEvent
        self._order_timestamps: dict[int, datetime] = {}  # ib_order_id → 下单时间
        self._order_strategies: dict[int, str] = {}     # ib_order_id → strategy（部分成交时保持可查）
        self._order_count: int = 0

        # 订单超时（秒）：超过此时间未成交则自动撤销
        self._order_timeout_seconds: int = 120  # 2 分钟

        # 最新市场价（由 LiveTrader._on_data 每 bar 更新，供风控层查询）
        self._current_prices: dict[str, float] = {}

    # ------------------------------------------------------------------
    # ExecutionHandler 接口实现
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """连接 TWS/Gateway 并注册成交回调"""
        self._connection.connect(self._host, self._port, self._client_id, self._timeout)
        self._register_callbacks()

        # 注册重连回调：断线恢复后自动重新注册成交回调
        self._connection.register_on_reconnect(self._on_reconnected)
        logger.info("[IBExecution] 连接成功，成交回调已注册")

    def disconnect(self) -> None:
        """注销回调并断开连接"""
        try:
            self._connection.ib.execDetailsEvent -= self._on_exec_details
        except Exception:
            pass
        self._connection.disconnect()

    def _register_callbacks(self) -> None:
        """注册 IB 成交回调"""
        ib = self._connection.ib
        # 先移除旧回调（防止重连后重复注册）
        try:
            ib.execDetailsEvent -= self._on_exec_details
        except Exception:
            pass
        ib.execDetailsEvent += self._on_exec_details

    def _on_reconnected(self) -> None:
        """重连成功后重新注册成交回调"""
        logger.info("[IBExecution] 重连恢复：重新注册成交回调")
        self._register_callbacks()

    def is_connected(self) -> bool:
        return self._connection.is_connected()

    def execute_order(self, order: OrderEvent) -> None:
        """提交订单到 IB"""
        from ib_insync import MarketOrder, LimitOrder, StopOrder  # type: ignore[import]

        ib = self._connection.ib
        self._order_count += 1

        contract = self._make_contract(order.symbol)
        action   = "BUY" if order.side == OrderSide.BUY else "SELL"

        if order.order_type == OrderType.LIMIT and order.limit_price is not None:
            ib_order = LimitOrder(action=action, totalQuantity=order.quantity,
                                  lmtPrice=order.limit_price)
        elif order.order_type == OrderType.STOP and order.stop_price is not None:
            ib_order = StopOrder(action=action, totalQuantity=order.quantity,
                                 stopPrice=order.stop_price)
        else:
            ib_order = MarketOrder(action=action, totalQuantity=order.quantity)

        # orderRef 用于日志追踪（IB 界面可见）
        ib_order.orderRef = order.strategy[:40] if order.strategy else ""

        trade = ib.placeOrder(contract, ib_order)
        self._open_orders[trade.order.orderId] = order
        self._order_timestamps[trade.order.orderId] = datetime.now(timezone.utc)
        self._order_strategies[trade.order.orderId] = order.strategy  # 部分成交保持可查

        logger.info(
            "[IBExecution] 订单已提交: %s %s %s qty=%d order_id=%d",
            action, order.symbol, order.order_type.value,
            order.quantity, trade.order.orderId,
        )

    def cancel_order(self, order_id: str) -> bool:
        """撤单"""
        ib = self._connection.ib
        try:
            oid = int(order_id)
            open_trades = {t.order.orderId: t for t in ib.openTrades()}
            if oid in open_trades:
                ib.cancelOrder(open_trades[oid].order)
                logger.info("[IBExecution] 撤单成功: order_id=%d", oid)
                return True
            logger.warning("[IBExecution] 撤单失败：找不到 order_id=%s", order_id)
        except Exception as e:
            logger.warning("[IBExecution] 撤单异常: %s | %s", order_id, e)
        return False

    def get_account_equity(self) -> float:
        """
        查询账户净值（NetLiquidation）。
        ib_insync 内部缓存账户数据，无需额外 async 调用。
        """
        ib = self._connection.ib
        try:
            for av in ib.accountValues():
                if av.tag == "NetLiquidation" and av.currency == "USD":
                    return float(av.value)
        except Exception as e:
            logger.error("[IBExecution] 查询净值失败: %s", e)
        return 0.0

    def get_positions(self) -> dict[str, int]:
        """查询当前持仓 {symbol: net_quantity}"""
        ib = self._connection.ib
        positions: dict[str, int] = {}
        try:
            for pos in ib.positions():
                symbol = pos.contract.symbol
                positions[symbol] = int(pos.position)
        except Exception as e:
            logger.error("[IBExecution] 查询持仓失败: %s", e)
        return positions

    def get_open_orders(self) -> list[OrderEvent]:
        return list(self._open_orders.values())

    # ------------------------------------------------------------------
    # LiveTrader 专用：每 bar 更新最新价
    # ------------------------------------------------------------------

    def update_price(self, symbol: str, price: float) -> None:
        """每根 K 线到达时由 LiveTrader 调用，供风控层查询当前价格"""
        self._current_prices[symbol] = price

    def check_stale_orders(self) -> list[dict]:
        """
        检查超时未成交的订单并自动撤销。

        返回被撤销的订单信息列表。由 LiveTrader 定期调用。
        """
        now = datetime.now(timezone.utc)
        stale: list[dict] = []

        for oid in list(self._order_timestamps.keys()):
            order_time = self._order_timestamps[oid]
            elapsed = (now - order_time).total_seconds()

            if elapsed > self._order_timeout_seconds:
                order = self._open_orders.get(oid)
                info = {
                    "order_id": oid,
                    "symbol": order.symbol if order else "unknown",
                    "strategy": order.strategy if order else "unknown",
                    "elapsed_seconds": int(elapsed),
                }
                stale.append(info)

                # 尝试撤销
                success = self.cancel_order(str(oid))
                if success:
                    logger.warning(
                        "[IBExecution] 超时订单已撤销: order_id=%d %s (%.0f秒)",
                        oid, info["symbol"], elapsed,
                    )
                    # 清理
                    self._open_orders.pop(oid, None)
                    self._order_timestamps.pop(oid, None)
                    self._order_strategies.pop(oid, None)
                else:
                    logger.error(
                        "[IBExecution] 超时订单撤销失败: order_id=%d %s",
                        oid, info["symbol"],
                    )
                    # IB 已无此订单（可能早已被拒绝/取消），清理本地状态避免重复报错
                    self._open_orders.pop(oid, None)
                    self._order_timestamps.pop(oid, None)
                    self._order_strategies.pop(oid, None)

        # 清理已超过 1 小时的策略缓存（订单早已完成，防止内存泄漏）
        cutoff = now.timestamp() - 3600
        stale_strats = [
            oid for oid, ts in self._order_timestamps.items()
            if ts.timestamp() < cutoff and oid not in self._open_orders
        ]
        for oid in stale_strats:
            self._order_strategies.pop(oid, None)

        return stale

    # ------------------------------------------------------------------
    # IB 成交回调（在 ib_insync 后台线程触发）
    # ------------------------------------------------------------------

    def _on_exec_details(self, trade, fill) -> None:
        """
        ib_insync execDetailsEvent 回调。
        在后台线程中触发，通过 event_queue（thread-safe）推送 FillEvent。
        """
        try:
            exec_data = fill.execution
            comm_report = fill.commissionReport

            action = exec_data.side  # "BOT" 或 "SLD"
            side   = OrderSide.BUY if action == "BOT" else OrderSide.SELL

            symbol    = trade.contract.symbol
            qty       = int(exec_data.shares)
            price     = float(exec_data.avgPrice)
            order_id  = str(exec_data.orderId)
            commission = (
                float(comm_report.commission)
                if comm_report and comm_report.commission != 1.7976931348623157e+308
                else self._commission_per_contract * qty
            )

            # 查找策略名（从持久缓存读取，支持同一订单多次部分成交）
            ib_oid   = exec_data.orderId
            strategy = self._order_strategies.get(ib_oid, "")
            # 首次成交时同步删除 open_orders（避免超时撤单误报），但保留 _order_strategies
            if ib_oid in self._open_orders:
                del self._open_orders[ib_oid]
                self._order_timestamps.pop(ib_oid, None)

            fill_event = FillEvent(
                symbol     = symbol,
                side       = side,
                quantity   = qty,
                fill_price = price,
                commission = commission,
                strategy   = strategy,
                order_id   = order_id,
                timestamp  = datetime.now(timezone.utc),
            )
            self._emit_fill(fill_event)

        except Exception as e:
            logger.error("[IBExecution] 处理成交回调失败: %s", e, exc_info=True)

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def _make_contract(self, symbol: str):
        """构建 ib_insync 合约对象，委托 IBConnectionManager 统一处理"""
        spec     = self._contract_specs.get(symbol, {})
        exchange = spec.get("exchange", "CME")
        currency = spec.get("currency", "USD")
        sec_type = spec.get("sec_type", "STK")
        return self._connection.resolve_contract(symbol, exchange, currency, sec_type)
