"""
execution/ib_connection.py — IB 连接管理（单例模式）

单例模式确保全局只有一个 IB 连接实例，防止多连接冲突。
所有需要 ib_insync 的模块通过此类获取连接，策略层和核心层不感知此模块。

功能：
  - 连接 TWS/IB Gateway（ib_insync）
  - 自动重连：断线后指数退避重试（1s → 2s → 4s → ... → 60s 上限）
  - 重连回调：上层模块（LiveTrader）注册回调，重连成功后恢复数据订阅和成交回调

用法：
    mgr = IBConnectionManager.get_instance()
    mgr.connect(host="127.0.0.1", port=7497, client_id=1)
    ib = mgr.ib   # 获取 ib_insync.IB 实例
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class IBConnectionManager:
    """
    IB 连接单例管理器。

    使用 ib_insync.util.startLoop() 在后台线程运行 asyncio 事件循环，
    使得 ib_insync 的所有回调（bar 更新、成交回报等）在后台线程异步触发，
    主线程通过 threading.Event / Queue 安全通信。

    自动重连：
      - 注册 ib.disconnectedEvent 回调
      - 断线后在后台线程自动重试，指数退避（1→2→4→...→60秒）
      - 重连成功后按序调用所有 _on_reconnect_callbacks
    """

    _instance: Optional[IBConnectionManager] = None
    _lock = threading.Lock()

    # 重连参数
    RECONNECT_INITIAL_DELAY: float = 1.0   # 首次重试延迟（秒）
    RECONNECT_MAX_DELAY: float     = 60.0  # 最大重试延迟
    RECONNECT_MAX_ATTEMPTS: int    = 50     # 最大重试次数（0=无限）

    def __init__(self) -> None:
        # ib_insync 仅在 execution/ 层 import，策略层不触发此 import
        from ib_insync import IB  # type: ignore[import]
        self._ib: IB = IB()
        self._connected: bool = False

        # 连接参数（connect 时保存，重连时复用）
        self._host: str = ""
        self._port: int = 0
        self._client_id: int = 0
        self._timeout: int = 30

        # 重连状态
        self._auto_reconnect: bool = True
        self._reconnecting: bool = False
        self._reconnect_thread: Optional[threading.Thread] = None
        self._stop_reconnect: bool = False

        # 重连成功后的回调列表（LiveTrader / IBExecution / IBLiveData 注册）
        self._on_reconnect_callbacks: list[Callable[[], None]] = []
        # 断线时的回调列表
        self._on_disconnect_callbacks: list[Callable[[], None]] = []

        # eventkit 对 bound method 使用弱引用，当 self 被 GC 后回调会变成
        # 未绑定函数导致 "missing 1 required positional argument: 'self'" 错误。
        # 用 lambda 包装确保持有强引用。
        self._disconnected_handler = lambda: self._on_disconnected()

    # ------------------------------------------------------------------
    # 单例接口
    # ------------------------------------------------------------------

    @classmethod
    def get_instance(cls) -> IBConnectionManager:
        """获取全局唯一实例（线程安全）"""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """重置单例（测试专用，生产代码不调用）"""
        with cls._lock:
            if cls._instance is not None:
                try:
                    cls._instance._stop_reconnect = True
                    cls._instance._auto_reconnect = False
                    cls._instance.disconnect()
                except Exception:
                    pass
            cls._instance = None

    # ------------------------------------------------------------------
    # 回调注册
    # ------------------------------------------------------------------

    def register_on_reconnect(self, callback: Callable[[], None]) -> None:
        """注册重连成功回调（用于重新订阅数据、重新注册成交回调等）"""
        self._on_reconnect_callbacks.append(callback)

    def register_on_disconnect(self, callback: Callable[[], None]) -> None:
        """注册断线回调（用于告警通知）"""
        self._on_disconnect_callbacks.append(callback)

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    @property
    def ib(self):
        """获取 ib_insync.IB 实例"""
        return self._ib

    @property
    def reconnecting(self) -> bool:
        """当前是否正在重连中"""
        return self._reconnecting

    def connect(self, host: str, port: int, client_id: int, timeout: int = 30) -> None:
        """
        连接到 TWS/IB Gateway。

        内部使用 util.startLoop() 在后台线程运行 asyncio 事件循环，
        主线程可以同步地调用 ib_insync API。
        """
        if self._connected:
            logger.warning("[IBConnection] 已连接，跳过重复连接 (%s:%d)", host, port)
            return

        # 保存连接参数（重连时复用）
        self._host      = host
        self._port      = port
        self._client_id = client_id
        self._timeout   = timeout

        # 启动后台 asyncio 事件循环（必须在 connect 之前调用）
        from ib_insync import util  # type: ignore[import]
        util.startLoop()

        logger.info("[IBConnection] 连接中 %s:%d (client_id=%d, timeout=%ds)",
                    host, port, client_id, timeout)
        self._ib.connect(host, port, clientId=client_id, timeout=timeout)
        self._connected = True
        self._stop_reconnect = False
        logger.info("[IBConnection] 连接成功 | %s:%d", host, port)

        # 注册断线事件回调（仅注册一次）
        self._ib.disconnectedEvent += self._disconnected_handler

    def disconnect(self) -> None:
        """主动断开 IB 连接（不触发自动重连）"""
        self._auto_reconnect = False
        self._stop_reconnect = True
        try:
            self._ib.disconnectedEvent -= self._disconnected_handler
        except Exception:
            pass
        if self._connected and self._ib.isConnected():
            self._ib.disconnect()
            self._connected = False
            logger.info("[IBConnection] 已主动断开连接")

    def is_connected(self) -> bool:
        return self._ib.isConnected()

    def reconnect(self, host: str = "", port: int = 0,
                  client_id: int = 0, timeout: int = 0) -> None:
        """手动重连（先断开再连接）"""
        logger.info("[IBConnection] 手动重连中...")
        # 使用传入参数或已保存的参数
        h = host or self._host
        p = port or self._port
        c = client_id or self._client_id
        t = timeout or self._timeout

        self._auto_reconnect = True

        try:
            self._ib.disconnectedEvent -= self._disconnected_handler
        except Exception:
            pass

        if self._ib.isConnected():
            self._ib.disconnect()
        self._connected = False

        self._ib.connect(h, p, clientId=c, timeout=t)
        self._connected = True
        self._ib.disconnectedEvent += self._disconnected_handler
        logger.info("[IBConnection] 手动重连成功 | %s:%d", h, p)

    # ------------------------------------------------------------------
    # 自动重连
    # ------------------------------------------------------------------

    def _on_disconnected(self) -> None:
        """
        ib_insync disconnectedEvent 回调。
        在后台线程中触发，启动自动重连流程。
        """
        self._connected = False
        logger.warning("[IBConnection] 连接断开！")

        # 通知上层（告警等）
        for cb in self._on_disconnect_callbacks:
            try:
                cb()
            except Exception as e:
                logger.error("[IBConnection] 断线回调异常: %s", e)

        # 启动自动重连（在新线程中，避免阻塞 ib_insync 事件循环）
        if self._auto_reconnect and not self._reconnecting:
            self._reconnect_thread = threading.Thread(
                target=self._auto_reconnect_loop,
                name="ib-reconnect",
                daemon=True,
            )
            self._reconnect_thread.start()

    def _auto_reconnect_loop(self) -> None:
        """自动重连循环：指数退避重试"""
        self._reconnecting = True
        delay = self.RECONNECT_INITIAL_DELAY
        attempt = 0

        logger.info("[IBConnection] 开始自动重连（最大 %d 次）", self.RECONNECT_MAX_ATTEMPTS)

        while not self._stop_reconnect:
            # Error 1102：TWS 可能已自动恢复连接（不经过我们的 connect()）
            # 每次重试前先检查，避免指数退避延迟导致长时间没有数据
            if self._ib.isConnected():
                logger.info("[IBConnection] 检测到连接已自动恢复（如 Error 1102），跳过手动重连")
                self._connected = True
                # 防止 disconnectedEvent 重复注册
                try:
                    self._ib.disconnectedEvent -= self._disconnected_handler
                except Exception:
                    pass
                self._ib.disconnectedEvent += self._disconnected_handler
                # 调用所有重连回调（重新订阅数据等）
                for cb in self._on_reconnect_callbacks:
                    try:
                        cb()
                    except Exception as e:
                        logger.error("[IBConnection] 重连回调异常: %s", e, exc_info=True)
                self._reconnecting = False
                return

            attempt += 1
            if self.RECONNECT_MAX_ATTEMPTS > 0 and attempt > self.RECONNECT_MAX_ATTEMPTS:
                logger.error(
                    "[IBConnection] 已达最大重试次数 %d，放弃重连",
                    self.RECONNECT_MAX_ATTEMPTS,
                )
                break

            logger.info("[IBConnection] 重连尝试 #%d（延迟 %.1f 秒）...", attempt, delay)
            time.sleep(delay)

            if self._stop_reconnect:
                break

            # 再次检查（sleep 期间可能已自动恢复）
            if self._ib.isConnected():
                continue

            try:
                self._ib.connect(
                    self._host, self._port,
                    clientId=self._client_id,
                    timeout=self._timeout,
                )
                self._connected = True
                self._ib.disconnectedEvent += self._disconnected_handler

                logger.info("[IBConnection] 重连成功！（第 %d 次尝试）", attempt)

                # 调用所有重连回调（重新订阅数据等）
                for cb in self._on_reconnect_callbacks:
                    try:
                        cb()
                    except Exception as e:
                        logger.error("[IBConnection] 重连回调异常: %s", e, exc_info=True)

                self._reconnecting = False
                return

            except Exception as e:
                logger.warning("[IBConnection] 重连失败 #%d: %s", attempt, e)
                delay = min(delay * 2, self.RECONNECT_MAX_DELAY)

        self._reconnecting = False
        logger.warning("[IBConnection] 自动重连已停止")

    # ------------------------------------------------------------------
    # 合约解析（统一入口，避免各模块重复实现）
    # ------------------------------------------------------------------

    _FUTURES_SYMBOLS = {"MES", "ES", "MNQ", "NQ"}
    _INDEX_SYMBOLS   = {"VIX", "VVIX", "SKEW", "SPX", "NDX", "RUT", "INDU"}

    def resolve_contract(self, symbol: str, exchange: str = "CME",
                         currency: str = "USD", sec_type: str = "STK"):
        """
        解析合约对象。期货自动选取最近到期的前月合约。
        统一由此方法构建，IBExecutionHandler 和 IBLiveDataHandler 共用。
        sec_type="IND" 或 symbol in _INDEX_SYMBOLS 时使用 Index 合约类型。
        """
        from ib_insync import Future, Stock, Index  # type: ignore[import]
        from datetime import datetime

        # 指数合约（VIX 等）：使用 Index 类型，默认交易所 CBOE
        if sec_type == "IND" or symbol in self._INDEX_SYMBOLS:
            idx_exchange = exchange if exchange != "CME" else "CBOE"
            return Index(symbol=symbol, exchange=idx_exchange, currency=currency)

        if symbol in self._FUTURES_SYMBOLS:
            contract = Future(symbol=symbol, exchange=exchange, currency=currency)
            details = self._ib.reqContractDetails(contract)

            if not details:
                raise ValueError(
                    f"[IBConnection] 找不到合约: {symbol}@{exchange}，"
                    f"请确认 TWS 已登录且有数据权限"
                )

            today = datetime.now().strftime("%Y%m%d")
            valid = [
                d for d in details
                if d.contract.lastTradeDateOrContractMonth >= today
            ] or details
            valid.sort(key=lambda d: d.contract.lastTradeDateOrContractMonth)
            front = valid[0].contract

            logger.info(
                "[IBConnection] 合约解析: %s → localSymbol=%s expiry=%s conId=%d",
                symbol, front.localSymbol,
                front.lastTradeDateOrContractMonth, front.conId,
            )
            return front

        return Stock(symbol=symbol, exchange=exchange, currency=currency)
