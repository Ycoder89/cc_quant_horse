"""
strategies/bases/mechanism_base.py — 工厂策略通用父类

继承 core.strategy.Strategy，为所有工厂策略提供：
- Regime 过滤（日级别，regime_daily_map 注入）
- 时间窗口过滤
- EOD 强制平仓信号
- R 倍数出场框架
- 日内 bar 缓存

子类不直接实现 on_bar()，而是实现 _generate_signal()。
"""
from __future__ import annotations

import logging
from abc import abstractmethod
from datetime import time
from typing import Optional

import pytz

from core.events import Bar, DataEvent, OrderSide, SignalEvent
from core.strategy import Strategy

logger = logging.getLogger(__name__)
ET = pytz.timezone("America/New_York")


class MechanismBase(Strategy):
    """工厂策略的通用父类。不直接实例化。"""

    # 子类必须设置
    strategy_id: str = ""
    mechanism: str = ""  # breakout / mean_reversion / trend / liquidity / hybrid

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)
        p = params

        # --- Regime 过滤 ---
        self._allowed_regimes: list[str] = p.get("allowed_regimes", [])
        self._regime_daily_map: dict[str, str] = p.get("regime_daily_map", {})
        self._current_regime: Optional[str] = None
        self._regime_blocked: bool = False

        # --- 时间窗口 ---
        _ts = p.get("time_start", "09:30")
        _te = p.get("time_end", "16:00")
        self._time_start = time(*map(int, _ts.split(":")))
        self._time_end = time(*map(int, _te.split(":")))

        # --- EOD 强平 ---
        _fc = p.get("force_close_time", "15:45")
        self._force_close_time = time(*map(int, _fc.split(":")))

        # --- R 倍数出场 ---
        self._tp_ratio: float = p.get("tp_ratio", 2.0)
        self._sl_ratio: float = p.get("sl_ratio", 1.0)

        # --- 方向过滤 ---
        self._long_only: bool = p.get("long_only", False)

        # --- 交易冷却（bar 数） ---
        self._cooldown_bars: int = p.get("cooldown_bars", 0)
        self._bars_since_last_trade: dict[str, int] = {s: 999 for s in symbols}

        # --- 入场追踪 + SL/TP 管理（基类管理） ---
        self._entry_price: dict[str, float] = {}
        self._stop_loss_price: dict[str, float] = {}
        self._take_profit_price: dict[str, float] = {}
        self._entry_side: dict[str, OrderSide] = {}
        self._initial_stop_price: dict[str, float] = {}  # 入场时的初始止损（breakeven stop 用）

        # --- 日内 bar 缓存（当日 bar，每日重置） ---
        self._day_bars: dict[str, list[Bar]] = {s: [] for s in symbols}

    # ------------------------------------------------------------------
    # on_session_start: 重置日内状态 + 读取 regime
    # ------------------------------------------------------------------

    def on_session_start(self, date: str) -> None:
        super().on_session_start(date)
        # 重置日内 bar
        for s in self.symbols:
            self._day_bars[s] = []
            self._bars_since_last_trade[s] = 999
        self._entry_price.clear()
        self._stop_loss_price.clear()
        self._take_profit_price.clear()
        self._entry_side.clear()
        self._initial_stop_price.clear()

        # 读取当日 regime
        self._current_regime = self._regime_daily_map.get(date)
        if self._allowed_regimes and self._current_regime:
            self._regime_blocked = self._current_regime not in self._allowed_regimes
        else:
            self._regime_blocked = False

        if self._regime_blocked:
            logger.debug("[%s] Regime 过滤: %s 不在 %s 中，当日静默",
                        self.name, self._current_regime, self._allowed_regimes)

    # ------------------------------------------------------------------
    # on_bar: 统一入口，子类不要覆写此方法
    # ------------------------------------------------------------------

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)

        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue

            # 维护日内 bar 缓存
            self._day_bars[symbol].append(bar)

            # 获取 ET 时间
            et_time = self._to_et_time(bar.timestamp)

            # EOD 强平检查（优先级最高）
            if et_time >= self._force_close_time and self.has_position(symbol):
                self._emit_close(symbol, bar)
                self._clear_exit_tracking(symbol)
                continue

            # ---- 止损/止盈检查（有仓位时每根 bar 检查） ----
            if self.has_position(symbol) and symbol in self._stop_loss_price:
                # 允许子类动态更新止损位（如 trailing stop）
                all_bars_for_exit = self.bars(symbol)
                self._update_exit_levels(symbol, bar, all_bars_for_exit)
                exit_signal = self._check_sl_tp(symbol, bar)
                if exit_signal is not None:
                    self.emit_signal(exit_signal)
                    self._clear_exit_tracking(symbol)
                    continue

            # Regime 过滤
            if self._regime_blocked:
                continue

            # 时间窗口过滤
            if not (self._time_start <= et_time < self._time_end):
                continue

            # 冷却计数
            self._bars_since_last_trade[symbol] = self._bars_since_last_trade.get(symbol, 999) + 1

            # 委托给子类生成信号
            all_bars = self.bars(symbol)
            signal = self._generate_signal(symbol, bar, all_bars)
            if signal is not None:
                # long_only 过滤：阻止空头入场，允许平仓
                if self._long_only and signal.side == OrderSide.SELL:
                    pos = self._position.get(symbol, 0)
                    if pos <= 0:
                        continue  # 阻止空头入场

                # 冷却过滤：无仓位时检查冷却
                if not self.has_position(symbol) and self._cooldown_bars > 0:
                    if self._bars_since_last_trade.get(symbol, 999) < self._cooldown_bars:
                        continue

                # 如果是入场信号，记录 SL/TP 用于后续 bar 检查
                if not self.has_position(symbol) and signal.stop_loss is not None:
                    self._stop_loss_price[symbol] = signal.stop_loss
                    self._take_profit_price[symbol] = signal.take_profit
                    self._entry_side[symbol] = signal.side
                    self._entry_price[symbol] = bar.close
                    self._initial_stop_price[symbol] = signal.stop_loss

                self.emit_signal(signal)
                # 记录交易时间（入场或平仓）
                self._bars_since_last_trade[symbol] = 0

    # ------------------------------------------------------------------
    # 子类必须实现的钩子
    # ------------------------------------------------------------------

    @abstractmethod
    def _generate_signal(
        self, symbol: str, bar: Bar, bars: list[Bar]
    ) -> Optional[SignalEvent]:
        """
        子类实现此方法生成信号。返回 SignalEvent 或 None。
        此方法在 regime/time 过滤通过后才会被调用。
        """
        ...

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _update_exit_levels(self, symbol: str, bar: Bar, bars: list[Bar]) -> None:
        """子类可覆写此方法动态更新止损/止盈位（如 trailing stop）。"""
        pass

    def _check_sl_tp(self, symbol: str, bar: Bar) -> Optional[SignalEvent]:
        """检查当前 bar 是否触发止损或止盈。返回平仓信号或 None。"""
        sl = self._stop_loss_price.get(symbol)
        tp = self._take_profit_price.get(symbol)
        side = self._entry_side.get(symbol)
        if sl is None or side is None:
            return None

        # 多头仓位检查
        if side == OrderSide.BUY:
            if bar.low <= sl:
                return SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    timeframe=bar.timeframe,
                )
            if tp is not None and bar.high >= tp:
                return SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    timeframe=bar.timeframe,
                )

        # 空头仓位检查
        elif side == OrderSide.SELL:
            if bar.high >= sl:
                return SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    timeframe=bar.timeframe,
                )
            if tp is not None and bar.low <= tp:
                return SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    timeframe=bar.timeframe,
                )

        return None

    def _clear_exit_tracking(self, symbol: str) -> None:
        """清除出场追踪状态"""
        self._stop_loss_price.pop(symbol, None)
        self._take_profit_price.pop(symbol, None)
        self._entry_side.pop(symbol, None)
        self._entry_price.pop(symbol, None)
        self._initial_stop_price.pop(symbol, None)
        self._bars_since_last_trade[symbol] = 0

    def _emit_close(self, symbol: str, bar: Bar) -> None:
        """发出平仓信号"""
        if self._position.get(symbol, 0) > 0:
            side = OrderSide.SELL
        elif self._position.get(symbol, 0) < 0:
            side = OrderSide.BUY
        else:
            return
        self.emit_signal(SignalEvent(
            symbol=symbol, side=side, strength=1.0,
            timeframe=bar.timeframe,
        ))

    def _to_et_time(self, ts) -> time:
        """将 timestamp 转换为 ET 时间的 time 对象"""
        if ts.tzinfo is None:
            ts = pytz.utc.localize(ts)
        et_dt = ts.astimezone(ET)
        return et_dt.time()

    def calc_take_profit(self, entry: float, stop: float, side: OrderSide) -> float:
        """根据 R 倍数计算止盈价"""
        r = abs(entry - stop)
        if side == OrderSide.BUY:
            return entry + self._tp_ratio * r
        else:
            return entry - self._tp_ratio * r
