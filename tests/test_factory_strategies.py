"""工厂策略 smoke tests"""
import pytest
from datetime import datetime, timedelta, timezone
from queue import Queue
from core.events import Bar, DataEvent, OrderSide


def feed_bars(strat, symbol, prices, start_ts, interval_min=5):
    """喂入一系列 bar，返回队列中的信号"""
    q = strat.event_queue
    for i, (o, h, l, c, v) in enumerate(prices):
        ts = start_ts + timedelta(minutes=i * interval_min)
        bar = Bar(symbol, ts, o, h, l, c, v, "5min")
        evt = DataEvent()
        evt.add_bar(bar)
        strat.on_bar(evt)
    signals = []
    while not q.empty():
        signals.append(q.get())
    return [s for s in signals if hasattr(s, 'side')]


class TestORBBasic:
    def _make(self):
        from strategies.factory.orb_basic import ORBBasicStrategy
        q = Queue()
        params = {
            "timeframe": "5min",
            "or_minutes": 15,  # 3 bars × 5min
            "tp_ratio": 2.0,
            "time_start": "09:30",
            "time_end": "11:00",
            "force_close_time": "15:45",
        }
        strat = ORBBasicStrategy(["SPY"], q, params)
        strat.on_session_start("2025-06-15")
        return strat

    def test_breakout_above_or(self):
        strat = self._make()
        # 09:30 ET = 13:30 UTC (EDT)
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        # 前3根bar: 形成OR, high=102, low=98
        or_bars = [
            (100, 101, 99, 100, 1000),   # 09:30
            (100, 102, 99, 101, 1000),   # 09:35
            (101, 102, 98, 99, 1000),    # 09:40
        ]
        # 需要16+根bar来计算ATR，继续喂 normal bars
        fill_bars = [(100, 101, 99, 100, 1000)] * 14  # 09:45 - 10:50
        # 突破bar: close=103 突破 OR high=102
        breakout = [(101, 104, 100, 103, 2000)]
        signals = feed_bars(strat, "SPY", or_bars + fill_bars + breakout, base)
        buy = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy) == 1
        # 止损现在是 ATR-based，不再是 OR low=98
        assert buy[0].stop_loss < 103  # 止损在入场价下方

    def test_no_breakout_no_signal(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        bars = [(100, 101, 99, 100, 1000)] * 6
        signals = feed_bars(strat, "SPY", bars, base)
        assert len(signals) == 0

    def test_outside_time_window_no_signal(self):
        strat = self._make()
        # 12:00 ET = 16:00 UTC → 超过 time_end=11:00
        base = datetime(2025, 6, 15, 16, 0, tzinfo=timezone.utc)
        or_bars = [(100, 102, 98, 100, 1000)] * 3
        breakout = [(101, 104, 100, 103, 2000)]
        signals = feed_bars(strat, "SPY", or_bars + breakout, base)
        assert len(signals) == 0


class TestVWAPReversion:
    def _make(self):
        from strategies.factory.vwap_reversion import VWAPReversionStrategy
        q = Queue()
        params = {
            "timeframe": "5min",
            "std_mult": 2.0,
            "time_start": "10:00",
            "time_end": "15:30",
            "force_close_time": "15:45",
            "sl_ratio": 1.0,
            "mr_use_rsi_filter": False,
        }
        strat = VWAPReversionStrategy(["SPY"], q, params)
        strat.on_session_start("2025-06-15")
        return strat

    def test_extreme_below_vwap_long(self):
        strat = self._make()
        # 10:00 ET = 14:00 UTC
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
        # 正常价格建立 VWAP 基准（需20+根）
        normal = [(100, 101, 99, 100, 5000)] * 20
        # 极端低价（前bar在带外）
        extreme = [(85, 86, 84, 85, 5000)]
        # 价格回归带内（确认反转）
        reversal = [(96, 97, 95, 96, 5000)]
        signals = feed_bars(strat, "SPY", normal + extreme + reversal, base)
        buy = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy) == 1

    def test_within_bands_no_signal(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
        normal = [(100, 101, 99, 100, 5000)] * 10
        signals = feed_bars(strat, "SPY", normal, base)
        assert len(signals) == 0


class TestEMATrend:
    def _make(self):
        from strategies.factory.ema_trend import EMATrendStrategy
        q = Queue()
        params = {
            "timeframe": "5min",
            "ema_fast": 9, "ema_mid": 21, "ema_slow": 50,
            "pullback_pct": 0.01,
            "trailing_atr_mult": 2.0,
            "tp_ratio": 2.0,
            "time_start": "09:30",
            "time_end": "16:00",
            "force_close_time": "15:45",
        }
        strat = EMATrendStrategy(["SPY"], q, params)
        strat.on_session_start("2025-06-15")
        return strat

    def test_strong_uptrend_long(self):
        strat = self._make()
        # 09:30 ET = 13:30 UTC
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        # 55根持续上涨bar，确保 EMA(50) 可以计算
        # 使用较小步长让价格贴近EMA
        bars = []
        for i in range(55):
            p = 100 + i * 0.2
            bars.append((p, p+1, p-1, p, 1000))
        signals = feed_bars(strat, "SPY", bars, base)
        buy = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy) >= 1

    def test_no_trend_no_signal(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        # 震荡价格
        bars = []
        for i in range(55):
            p = 100 + (1 if i % 2 == 0 else -1)
            bars.append((p, p+1, p-1, p, 1000))
        signals = feed_bars(strat, "SPY", bars, base)
        buy = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy) == 0


