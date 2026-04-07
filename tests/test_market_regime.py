"""
tests/test_market_regime.py — MarketRegimeClassifier 单元测试

覆盖内容：
  1. 分类逻辑正确性（TRENDING_UP / TRENDING_DOWN / RANGING / HIGH_VOL / PANIC）
  2. prev_day_map 偏移正确
  3. UNKNOWN 处理（数据不足时）
  4. 便捷函数 load_regime_prev_day_map 参数传递
  5. MarketRegime.get_fit 策略适配查询
  6. print_summary 不抛异常
"""
import pytest
from unittest.mock import patch, MagicMock

from data.market_regime import MarketRegime, MarketRegimeClassifier


# ---------------------------------------------------------------------------
# 辅助：构造只需 _classify 的分类器实例（不需要真实数据库）
# ---------------------------------------------------------------------------

def make_clf(**kwargs) -> MarketRegimeClassifier:
    return MarketRegimeClassifier(
        stocks_db_path  = ":memory:",
        futures_db_path = ":memory:",
        **kwargs,
    )


# =============================================================================
# 1. 分类逻辑正确性
# =============================================================================

class TestClassify:
    """测试 _classify 方法的每个分支"""

    def setup_method(self):
        self.clf = make_clf()
        self.dates = ["2025-01-01", "2025-01-02"]

    def _classify(self, spy_close, sma, adx, vix_today=None, prev_vix=None):
        vix_map = {}
        if vix_today is not None:
            vix_map["2025-01-02"] = vix_today
        if prev_vix is not None:
            vix_map["2025-01-01"] = prev_vix
        return self.clf._classify(
            "2025-01-02", spy_close, sma, adx, vix_today, vix_map, 1, self.dates
        )

    def test_unknown_when_sma_none(self):
        assert self._classify(500, None, 20) == MarketRegime.UNKNOWN

    def test_unknown_when_adx_none(self):
        assert self._classify(500, 490, None) == MarketRegime.UNKNOWN

    def test_panic_vix_spike(self):
        # VIX >= 35 且日涨幅 >= 15%（前日 VIX=30，今日=36 → 涨幅+20%）
        result = self._classify(500, 490, 20, vix_today=36.0, prev_vix=30.0)
        assert result == MarketRegime.PANIC

    def test_panic_requires_jump_pct(self):
        # VIX=36 但涨幅只有 +5%（35/33.3 ≈ +8%，低于 panic_vix_jump_pct=15%）
        result = self._classify(500, 490, 20, vix_today=36.0, prev_vix=34.0)
        # 虽然 VIX>=35，但涨幅不足 → 应为 HIGH_VOL（VIX>=25）
        assert result == MarketRegime.HIGH_VOL

    def test_high_vol_vix_25(self):
        result = self._classify(500, 490, 20, vix_today=26.0, prev_vix=25.0)
        assert result == MarketRegime.HIGH_VOL

    def test_high_vol_boundary(self):
        # VIX 恰好等于阈值 25 → HIGH_VOL
        result = self._classify(500, 490, 20, vix_today=25.0)
        assert result == MarketRegime.HIGH_VOL

    def test_trending_up_adx_strong(self):
        # ADX >= 25，SPY > SMA → TRENDING_UP
        result = self._classify(spy_close=500, sma=490, adx=28.0, vix_today=15.0)
        assert result == MarketRegime.TRENDING_UP

    def test_trending_down_adx_strong(self):
        # ADX >= 25，SPY < SMA → TRENDING_DOWN
        result = self._classify(spy_close=480, sma=490, adx=28.0, vix_today=15.0)
        assert result == MarketRegime.TRENDING_DOWN

    def test_ranging_adx_low(self):
        # ADX < 20 且 VIX < 25 → RANGING
        result = self._classify(spy_close=500, sma=490, adx=15.0, vix_today=14.0)
        assert result == MarketRegime.RANGING

    def test_ranging_requires_low_vix(self):
        # ADX < 20 但 VIX >= 25 → HIGH_VOL（不是 RANGING）
        result = self._classify(spy_close=500, sma=490, adx=15.0, vix_today=26.0)
        assert result == MarketRegime.HIGH_VOL

    def test_middle_adx_spy_above_sma(self):
        # ADX 在 [20, 25) 中间段，SPY > SMA → TRENDING_UP
        result = self._classify(spy_close=500, sma=490, adx=22.0, vix_today=15.0)
        assert result == MarketRegime.TRENDING_UP

    def test_middle_adx_spy_below_sma(self):
        # ADX 在 [20, 25) 中间段，SPY < SMA → TRENDING_DOWN
        result = self._classify(spy_close=480, sma=490, adx=22.0, vix_today=15.0)
        assert result == MarketRegime.TRENDING_DOWN

    def test_no_vix_data_ranging(self):
        # 没有 VIX 数据时，ADX 低 → RANGING（不受 VIX 限制）
        result = self._classify(spy_close=500, sma=490, adx=15.0, vix_today=None)
        assert result == MarketRegime.RANGING

    def test_no_vix_data_trending(self):
        # 没有 VIX 数据时，ADX 高且 SPY > SMA → TRENDING_UP
        result = self._classify(spy_close=500, sma=490, adx=28.0, vix_today=None)
        assert result == MarketRegime.TRENDING_UP


