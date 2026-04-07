"""
live/trader.py — 实盘事件循环

与 BacktestEngine 相同的严格单向事件流：
    DataEvent → Strategy.on_bar() → SignalEvent
              → RiskManager.on_signal() → OrderEvent
              → ExecutionHandler.execute_order() → FillEvent
              → Portfolio.on_fill()

区别（vs BacktestEngine）：
  1. 数据来自 IBLiveDataHandler（实时 IB K 线），stream_next() 阻塞等待
  2. 执行通过 IBExecutionHandler（真实 IB 订单）
  3. 无固定结束时间，运行直到手动停止或熔断触发
  4. EOD 强制平仓：交易日 15:55 ET（UTC 19:55 夏令时 / 20:55 冬令时）
  5. 支持 Ctrl+C 优雅退出（自动平仓后断开）
  6. 集成监控模块：TradeLogger / Dashboard / DailyReporter / AlertManager

EOD 时区处理：
  IB 返回的 bar 时间戳为 UTC（formatDate=2）
  美东夏令时（EDT, UTC-4）：15:55 ET = 19:55 UTC
  美东冬令时（EST, UTC-5）：15:55 ET = 20:55 UTC
  本实现使用 pytz 进行精确转换。
"""
from __future__ import annotations

import logging
import signal as _signal
from datetime import date, datetime, timezone, time as dtime
from pathlib import Path
from queue import Empty, Queue
from typing import Optional

import pytz

from core.events import (
    DataEvent, EventType, FillEvent, OrderEvent,
    OrderSide, OrderType, SignalEvent,
)
from core.data_handler import DataHandler
from core.strategy import Strategy
from core.risk_manager import RiskManager
from core.execution_handler import ExecutionHandler
from core.portfolio import Portfolio
from data.market_calendar import MarketCalendar

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")

# 日内最后开仓截止：ET 15:45（之后不接受新信号）
_EOD_CUTOFF_ET    = dtime(15, 45)
# 强制平仓时间：ET 15:55
_FORCE_CLOSE_ET   = dtime(15, 55)


