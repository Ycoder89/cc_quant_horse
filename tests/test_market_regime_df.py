"""
tests/test_market_regime_df.py — MarketRegimeClassifier.compute_from_dataframes() 单元测试

覆盖内容：
  1. 返回 dict，键为日期字符串，值为有效 MarketRegime 字符串
  2. 过滤：只返回 start <= date <= end 范围内的结果
  3. 高 VIX（>=25）产生 HIGH_VOL 条目
  4. 极高 VIX 单日暴涨（>=35，日涨幅>=15%）产生 PANIC
  5. 数据不足时返回空 dict 或 UNKNOWN（不抛异常）
  6. 支持 DatetimeIndex（pandas Timestamp）
  7. 支持列名大写（yfinance 原始格式）
"""
import pytest
import pandas as pd
import numpy as np
from datetime import date, timedelta

from data.market_regime import MarketRegime, MarketRegimeClassifier


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

VALID_REGIMES = {
    MarketRegime.TRENDING_UP,
    MarketRegime.TRENDING_DOWN,
    MarketRegime.RANGING,
    MarketRegime.HIGH_VOL,
    MarketRegime.PANIC,
    MarketRegime.UNKNOWN,
}


def _make_spy_df(
    start: str = "2024-01-01",
    periods: int = 300,
    base: float = 450.0,
    trend: float = 0.001,
    seed: int = 42,
) -> pd.DataFrame:
    """生成模拟 SPY 日线 DataFrame（DatetimeIndex，小写列名）"""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start=start, periods=periods)
    rets = rng.normal(trend, 0.01, periods)
    closes = base * np.cumprod(1 + rets)
    highs = closes * (1 + np.abs(rng.normal(0, 0.005, periods)))
    lows = closes * (1 - np.abs(rng.normal(0, 0.005, periods)))
    opens = closes * (1 + rng.normal(0, 0.003, periods))
    volumes = rng.integers(50_000_000, 200_000_000, periods).astype(float)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_vix_df(
    spy_df: pd.DataFrame,
    vix_level: float = 15.0,
    seed: int = 99,
) -> pd.DataFrame:
    """生成模拟 VIX 日线 DataFrame，与 spy_df 索引对齐"""
    rng = np.random.default_rng(seed)
    closes = vix_level + rng.normal(0, 1.0, len(spy_df))
    closes = np.clip(closes, 5.0, 80.0)
    return pd.DataFrame({"close": closes}, index=spy_df.index)


# ---------------------------------------------------------------------------
# 测试类
# ---------------------------------------------------------------------------

class TestComputeFromDataframes:

    def test_returns_dict_of_valid_regimes(self):
        """返回 dict，所有值都是合法的 MarketRegime 字符串"""
        spy = _make_spy_df(periods=300)
        vix = _make_vix_df(spy)
        start = spy.index[100].strftime("%Y-%m-%d")
        end   = spy.index[-1].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy, vix, start, end)

        assert isinstance(result, dict)
        assert len(result) > 0
        for date_str, regime in result.items():
            assert regime in VALID_REGIMES, f"{date_str}: unexpected regime '{regime}'"

    def test_date_filter_respected(self):
        """只返回 start~end 范围内的日期"""
        spy = _make_spy_df(periods=300)
        vix = _make_vix_df(spy)
        start = spy.index[150].strftime("%Y-%m-%d")
        end   = spy.index[200].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy, vix, start, end)

        for date_str in result:
            assert start <= date_str <= end, (
                f"日期 {date_str} 超出范围 [{start}, {end}]"
            )

    def test_high_vix_produces_high_vol(self):
        """VIX 持续高位（>=25）应产生 HIGH_VOL 条目"""
        spy = _make_spy_df(periods=300)
        # VIX 固定在 28（高于 vix_high_threshold=25，低于 panic=35）
        vix = _make_vix_df(spy, vix_level=28.0)

        start = spy.index[150].strftime("%Y-%m-%d")
        end   = spy.index[-1].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy, vix, start, end)

        high_vol_count = sum(1 for v in result.values() if v == MarketRegime.HIGH_VOL)
        assert high_vol_count > 0, "VIX=28 应产生 HIGH_VOL 条目"

    def test_panic_vix_spike(self):
        """VIX 从低位单日暴涨 >15% 且超过 35 → 应有 PANIC 条目"""
        spy = _make_spy_df(periods=300)
        vix_closes = np.full(len(spy), 15.0)
        # 在第 200 根 bar 注入 VIX 恐慌：前日 30，今日 36（涨幅+20%）
        vix_closes[199] = 30.0
        vix_closes[200] = 36.0
        vix = pd.DataFrame({"close": vix_closes}, index=spy.index)

        # start 要早于第 200 根 bar，且包含足够预热数据
        start = spy.index[150].strftime("%Y-%m-%d")
        end   = spy.index[210].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy, vix, start, end)

        panic_count = sum(1 for v in result.values() if v == MarketRegime.PANIC)
        assert panic_count >= 1, "VIX 单日暴涨 +20% 应产生至少 1 个 PANIC 条目"

    def test_insufficient_data_no_crash(self):
        """数据不足时不应抛异常，返回空 dict 或全 UNKNOWN"""
        # 只有 10 行数据，远不足 SMA20+ADX14 所需
        spy = _make_spy_df(periods=10)
        vix = _make_vix_df(spy)
        start = spy.index[0].strftime("%Y-%m-%d")
        end   = spy.index[-1].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        # 不应抛异常
        result = clf.compute_from_dataframes(spy, vix, start, end)
        assert isinstance(result, dict)
        # 全部应为 UNKNOWN（或为空）
        for v in result.values():
            assert v == MarketRegime.UNKNOWN

    def test_uppercase_column_names(self):
        """支持 yfinance 原始大写列名（Open/High/Low/Close/Volume）"""
        spy_lower = _make_spy_df(periods=300)
        spy_upper = spy_lower.rename(columns={
            "open": "Open", "high": "High", "low": "Low",
            "close": "Close", "volume": "Volume",
        })
        vix_lower = _make_vix_df(spy_lower)
        vix_upper = vix_lower.rename(columns={"close": "Close"})

        start = spy_lower.index[150].strftime("%Y-%m-%d")
        end   = spy_lower.index[-1].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy_upper, vix_upper, start, end)

        assert isinstance(result, dict)
        assert len(result) > 0
        for v in result.values():
            assert v in VALID_REGIMES

    def test_end_none_returns_all_from_start(self):
        """end=None 时返回从 start 到数据末尾的所有日期"""
        spy = _make_spy_df(periods=250)
        vix = _make_vix_df(spy)
        start = spy.index[150].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy, vix, start, end=None)

        assert len(result) > 0
        for date_str in result:
            assert date_str >= start

    def test_result_dates_are_iso_format(self):
        """返回字典的键应为 YYYY-MM-DD 格式"""
        spy = _make_spy_df(periods=250)
        vix = _make_vix_df(spy)
        start = spy.index[150].strftime("%Y-%m-%d")
        end   = spy.index[-1].strftime("%Y-%m-%d")

        clf = MarketRegimeClassifier()
        result = clf.compute_from_dataframes(spy, vix, start, end)

        import re
        pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        for date_str in result:
            assert pattern.match(date_str), f"日期格式错误: {date_str}"