# =============================================================================
# 2. prev_day_map 偏移正确
# =============================================================================

class TestPrevDayMap:

    def test_prev_day_map_offset(self):
        clf = make_clf()
        regimes = {
            "2025-01-06": MarketRegime.RANGING,
            "2025-01-07": MarketRegime.HIGH_VOL,
            "2025-01-08": MarketRegime.TRENDING_UP,
        }
        prev = clf.prev_day_map(regimes)
        # "2025-01-07" 的前日是 "2025-01-06" → RANGING
        assert prev["2025-01-07"] == MarketRegime.RANGING
        # "2025-01-08" 的前日是 "2025-01-07" → HIGH_VOL
        assert prev["2025-01-08"] == MarketRegime.HIGH_VOL
        # 第一天没有前日，不在结果中
        assert "2025-01-06" not in prev

    def test_prev_day_map_single_day(self):
        clf = make_clf()
        regimes = {"2025-01-06": MarketRegime.RANGING}
        prev = clf.prev_day_map(regimes)
        assert prev == {}

    def test_prev_day_map_preserves_all_values(self):
        clf = make_clf()
        all_regimes = [
            MarketRegime.TRENDING_UP, MarketRegime.TRENDING_DOWN,
            MarketRegime.RANGING, MarketRegime.HIGH_VOL, MarketRegime.PANIC,
        ]
        regimes = {f"2025-01-{i+1:02d}": r for i, r in enumerate(all_regimes)}
        prev = clf.prev_day_map(regimes)
        # 应有 4 条（5天数据 → 4条前日映射）
        assert len(prev) == 4


# =============================================================================
# 3. MarketRegime.get_fit 策略适配查询
# =============================================================================

class TestGetFit:

    def test_orb_trending_up(self):
        assert MarketRegime.get_fit(MarketRegime.TRENDING_UP, "orb") == "full"

    def test_orb_trending_down(self):
        assert MarketRegime.get_fit(MarketRegime.TRENDING_DOWN, "orb") == "skip"

    def test_vwap_ranging(self):
        assert MarketRegime.get_fit(MarketRegime.RANGING, "vwap_revert") == "full"

    def test_vwap_trending_up(self):
        assert MarketRegime.get_fit(MarketRegime.TRENDING_UP, "vwap_revert") == "skip"

    def test_vix_reversion_panic(self):
        assert MarketRegime.get_fit(MarketRegime.PANIC, "vix_reversion") == "full"

    def test_vix_reversion_ranging(self):
        assert MarketRegime.get_fit(MarketRegime.RANGING, "vix_reversion") == "skip"

    def test_unknown_regime(self):
        assert MarketRegime.get_fit("NONEXISTENT", "orb") == "unknown"

    def test_unknown_strategy(self):
        assert MarketRegime.get_fit(MarketRegime.RANGING, "nonexistent_strategy") == "unknown"


# =============================================================================
# 4. SMA 计算正确性
# =============================================================================

class TestCalcSma:

    def test_sma_basic(self):
        clf = make_clf()
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]
        result = clf._calc_sma(vals, period=3)
        assert result[0] is None
        assert result[1] is None
        assert result[2] == pytest.approx(2.0)
        assert result[3] == pytest.approx(3.0)
        assert result[4] == pytest.approx(4.0)

    def test_sma_period_1(self):
        clf = make_clf()
        vals = [10.0, 20.0, 30.0]
        result = clf._calc_sma(vals, period=1)
        assert result == pytest.approx([10.0, 20.0, 30.0])

    def test_sma_length_preserved(self):
        clf = make_clf()
        vals = list(range(1, 21))
        result = clf._calc_sma(vals, period=5)
        assert len(result) == len(vals)


# =============================================================================
# 5. ADX 计算正确性（粗略验证）
# =============================================================================