class TestORBFakeBreak:
    def _make(self):
        from strategies.factory.orb_fake_break import ORBFakeBreakStrategy
        q = Queue()
        params = {
            "timeframe": "5min",
            "or_minutes": 15,
            "sl_ratio": 1.0, "tp_ratio": 2.0,
            "time_start": "09:30",
            "time_end": "11:30",
            "force_close_time": "15:45",
        }
        strat = ORBFakeBreakStrategy(["SPY"], q, params)
        strat.on_session_start("2025-06-15")
        return strat

    def test_fake_breakout_above_or(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        # 形成 OR: high=102, low=98
        or_bars = [
            (100, 101, 99, 100, 1000),
            (100, 102, 99, 101, 1000),
            (101, 102, 98, 99, 1000),
        ]
        # 过渡 bar（等OR形成，同时积累缓冲 >= 5 bars）
        settle = [
            (100, 101, 99, 100, 1000),
            (100, 101, 99, 100, 1000),
        ]
        # 假突破: high=103 > OR high=102, 但 close=101 < 102
        fake = [(101, 103, 100, 101, 2000)]
        signals = feed_bars(strat, "SPY", or_bars + settle + fake, base)
        sell = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell) == 1

    def test_real_breakout_no_signal(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        or_bars = [
            (100, 101, 99, 100, 1000),
            (100, 102, 99, 101, 1000),
            (101, 102, 98, 99, 1000),
        ]
        settle = [
            (100, 101, 99, 100, 1000),
            (100, 101, 99, 100, 1000),
        ]
        # 真突破: high=104, close=103 > 102 → 不是假突破
        real = [(101, 104, 100, 103, 2000)]
        signals = feed_bars(strat, "SPY", or_bars + settle + real, base)
        sell = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell) == 0


class TestTrendVWAPFilter:
    def _make(self):
        from strategies.factory.trend_vwap_filter import TrendVWAPFilterStrategy
        q = Queue()
        params = {
            "timeframe": "5min",
            "ema_fast": 9, "ema_slow": 21,
            "trailing_atr_mult": 2.0,
            "tp_ratio": 2.0,
            "time_start": "09:30",
            "time_end": "16:00",
            "force_close_time": "15:45",
        }
        strat = TrendVWAPFilterStrategy(["SPY"], q, params)
        strat.on_session_start("2025-06-15")
        return strat

    def test_uptrend_above_vwap_long(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        # 30根持续上涨bar
        bars = []
        for i in range(30):
            p = 100 + i * 0.5
            bars.append((p, p+1, p-1, p, 1000))
        signals = feed_bars(strat, "SPY", bars, base)
        buy = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy) >= 1

    def test_no_trend_no_signal(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        bars = [(100, 101, 99, 100, 1000)] * 30
        signals = feed_bars(strat, "SPY", bars, base)
        assert len(signals) == 0
