"""
monitoring/dashboard.py — 终端实时监控看板

每根 K 线到达时刷新，显示：
  1. 当前持仓（标的、方向、数量、均价、未实现PnL）
  2. 当日 PnL（已实现 + 未实现）
  3. 风控状态（日内交易数、连续亏损、日亏损）
  4. 系统状态（K线计数、运行时间、最后更新时间）

设计原则：
  - 不使用 curses/rich 等第三方库，纯 print 实现（Windows 兼容）
  - 每次刷新清屏重绘，避免残留
  - 不阻塞主事件循环
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone

import pytz

from core.events import Bar
from core.portfolio import Portfolio, Position
from core.risk_manager import RiskManager

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


class Dashboard:
    """终端实时监控看板。"""

    def __init__(
        self,
        portfolio: Portfolio,
        risk_manager: RiskManager,
        config: dict,
    ) -> None:
        self._portfolio = portfolio
        self._risk = risk_manager
        self._config = config

        # 合约规格
        self._contract_specs: dict = {}
        for spec in config.get("symbols", {}).get("futures", []):
            self._contract_specs[spec["symbol"]] = spec
        for sym, spec in config.get("contract_specs", {}).items():
            self._contract_specs[sym] = spec

        self._start_time = datetime.now(timezone.utc)
        self._bar_count = 0
        self._last_bar_time: str = "--"
        self._last_prices: dict[str, float] = {}

        # 控制刷新频率：每 N 根 K 线刷新一次（默认每根都刷新）
        mon_cfg = config.get("monitoring", {})
        self._refresh_interval = mon_cfg.get("dashboard_refresh_bars", 1)
        self._enabled = mon_cfg.get("dashboard_enabled", True)

    def update(self, bars: dict[str, Bar], bar_count: int) -> None:
        """每根 K 线调用，按配置频率刷新看板"""
        if not self._enabled:
            return

        self._bar_count = bar_count
        for symbol, bar in bars.items():
            self._last_prices[symbol] = bar.close
            self._last_bar_time = bar.timestamp.astimezone(ET).strftime("%H:%M:%S ET")

        if bar_count % self._refresh_interval != 0:
            return

        self._render()

    def render_final(self) -> None:
        """程序退出时最后一次渲染"""
        if self._enabled:
            self._render(final=True)

    def _render(self, final: bool = False) -> None:
        """渲染完整看板"""
        try:
            lines = self._build_lines(final)
            # 清屏 + 输出
            if sys.platform == "win32":
                os.system("cls")
            else:
                print("\033[2J\033[H", end="")
            print("\n".join(lines), flush=True)
        except Exception as e:
            logger.debug("[Dashboard] 渲染异常: %s", e)

    def _build_lines(self, final: bool = False) -> list[str]:
        """构建看板文本行"""
        now_et = datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S ET")
        uptime = datetime.now(timezone.utc) - self._start_time
        hours, remainder = divmod(int(uptime.total_seconds()), 3600)
        minutes, seconds = divmod(remainder, 60)

        mode = self._config.get("account", {}).get("mode", "paper").upper()
        status = "已停止" if final else "运行中"

        lines = []
        w = 62  # 看板宽度

        # 标题
        lines.append("=" * w)
        lines.append(f"  cc_quant_horse 实盘监控  |  {mode}  |  {status}")
        lines.append("=" * w)

        # 系统状态
        lines.append(f"  当前时间 : {now_et}")
        lines.append(f"  运行时间 : {hours:02d}:{minutes:02d}:{seconds:02d}")
        lines.append(f"  K线计数  : {self._bar_count}")
        lines.append(f"  最后K线  : {self._last_bar_time}")
        lines.append("-" * w)

        # 持仓看板
        lines.append("  【持仓】")
        positions = self._portfolio._positions
        has_pos = False
        for symbol, pos in positions.items():
            if pos.quantity == 0:
                continue
            has_pos = True
            direction = "多" if pos.quantity > 0 else "空"
            qty = abs(pos.quantity)
            current = self._last_prices.get(symbol, 0.0)
            pnl_str = f"{pos.unrealized_pnl:+.2f}"
            lines.append(
                f"    {symbol:>5s} | {direction} {qty}手 | "
                f"均价 {pos.avg_price:.2f} | "
                f"现价 {current:.2f} | "
                f"浮动PnL ${pnl_str}"
            )
        if not has_pos:
            lines.append("    （无持仓）")
        lines.append("-" * w)

        # PnL 看板
        equity = self._portfolio.current_equity()
        initial = self._portfolio.initial_equity
        total_return = (equity - initial) / initial * 100 if initial > 0 else 0
        day_start = getattr(self._portfolio, "_day_start_equity", initial)
        daily_pnl = equity - day_start
        realized = getattr(self._portfolio, "_realized_pnl_total", 0.0)

        unrealized = sum(
            p.unrealized_pnl for p in positions.values()
        )

        lines.append("  【盈亏】")
        lines.append(f"    账户净值   : ${equity:>12,.2f}")
        lines.append(f"    初始资金   : ${initial:>12,.2f}")
        lines.append(f"    总收益率   : {total_return:>11.2f}%")
        lines.append(f"    当日 PnL   : ${daily_pnl:>+12,.2f}")
        lines.append(f"    已实现 PnL : ${realized:>+12,.2f}")
        lines.append(f"    未实现 PnL : ${unrealized:>+12,.2f}")
        lines.append("-" * w)

        # 风控状态
        risk_state = self._risk.state
        trading_ok = self._risk.is_trading_allowed()
        risk_status = "正常" if trading_ok else "已停止"

        lines.append("  【风控】")
        lines.append(f"    交易状态   : {risk_status}")
        lines.append(f"    当日交易数 : {risk_state.daily_trades} / "
                      f"{getattr(self._risk, '_max_trades_per_day', 6)}")
        lines.append(f"    连续亏损   : {risk_state.consecutive_losses} / "
                      f"{getattr(self._risk, '_max_consecutive_losses', 2)}")
        lines.append(f"    日内 PnL   : ${risk_state.daily_pnl:>+12,.2f}")

        # 最新价格
        if self._last_prices:
            lines.append("-" * w)
            lines.append("  【行情】")
            for symbol, price in self._last_prices.items():
                lines.append(f"    {symbol:>5s} : {price:.2f}")

        lines.append("=" * w)
        lines.append("  Ctrl+C 优雅退出（自动平仓后断开）")
        lines.append("=" * w)
        return lines
