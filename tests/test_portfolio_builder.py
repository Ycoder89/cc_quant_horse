"""PortfolioBuilder 单元测试"""
import pytest
import random
from factory.batch_runner import BacktestResult
from factory.portfolio_builder import PortfolioBuilder, PortfolioResult


def make_result(sid="test", sharpe=1.0, mechanism="breakout", daily_returns=None):
    if daily_returns is None:
        random.seed(hash(sid) % 2**32)
        daily_returns = [random.gauss(0.001, 0.01) for _ in range(100)]
    return BacktestResult(
        strategy_id=sid, mechanism=mechanism, symbol="SPY",
        total_trades=200, win_rate=0.55, sharpe=sharpe,
        total_return=0.20, daily_returns=daily_returns,
    )


class TestPortfolioBuilder:
    def test_builds_portfolio(self):
        pb = PortfolioBuilder(max_strategies=3, max_correlation=0.5)
        results = [
            make_result("a", 2.0, "breakout"),
            make_result("b", 1.5, "mean_reversion"),
            make_result("c", 1.0, "trend"),
        ]
        portfolio = pb.build(results)
        assert len(portfolio.selected_strategies) >= 1
        assert len(portfolio.selected_strategies) <= 3

    def test_equal_weights(self):
        pb = PortfolioBuilder(max_strategies=3, max_correlation=0.9)
        results = [
            make_result("a", 2.0),
            make_result("b", 1.5),
        ]
        portfolio = pb.build(results)
        for w in portfolio.weights.values():
            assert abs(w - 0.5) < 0.01

    def test_correlation_filter(self):
        """高相关性策略应被过滤"""
        pb = PortfolioBuilder(max_strategies=5, max_correlation=0.3)
        # 完全相同的日收益 → 相关性 = 1.0
        same_returns = [0.01] * 100
        results = [
            make_result("a", 2.0, daily_returns=same_returns),
            make_result("b", 1.5, daily_returns=same_returns),
            make_result("c", 1.0, daily_returns=[0.02, -0.01] * 50),
        ]
        portfolio = pb.build(results)
        # b 应该被过滤（和 a 完全相关）
        ids = portfolio.selected_strategies
        assert "a_SPY" in ids  # sharpe 最高
        # b 和 a 完全相关，不应同时入选
        assert not ("a_SPY" in ids and "b_SPY" in ids)

    def test_mechanism_diversity(self):
        pb = PortfolioBuilder(max_strategies=5, max_correlation=0.9)
        results = [
            make_result("a", 2.0, "breakout"),
            make_result("b", 1.5, "mean_reversion"),
            make_result("c", 1.0, "trend"),
        ]
        portfolio = pb.build(results)
        assert len(portfolio.mechanism_diversity) >= 1

    def test_empty_results(self):
        pb = PortfolioBuilder()
        portfolio = pb.build([])
        assert len(portfolio.selected_strategies) == 0

    def test_summary_text(self):
        pb = PortfolioBuilder(max_strategies=3, max_correlation=0.9)
        results = [make_result("strat_a", 1.5)]
        portfolio = pb.build(results)
        text = pb.summary(portfolio)
        assert "strat_a" in text
        assert "Sharpe" in text