class LiveTrader:
    """
    实盘交易引擎。

    用法：
        trader = LiveTrader(
            data_handler      = ib_live_handler,
            strategies        = [orb_strategy],
            risk_manager      = risk_mgr,
            execution_handler = ib_exec,
            portfolio         = portfolio,
        )
        trader.run()     # 阻塞，Ctrl+C 退出
    """

    def __init__(
        self,
        data_handler:      DataHandler,
        strategies:        list[Strategy],
        risk_manager:      RiskManager,
        execution_handler: ExecutionHandler,
        portfolio:         Portfolio,
        # 监控组件（可选，不传则不启用对应功能）
        trade_logger=None,       # monitoring.TradeLogger
        dashboard=None,          # monitoring.Dashboard
        daily_reporter=None,     # monitoring.DailyReporter
        alert_manager=None,      # monitoring.AlertManager
        # EOD 平仓范围：只平仓日内标的（None = 全部平仓）
        intraday_symbols: Optional[set] = None,
        # 心跳文件路径（外部监控面板用，None = 不写文件）
        heartbeat_path: Optional[str] = None,
    ) -> None:
        self._data       = data_handler
        self._strategies = strategies
        self._risk       = risk_manager
        self._execution  = execution_handler
        self._portfolio  = portfolio

        # 监控组件
        self._trade_logger   = trade_logger
        self._dashboard      = dashboard
        self._daily_reporter = daily_reporter
        self._alert          = alert_manager

        # 所有组件共享同一事件队列
        self._queue: Queue = data_handler.event_queue

        # 市场日历（节假日/半日交易）
        self._calendar = MarketCalendar()

        self._current_date: Optional[date] = None
        self._eod_closed:   bool           = False
        self._running:      bool           = False
        self._bar_count:    int            = 0

        # 心跳监控：追踪最后收到数据的时间
        self._last_data_time: Optional[datetime] = None
        # 数据中断告警阈值（秒）：超过此时间未收到 bar 则告警
        # 1 分钟 K 线正常间隔 60 秒，设 180 秒（3 根 bar 未到）
        self._data_timeout_seconds: int = 180
        self._data_timeout_alerted: bool = False

        # EOD 平仓范围：日内策略的标的（1min/5min/15min），不平波段持仓
        # None = 全部平仓（仅在所有策略都是日内策略时安全）
        self._intraday_symbols: Optional[set] = intraday_symbols

        # 持仓对账：每 N 根 K 线对比 Portfolio vs IB 持仓
        self._reconcile_interval: int = 30  # 每 30 根 K 线对账一次
        # 自动修复：连续 N 次对账不一致后自动同步 Portfolio → IB
        self._reconcile_auto_sync_threshold: int = 3  # 连续3次（≈90根K线）
        self._reconcile_streak: dict[str, int] = {}   # {symbol: 连续不一致次数}

        # 多终端对账：心跳文件目录（用于扣减其他终端声称的仓位，避免跨终端误报）
        self._heartbeat_dir: Optional[Path] = (
            Path(heartbeat_path).parent if heartbeat_path else None
        )

        # 心跳文件（外部监控面板读取）
        self._heartbeat_path: Optional[str] = heartbeat_path
        self._heartbeat_warnings: list[str] = []  # 待写入的预警信息
        self._last_heartbeat_ts: float = 0.0      # 上次写入时间（time.time()）

        # 收盘净值持久化文件（用于跨重启还原 _day_start_equity，修复今日PnL显示偏差）
        self._equity_persist_path: Optional[Path] = (
            Path(heartbeat_path).parent /
            Path(heartbeat_path).name.replace("heartbeat_", "session_equity_")
            if heartbeat_path else None
        )

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def run(self) -> None:
        """启动实盘交易（阻塞直到停止）"""
        logger.info(
            "[LiveTrader] 启动 | 策略=%s | 标的=%s",
            [s.name for s in self._strategies],
            self._data.symbols,
        )

        # 交易日检查
        today = datetime.now(ET).date()
        if not self._calendar.is_trading_day(today):
            logger.warning("[LiveTrader] 今日 %s 非交易日（节假日或周末），不启动交易", today)
            return

        if self._calendar.is_early_close(today):
            early_time = self._calendar.get_early_close_time(today)
            logger.warning("[LiveTrader] 今日 %s 为半日交易，收盘时间 %s ET", today, early_time)

        self._running = True

        # 注册 Ctrl+C 优雅退出
        _signal.signal(_signal.SIGINT, self._on_sigint)

        # 连接：先连执行层（注册成交回调），再订阅数据
        self._execution.connect()
        self._data.connect()

        # 注册断线/重连告警回调
        self._register_connection_callbacks()

        # 将预热历史 K 线回灌给策略（补全 ORB 区间等日内状态）
        self._warmup_strategies()

        # 启动后立即写一次心跳（盘前无 K 线时也能让监控面板看到终端在线）
        self._last_heartbeat_ts = 0.0   # 强制立刻写
        self._write_heartbeat()

        # 注册空闲心跳回调：盘前长期等待期间每 30 秒更新心跳文件
        if hasattr(self._data, "_on_idle_callback"):
            self._data._on_idle_callback = self._write_heartbeat

        try:
            while self._running:
                # 阻塞等待新 bar（IBLiveDataHandler 内部处理 IB 事件循环）
                has_more = self._data.stream_next()
                if not has_more:
                    break

                self._drain_queue()
                self._bar_count += 1

                # 心跳检测：数据超时告警
                self._check_data_heartbeat()

                # 心跳文件：每 30 秒更新一次（外部监控面板读取）
                self._write_heartbeat()

                # 定期持仓对账 + 订单超时检查
                if self._bar_count % self._reconcile_interval == 0:
                    self._reconcile_positions()
                self._check_stale_orders()

        except Exception as e:
            logger.error("[LiveTrader] 主循环异常: %s", e, exc_info=True)
            if self._alert:
                self._alert.alert_system_error(str(e))

        finally:
            logger.info("[LiveTrader] 停止中 | 共处理 %d 根K线", self._bar_count)
            if self._dashboard:
                self._dashboard.render_final()
            self._emergency_close()
            if self._trade_logger:
                self._trade_logger.close()
            self._data.disconnect()
            self._execution.disconnect()
            # 清除心跳文件，让监控面板知道此终端已停止
            if self._heartbeat_path:
                try:
                    Path(self._heartbeat_path).unlink(missing_ok=True)
                except Exception:
                    pass
            logger.info("[LiveTrader] 已停止")

    def stop(self) -> None:
        """外部停止（线程安全）"""
        logger.info("[LiveTrader] 收到停止信号")
        self._running = False
        # 解除 stream_next() 的阻塞等待
        if hasattr(self._data, "_stop_flag"):
            self._data._stop_flag = True
        if hasattr(self._data, "_new_bar_event"):
            self._data._new_bar_event.set()

    # ------------------------------------------------------------------
    # 策略预热（用历史 K 线补全日内状态）
    # ------------------------------------------------------------------

    def _warmup_strategies(self) -> None:
        """
        将数据层预热的历史 K 线回灌给策略。

        解决问题：如果系统在 9:45 ET 启动，ORB 策略需要 9:30-10:00 的完整数据
        来形成正确的开盘区间。预热的历史 bar 已在 data handler 缓冲中，
        但策略从未见过——此方法将今日 RTH 的历史 bar 逐一推送给策略。
        """
        from datetime import time as dtime

        for symbol in self._data.symbols:
            all_bars = self._data.get_latest_bars(symbol, n=500)
            if not all_bars:
                continue

            # 找出今天 9:30 ET 之后的历史 bar（必须同时匹配日期，排除昨天 RTH 数据）
            today_et = datetime.now(ET).date()
            today_bars = []
            for bar in all_bars:
                bar_et = bar.timestamp.astimezone(ET)
                if bar_et.date() == today_et and bar_et.time() >= dtime(9, 30):
                    today_bars.append(bar)

            if not today_bars:
                logger.info("[LiveTrader] 预热: %s 无今日 RTH 历史 bar，跳过", symbol)
                continue

            logger.info(
                "[LiveTrader] 预热策略: %s | 回灌 %d 根今日 RTH 历史K线 (%s ~ %s ET)",
                symbol, len(today_bars),
                today_bars[0].timestamp.astimezone(ET).strftime("%H:%M"),
                today_bars[-1].timestamp.astimezone(ET).strftime("%H:%M"),
            )

            # 先触发 session_start（如果尚未触发）
            bar_date = today_bars[0].timestamp.date()
            if bar_date != self._current_date:
                self._on_new_session(str(bar_date))
                self._current_date = bar_date
                self._eod_closed = False

            # 预热模式：阻止 emit_signal 发出信号
            for strategy in self._strategies:
                strategy._warmup_mode = True

            # 逐一推送给策略（模拟历史重放，信号被静默跳过）
            for bar in today_bars:
                event = DataEvent()
                event.add_bar(bar)
                for strategy in self._strategies:
                    strategy.on_bar(event)  # on_bar 内部自行调用 _update_bar_buffer

            # 关闭预热模式 + 防御性清空队列
            for strategy in self._strategies:
                strategy._warmup_mode = False
            while True:
                try:
                    self._queue.get(block=False)
                except Empty:
                    break

            # 信号被丢弃了，但策略内部状态（_signal_fired 等）仍认为已发过信号。
            # 必须重置信号执行状态，保留市场状态（ORB区间、VWAP累积）。
            for strategy in self._strategies:
                # ORB: _signal_fired(bool); TrendCont: _signal_fired(dict)
                if hasattr(strategy, '_signal_fired'):
                    if isinstance(strategy._signal_fired, dict):
                        for s in strategy.symbols:
                            strategy._signal_fired[s] = False
                    else:
                        strategy._signal_fired = False
                # VWAP: _signals_today(dict), _open_stop/tp(dict)
                if hasattr(strategy, '_signals_today'):
                    for s in strategy.symbols:
                        strategy._signals_today[s] = 0
                # 统一重置 _open_stop/_open_tp（兼容单值和 dict 两种结构）
                if hasattr(strategy, '_open_stop'):
                    if isinstance(strategy._open_stop, dict):
                        for s in strategy.symbols:
                            strategy._open_stop[s] = None
                    else:
                        strategy._open_stop = None
                if hasattr(strategy, '_open_tp'):
                    if isinstance(strategy._open_tp, dict):
                        for s in strategy.symbols:
                            strategy._open_tp[s] = None
                    else:
                        strategy._open_tp = None
                # 持仓清零（没有实际成交）
                for s in strategy.symbols:
                    strategy._position[s] = 0

            logger.info("[LiveTrader] 预热完成，信号执行状态已重置（市场状态保留）")

    # ------------------------------------------------------------------
    # 中线策略 DB 预热（TrendMomentum / High52W）
    # ------------------------------------------------------------------

    def warmup_strategies_from_db(
        self,
        db_path: str,
        timeframe: str,
        lookback_days: int = 400,
        is_futures: bool = False,
    ) -> None:
        """
        从 SQLite 数据库预热策略的内部状态（EMA / ADX / 52W高点等）。

        解决问题：
          TrendMomentum / High52W 需要 60~252 根日线 bar 才能激活信号。
          SwingTrend 需要 21 根 15min bar 预热 EMA（内部从 5min 聚合）。
          本方法在启动时从本地 SQLite 批量重放历史数据，让策略立即就绪。

        注意：
          - 预热期间产生的所有信号会被丢弃（不执行历史信号）
          - 预热后策略的 _pending_entry 可能保留昨日信号（正常，今日继续等待入场）
          - is_futures=True 时使用期货表名格式（{symbol}_continuous_{suffix}）
        """
        import sqlite3

        _TF_SUFFIX = {
            "1hour": "1_hour", "1min": "1_min",
            "5min": "5_mins", "5mins": "5_mins",
            "15min": "15_mins", "15mins": "15_mins",
            "daily": "1_day",
        }
        suffix = _TF_SUFFIX.get(timeframe)
        if not suffix:
            logger.warning("[LiveTrader] DB预热：不支持的周期 %s，跳过", timeframe)
            return

        end_dt    = datetime.now(timezone.utc)
        start_dt  = end_dt - __import__("datetime").timedelta(days=lookback_days)
        start_str = start_dt.strftime("%Y-%m-%d")

        all_symbols = list(self._data.symbols)
        logger.info(
            "[LiveTrader] DB预热开始 | %d 只标的 | 周期=%s | 回溯%d天（%s起）",
            len(all_symbols), timeframe, lookback_days, start_str,
        )

        # 从 SQLite 加载各标的历史 bar，按时间戳对齐
        bars_by_ts: dict[str, dict] = {}   # { "YYYY-MM-DD HH:MM:SS": {sym: Bar} }
        loaded_symbols = []
        try:
            conn = sqlite3.connect(db_path)
            for symbol in all_symbols:
                table = f"{symbol}_continuous_{suffix}" if is_futures else f"{symbol}_{suffix}"
                try:
                    rows = conn.execute(
                        f'SELECT "date", open, high, low, close, volume '
                        f'FROM "{table}" WHERE "date" >= ? ORDER BY "date" ASC',
                        (start_str,)
                    ).fetchall()
                except Exception:
                    logger.debug("[LiveTrader] DB预热：表 %s 不存在，跳过", table)
                    continue

                from core.events import Bar
                bar_count = 0
                for ts_raw, o, h, l, c, v in rows:
                    try:
                        ts = datetime.fromisoformat(str(ts_raw))
                        if ts.tzinfo is None:
                            ts = ts.replace(tzinfo=timezone.utc)
                    except Exception:
                        continue
                    bar = Bar(
                        symbol=symbol, timestamp=ts,
                        open=float(o), high=float(h), low=float(l),
                        close=float(c), volume=float(v or 0),
                        timeframe=timeframe,
                    )
                    key = ts.strftime("%Y-%m-%d %H:%M:%S")
                    bars_by_ts.setdefault(key, {})[symbol] = bar
                    bar_count += 1

                if bar_count:
                    loaded_symbols.append(symbol)
                    logger.info("[LiveTrader] DB预热 %s: 加载 %d 根 %s K线",
                                symbol, bar_count, timeframe)
            conn.close()
        except Exception as e:
            logger.warning("[LiveTrader] DB预热：数据库读取失败 %s，跳过", e)
            return

        if not bars_by_ts:
            logger.warning("[LiveTrader] DB预热：未读到任何数据（%d 只标的无表）", len(all_symbols))
            return

        # 预热模式：阻止策略在重放历史数据时发出信号
        for strategy in self._strategies:
            strategy._warmup_mode = True

        # 按时间顺序重放，日期变化时触发 on_session_start
        total_steps   = 0
        current_date  = None
        for ts_key in sorted(bars_by_ts.keys()):
            bars_dict = bars_by_ts[ts_key]
            date_str  = ts_key[:10]

            if date_str != current_date:
                for strategy in self._strategies:
                    strategy.on_session_start(date_str)
                current_date = date_str

            event = DataEvent()
            for sym, bar in bars_dict.items():
                event.add_bar(bar)

            for strategy in self._strategies:
                strategy.on_bar(event)  # on_bar 内部自行调用 _update_bar_buffer

            total_steps += 1

        # 关闭预热模式 + 清空队列中的残余信号（防御性）
        for strategy in self._strategies:
            strategy._warmup_mode = False
        discarded = 0
        while True:
            try:
                self._queue.get(block=False)
                discarded += 1
            except Empty:
                break

        logger.info(
            "[LiveTrader] DB预热完成 | 回放 %d 步 | 有效标的 %d/%d 只 | 预热信号已静默跳过",
            total_steps, len(loaded_symbols), len(all_symbols),
        )

        # 预热后同步：将策略内部虚拟持仓与 IB 实际持仓对比，清除 IB 中不存在的虚拟持仓
        # 问题：DB预热重放历史数据时，策略可能建立"虚拟持仓"（_open_positions/_position），
        #       但 IB 账户中并无对应实仓，导致策略认为持仓槽位已满，无法产生新入场信号。
        # 修复：IB=0 但策略>0 的仓位为虚拟历史仓位，直接清除（不影响IB真实持仓）。
        self._sync_warmup_positions()

    def _sync_warmup_positions(self) -> None:
        """
        DB预热后：同步策略虚拟持仓与 IB 实际持仓（Bug K 修复）。

        规则：
          - IB=0 且 策略>0 → 策略持仓为历史虚拟仓位，清除（让出槽位）
          - IB>0 且 策略>0 → 策略正确追踪真实持仓，保留
          - IB>0 且 策略=0 → IB有仓但策略未追踪，记录警告（异常状态，不自动修复）
        """
        try:
            broker_positions = self._execution.get_positions()
        except Exception as e:
            logger.warning("[LiveTrader] 预热持仓同步：获取IB持仓失败 %s，跳过同步", e)
            return

        for strategy in self._strategies:
            if not hasattr(strategy, '_open_positions'):
                continue  # 只处理有 _open_positions 的中线策略（TM / High52W）

            to_clear = []
            for symbol in list(strategy._open_positions.keys()):
                ib_qty   = broker_positions.get(symbol, 0)
                strat_qty = strategy._position.get(symbol, 0)
                if ib_qty == 0 and strat_qty != 0:
                    to_clear.append(symbol)

            for symbol in to_clear:
                strategy._open_positions.pop(symbol, None)
                strategy._position[symbol] = 0
                # _pending_entry 是未入场信号，也一并清除（若有）
                if hasattr(strategy, '_pending_entry'):
                    strategy._pending_entry.pop(symbol, None)
                logger.info(
                    "[LiveTrader] 预热持仓同步: %s [%s] 虚拟持仓已清除（IB无实仓）",
                    strategy.name, symbol,
                )

            if to_clear:
                max_pos = getattr(strategy, '_max_positions', '?')
                logger.info(
                    "[LiveTrader] 预热持仓同步完成: 策略 %s 清除 %d 个虚拟仓位 | "
                    "剩余持仓槽 %d/%s",
                    strategy.name, len(to_clear),
                    len(strategy._open_positions), max_pos,
                )
            else:
                logger.info(
                    "[LiveTrader] 预热持仓同步: 策略 %s 持仓与IB一致，无需调整 | "
                    "持仓 %d 个",
                    strategy.name, len(strategy._open_positions),
                )

            # IB 有仓但策略未追踪 → 尝试从 trade_log.db 恢复
            my_symbols = set(self._data.symbols)
            for symbol, ib_qty in broker_positions.items():
                if symbol not in my_symbols:
                    continue
                if ib_qty != 0 and strategy._position.get(symbol, 0) == 0:
                    if self._try_recover_position(strategy, symbol, ib_qty):
                        continue
                    logger.warning(
                        "[LiveTrader] 预热持仓同步警告: %s [%s] IB有持仓 qty=%d 但策略未追踪"
                        "且无法从DB恢复，请手动检查",
                        strategy.name, symbol, ib_qty,
                    )

    def _try_recover_position(
        self, strategy: Strategy, symbol: str, ib_qty: int,
    ) -> bool:
        """尝试从 trade_log.db 恢复 IB 持仓到策略和 Portfolio。

        查找该策略+标的最近的未平仓 fill 记录：
        - 如果能找到匹配的开仓记录（方向一致、数量匹配）→ 恢复
        - 否则返回 False

        Returns:
            True = 恢复成功, False = 无法恢复
        """
        if not self._trade_logger:
            return False

        try:
            conn = self._trade_logger._conn
            # 查找该策略+标的最近一笔开仓 fill（realized_pnl=0 表示开仓）
            row = conn.execute(
                "SELECT side, quantity, fill_price FROM fills "
                "WHERE strategy = ? AND symbol = ? AND realized_pnl = 0.0 "
                "ORDER BY timestamp DESC LIMIT 1",
                (strategy.name, symbol),
            ).fetchone()

            if not row:
                return False

            db_side, db_qty, db_price = row
            # 验证方向一致：IB多头 → DB应为BUY，IB空头 → DB应为SELL
            expected_side = "BUY" if ib_qty > 0 else "SELL"
            if db_side != expected_side:
                return False

            # 恢复到 Portfolio
            self._portfolio.force_sync_position(symbol, ib_qty)

            # 恢复到策略层
            strategy._position[symbol] = ib_qty
            if hasattr(strategy, '_open_positions'):
                strategy._open_positions[symbol] = {
                    "side": db_side,
                    "entry_price": db_price,
                    "recovered": True,  # 标记为恢复仓位
                }

            logger.info(
                "[LiveTrader] 持仓恢复: %s [%s] IB=%d → 从DB恢复（%s %d @ %.2f）",
                strategy.name, symbol, ib_qty, db_side, db_qty, db_price,
            )
            if self._alert:
                self._alert.send(
                    "持仓恢复",
                    f"{strategy.name} [{symbol}]: IB持仓={ib_qty}，"
                    f"已从trade_log.db恢复（{db_side} @ {db_price:.2f}）",
                    level="WARNING",
                )
            return True

        except Exception as e:
            logger.error("[LiveTrader] 持仓恢复失败 %s [%s]: %s", strategy.name, symbol, e)
            return False

    # ------------------------------------------------------------------
    # 事件分发
    # ------------------------------------------------------------------

    def _drain_queue(self) -> None:
        """处理队列中所有待处理事件"""
        while True:
            try:
                event = self._queue.get(block=False)
            except Empty:
                break
            self._dispatch(event)

    def _dispatch(self, event) -> None:
        """根据事件类型分发"""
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
        """DataEvent → 日期检查 → EOD 检查 → 策略 on_bar()"""
        if not event.bars:
            return

        bar      = next(iter(event.bars.values()))
        bar_date = bar.timestamp.date()

        # 心跳更新：收到数据，重置超时告警
        self._last_data_time = datetime.now(timezone.utc)
        self._data_timeout_alerted = False

        # 更新执行层最新价格（供风控层查询）
        for symbol, b in event.bars.items():
            if hasattr(self._execution, "update_price"):
                self._execution.update_price(symbol, b.close)

        # 新交易日检查
        if bar_date != self._current_date:
            self._on_new_session(str(bar_date))
            self._current_date = bar_date
            self._eod_closed   = False

        # EOD 强制平仓检查（半日交易日使用提前收盘时间）
        bar_et = bar.timestamp.astimezone(ET)
        eod_time = _FORCE_CLOSE_ET
        early_close = self._calendar.get_early_close_time(bar_et.date())
        if early_close:
            # 半日交易：提前5分钟平仓（如 13:00 收盘 → 12:55 平仓）
            from datetime import datetime as _dt
            eod_dt = _dt.combine(bar_et.date(), early_close) - timedelta(minutes=5)
            eod_time = eod_dt.time()

        if not self._eod_closed and bar_et.time() >= eod_time:
            # EOD 前执行一次对账
            self._reconcile_positions()
            logger.info("[LiveTrader] 触发 EOD 平仓 | bar_time_ET=%s", bar_et.time())
            self._force_close_all_positions(str(bar_date))
            self._eod_closed = True

            # 生成每日报告
            if self._daily_reporter:
                self._daily_reporter.generate(str(bar_date))

            # Bug F 修复：EOD 后 60 秒自动停止（避免终端永久等待新K线）
            import threading as _threading
            _threading.Timer(60.0, self.stop).start()
            logger.info("[LiveTrader] EOD 完成，60 秒后自动退出")

            return

        if self._eod_closed:
            return  # EOD 后忽略所有新信号

        # 推送给所有策略（各策略在 on_bar 内部自行调用 _update_bar_buffer）
        for strategy in self._strategies:
            strategy.on_bar(event)

        # 更新未实现 PnL
        self._portfolio.on_bar(event.bars)

        # 刷新终端看板
        if self._dashboard:
            self._dashboard.update(event.bars, self._bar_count)

    def _on_signal(self, signal_event: SignalEvent) -> None:
        """SignalEvent → RiskManager（风控 + 仓位计算 → OrderEvent）"""
        logger.info("[LiveTrader] 收到信号: %s %s %s | 策略=%s",
                    signal_event.side.value, signal_event.symbol,
                    f"stop={signal_event.stop_loss:.2f}" if signal_event.stop_loss else "",
                    signal_event.strategy)

        # 记录信号到 TradeLogger
        if self._trade_logger:
            self._trade_logger.log_signal(signal_event)

        self._risk.on_signal(signal_event)

        # 风控拦截后检查是否触发了告警条件
        if self._alert and not self._risk.is_trading_allowed():
            risk_state = self._risk.state
            if risk_state.consecutive_losses >= getattr(self._risk, '_max_consecutive_losses', 2):
                self._alert.alert_consecutive_losses(
                    risk_state.consecutive_losses, risk_state.daily_pnl
                )
            equity = getattr(self._risk, '_get_equity', lambda: 100000)()
            max_loss = getattr(self._risk, '_max_daily_loss', 0.06)
            if risk_state.daily_pnl <= -(max_loss * equity):
                self._alert.alert_daily_loss_limit(risk_state.daily_pnl, max_loss * equity)

    def _on_order(self, order: OrderEvent) -> None:
        """OrderEvent → ExecutionHandler（提交 IB 订单 → FillEvent 异步回来）"""
        logger.info("[LiveTrader] 提交订单: %s %s qty=%d type=%s | 策略=%s",
                    order.side.value, order.symbol, order.quantity,
                    order.order_type.value, order.strategy)

        # 记录订单到 TradeLogger
        if self._trade_logger:
            self._trade_logger.log_order(order)

        self._execution.execute_order(order)

    def _on_fill(self, fill: FillEvent) -> None:
        """FillEvent → Portfolio（更新持仓/PnL）+ RiskManager + Strategy"""
        logger.info("[LiveTrader] 成交回报: %s %s qty=%d @ %.2f | 策略=%s",
                    fill.side.value, fill.symbol, fill.quantity,
                    fill.fill_price, fill.strategy)

        self._portfolio.on_fill(fill)
        self._risk.on_fill(fill)

        # Bug E 修复：用 portfolio 内部计算的 realized_pnl，而非 equity 差值
        # （equity_after - equity_before ≈ 0，因为 unrealized_pnl 已抵消了 realized 变化）
        realized_pnl = self._portfolio.last_realized_pnl

        # 记录成交到 TradeLogger
        if self._trade_logger:
            self._trade_logger.log_fill(fill, realized_pnl)

        for strategy in self._strategies:
            if fill.strategy == strategy.name:
                strategy.on_fill(fill.symbol, fill.side, fill.quantity)
            elif fill.strategy == "eod_close" and strategy.has_position(fill.symbol):
                strategy.on_fill(fill.symbol, fill.side, fill.quantity)

    def _on_new_session(self, date_str: str) -> None:
        """新交易日开始：重置各层日内状态"""
        logger.info("[LiveTrader] 新交易日: %s", date_str)

        # 1. 加载持久化数据（由 _write_heartbeat 持续更新，不在此处写）
        saved = self._load_close_equity()

        self._risk.on_session_start(date_str)
        self._portfolio.on_session_start(date_str)  # 内部设 _day_start_equity = current_equity()

        # 2. 还原 _day_start_equity，区分两种场景：
        #    a) 同日重启：用 current_equity - saved_today_pnl，使 today_pnl 连续累计
        #    b) 次日首启：用 saved_equity，作为昨日收盘基准
        if saved is not None:
            if saved["date"] == date_str:
                # 同日重启：IB 不回放历史成交，current_equity 从初始值开始
                # 通过倒推还原 _day_start_equity，使今日 PnL 连续
                current = self._portfolio.current_equity()
                self._portfolio._day_start_equity = current - saved["today_pnl"]
                logger.info(
                    "[LiveTrader] 同日重启，还原今日PnL %.2f → _day_start_equity=%.2f",
                    saved["today_pnl"], self._portfolio._day_start_equity,
                )
            else:
                # 次日：以昨日收盘净值为基准
                self._portfolio._day_start_equity = saved["equity"]
                logger.info(
                    "[LiveTrader] 新交易日，还原昨日收盘净值 %.2f → _day_start_equity",
                    saved["equity"],
                )

        for strategy in self._strategies:
            strategy.on_session_start(date_str)

        # 告警系统重置去重
        if self._alert:
            self._alert.on_session_start(date_str)

    # ------------------------------------------------------------------
    # EOD 和紧急平仓
    # ------------------------------------------------------------------

    def _force_close_all_positions(self, date_str: str) -> None:
        """强制平仓日内持仓（市价单，绕过信号层直接到执行层）。
        基于内部 Portfolio 持仓，避免误平其他终端仓位。
        波段策略（1H/daily）的持仓不在此处平仓，由策略自身管理。
        """
        # 使用内部 Portfolio 持仓（本终端视角）
        internal_positions = self._portfolio.get_all_positions()
        positions = {s: p.quantity for s, p in internal_positions.items() if p.quantity != 0}

        # 若设置了 intraday_symbols，只平仓该范围内的标的（保护波段持仓）
        if self._intraday_symbols is not None:
            positions = {s: q for s, q in positions.items()
                         if s in self._intraday_symbols}
            if not positions:
                logger.info("[LiveTrader] EOD 检查: 日内标的无持仓，无需平仓")
                return
        else:
            if not positions:
                logger.info("[LiveTrader] EOD 检查: 无持仓，无需平仓")
                return

        closed_count = 0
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
            logger.info("[LiveTrader] EOD 平仓提交: %s %s qty=%d",
                        date_str, symbol, abs(qty))
            self._execution.execute_order(close_order)
            closed_count += 1

        # 发送 EOD 平仓告警
        if self._alert and closed_count > 0:
            self._alert.alert_eod_close(closed_count, date_str)

    def _emergency_close(self) -> None:
        """程序退出前紧急平仓（仅平本终端内部 Portfolio 记录的持仓）"""
        try:
            # 优先使用内部 Portfolio 持仓，避免误平其他终端的仓位
            internal_positions = self._portfolio.get_all_positions()
            if internal_positions:
                logger.warning("[LiveTrader] 程序退出前执行紧急平仓（内部持仓）...")
                date_str = str(datetime.now(timezone.utc).date())
                closed_count = 0
                for symbol, pos in internal_positions.items():
                    qty = pos.quantity
                    if qty == 0:
                        continue
                    # 仅平仓日内标的（若设置了 intraday_symbols）
                    if self._intraday_symbols is not None and symbol not in self._intraday_symbols:
                        continue
                    side = OrderSide.SELL if qty > 0 else OrderSide.BUY
                    close_order = OrderEvent(
                        symbol     = symbol,
                        side       = side,
                        quantity   = abs(qty),
                        order_type = OrderType.MARKET,
                        strategy   = "emergency_close",
                    )
                    logger.info("[LiveTrader] 紧急平仓提交: %s %s qty=%d",
                                date_str, symbol, abs(qty))
                    self._execution.execute_order(close_order)
                    closed_count += 1
                if self._alert and closed_count > 0:
                    self._alert.alert_eod_close(closed_count, date_str)
            else:
                logger.info("[LiveTrader] 紧急平仓检查: 内部无持仓，无需平仓")
        except Exception as e:
            logger.error("[LiveTrader] 紧急平仓失败: %s", e)

    def _on_sigint(self, signum, frame) -> None:
        """Ctrl+C 优雅退出"""
        logger.info("[LiveTrader] Ctrl+C 捕获，正在优雅退出（先平仓再断开）...")
        self.stop()

    # ------------------------------------------------------------------
    # 连接监控
    # ------------------------------------------------------------------

    def _register_connection_callbacks(self) -> None:
        """注册断线/重连告警回调到 IBConnectionManager"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        mgr.register_on_disconnect(self._on_connection_lost)
        mgr.register_on_reconnect(self._on_connection_restored)

    def _on_connection_lost(self) -> None:
        """IB 连接断开时调用"""
        logger.error("[LiveTrader] IB 连接断开！等待自动重连...")
        if self._alert:
            self._alert.alert_connection_lost("系统将自动尝试重连（指数退避）")

    def _on_connection_restored(self) -> None:
        """IB 重连成功后调用（数据订阅和成交回调已由各自模块恢复）"""
        logger.info("[LiveTrader] IB 连接已恢复")
        self._data_timeout_alerted = False
        if self._alert:
            self._alert.alert_connection_restored()

    def _check_stale_orders(self) -> None:
        """检查超时未成交订单，自动撤销并告警"""
        if not hasattr(self._execution, "check_stale_orders"):
            return
        try:
            stale = self._execution.check_stale_orders()
            if stale and self._alert:
                details = "\n".join(
                    f"  order_id={s['order_id']} {s['symbol']} ({s['strategy']}) 超时{s['elapsed_seconds']}秒"
                    for s in stale
                )
                self._alert.send(
                    "订单超时撤销",
                    f"以下订单超时未成交已自动撤销：\n{details}",
                    level="WARNING",
                )
        except Exception as e:
            logger.error("[LiveTrader] 订单超时检查失败: %s", e)

    def _get_other_terminals_positions(self) -> dict[str, int]:
        """读取其他活跃终端的心跳文件，汇总它们声称持有的各标的仓位。

        用于多终端对账：IB账户总仓 - 其他终端仓位 = 本终端应有仓位，
        避免 T2/T7 同交易 MES 时互相误报孤儿仓位。

        超过 5 分钟未更新的心跳视为终端已停机，仓位贡献计为 0（保守处理）。
        """
        import json as _json
        import time as _time

        if not self._heartbeat_dir or not self._heartbeat_path:
            return {}

        my_path   = Path(self._heartbeat_path).resolve()
        stale_sec = 300  # 5 分钟内无更新视为停机
        now       = _time.time()
        combined: dict[str, int] = {}

        try:
            for hb_file in self._heartbeat_dir.glob("heartbeat_*.json"):
                if hb_file.resolve() == my_path:
                    continue  # 跳过本终端
                try:
                    data = _json.loads(hb_file.read_text(encoding="utf-8"))
                    # 检查心跳新鲜度
                    ts_str = data.get("ts")
                    if ts_str:
                        from datetime import datetime, timezone
                        ts = datetime.fromisoformat(ts_str)
                        age = now - ts.timestamp()
                        if age > stale_sec:
                            continue  # 终端已停机，忽略其仓位
                    positions = data.get("positions", {})
                    for sym, qty in positions.items():
                        combined[sym] = combined.get(sym, 0) + int(qty)
                except Exception:
                    continue  # 单个文件读取失败不影响整体
        except Exception:
            pass

        return combined

    def _reconcile_positions(self) -> None:
        """对比 Portfolio 内部持仓与 IB 实际持仓，差异时告警或自动修复。

        自动修复规则（连续 N 次不一致后触发）：
        - 内部有仓 + IB=0 → 清零内部持仓（仓位已被外部平仓）
        - 内部=0 + IB≠0 → 仅升级告警为 CRITICAL（孤儿仓位，需手动处理）
        - 双方都有仓但数量不同 → 同步内部持仓为 IB 数量

        多终端支持：对于多个终端共享同一 IB 账户交易同一标的的情况，
        从 IB 总仓中扣除其他活跃终端声称的仓位，再与本终端内部仓对比，
        避免跨终端误报（如 T2/T7 同交易 MES 时互相干扰）。
        """
        if self._eod_closed:
            # EOD 平仓后不再对账：平仓 Fill 可能尚未完全处理，避免误报警
            return
        try:
            broker_positions = self._execution.get_positions()
            # 多终端扣减：从 IB 总仓扣除其他活跃终端的仓位，得到本终端应有仓位
            other_positions = self._get_other_terminals_positions()
            # 只检查本终端负责的标的，同时应用跨终端扣减
            my_symbols = set(self._data.symbols)
            filtered_positions = {
                s: broker_positions.get(s, 0) - other_positions.get(s, 0)
                for s in my_symbols
                if s in broker_positions or s in other_positions
            }
            if other_positions:
                logger.debug(
                    "[LiveTrader] 多终端对账扣减: %s",
                    {s: f"IB{broker_positions.get(s,0)}-其他{other_positions.get(s,0)}={v}"
                     for s, v in filtered_positions.items() if other_positions.get(s, 0) != 0},
                )
            discrepancies = self._portfolio.reconcile_positions(filtered_positions)

            if discrepancies:
                # 解析差异，更新连续计数
                internal_positions = self._portfolio.get_internal_positions()
                for desc in discrepancies:
                    # 格式: "MES: 内部=0, IB=-2, 差异=2"
                    sym = desc.split(":")[0].strip()
                    self._reconcile_streak[sym] = self._reconcile_streak.get(sym, 0) + 1
                    streak = self._reconcile_streak[sym]

                    internal_qty = internal_positions.get(sym, 0)
                    broker_qty = filtered_positions.get(sym, 0)

                    if streak >= self._reconcile_auto_sync_threshold:
                        self._auto_sync_position(sym, internal_qty, broker_qty, streak)
                    else:
                        logger.warning(
                            "[LiveTrader] 持仓对账异常 (%d/%d): %s",
                            streak, self._reconcile_auto_sync_threshold, desc,
                        )

                # 对不在差异列表中的标的，重置连续计数
                discrepancy_symbols = {d.split(":")[0].strip() for d in discrepancies}
                for sym in list(self._reconcile_streak):
                    if sym not in discrepancy_symbols:
                        del self._reconcile_streak[sym]

                if self._alert:
                    msg = "Portfolio 与 IB 持仓不一致：\n" + "\n".join(discrepancies)
                    self._alert.send("持仓对账异常", msg, level="WARNING")
            else:
                # 全部一致，清空连续计数
                self._reconcile_streak.clear()
                logger.debug("[LiveTrader] 持仓对账: 一致")
        except Exception as e:
            logger.error("[LiveTrader] 持仓对账失败: %s", e)

    def _auto_sync_position(
        self, symbol: str, internal_qty: int, broker_qty: int, streak: int,
    ) -> None:
        """自动同步持仓差异。"""
        if internal_qty != 0 and broker_qty == 0:
            # 内部有仓但 IB 已无 → 清零内部持仓
            logger.warning(
                "[LiveTrader] 对账自动修复: %s 内部=%d → 0（IB已无仓位，连续%d次不一致）",
                symbol, internal_qty, streak,
            )
            self._portfolio.force_sync_position(symbol, 0)
            # 同步策略层持仓追踪
            for strat in self._strategies:
                if symbol in strat.symbols:
                    strat._position[symbol] = 0
            self._reconcile_streak.pop(symbol, None)
            if self._alert:
                self._alert.send(
                    "对账自动修复",
                    f"{symbol}: 内部持仓 {internal_qty} → 0（IB已无仓位）",
                    level="WARNING",
                )

        elif internal_qty == 0 and broker_qty != 0:
            # IB 有孤儿仓位，本终端内部无仓 → 升级告警，不自动认领
            logger.critical(
                "[LiveTrader] 孤儿仓位: %s IB=%d 但内部=0（连续%d次）| "
                "请手动在 TWS 平仓或确认来源",
                symbol, broker_qty, streak,
            )
            if self._alert:
                self._alert.send(
                    "孤儿仓位（需手动处理）",
                    f"{symbol}: IB持仓={broker_qty}，所有终端内部=0 | "
                    f"连续{streak}次对账不一致，请在TWS手动平仓",
                    level="CRITICAL",
                )

        else:
            # 双方都有仓但数量不同 → 同步内部为 IB
            logger.warning(
                "[LiveTrader] 对账自动修复: %s 内部=%d → %d（同步至IB，连续%d次不一致）",
                symbol, internal_qty, broker_qty, streak,
            )
            self._portfolio.force_sync_position(symbol, broker_qty)
            for strat in self._strategies:
                if symbol in strat.symbols:
                    strat._position[symbol] = broker_qty
            self._reconcile_streak.pop(symbol, None)
            if self._alert:
                self._alert.send(
                    "对账自动修复",
                    f"{symbol}: 内部持仓 {internal_qty} → {broker_qty}（同步至IB）",
                    level="WARNING",
                )

    def _write_heartbeat(self) -> None:
        """每 30 秒向心跳文件写入当前状态，供外部监控面板读取"""
        if not self._heartbeat_path:
            return
        import json
        import time as _t
        now = _t.time()
        if now - self._last_heartbeat_ts < 30:
            return
        self._last_heartbeat_ts = now

        # 持仓快照：{symbol: qty}，过滤 qty=0
        positions = {
            s: q for s, q in self._portfolio.get_internal_positions().items() if q != 0
        }
        # 当日 PnL = 当前净值 - 日初净值
        equity = self._portfolio.current_equity()
        day_start = getattr(self._portfolio, "_day_start_equity", equity)
        today_pnl = equity - day_start

        payload = {
            "strategy":           [s.name for s in self._strategies],
            "symbols":            list(self._data.symbols),
            "pid":                __import__("os").getpid(),
            "ts":                 datetime.now(timezone.utc).isoformat(),
            "connected":          self._execution.is_connected()
                                  if hasattr(self._execution, "is_connected") else True,
            "running":            self._running,
            "bar_count":          self._bar_count,
            "last_bar_time":      self._last_data_time.isoformat()
                                  if self._last_data_time else None,
            "data_timeout":       self._data_timeout_alerted,
            "eod_closed":         self._eod_closed,
            "positions":          positions,
            "today_pnl":          round(today_pnl, 2),
            "equity":             round(equity, 2),
            "warnings":           list(self._heartbeat_warnings),
        }
        try:
            path = Path(self._heartbeat_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            # 原子写入：先写临时文件再 rename，防止监控面板读到半写文件
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception as e:
            logger.debug("[LiveTrader] 写心跳文件失败: %s", e)

        # 同时持久化收盘净值（不随终端退出被删除，供次日还原 _day_start_equity）
        self._save_close_equity()

    def _save_close_equity(self) -> None:
        """将当前净值和今日 PnL 保存到 session_equity_*.json。

        字段说明：
          equity     — 当前净值（含今日已实现 PnL）
          today_pnl  — 今日已实现 PnL（= equity - _day_start_equity）
          date       — 交易日（UTC，YYYY-MM-DD）
          ts         — 写入时间戳

        供同日重启时还原 _day_start_equity，使 today_pnl 连续累计。
        """
        if not self._equity_persist_path:
            return
        try:
            import json as _json
            equity    = self._portfolio.current_equity()
            day_start = getattr(self._portfolio, "_day_start_equity", equity)
            today_pnl = equity - day_start
            now       = datetime.now(timezone.utc)
            self._equity_persist_path.parent.mkdir(parents=True, exist_ok=True)
            self._equity_persist_path.write_text(
                _json.dumps({
                    "equity":    round(equity, 2),
                    "today_pnl": round(today_pnl, 2),
                    "date":      now.strftime("%Y-%m-%d"),
                    "ts":        now.isoformat(),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            logger.debug("[LiveTrader] 收盘净值已保存: equity=%.2f today_pnl=%.2f → %s",
                         equity, today_pnl, self._equity_persist_path.name)
        except Exception as e:
            logger.debug("[LiveTrader] 保存收盘净值失败: %s", e)

    def _load_close_equity(self) -> Optional[dict]:
        """从 session_equity_*.json 加载持久化数据。

        返回 dict（含 equity / today_pnl / date），或 None（文件不存在/解析失败）。
        """
        if not self._equity_persist_path or not self._equity_persist_path.exists():
            return None
        try:
            import json as _json
            data = _json.loads(self._equity_persist_path.read_text(encoding="utf-8"))
            # 兼容旧格式（只有 equity 字段）
            if "equity" not in data:
                return None
            return {
                "equity":    float(data["equity"]),
                "today_pnl": float(data.get("today_pnl", 0.0)),
                "date":      data.get("date", ""),
            }
        except Exception as e:
            logger.debug("[LiveTrader] 加载收盘净值失败: %s", e)
            return None

    def _check_data_heartbeat(self) -> None:
        """检查数据心跳：长时间未收到 bar 则告警"""
        if self._last_data_time is None:
            return

        elapsed = (datetime.now(timezone.utc) - self._last_data_time).total_seconds()
        if elapsed > self._data_timeout_seconds and not self._data_timeout_alerted:
            self._data_timeout_alerted = True
            msg = f"已超过 {self._data_timeout_seconds} 秒未收到新 K 线数据（上次: {self._last_data_time.strftime('%H:%M:%S UTC')}）"
            logger.warning("[LiveTrader] 数据心跳超时: %s", msg)
            if self._alert:
                self._alert.send("数据中断", msg, level="WARNING")
