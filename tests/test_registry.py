"""StrategyRegistry 单元测试"""
import pytest
from queue import Queue


class TestStrategyRegistry:
    def _make_registry(self):
        from factory.registry import StrategyRegistry
        reg = StrategyRegistry()
        return reg

    def test_discover_finds_factory_strategies(self):
        reg = self._make_registry()
        count = reg.discover()
        assert count >= 5  # 至少 5 个工厂策略

    def test_list_all_after_discover(self):
        reg = self._make_registry()
        reg.discover()
        all_strats = reg.list_all()
        assert len(all_strats) >= 5
        ids = [s.strategy_id for s in all_strats]
        assert "orb_basic" in ids
        assert "vwap_reversion" in ids
        assert "ema_trend" in ids

    def test_list_by_mechanism(self):
        reg = self._make_registry()
        reg.discover()
        breakouts = reg.list_by_mechanism("breakout")
        assert len(breakouts) >= 1
        assert all(s.mechanism == "breakout" for s in breakouts)

    def test_get_strategy_info(self):
        reg = self._make_registry()
        reg.discover()
        info = reg.get("orb_basic")
        assert info is not None
        assert info.strategy_id == "orb_basic"
        assert info.mechanism == "breakout"
        assert info.class_name == "ORBBasicStrategy"

    def test_register_baseline(self):
        reg = self._make_registry()
        reg.discover()
        before = len(reg)
        reg.register_baseline(
            strategy_id="swing_revert_baseline",
            mechanism="mean_reversion",
            class_name="SwingRevertStrategy",
            module_path="strategies.swing_revert",
            config_path="config/strategies/swing_revert.yaml",
        )
        assert len(reg) == before + 1
        info = reg.get("swing_revert_baseline")
        assert info is not None
        assert info.is_baseline is True

    def test_register_all_baselines_23_total(self):
        """注册 T3/T7/T9 baseline 后总共 23 个策略"""
        reg = self._make_registry()
        reg.discover()
        assert len(reg) == 20

        # T3 SwingRevert
        reg.register_baseline(
            strategy_id="swing_revert_baseline",
            mechanism="mean_reversion",
            class_name="SwingRevertStrategy",
            module_path="strategies.swing_revert",
            config_path="config/strategies/swing_revert.yaml",
        )
        # T7 TrendContinuation
        reg.register_baseline(
            strategy_id="trend_continuation_baseline",
            mechanism="trend",
            class_name="TrendContinuationStrategy",
            module_path="strategies.trend_continuation",
            config_path="config/strategies/trend_continuation.yaml",
        )
        # T9 SwingTrend
        reg.register_baseline(
            strategy_id="swing_trend_baseline",
            mechanism="trend",
            class_name="SwingTrendStrategy",
            module_path="strategies.swing_trend",
            config_path="config/strategies/swing_trend.yaml",
        )
        assert len(reg) == 23
        assert len(reg.list_baselines()) == 3
        assert len(reg.list_factory()) == 20

    def test_instantiate(self):
        reg = self._make_registry()
        reg.discover()
        q = Queue()
        params = {
            "timeframe": "5min", "or_minutes": 15,
            "time_start": "09:30", "time_end": "16:00",
            "force_close_time": "15:45",
        }
        strat = reg.instantiate("orb_basic", ["SPY"], q, params)
        assert strat.strategy_id == "orb_basic"
        assert strat.symbols == ["SPY"]
