"""BatchRunner 单元测试（unit-level，不依赖真实数据库）"""
import pytest
from unittest.mock import patch, MagicMock
from factory.batch_runner import BacktestResult, BatchRunner
from factory.registry import StrategyRegistry


class TestBacktestResult:
    def test_default_values(self):
        r = BacktestResult(strategy_id="test", mechanism="breakout", symbol="SPY")
        assert r.total_trades == 0
        assert r.sharpe == 0.0
        assert r.error is None

    def test_with_error(self):
        r = BacktestResult(strategy_id="test", mechanism="breakout", symbol="SPY", error="无数据")
        assert r.error == "无数据"


class TestBatchRunnerUnit:
    def test_registry_integration(self):
        """验证 BatchRunner 能正确读取 registry"""
        reg = StrategyRegistry()
        reg.discover()
        assert len(reg) >= 5

        # 验证所有策略都有 config_path
        for info in reg.list_all():
            assert info.config_path is not None
            assert info.strategy_id != ""

    def test_run_all_returns_results(self):
        """用 mock 验证 run_all 结构正确"""
        reg = StrategyRegistry()
        reg.discover()

        runner = BatchRunner(
            registry=reg,
            symbols=["SPY"],
            start="2024-01-01",
            end="2024-02-01",
        )

        # Mock _run_single 避免真实回测
        mock_result = BacktestResult(
            strategy_id="orb_basic", mechanism="breakout", symbol="SPY",
            total_trades=50, sharpe=1.5, win_rate=0.55,
        )
        with patch.object(runner, '_run_single', return_value=mock_result):
            results = runner.run_all(strategy_ids=["orb_basic"])
            assert len(results) == 1
            assert results[0].strategy_id == "orb_basic"
            assert results[0].total_trades == 50