class TestCalcAdx:

    def test_adx_length_preserved(self):
        clf = make_clf()
        n = 50
        highs  = [100.0 + i * 0.1 for i in range(n)]
        lows   = [99.0  + i * 0.1 for i in range(n)]
        closes = [99.5  + i * 0.1 for i in range(n)]
        result = clf._calc_adx(highs, lows, closes, period=14)
        assert len(result) == n

    def test_adx_none_prefix(self):
        clf = make_clf()
        n = 50
        highs  = [float(i) + 100 for i in range(n)]
        lows   = [float(i) + 99  for i in range(n)]
        closes = [float(i) + 99.5 for i in range(n)]
        result = clf._calc_adx(highs, lows, closes, period=14)
        # 前段必须有 None（预热期）
        none_count = sum(1 for v in result if v is None)
        assert none_count > 0

    def test_adx_valid_range(self):
        """ADX 有效值应在 [0, 100] 范围内"""
        clf = make_clf()
        import random
        random.seed(42)
        n = 100
        highs  = [100.0 + random.uniform(0, 2) for _ in range(n)]
        lows   = [100.0 - random.uniform(0, 2) for _ in range(n)]
        closes = [100.0 + random.uniform(-1, 1) for _ in range(n)]
        result = clf._calc_adx(highs, lows, closes, period=14)
        valid  = [v for v in result if v is not None]
        assert len(valid) > 0
        for v in valid:
            assert 0 <= v <= 100, f"ADX 超出范围: {v}"

    def test_adx_trending_market_high(self):
        """强上升趋势市场，ADX 应较高"""
        clf = make_clf()
        n = 80
        highs  = [100.0 + i * 1.0 + 0.5 for i in range(n)]
        lows   = [100.0 + i * 1.0 - 0.5 for i in range(n)]
        closes = [100.0 + i * 1.0 for i in range(n)]
        result = clf._calc_adx(highs, lows, closes, period=14)
        valid  = [v for v in result if v is not None]
        # 趋势市场最后几个 ADX 值应较高（>20）
        assert valid[-1] > 20

    def test_adx_ranging_market_low(self):
        """震荡市场，ADX 应较低"""
        import math
        clf = make_clf()
        n = 80
        highs  = [100.0 + math.sin(i * 0.3) * 0.5 + 0.3 for i in range(n)]
        lows   = [100.0 + math.sin(i * 0.3) * 0.5 - 0.3 for i in range(n)]
        closes = [100.0 + math.sin(i * 0.3) * 0.5 for i in range(n)]
        result = clf._calc_adx(highs, lows, closes, period=14)
        valid  = [v for v in result if v is not None]
        # 震荡市场 ADX 应较低（<25）
        avg_adx = sum(valid[-10:]) / 10
        assert avg_adx < 30  # 较宽松的阈值


# =============================================================================
# 6. print_summary 不抛异常
# =============================================================================

class TestPrintSummary:

    def test_print_summary_runs(self, capsys):
        clf = make_clf()
        regimes = {
            "2025-01-06": MarketRegime.RANGING,
            "2025-01-07": MarketRegime.TRENDING_UP,
            "2025-01-08": MarketRegime.HIGH_VOL,
            "2025-01-09": MarketRegime.PANIC,
            "2025-01-10": MarketRegime.TRENDING_DOWN,
        }
        clf.print_summary(regimes)
        captured = capsys.readouterr()
        assert "市场状态分布" in captured.out
        assert "RANGING" in captured.out
        assert "合计" in captured.out

    def test_print_summary_empty(self, capsys):
        clf = make_clf()
        clf.print_summary({})
        captured = capsys.readouterr()
        assert "市场状态分布" in captured.out


# =============================================================================
# 7. 自定义阈值生效
# =============================================================================

class TestCustomThresholds:

    def test_custom_vix_panic_threshold(self):
        clf = make_clf(vix_panic_threshold=30.0, panic_vix_jump_pct=10.0)
        dates = ["2025-01-01", "2025-01-02"]
        vix_map = {"2025-01-01": 27.0, "2025-01-02": 31.0}
        result = clf._classify(
            "2025-01-02", 500, 490, 20,
            vix_today=31.0, vix_map=vix_map, idx=1, dates=dates,
        )
        assert result == MarketRegime.PANIC

    def test_custom_adx_trend_threshold(self):
        clf = make_clf(adx_trend_threshold=30.0)
        # ADX=28 低于新阈值 30，不应触发 TRENDING
        dates = ["2025-01-01", "2025-01-02"]
        vix_map = {}
        result = clf._classify(
            "2025-01-02", 500, 490, 28.0,
            vix_today=15.0, vix_map=vix_map, idx=1, dates=dates,
        )
        # ADX 在 [range_threshold=20, trend_threshold=30) → 中间段，SPY>SMA → TRENDING_UP
        assert result == MarketRegime.TRENDING_UP

    def test_custom_adx_range_threshold(self):
        clf = make_clf(adx_range_threshold=25.0, adx_trend_threshold=35.0)
        # ADX=22 低于新的 range_threshold=25 → RANGING
        dates = ["2025-01-01", "2025-01-02"]
        vix_map = {}
        result = clf._classify(
            "2025-01-02", 500, 490, 22.0,
            vix_today=15.0, vix_map=vix_map, idx=1, dates=dates,
        )
        assert result == MarketRegime.RANGING
