"""
data/ib_live_handler.py — IB 实时数据处理器

继承 core.DataHandler，订阅 IB 实时 K 线（reqHistoricalData + keepUpToDate=True）。

工作原理：
1. connect() 时，为每个标的订阅实时 K 线（先拉历史，再实时推送）
2. 每当新 K 线完成，ib_insync 在后台线程触发 updateEvent 回调
3. 回调将 Bar 封装成 DataEvent 推入事件队列，并设置 threading.Event
4. stream_next() 在主线程阻塞等待该 Event，新 bar 到达后返回 True

连接管理：
- 使用 IBConnectionManager 单例，保证全局只有一个 IB 连接
- ib_insync 的 asyncio 事件循环在后台线程运行（util.startLoop()）

时间戳处理：
- IB 返回 datetime 对象（带时区），统一转为 UTC

Bug U 修复（2026-03-26）：
- 1H+ 周期（股票）：IB 在 keepUpToDate=True 时，中间小时 bar 只触发 hasNewBar=False，
  只有最后一根收盘 bar 触发 hasNewBar=True。
- 修复方案：对 1H+ 周期接受 hasNewBar=False 回调，
  通过"当前形成 bar 的时间戳发生变化"来检测前一根 bar 的完成。
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timezone
from queue import Queue
from typing import Optional

import pytz

from core.data_handler import DataHandler
from core.events import Bar, DataEvent, TimeFrame
from execution.ib_connection import IBConnectionManager

logger = logging.getLogger(__name__)


# ib_insync barSizeSetting 映射
_TIMEFRAME_TO_IB: dict[str, str] = {
    TimeFrame.MIN1.value:  "1 min",
    TimeFrame.MIN5.value:  "5 mins",
    TimeFrame.MIN15.value: "15 mins",
    TimeFrame.HOUR1.value: "1 hour",
    TimeFrame.DAILY.value: "1 day",
}


class IBLiveDataHandler(DataHandler):
    """
    IB 实时 K 线数据处理器。

    用法（在 LiveTrader 中）：
        handler = IBLiveDataHandler(symbols=["MES"], timeframe="1min",
                                    event_queue=queue, config=config)
        handler.connect()

        while True:
            handler.stream_next()  # 阻塞直到新 bar 到达
    """

    MAX_BARS_BUFFER = 500  # 每个标的最多缓存多少根 K 线

    def __init__(
        self,
        symbols: list[str],
        timeframe: str,
        event_queue: Queue,
        config: dict,
    ) -> None:
        super().__init__(symbols, timeframe, event_queue)
        self._config     = config
        self._connection = IBConnectionManager.get_instance()
        # 空闲回调：每 30 秒在 stream_next() 等待循环中调用一次（用于心跳更新）
        self._on_idle_callback = None

        # K 线缓冲（每个标的独立）
        self._bar_buffers: dict[str, deque[Bar]] = {
            s: deque(maxlen=self.MAX_BARS_BUFFER) for s in symbols
        }

        # 实时订阅对象（ib_insync BarDataList）
        self._subscriptions: dict[str, object] = {}

        # 主线程等待新 bar 的同步信号
        self._new_bar_event = threading.Event()
        self._stop_flag     = False

        # 连续 V=0 监控：每个标的连续零成交量 bar 计数
        # 超过阈值时告警（IB 数据冻结或订阅异常的信号）
        self._consecutive_zero_vol: dict[str, int] = {s: 0 for s in symbols}
        self._ZERO_VOL_WARN_THRESHOLD       = 5   # 连续 5 根 V=0 则告警
        self._ZERO_VOL_RESUBSCRIBE_THRESHOLD = 30 # 连续 30 根 V=0 则自动重新订阅
        # 最近一次重订阅时间（防止短时间内反复重订阅）
        self._last_resubscribe_time: dict[str, float] = {s: 0.0 for s in symbols}

        # IB barSizeSetting
        self._ib_bar_size = _TIMEFRAME_TO_IB.get(timeframe, "1 min")

        # 动态超时告警阈值：
        # 短周期(1min/5min/15min): max(600, tf_sec*2)，上限 14400s
        # 1hour: 7200s
        # 1day: 36000s（10小时）—— 日线K线须等到 16:00 ET 才到达，
        #        4小时上限会在盘中误报 CRITICAL，改为 10 小时覆盖全交易日
        _tf_seconds: dict[str, int] = {
            "1 min": 60, "5 mins": 300, "15 mins": 900,
            "1 hour": 3600, "1 day": 86400,
        }
        _tf_sec = _tf_seconds.get(self._ib_bar_size, 60)
        if self._ib_bar_size == "1 day":
            self._alert_threshold_secs: int = 36000  # 10小时：日线策略专用
        else:
            self._alert_threshold_secs: int = max(600, min(_tf_sec * 2, 14400))

        # Bug U 修复：1H+ 周期 bar 完成检测
        # IB 对股票 1H bar 在交易时段只发送 hasNewBar=False（更新），
        # 只在收盘时才发送 hasNewBar=True。需通过形成中 bar 的时间戳变化来检测完成。
        # 适用范围：1 hour / 1 day（短周期 1min/5min/15min 仍用 hasNewBar=True 原始逻辑）
        self._LONG_TIMEFRAMES = {"1 hour", "1 day"}
        # 上一次观察到的"形成中 bar"时间戳（用于检测新 bar 开始）
        self._prev_forming_ts: dict[str, object] = {s: None for s in symbols}
        # 上一次已发出事件的 bar 时间戳（去重，防止 warmup 历史 bar 被重复发出）
        self._last_emitted_ts: dict[str, object] = {s: None for s in symbols}

        # 合约规格（期货 + 股票/ETF + 指数 统一查找）
        _sym_cfg = config.get("symbols", {})
        self._contract_specs: list[dict] = (
            _sym_cfg.get("futures", []) + _sym_cfg.get("etf", []) + _sym_cfg.get("indices", [])
        )

    # ------------------------------------------------------------------
    # DataHandler 接口实现
    # ------------------------------------------------------------------

    def stream_next(self) -> bool:
        """
        阻塞等待下一根 K 线到达，然后返回 True。
        实盘模式永远返回 True（直到外部 stop_flag 置 True）。

        关键：必须调用 ib.sleep() 而非 threading.Event.wait()，
        因为 ib_insync 的事件循环需要 ib.sleep() 来驱动——
        只有在 ib.sleep() 期间，IB 推送的消息才会被处理，回调才会触发。

        断线期间：ib.sleep() 可能抛异常，此时切换到 time.sleep()
        等待 IBConnectionManager 自动重连成功后恢复。
        """
        import time as _time

        if self._stop_flag:
            return False

        ib = self._connection.ib
        wait_count = 0
        while not self._stop_flag:
            try:
                # 驱动 ib_insync 事件循环：处理 IB 推送，触发 updateEvent 回调
                ib.sleep(1)
            except Exception:
                # 连接断开时 ib.sleep() 可能抛异常
                # 等待 IBConnectionManager 自动重连
                if self._connection.reconnecting:
                    _time.sleep(1)
                    continue
                elif not self._connection.is_connected():
                    _time.sleep(1)
                    continue
                else:
                    # 连接看似正常但 ib.sleep() 仍异常（asyncio 事件循环短暂异常）
                    # 必须在此 sleep，否则循环会以 CPU 全速空转
                    _time.sleep(1)

            if self._new_bar_event.is_set():
                self._new_bar_event.clear()
                return True

            wait_count += 1
            if wait_count % 30 == 0:
                if self._connection.reconnecting:
                    logger.info("[IBLiveData] 等待重连中... (已等 %d 秒)", wait_count)
                else:
                    logger.info("[IBLiveData] 等待新K线中... (已等 %d 秒)", wait_count)
                # 触发空闲回调（如心跳文件更新），每 30 秒一次
                if self._on_idle_callback:
                    try:
                        self._on_idle_callback()
                    except Exception:
                        pass

            # 动态阈值无新 bar：仅在NYSE交易时段内升级为 CRITICAL
            if wait_count == self._alert_threshold_secs:
                if self._is_nyse_trading_hours():
                    logger.critical(
                        "[IBLiveData] ⚠️ 严重超时：已 %d 秒未收到新K线！"
                        "（标的=%s，请检查 IB 连接和市场订阅）",
                        wait_count,
                        list(self.symbols),
                    )
                    if hasattr(self, "_alert") and self._alert:
                        self._alert.send(
                            "数据严重超时",
                            f"已 {wait_count} 秒未收到新K线，标的={list(self.symbols)}",
                            level="CRITICAL",
                        )
                else:
                    logger.info(
                        "[IBLiveData] 已 %d 秒未收到新K线（盘外时段，正常待机）",
                        wait_count,
                    )

        return False

    def get_latest_bars(self, symbol: str, n: int = 1) -> list[Bar]:
        buf  = self._bar_buffers.get(symbol, deque())
        bars = list(buf)
        return bars[-n:] if n <= len(bars) else bars

    def get_latest_bar(self, symbol: str) -> Optional[Bar]:
        buf = self._bar_buffers.get(symbol, deque())
        return buf[-1] if buf else None

    def is_live(self) -> bool:
        return True

    # ------------------------------------------------------------------
    # 连接和订阅管理
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """为所有标的建立实时 K 线订阅"""
        self._subscribe_all()

        # 注册重连回调：断线恢复后自动重新订阅
        self._connection.register_on_reconnect(self._on_reconnected)

    def _subscribe_all(self) -> None:
        """为所有标的建立实时 K 线订阅（首次连接和重连后均调用）"""
        ib = self._connection.ib

        for symbol in self.symbols:
            contract = self._make_contract(symbol)

            logger.info("[IBLiveData] 订阅实时K线: %s %s", symbol, self._ib_bar_size)

            # keepUpToDate=True：先拉今日历史，再实时推送新 bar
            # useRTH=False：期货几乎24小时交易，盘前/盘后也要接收K线
            # 策略内部已有 market_open 过滤，盘前bar会被忽略但能确认系统存活
            bars = ib.reqHistoricalData(
                contract,
                endDateTime="",
                durationStr="1 D",
                barSizeSetting=self._ib_bar_size,
                whatToShow="TRADES",
                useRTH=False,
                formatDate=2,          # 返回 UTC datetime 对象
                keepUpToDate=True,
            )

            self._subscriptions[symbol] = bars

            # 用历史 bar 初始化缓冲（不推送事件）
            self._fill_buffer_from_history(symbol, bars)

            # Bug U 修复：初始化形成 bar 追踪状态
            # 将 warmup 最后一根 bar 的时间戳记为"已见"，防止重复发出
            if bars and self._ib_bar_size in self._LONG_TIMEFRAMES:
                self._prev_forming_ts[symbol] = bars[-1].date
                self._last_emitted_ts[symbol] = bars[-1].date
                logger.debug(
                    "[IBLiveData] 初始化形成bar追踪: %s | forming_ts=%s",
                    symbol, bars[-1].date,
                )

            # 注册实时更新回调
            bars.updateEvent += self._make_bar_callback(symbol)

        logger.info("[IBLiveData] 所有订阅已建立 | symbols=%s", self.symbols)

    def _make_bar_callback(self, symbol: str):
        """
        构造 updateEvent 回调函数。

        对于短周期（1min/5min/15min）：只处理 hasNewBar=True（原逻辑）。
        对于长周期（1hour/1day）：同时处理 hasNewBar=False，
            通过"形成中 bar 的时间戳变化"检测 bar 完成（Bug U 修复）。
        """
        sym = symbol

        def on_update(bars, hasNewBar: bool) -> None:
            if not bars:
                return

            if hasNewBar:
                # 标准路径：bar 已完成（bars[-1] 是刚完成的 bar）
                self._on_bar_update(sym, bars, bar_index=-1)
                # 重置形成 bar 追踪（下一次 hasNewBar=False 时重新初始化）
                self._prev_forming_ts[sym] = None
                return

            # hasNewBar=False：形成中 bar 更新
            # 仅对 1H+ 周期启用时间戳变化检测（短周期 hasNewBar=True 完全可靠）
            if self._ib_bar_size not in self._LONG_TIMEFRAMES:
                return

            curr_ts = getattr(bars[-1], "date", None)
            if curr_ts is None:
                return

            prev_ts = self._prev_forming_ts.get(sym)
            self._prev_forming_ts[sym] = curr_ts  # 始终更新追踪

            if prev_ts is not None and curr_ts != prev_ts:
                # 形成 bar 时间戳变化 → 旧 bar 已完成，现在是 bars[-2]
                if len(bars) >= 2:
                    logger.debug(
                        "[IBLiveData] 长周期bar完成检测: %s | prev_ts=%s → curr_ts=%s",
                        sym, prev_ts, curr_ts,
                    )
                    self._on_bar_update(sym, bars, bar_index=-2)

            # Bug G 修复（日线 Paper Trading 兜底）：
            # IB Paper Trading 的 daily bar 有时不触发 hasNewBar=True，
            # 导致当日 bar 永远不被发出。
            # 兜底逻辑：若当前是 1day 周期、当前时间已过 NYSE 收盘（16:05 ET），
            # 且 bars[-1]（今日形成中 bar）尚未被发出过，则立即发出。
            if self._ib_bar_size == "1 day":
                self._try_emit_daily_bar_after_close(sym, bars)

        return on_update

    def _resubscribe_symbol(self, symbol: str) -> None:
        """
        针对单个标的取消旧订阅并重新订阅（V=0 冻结自动恢复）。
        由 ib_insync 后台线程调用，操作完成后重置 V=0 计数器。
        """
        logger.warning(
            "[IBLiveData] 自动重订阅: %s 连续 V=0 已达 %d 根，正在重新订阅...",
            symbol, self._consecutive_zero_vol.get(symbol, 0),
        )
        ib = self._connection.ib

        # 取消旧订阅
        old_bars = self._subscriptions.pop(symbol, None)
        if old_bars is not None:
            try:
                ib.cancelHistoricalData(old_bars)
            except Exception as e:
                logger.warning("[IBLiveData] 取消旧订阅失败: %s | %s", symbol, e)

        # 重新订阅
        try:
            contract = self._make_contract(symbol)
            bars = ib.reqHistoricalData(
                contract,
                endDateTime="",
                durationStr="1 D",
                barSizeSetting=self._ib_bar_size,
                whatToShow="TRADES",
                useRTH=False,
                formatDate=2,
                keepUpToDate=True,
            )
            self._subscriptions[symbol] = bars

            # 重置形成 bar 追踪状态（重订阅后历史 bar 已刷新）
            if bars and self._ib_bar_size in self._LONG_TIMEFRAMES:
                self._prev_forming_ts[symbol] = bars[-1].date
                self._last_emitted_ts[symbol] = bars[-1].date
            else:
                self._prev_forming_ts[symbol] = None

            bars.updateEvent += self._make_bar_callback(symbol)
            self._consecutive_zero_vol[symbol] = 0
            logger.info("[IBLiveData] 自动重订阅完成: %s", symbol)
        except Exception as e:
            logger.error("[IBLiveData] 自动重订阅失败: %s | %s", symbol, e)

    def _on_reconnected(self) -> None:
        """重连成功后重新订阅实时数据"""
        logger.info("[IBLiveData] 重连恢复：重新订阅实时K线")
        # 清除旧的订阅对象（连接已断，旧订阅无效）
        self._subscriptions.clear()
        self._subscribe_all()

    def disconnect(self) -> None:
        """取消所有实时订阅"""
        ib = self._connection.ib
        self._stop_flag = True
        self._new_bar_event.set()  # 解除 stream_next() 等待

        for symbol, bars in self._subscriptions.items():
            try:
                ib.cancelHistoricalData(bars)
                logger.info("[IBLiveData] 取消订阅: %s", symbol)
            except Exception as e:
                logger.warning("[IBLiveData] 取消订阅失败: %s | %s", symbol, e)

        self._subscriptions.clear()

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _try_emit_daily_bar_after_close(self, symbol: str, bars) -> None:
        """
        Bug G 修复：日线 Paper Trading 兜底发出。

        IB Paper Trading 有时不发送 hasNewBar=True（daily bar 完成信号），
        导致当日 bar 永远不被推送。本方法在每次 hasNewBar=False 更新时检查：
        若当前 ET 时间已过 16:05（NYSE 收盘后 5 分钟），且 bars[-1] 尚未发出过，
        则视为 bar 已完成，强制发出。
        """
        import datetime as _dt
        eastern = pytz.timezone("America/New_York")
        now_et = _dt.datetime.now(eastern).time()
        # 仅在 16:05–20:00 ET 窗口内尝试（避免盘前误触发）
        if not (_dt.time(16, 5) <= now_et <= _dt.time(20, 0)):
            return

        if not bars:
            return

        curr_ts_raw = getattr(bars[-1], "date", None)
        if curr_ts_raw is None:
            return

        last_emitted = self._last_emitted_ts.get(symbol)
        if last_emitted is not None:
            last_parsed = self._parse_timestamp(last_emitted)
            curr_parsed = self._parse_timestamp(curr_ts_raw)
            if curr_parsed <= last_parsed:
                return  # 已发出过，跳过

        logger.info(
            "[IBLiveData] 日线兜底发出（Paper Trading hasNewBar=True 未到达）: %s ts=%s",
            symbol, curr_ts_raw,
        )
        self._on_bar_update(symbol, bars, bar_index=-1)

    @staticmethod
    def _is_nyse_trading_hours() -> bool:
        """
        判断当前时间是否在 NYSE 正常交易时段（09:30–16:00 ET，周一至周五）。
        用于区分"盘中数据冻结"（真正告警）与"盘外正常停止"（误报）。
        """
        import datetime as _dt
        eastern = pytz.timezone("America/New_York")
        now_et = _dt.datetime.now(eastern)
        if now_et.weekday() >= 5:  # 周六/周日
            return False
        market_open  = now_et.replace(hour=9,  minute=30, second=0, microsecond=0)
        market_close = now_et.replace(hour=16, minute=0,  second=0, microsecond=0)
        return market_open <= now_et <= market_close

    # ------------------------------------------------------------------
    # 内部回调（在 ib_insync 后台线程触发）
    # ------------------------------------------------------------------

    def _on_bar_update(self, symbol: str, bars, bar_index: int = -1) -> None:
        """
        新 K 线完成时由 ib_insync 后台线程调用。
        通过 Queue（thread-safe）推送 DataEvent，通过 threading.Event 通知主线程。

        bar_index: 取 bars 中哪一根作为完成的 bar。
          -1 (默认): bars[-1]，用于 hasNewBar=True 路径（刚完成的 bar 在末尾）
          -2: bars[-2]，用于 1H+ 长周期时间戳变化检测路径（新 bar 已开始形成）
        """
        if not bars:
            return
        if abs(bar_index) > len(bars):
            return

        ib_bar = bars[bar_index]  # 指定索引的完成 bar
        ts     = self._parse_timestamp(ib_bar.date)

        # 去重：跳过已发出过事件的 bar（防止 warmup 历史 bar 重复推送）
        last_ts_raw = self._last_emitted_ts.get(symbol)
        if last_ts_raw is not None:
            last_ts_parsed = self._parse_timestamp(last_ts_raw)
            if ts <= last_ts_parsed:
                logger.debug(
                    "[IBLiveData] 跳过重复/旧bar: %s %s（last_emitted=%s）",
                    symbol, ts, last_ts_parsed,
                )
                return
        self._last_emitted_ts[symbol] = ib_bar.date

        bar = Bar(
            symbol    = symbol,
            timestamp = ts,
            open      = float(ib_bar.open),
            high      = float(ib_bar.high),
            low       = float(ib_bar.low),
            close     = float(ib_bar.close),
            volume    = float(ib_bar.volume),
            timeframe = self.timeframe,
        )

        # 更新缓冲
        self._bar_buffers[symbol].append(bar)

        # 推送 DataEvent（thread-safe Queue）
        event = DataEvent()
        event.add_bar(bar)
        self._push_event(event)

        # 通知主线程 stream_next()
        self._new_bar_event.set()

        buf_size = len(self._bar_buffers[symbol])
        logger.info("[IBLiveData] 新K线: %s %s | O=%.2f H=%.2f L=%.2f C=%.2f V=%d | 缓冲=%d",
                    symbol, ts.strftime("%H:%M:%S UTC"), bar.open, bar.high, bar.low, bar.close,
                    int(bar.volume), buf_size)

        # 连续 V=0 监控：数据冻结早期预警 + 自动重订阅
        # 盘外（非 NYSE RTH）的空量是正常现象，不触发告警或重订阅
        if bar.volume == 0 and self._is_nyse_trading_hours():
            self._consecutive_zero_vol[symbol] = self._consecutive_zero_vol.get(symbol, 0) + 1
            count = self._consecutive_zero_vol[symbol]
            if count == self._ZERO_VOL_WARN_THRESHOLD:
                logger.warning(
                    "[IBLiveData] 数据质量警告: %s 连续 %d 根 V=0（IB 数据订阅可能冻结，请检查 TWS）",
                    symbol, count,
                )
            elif count > self._ZERO_VOL_WARN_THRESHOLD and count % 10 == 0:
                logger.warning(
                    "[IBLiveData] 数据质量警告: %s 连续 V=0 已达 %d 根",
                    symbol, count,
                )
            # 自动重订阅：连续 V=0 超过阈值且距上次重订阅超过 5 分钟
            if count >= self._ZERO_VOL_RESUBSCRIBE_THRESHOLD:
                import time as _time
                now = _time.monotonic()
                if now - self._last_resubscribe_time.get(symbol, 0.0) > 300:
                    self._resubscribe_symbol(symbol)
                    self._last_resubscribe_time[symbol] = now
        else:
            self._consecutive_zero_vol[symbol] = 0  # 有成交量或盘外时段，重置计数器

    def _fill_buffer_from_history(self, symbol: str, bars) -> None:
        """将历史 K 线加载到缓冲（启动时预热，不推送事件）"""
        count = 0
        for ib_bar in bars:
            ts = self._parse_timestamp(ib_bar.date)
            bar = Bar(
                symbol    = symbol,
                timestamp = ts,
                open      = float(ib_bar.open),
                high      = float(ib_bar.high),
                low       = float(ib_bar.low),
                close     = float(ib_bar.close),
                volume    = float(ib_bar.volume),
                timeframe = self.timeframe,
            )
            self._bar_buffers[symbol].append(bar)
            count += 1

        logger.info("[IBLiveData] 历史K线预热完成: %s | %d 根", symbol, count)

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_timestamp(ts) -> datetime:
        """将 ib_insync 的时间戳统一转为 UTC datetime"""
        if isinstance(ts, datetime):
            if ts.tzinfo is None:
                return ts.replace(tzinfo=timezone.utc)
            return ts.astimezone(timezone.utc)
        if isinstance(ts, str):
            # ib_insync formatDate=2 返回 "YYYYMMDD HH:MM:SS" 或 ISO 格式
            try:
                return datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
            except ValueError:
                # 尝试 "YYYYMMDD HH:MM:SS" 格式
                return datetime.strptime(ts, "%Y%m%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc)

    def _make_contract(self, symbol: str):
        """构建 ib_insync 合约对象，委托 IBConnectionManager 统一处理"""
        spec     = next((s for s in self._contract_specs if s["symbol"] == symbol), {})
        exchange = spec.get("exchange", "CME")
        currency = spec.get("currency", "USD")
        sec_type = spec.get("sec_type", "STK")
        return self._connection.resolve_contract(symbol, exchange, currency, sec_type)
