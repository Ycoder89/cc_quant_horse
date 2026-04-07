"""strategies/bases/indicators.py 单元测试"""
import pytest
from datetime import datetime, timedelta, timezone
from core.events import Bar


# helper: 快速创建 Bar
def make_bar(close, high=None, low=None, open_=None, volume=100.0, ts=None):
    return Bar(
        symbol="SPY", timestamp=ts or datetime(2025, 1, 1, tzinfo=timezone.utc),
        open=open_ or close, high=high or close, low=low or close,
        close=close, volume=volume,
    )


def make_bars_from_closes(closes, volumes=None):
    bars = []
    for i, c in enumerate(closes):
        v = volumes[i] if volumes else 100.0
        bars.append(make_bar(c, high=c+1, low=c-1, open_=c, volume=v,
                             ts=datetime(2025, 1, 1, i, 0, tzinfo=timezone.utc)))
    return bars


class TestEMA:
    def test_ema_single_value(self):
        from strategies.bases.indicators import ema
        result = ema([100.0], 1)
        assert result == [100.0]

    def test_ema_known_values(self):
        from strategies.bases.indicators import ema
        prices = [44, 44.34, 44.09, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84]
        result = ema(prices, 5)
        # EMA(5) 的第5个值 = SMA(前5个) = (44+44.34+44.09+43.61+44.33)/5 = 44.074
        assert abs(result[4] - 44.074) < 0.01
        assert len(result) == len(prices)
        # 前4个值是 None
        assert all(r is None for r in result[:4])

    def test_ema_returns_correct_length(self):
        from strategies.bases.indicators import ema
        result = ema([1,2,3,4,5,6,7,8,9,10], 3)
        assert len(result) == 10


class TestSMA:
    def test_sma_basic(self):
        from strategies.bases.indicators import sma
        result = sma([1, 2, 3, 4, 5], 3)
        assert result[-1] == 4.0  # (3+4+5)/3
        assert result[-2] == 3.0  # (2+3+4)/3


class TestVWAP:
    def test_vwap_basic(self):
        from strategies.bases.indicators import vwap
        bars = [
            make_bar(close=100, high=102, low=98, volume=1000),
            make_bar(close=101, high=103, low=99, volume=2000),
        ]
        result = vwap(bars)
        # VWAP = sum(typical_price * volume) / sum(volume)
        # typical = (H+L+C)/3: (102+98+100)/3=100, (103+99+101)/3=101
        expected = (100*1000 + 101*2000) / 3000
        assert abs(result - expected) < 0.01


class TestATR:
    def test_atr_basic(self):
        from strategies.bases.indicators import atr
        bars = make_bars_from_closes([100, 102, 98, 103, 97, 105, 99, 101, 104, 96])
        result = atr(bars, 5)
        assert result > 0  # ATR 一定为正


class TestBollingerBands:
    def test_bb_basic(self):
        from strategies.bases.indicators import bollinger_bands
        prices = [20, 21, 19, 22, 18, 23, 17, 24, 16, 25]
        upper, mid, lower = bollinger_bands(prices, 5, 2.0)
        assert len(upper) == len(prices)
        # 中轨 = SMA(5)
        assert mid[-1] is not None
        assert upper[-1] > mid[-1] > lower[-1]


class TestRSI:
    def test_rsi_overbought(self):
        from strategies.bases.indicators import rsi
        # 连续上涨 → RSI 接近 100
        prices = list(range(100, 120))
        result = rsi(prices, 14)
        assert result > 80

    def test_rsi_oversold(self):
        from strategies.bases.indicators import rsi
        # 连续下跌 → RSI 接近 0
        prices = list(range(120, 100, -1))
        result = rsi(prices, 14)
        assert result < 20


class TestOpeningRange:
    def test_opening_range(self):
        from strategies.bases.indicators import opening_range
        base = datetime(2025, 1, 2, 9, 30, tzinfo=timezone.utc)
        bars = []
        for i in range(6):  # 6 bars × 5min = 30min
            ts = base + timedelta(minutes=i*5)
            bars.append(Bar("SPY", ts, 100+i, 103+i, 97+i, 101+i, 1000, "5min"))
        h, l = opening_range(bars, 15)  # 前15分钟 = 前3根bar
        assert h == 105  # max high of first 3 bars: 103,104,105
        assert l == 97   # min low of first 3 bars: 97,98,99


class TestVolumeRatio:
    def test_volume_ratio(self):
        from strategies.bases.indicators import volume_ratio
        bars = make_bars_from_closes([100]*10, volumes=[100]*9 + [200])
        result = volume_ratio(bars, 9)
        assert abs(result - 2.0) < 0.01  # 200/100


class TestHighLowOfDay:
    def test_hod_lod(self):
        from strategies.bases.indicators import high_of_day, low_of_day
        bars = make_bars_from_closes([100, 105, 95, 102])
        # highs = 101, 106, 96, 103
        assert high_of_day(bars) == 106
        # lows = 99, 104, 94, 101
        assert low_of_day(bars) == 94


class TestPrevDayHighLow:
    def test_prev_day_hl(self):
        from strategies.bases.indicators import prev_day_high_low
        bars = []
        # day1: 3 bars
        for i in range(3):
            ts = datetime(2025, 1, 1, 10+i, 0, tzinfo=timezone.utc)
            bars.append(Bar("SPY", ts, 100, 110, 90, 105, 1000, "1hour"))
        # day2: 2 bars (current day)
        for i in range(2):
            ts = datetime(2025, 1, 2, 10+i, 0, tzinfo=timezone.utc)
            bars.append(Bar("SPY", ts, 200, 210, 190, 205, 1000, "1hour"))
        pdh, pdl = prev_day_high_low(bars)
        assert pdh == 110
        assert pdl == 90
