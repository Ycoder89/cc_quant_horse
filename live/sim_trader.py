"""
live/sim_trader.py — 模拟实盘交易引擎（离线版）

继承 LiveTrader，覆盖以下行为以支持周末/节假日/无 IB 连接的离线测试：
  1. 跳过交易日检查（周末也可运行）
  2. 跳过 IB 连接回调注册（使用 SimulatedExecutionHandler）
  3. 跳过持仓对账（SimulatedExecutionHandler 内部持仓即真相）
  4. 跳过订单超时检查（SimulatedExecution 订单立即成交，无超时问题）

所有其他逻辑与 LiveTrader 完全相同：
  - 完整事件驱动架构（DataEvent → Signal → Order → Fill → Portfolio）
  - EOD 强制平仓（基于历史 bar 时间戳，而非系统时钟）
  - 监控组件（TradeLogger / Dashboard / DailyReporter）
  - Ctrl+C 优雅退出（先平仓再断开）
  - 新交易日检测 / 会话重置

用途：
  运行 run_sim_live.py 时自动使用此类，无需手动实例化。
"""
from __future__ import annotations

import logging
import signal as _signal
from datetime import datetime, timezone

from live.trader import LiveTrader

logger = logging.getLogger(__name__)


class SimLiveTrader(LiveTrader):
    """
    模拟实盘交易引擎（离线版）。

    与 LiveTrader 的区别：
    - 不检查是否为交易日（支持周末/节假日运行）
    - 不注册 IB 连接/断线回调（使用 SimulatedExecutionHandler）
    - 持仓对账和订单超时检查为空操作
    - stream_next() 返回 False（数据回放完毕）时正常退出，而非错误

    其他所有逻辑（事件分发、EOD 平仓、监控、Ctrl+C）与父类完全相同。
    """

    def run(self) -> None:
        """启动模拟实盘（跳过交易日检查）"""
        logger.info(
            "[SimLiveTrader] 启动模拟实盘 | 策略=%s | 标的=%s",
            [s.name for s in self._strategies],
            self._data.symbols,
        )

        # 打印回放信息
        if hasattr(self._data, "sim_date") and self._data.sim_date:
            speed_val = getattr(self._data, "_speed", None)
            speed_desc = f"{speed_val}x" if speed_val and speed_val > 0 else "无延迟"
            logger.info(
                "[SimLiveTrader] 回放日期: %s | 速度: %s | bar间隔: %.1f 秒",
                self._data.sim_date,
                speed_desc,
                getattr(self._data, "_bar_interval", 60) / max(speed_val or 1, 0.001),
            )

        self._running = True

        # 注册 Ctrl+C 优雅退出
        _signal.signal(_signal.SIGINT, self._on_sigint)

        # 连接执行层（SimulatedExecutionHandler.connect() → 立即就绪）
        # 连接数据层（ReplayLiveDataHandler.connect() → 加载历史数据）
        self._execution.connect()
        self._data.connect()

        # 不调用 _register_connection_callbacks()（已覆盖为 no-op）

        # 策略预热
        # 注意：LiveTrader._warmup_strategies() 过滤"今日" bar，
        # 历史日期的 bar 会被跳过（日期不匹配），即自动无操作，属预期行为。
        # 策略将在接收到回放 bar 时自然建立状态（ORB 前30分钟形成区间等）。
        self._warmup_strategies()

        try:
            while self._running:
                # 推送下一根 bar（按速度等待，返回 False 表示回放完毕）
                has_more = self._data.stream_next()
                if not has_more:
                    logger.info("[SimLiveTrader] 数据回放完毕，正常退出")
                    break

                # 处理事件队列（DataEvent → Signal → Order → Fill）
                self._drain_queue()
                self._bar_count += 1

                # 心跳检测（模拟环境中仅记录日志，不发告警）
                self._check_data_heartbeat()

                # 注意：不调用 _reconcile_positions() 和 _check_stale_orders()
                # （已覆盖为空操作）

        except Exception as e:
            logger.error("[SimLiveTrader] 主循环异常: %s", e, exc_info=True)
            if self._alert:
                self._alert.alert_system_error(str(e))

        finally:
            logger.info("[SimLiveTrader] 停止 | 共处理 %d 根K线", self._bar_count)
            if self._dashboard:
                self._dashboard.render_final()
            self._emergency_close()
            if self._trade_logger:
                self._trade_logger.close()
            self._data.disconnect()
            self._execution.disconnect()
            logger.info("[SimLiveTrader] 已停止")

    # ------------------------------------------------------------------
    # 覆盖父类：移除 IB 相关操作
    # ------------------------------------------------------------------

    def _register_connection_callbacks(self) -> None:
        """覆盖父类：模拟环境无 IB 连接，跳过回调注册"""
        pass

    def _reconcile_positions(self) -> None:
        """覆盖父类：模拟环境无需持仓对账（SimulatedExecution 内部持仓即真相）"""
        pass

    def _check_stale_orders(self) -> None:
        """覆盖父类：SimulatedExecution 订单立即成交，不存在超时订单"""
        pass
