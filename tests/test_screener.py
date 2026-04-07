"""Screener 单元测试"""
import pytest
from factory.batch_runner import BacktestResult
from factory.screener import Screener, ScreeningResult


def make_result(sid="test", trades=200, wr=0.55, exp=0.3, pf=1.5, sharpe=1.2,
                calmar=0.8, dd=0.10, ret=0.20, error=None):
    return BacktestResult(
        strategy_id=sid, mechanism="breakout", symbol="SPY",
        total_trades=trades, win_rate=wr, expectancy=exp,
        profit_factor=pf, sharpe=sharpe, calmar=calmar,
        max_drawdown=dd, total_return=ret, error=error,
    )


class TestScreenerLayer1:
    def test_reject_too_few_trades(self):
        s = Screener(min_trades=100)
        results = [make_result(trades=50)]
        screened = s.screen(results)
        assert not screened[0].passed_layer1

    def test_reject_low_win_rate(self):
        s = Screener(min_win_rate=0.30)
        results = [make_result(wr=0.20)]
        screened = s.screen(results)
        assert not screened[0].passed_layer1

    def test_reject_high_drawdown(self):
        s = Screener(max_drawdown=0.20)
        results = [make_result(dd=0.25)]
        screened = s.screen(results)
        assert not screened[0].passed_layer1

    def test_pass_layer1(self):
        s = Screener()
        results = [make_result()]
        screened = s.screen(results)
        assert screened[0].passed_layer1


class TestScreenerLayer2:
    def test_pass_layer2_good_strategy(self):
        s = Screener()
        results = [make_result(exp=0.5, pf=2.0, sharpe=1.5)]
        screened = s.screen(results)
        assert screened[0].passed_layer2

    def test_reject_low_expectancy(self):
        s = Screener(min_expectancy=0.2)
        results = [make_result(exp=0.1)]
        screened = s.screen(results)
        assert screened[0].passed_layer1
        assert not screened[0].passed_layer2

    def test_reject_low_sharpe(self):
        s = Screener(min_sharpe=0.5)
        results = [make_result(sharpe=0.3)]
        screened = s.screen(results)
        assert not screened[0].passed_layer2


class TestScreenerLayer3:
    def test_flag_overfit(self):
        s = Screener()
        results = [make_result(wr=0.90, sharpe=3.5)]
        screened = s.screen(results)
        assert screened[0].overfit_flag

    def test_no_flag_normal(self):
        s = Screener()
        results = [make_result(wr=0.55, sharpe=1.5)]
        screened = s.screen(results)
        assert not screened[0].overfit_flag


class TestScreenerRanking:
    def test_ranking_order(self):
        s = Screener()
        results = [
            make_result(sid="low", sharpe=0.5, exp=0.1, calmar=0.3),
            make_result(sid="high", sharpe=2.0, exp=0.8, calmar=1.5),
            make_result(sid="mid", sharpe=1.0, exp=0.3, calmar=0.5),
        ]
        screened = s.screen(results)
        assert screened[0].strategy_id == "high"
        assert screened[-1].strategy_id == "low"

    def test_skip_errored(self):
        s = Screener()
        results = [make_result(error="无数据")]
        screened = s.screen(results)
        assert len(screened) == 0


class TestWalkForward:
    def test_wf_flags_degraded(self):
        s = Screener()
        is_results = [make_result(sid="strat_a", sharpe=3.0)]
        oos_results = [make_result(sid="strat_a", sharpe=0.5)]
        wf = s.walk_forward_check(is_results, oos_results)
        assert len(wf) == 1
        key = list(wf.keys())[0]
        assert wf[key]["flagged"] is True  # 3.0/0.5 = 6.0 > 2.0

    def test_wf_passes_consistent(self):
        s = Screener()
        is_results = [make_result(sid="strat_b", sharpe=1.5)]
        oos_results = [make_result(sid="strat_b", sharpe=1.2)]
        wf = s.walk_forward_check(is_results, oos_results)
        key = list(wf.keys())[0]
        assert wf[key]["flagged"] is False  # 1.5/1.2 = 1.25 < 2.0

    def test_wf_missing_oos_ignored(self):
        s = Screener()
        is_results = [make_result(sid="strat_c", sharpe=2.0)]
        oos_results = []  # 无 OOS 数据
        wf = s.walk_forward_check(is_results, oos_results)
        assert len(wf) == 0


class TestScreenerSummary:
    def test_summary_text(self):
        s = Screener()
        results = [make_result(sid="good_strat")]
        screened = s.screen(results)
        summary = s.summary(screened)
        assert "good_strat" in summary
        assert "通过" in summary
