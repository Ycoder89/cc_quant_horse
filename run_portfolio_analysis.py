"""
run_portfolio_analysis.py — 策略组合相关性分析 + 资金分配优化（第17-19天）

功能：
  1. 运行 5 个已验证策略，收集日收益率序列
  2. 计算相关性矩阵（热力图 PNG）
  3. 均值-方差优化（马科维茨有效前沿）
  4. 风险平价分配
  5. 组合权益曲线模拟 + 对比图

分析的策略（公共区间 2021-01-01 ~ 2025-01-01）：
  ① ORB TSLA long_only     5min    2020-2025   风险 0.5%/笔
  ② SwingRevert SPY        15min   2020-2025   风险 1.0%/笔（risk_swing）
  ③ TrendMomentum v2       1H      2021-2025   风险 1.0%/笔（risk_swing）
  ④ High52W                1H      2021-2025   风险 1.0%/笔（risk_swing）
  ⑤ VIX恐慌回归            daily   2014-2025   风险 1.0% → 2x 缩放至 2%/笔

注：VWAP_MES 数据仅2025-06至今，无法与上述策略作历史相关性分析，
    单独在报告末尾列示，按低相关（ρ≈0.1）假设加入最终分配建议。

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse
    python run_portfolio_analysis.py
    python run_portfolio_analysis.py --start 2021-01-01 --end 2025-01-01
    python run_portfolio_analysis.py --no-run   # 仅加载已有 equity CSV，不重新运行
"""
from __future__ import annotations

import argparse
import copy
import logging
import os
import sys
from pathlib import Path
from queue import Queue
from typing import Optional

import numpy as np
import pandas as pd
import yaml

# scipy 可选（用于精确 Markowitz 优化）；若不可用则回退到 Monte Carlo 随机权重法
try:
    from scipy.optimize import minimize as _scipy_minimize
    _SCIPY_AVAILABLE = True
except ImportError:
    _scipy_minimize = None
    _SCIPY_AVAILABLE = False

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("portfolio_analysis")
logger.setLevel(logging.INFO)


# =============================================================================
# 常量：5 个策略的配置元数据
# =============================================================================

STRATEGY_CONFIGS = [
    {
        "id":            "orb_tsla",
        "label":         "ORB TSLA",
        "strategy":      "orb",
        "symbols":       ["TSLA"],
        "timeframe":     "5mins",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "risk",          # 0.5%/笔
        "strat_config":  "config/strategies/orb_tsla.yaml",
        "start":         "2020-01-01",
        "end":           "2025-01-01",
        "vix_scale":     1.0,             # 不缩放
        "color":         "#E74C3C",
    },
    {
        "id":            "swing_revert_spy",
        "label":         "SwingRevert SPY",
        "strategy":      "swing_revert",
        "symbols":       ["SPY"],
        "timeframe":     "15mins",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "swing",         # 1.0%/笔
        "strat_config":  "config/strategies/swing_revert.yaml",
        "start":         "2020-01-01",
        "end":           "2025-01-01",
        "vix_scale":     1.0,
        "color":         "#2ECC71",
    },
    {
        "id":            "trend_momentum",
        "label":         "TrendMomentum v2",
        "strategy":      "trend_momentum",
        "symbols":       [],              # 从 YAML stock_pool 读取
        "timeframe":     "1hour",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "swing",         # 1.0%/笔
        "strat_config":  "config/strategies/trend_momentum.yaml",
        "start":         "2021-01-01",
        "end":           "2026-01-01",    # 第26天扩池后更新至2026
        "vix_scale":     1.0,
        "color":         "#3498DB",
    },
    {
        "id":            "high_52w",
        "label":         "High52W",
        "strategy":      "high_52w",
        "symbols":       [],              # 从 YAML stock_pool 读取
        "timeframe":     "1hour",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "swing",         # 1.0%/笔
        "strat_config":  "config/strategies/high_52w.yaml",
        "start":         "2021-01-01",
        "end":           "2026-01-01",    # 第26天扩池后更新至2026
        "vix_scale":     1.0,
        "color":         "#9B59B6",
    },
    {
        "id":            "vix_reversion",
        "label":         "VIX恐慌回归",
        "strategy":      "vix_reversion",
        "symbols":       ["SPY", "VIX"],
        "timeframe":     "daily",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "swing",         # 运行在 1%，然后 ×2 缩放到 2%
        "strat_config":  "config/strategies/vix_reversion.yaml",
        "start":         "2014-01-01",
        "end":           "2025-01-01",
        "vix_scale":     2.0,             # 1% → 2% 线性缩放
        "color":         "#F39C12",
    },
]

# VWAP 单独描述（仅有 2025 数据，不参与相关性矩阵）
# 第22天更新：使用 VWAP + VIX 过滤优化版（第19-20天，vix_filter_threshold=25）
VWAP_NOTE = {
    "id":    "vwap_mes",
    "label": "VWAP+VIX过滤 MES（13个月）",
    "total_return": 0.0859,   # +8.59%（2025-02~2026-03，VIX>25跳过）
    "mdd":          0.1402,   # 14.02%
    "annualized":   0.0777,   # +7.77%/年
    "assumed_corr": 0.10,     # 与其他策略假设相关性（日内期货 vs 中线股票）
    "color":        "#1ABC9C",
}


# =============================================================================
# 辅助函数
# =============================================================================

def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_strategy_config(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def build_config(settings_path: str, risk_path: str, risk_profile: str) -> dict:
    """加载并合并 settings.yaml + risk.yaml，按 risk_profile 选择风控节"""
    settings = load_yaml(settings_path)
    risk_cfg  = load_yaml(risk_path)

    _profile_map = {"risk": "risk", "swing": "risk_swing", "etf_trend": "risk_etf_trend"}
    risk_key = _profile_map.get(risk_profile, "risk")

    merged = dict(settings)
    if risk_profile == "risk":
        merged["risk"]           = risk_cfg.get("risk", {})
    else:
        merged["risk"]           = risk_cfg.get(risk_key, risk_cfg.get("risk", {}))
    merged["contract_specs"]     = risk_cfg.get("contract_specs", {})
    return merged


def equity_curve_to_daily_series(equity_curve) -> pd.Series:
    """
    将 EquityPoint 列表转为日频权益 Series（每日最后一根 K 线的净值）。
    返回 pd.Series，index=日期（date），values=权益（float）
    """
    if not equity_curve:
        return pd.Series(dtype=float)

    rows = []
    for ep in equity_curve:
        ts = ep.timestamp
        d  = ts.date() if hasattr(ts, "date") else ts
        rows.append({"date": d, "equity": ep.equity})

    df = pd.DataFrame(rows)
    # 每日取最后一条（最新净值）
    daily = df.groupby("date")["equity"].last()
    daily.index = pd.DatetimeIndex(daily.index)
    return daily


def equity_to_daily_returns(equity_series: pd.Series) -> pd.Series:
    """日频净值序列 → 日收益率序列（百分比变化）"""
    return equity_series.pct_change().dropna()


# =============================================================================
# 单策略回测运行器（返回 portfolio 对象）
# =============================================================================

def run_single_strategy(cfg: dict, settings_path: str, risk_path: str) -> Optional[object]:
    """
    运行单个策略的完整回测，返回 BasicPortfolio 对象（包含权益曲线）。
    失败时返回 None。
    """
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine

    label = cfg["label"]
    logger.info("[%s] 开始运行 %s ~ %s", label, cfg["start"], cfg["end"])

    config = build_config(settings_path, risk_path, cfg["risk_profile"])
    strat_params = flatten_strategy_config(load_yaml(cfg["strat_config"]))

    # 填充 symbols（stock_pool 策略）
    symbols = cfg["symbols"]
    if not symbols:
        symbols = strat_params.get("stock_pool", [])
    if not symbols:
        logger.error("[%s] 无法确定标的列表", label)
        return None

    queue = Queue()
    try:
        data_handler = HistoricalDataHandler(
            symbols    = symbols,
            timeframe  = strat_params.get("timeframe", cfg["timeframe"]),
            event_queue = queue,
            config     = config,
            start      = cfg["start"],
            end        = cfg["end"],
            is_futures = cfg["is_futures"],
        )
    except Exception as e:
        logger.error("[%s] DataHandler 初始化失败: %s", label, e)
        return None

    if data_handler.total_bars == 0:
        logger.error("[%s] 数据库无数据（区间: %s ~ %s）", label, cfg["start"], cfg["end"])
        return None

    logger.info("[%s] 加载 %d 根K线", label, data_handler.total_bars)

    execution = SimulatedExecutionHandler(
        event_queue    = queue,
        config         = config,
        initial_equity = config["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr = BasicRiskManager(
        event_queue       = queue,
        config            = config,
        execution_handler = execution,
    )

    portfolio = BasicPortfolio(
        initial_equity    = config["account"]["initial_equity"],
        config            = config,
        risk_manager      = risk_mgr,
        execution_handler = execution,
    )

    # 策略工厂（复用 run_backtest.py 的逻辑）
    strategy = _build_strategy(cfg["strategy"], symbols, queue, strat_params)
    if strategy is None:
        return None

    engine = BacktestEngine(
        data_handler      = data_handler,
        strategies        = [strategy],
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        show_progress     = False,
        allow_overnight   = cfg["allow_overnight"],
    )
    engine.run()

    stats = portfolio.get_performance_stats()
    logger.info(
        "[%s] 完成 | 总收益=%.2f%% | MDD=%.2f%% | WR=%.1f%% | PF=%.2f | 交易=%d笔",
        label,
        stats.get("total_return", 0) * 100,
        stats.get("max_drawdown", 0) * 100,
        stats.get("win_rate", 0) * 100,
        stats.get("profit_factor", 0),
        stats.get("total_trades", 0),
    )
    return portfolio


def _build_strategy(name: str, symbols: list, queue: Queue, params: dict):
    if name == "orb":
        from strategies.orb import ORBStrategy
        return ORBStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "vwap_revert":
        from strategies.vwap_revert import VWAPRevertStrategy
        return VWAPRevertStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "trend_momentum":
        from strategies.trend_momentum import TrendMomentumStrategy
        return TrendMomentumStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "swing_revert":
        from strategies.swing_revert import SwingRevertStrategy
        return SwingRevertStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "high_52w":
        from strategies.high_52w import High52WStrategy
        return High52WStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "vix_reversion":
        from strategies.vix_reversion import VIXReversionStrategy
        return VIXReversionStrategy(symbols=symbols, event_queue=queue, params=params)
    logger.error("未知策略: %s", name)
    return None


# =============================================================================
# 相关性分析
# =============================================================================

def compute_correlation(returns_df: pd.DataFrame) -> pd.DataFrame:
    """计算日收益率相关性矩阵"""
    return returns_df.corr()


def plot_correlation_heatmap(corr: pd.DataFrame, save_path: str) -> None:
    """绘制并保存相关性热力图"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.font_manager as fm
        _cjk = ["Microsoft YaHei", "SimHei", "PingFang SC"]
        _avail = {f.name for f in fm.fontManager.ttflist}
        _chosen = next((f for f in _cjk if f in _avail), None)
        if _chosen:
            matplotlib.rcParams["font.family"] = [_chosen, "DejaVu Sans"]
    except ImportError:
        logger.warning("matplotlib 未安装，跳过图表生成")
        return

    n = len(corr)
    fig, ax = plt.subplots(figsize=(max(7, n * 1.6), max(5, n * 1.4)))

    mask = np.zeros_like(corr.values)
    cmap = plt.cm.RdYlGn

    im = ax.imshow(corr.values, cmap=cmap, vmin=-1, vmax=1, aspect="auto")
    plt.colorbar(im, ax=ax, fraction=0.046, pad=0.04)

    ax.set_xticks(range(n))
    ax.set_yticks(range(n))
    ax.set_xticklabels(corr.columns, rotation=30, ha="right", fontsize=10)
    ax.set_yticklabels(corr.index, fontsize=10)

    for i in range(n):
        for j in range(n):
            val = corr.values[i, j]
            color = "black" if abs(val) < 0.6 else "white"
            ax.text(j, i, f"{val:.2f}", ha="center", va="center",
                    fontsize=10, color=color, fontweight="bold")

    ax.set_title("策略日收益率相关性矩阵", fontsize=13, fontweight="bold", pad=15)
    plt.tight_layout()
    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close()
    logger.info("相关性热力图 → %s", save_path)


# =============================================================================
# 均值-方差优化（马科维茨）
# =============================================================================

def _portfolio_stats_from_weights(
    w: np.ndarray,
    mu: np.ndarray,
    cov_mat: np.ndarray,
) -> tuple[float, float, float]:
    """给定权重向量，返回 (annual_return, annual_vol, sharpe)。
    纯元素级 numpy（无 BLAS / 无矩阵乘法），可在非 conda 激活环境下安全运行。
    """
    # ret = Σ mu_i * w_i（元素级乘法后 sum，不使用 np.dot）
    ret = float(np.sum(mu * w))
    # var = w^T cov w = Σ_i Σ_j w_i * cov_ij * w_j（双重元素级展开）
    # cov_mat: (n,n)   w: (n,)
    # w_col * cov_mat: 每列乘 w_i（广播），再对行求和得 cov@w，最后再乘 w 求和
    cov_w = np.sum(cov_mat * w[np.newaxis, :], axis=1)   # shape (n,)  — 广播，无 BLAS
    var   = float(np.sum(w * cov_w))                      # w · (cov@w)  — 元素级，无 BLAS
    vol   = float(np.sqrt(max(var, 0)))
    sharpe = (ret - 0.05) / vol if vol > 1e-10 else 0.0  # 无风险利率 5%
    return ret, vol, sharpe


def markowitz_optimize(
    returns_df: pd.DataFrame,
    target_return: Optional[float] = None,
    min_weight: float = 0.05,
    max_weight: float = 0.50,
    n_simulations: int = 20_000,
    random_seed: int = 42,
) -> dict:
    """
    最大夏普比组合 —— Monte Carlo 随机权重法（无 scipy 依赖，纯 numpy）。

    参数：
        returns_df    : 日收益率 DataFrame（列=策略，行=日期）
        target_return : 目标年化收益率（None=最大夏普；指定则找最小波动点）
        min_weight    : 单策略最小权重
        max_weight    : 单策略最大权重
        n_simulations : 随机组合数（越多越精确，默认 20000）
        random_seed   : 随机种子（保证可重现）

    返回：
        {"weights": dict, "annual_return": float, "annual_vol": float, "sharpe": float}
    """
    labels  = list(returns_df.columns)
    n       = len(labels)
    arr     = returns_df.values.astype(float)   # (T, n) ndarray

    mu      = arr.mean(axis=0) * 252            # 年化期望（元素级均值，无 BLAS）
    # 手动计算协方差——逐列对计算，避免 T@T 矩阵乘（BLAS 调用）
    # cov[i,j] = Σ_t (arr_t,i - μ_i)(arr_t,j - μ_j) / (T-1) * 252
    means   = arr.mean(axis=0)
    n_obs   = len(arr)
    cov_mat = np.zeros((n, n))
    for i in range(n):
        di = arr[:, i] - means[i]               # 长度 T 的 1D 向量
        for j in range(i, n):
            dj    = arr[:, j] - means[j]
            val   = float(np.sum(di * dj)) / max(n_obs - 1, 1) * 252  # 元素级乘 + sum
            cov_mat[i, j] = val
            cov_mat[j, i] = val

    rng = np.random.default_rng(random_seed)

    best_score = -np.inf
    best_w     = np.ones(n) / n

    for _ in range(n_simulations):
        # 生成满足 [min_weight, max_weight] 约束的随机权重
        raw = rng.uniform(min_weight, max_weight, size=n)
        w   = raw / raw.sum()
        # 如果有超出 max_weight 的，截断后重归一化
        w   = np.clip(w, min_weight, max_weight)
        w  /= w.sum()

        ret, vol, sharpe = _portfolio_stats_from_weights(w, mu, cov_mat)

        if target_return is None:
            score = sharpe
        else:
            # 找最小波动率，同时收益率接近目标
            score = -vol - abs(ret - target_return) * 100

        if score > best_score:
            best_score = score
            best_w     = w

    ret_opt, vol_opt, sharpe_opt = _portfolio_stats_from_weights(best_w, mu, cov_mat)

    return {
        "weights":       {labels[i]: float(best_w[i]) for i in range(n)},
        "annual_return": ret_opt,
        "annual_vol":    vol_opt,
        "sharpe":        sharpe_opt,
    }


def risk_parity_weights(returns_df: pd.DataFrame) -> dict:
    """
    风险平价：每个策略的风险贡献相等。
    近似：权重反比于各策略年化波动率（纯 numpy，无 BLAS 依赖）。
    """
    arr  = returns_df.values.astype(float)
    vols = arr.std(axis=0, ddof=1) * np.sqrt(252)
    vols = np.where(vols < 1e-12, np.nan, vols)
    inv_v = 1.0 / vols
    inv_v = np.where(np.isnan(inv_v), 0.0, inv_v)
    total = inv_v.sum()
    w     = inv_v / total if total > 0 else np.ones(len(inv_v)) / len(inv_v)
    return {col: float(w[i]) for i, col in enumerate(returns_df.columns)}


def compute_efficient_frontier(
    returns_df: pd.DataFrame,
    n_points: int = 30,
    min_weight: float = 0.05,
    max_weight: float = 0.50,
) -> pd.DataFrame:
    """
    Monte Carlo 采样有效前沿（n_simulations 个随机组合，按收益率排序）。
    返回 DataFrame，列：annual_return, annual_vol, sharpe
    """
    labels  = list(returns_df.columns)
    n       = len(labels)
    arr     = returns_df.values.astype(float)
    mu      = arr.mean(axis=0) * 252
    # 逐列对计算协方差（元素级，无 BLAS）
    means   = arr.mean(axis=0)
    n_obs   = len(arr)
    cov_mat = np.zeros((n, n))
    for _i in range(n):
        di = arr[:, _i] - means[_i]
        for _j in range(_i, n):
            dj = arr[:, _j] - means[_j]
            val = float(np.sum(di * dj)) / max(n_obs - 1, 1) * 252
            cov_mat[_i, _j] = val
            cov_mat[_j, _i] = val

    rng = np.random.default_rng(0)
    n_sim = max(n_points * 200, 5000)   # 采样足够多的点

    rows = []
    for _ in range(n_sim):
        raw = rng.uniform(min_weight, max_weight, size=n)
        w   = raw / raw.sum()
        w   = np.clip(w, min_weight, max_weight)
        w  /= w.sum()
        ret, vol, sharpe = _portfolio_stats_from_weights(w, mu, cov_mat)
        rows.append({"annual_return": ret, "annual_vol": vol, "sharpe": sharpe})

    df_all = pd.DataFrame(rows).sort_values("annual_return")

    # 对收益率等分区间取每区间最小波动的点（近似有效前沿）
    df_all["bin"] = pd.cut(df_all["annual_return"], bins=n_points, labels=False)
    frontier = (
        df_all.groupby("bin", observed=True)
              .apply(lambda g: g.loc[g["annual_vol"].idxmin()], include_groups=False)
              .reset_index(drop=True)
    )
    return frontier[["annual_return", "annual_vol", "sharpe"]].dropna()


# =============================================================================
# 组合模拟
# =============================================================================

def simulate_combined_portfolio(
    returns_df: pd.DataFrame,
    weights: dict,
    initial_equity: float = 100_000,
) -> pd.Series:
    """
    用给定权重模拟组合日收益，返回权益曲线 Series。
    """
    w_series = pd.Series(weights).reindex(returns_df.columns).fillna(0)
    w_series /= w_series.sum()

    combined_daily_ret = (returns_df * w_series).sum(axis=1)

    equity = (1 + combined_daily_ret).cumprod() * initial_equity
    return equity


def compute_portfolio_stats(equity: pd.Series, initial_equity: float = 100_000) -> dict:
    """计算组合绩效指标"""
    if equity.empty:
        return {}

    daily_returns = equity.pct_change().dropna()
    total_ret     = (equity.iloc[-1] - initial_equity) / initial_equity
    years         = (equity.index[-1] - equity.index[0]).days / 365.25
    annual_ret    = (1 + total_ret) ** (1 / years) - 1 if years > 0 else 0

    vol = daily_returns.std() * np.sqrt(252)
    sharpe = (annual_ret - 0.05) / vol if vol > 0 else 0  # 无风险利率 5%

    peak = equity.expanding().max()
    drawdown = (equity - peak) / peak
    mdd = float(drawdown.min())

    win_days  = (daily_returns > 0).sum()
    total_days = len(daily_returns)
    win_rate  = win_days / total_days if total_days > 0 else 0

    return {
        "total_return":  total_ret,
        "annual_return": annual_ret,
        "annual_vol":    vol,
        "sharpe":        sharpe,
        "max_drawdown":  mdd,
        "win_rate_days": win_rate,
        "years":         years,
    }


# =============================================================================
# 可视化
# =============================================================================

def plot_combined_equity(
    returns_df: pd.DataFrame,
    strategy_cfgs: list,
    weights_scenarios: dict,
    save_path: str,
    initial_equity: float = 100_000,
) -> None:
    """
    绘制：
      - 每个策略独立权益曲线（细线）
      - 最优组合权益曲线（粗线）
      - SPY 基准（灰色虚线）
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.font_manager as fm
        _cjk = ["Microsoft YaHei", "SimHei", "PingFang SC"]
        _avail = {f.name for f in fm.fontManager.ttflist}
        _chosen = next((f for f in _cjk if f in _avail), None)
        if _chosen:
            matplotlib.rcParams["font.family"] = [_chosen, "DejaVu Sans"]
    except ImportError:
        return

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 9),
                                    gridspec_kw={"height_ratios": [3, 1]})
    fig.suptitle("策略组合相关性分析 — 权益曲线对比", fontsize=13, fontweight="bold")

    color_map = {c["id"]: c["color"] for c in strategy_cfgs}

    # 各策略独立权益曲线
    for col in returns_df.columns:
        equity_s = (1 + returns_df[col]).cumprod() * initial_equity
        color    = color_map.get(col, "#aaaaaa")
        ax1.plot(equity_s.index, equity_s.values, linewidth=0.8,
                 color=color, alpha=0.6, label=col)

    # 各场景组合
    scenario_styles = {
        "等权组合":   ("black",   2.0, "--"),
        "最大夏普":   ("navy",    2.2, "-"),
        "风险平价":   ("darkgreen", 2.0, "-."),
    }
    for name, weights in weights_scenarios.items():
        combined = simulate_combined_portfolio(returns_df, weights, initial_equity)
        style = scenario_styles.get(name, ("gray", 1.5, "-"))
        ax1.plot(combined.index, combined.values, linewidth=style[1],
                 color=style[0], linestyle=style[2], label=f"【{name}】", zorder=5)

    ax1.axhline(initial_equity, color="gray", linestyle=":", linewidth=0.8, alpha=0.5)
    ax1.set_ylabel("账户净值 (USD)")
    ax1.legend(fontsize=8, ncol=2, loc="upper left")
    ax1.set_title("各策略 + 组合 权益曲线", fontsize=11)

    # 最大夏普组合的回撤
    if "最大夏普" in weights_scenarios:
        combined_ms = simulate_combined_portfolio(
            returns_df, weights_scenarios["最大夏普"], initial_equity)
        peak = combined_ms.expanding().max()
        dd   = (combined_ms - peak) / peak * 100
        ax2.fill_between(dd.index, 0, dd.values, color="red", alpha=0.4)
        ax2.set_ylabel("最大夏普组合回撤 (%)")
        ax2.set_xlabel("日期")

    plt.tight_layout()
    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close()
    logger.info("组合权益曲线图 → %s", save_path)


def plot_efficient_frontier(
    frontier_df: pd.DataFrame,
    current_points: dict,
    save_path: str,
) -> None:
    """绘制有效前沿 + 各策略单独点位 + 最优组合点位"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.font_manager as fm
        _cjk = ["Microsoft YaHei", "SimHei", "PingFang SC"]
        _avail = {f.name for f in fm.fontManager.ttflist}
        _chosen = next((f for f in _cjk if f in _avail), None)
        if _chosen:
            matplotlib.rcParams["font.family"] = [_chosen, "DejaVu Sans"]
    except ImportError:
        return

    fig, ax = plt.subplots(figsize=(9, 6))
    ax.set_title("马科维茨有效前沿", fontsize=13, fontweight="bold")

    if not frontier_df.empty:
        ax.plot(
            frontier_df["annual_vol"] * 100,
            frontier_df["annual_return"] * 100,
            "b-", linewidth=2, label="有效前沿",
        )

    # 各策略个别点
    colors = ["#E74C3C", "#2ECC71", "#3498DB", "#9B59B6", "#F39C12"]
    for i, (name, (ret, vol)) in enumerate(current_points.items()):
        c = colors[i % len(colors)]
        ax.scatter(vol * 100, ret * 100, s=80, color=c, zorder=5)
        ax.annotate(name, (vol * 100, ret * 100),
                    textcoords="offset points", xytext=(5, 5), fontsize=8, color=c)

    ax.set_xlabel("年化波动率 (%)")
    ax.set_ylabel("年化收益率 (%)")
    ax.axhline(0, color="gray", linestyle="--", linewidth=0.5)
    ax.legend(fontsize=9)
    ax.grid(True, alpha=0.3)

    plt.tight_layout()
    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close()
    logger.info("有效前沿图 → %s", save_path)


def plot_allocation_bar(
    weights_scenarios: dict,
    save_path: str,
) -> None:
    """绘制分配权重柱状图（对比不同优化方案）"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.font_manager as fm
        _cjk = ["Microsoft YaHei", "SimHei", "PingFang SC"]
        _avail = {f.name for f in fm.fontManager.ttflist}
        _chosen = next((f for f in _cjk if f in _avail), None)
        if _chosen:
            matplotlib.rcParams["font.family"] = [_chosen, "DejaVu Sans"]
    except ImportError:
        return

    strategies = list(next(iter(weights_scenarios.values())).keys())
    scenarios  = list(weights_scenarios.keys())
    x          = np.arange(len(strategies))
    width      = 0.25
    n_s        = len(scenarios)

    fig, ax = plt.subplots(figsize=(10, 5))
    colors_bar = ["#2C3E50", "#2980B9", "#27AE60"]

    for i, scenario in enumerate(scenarios):
        vals = [weights_scenarios[scenario].get(s, 0) * 100 for s in strategies]
        offset = (i - n_s / 2 + 0.5) * width
        bars = ax.bar(x + offset, vals, width, label=scenario,
                      color=colors_bar[i % len(colors_bar)], alpha=0.85)
        for bar, val in zip(bars, vals):
            if val > 3:
                ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.5,
                        f"{val:.1f}%", ha="center", va="bottom", fontsize=7)

    ax.set_xticks(x)
    ax.set_xticklabels(strategies, rotation=15, ha="right", fontsize=9)
    ax.set_ylabel("分配权重 (%)")
    ax.set_title("资金分配方案对比（等权 / 最大夏普 / 风险平价）", fontsize=12)
    ax.legend(fontsize=9)
    ax.set_ylim(0, 60)
    ax.grid(axis="y", alpha=0.3)

    plt.tight_layout()
    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close()
    logger.info("分配权重对比图 → %s", save_path)


# =============================================================================
# 报告打印
# =============================================================================

def print_strategy_stats_table(stats_list: list) -> None:
    print(f"\n{'='*80}")
    print("  各策略独立绩效（公共分析区间）")
    print(f"{'='*80}")
    print(f"  {'策略':<20} {'总收益':>9} {'年化':>8} {'波动':>8} {'夏普':>7} {'MDD':>9} {'交易数':>7}")
    print(f"  {'-'*20} {'-'*9} {'-'*8} {'-'*8} {'-'*7} {'-'*9} {'-'*7}")
    for s in stats_list:
        print(f"  {s['label']:<20} "
              f"{s['total_return']*100:>8.2f}% "
              f"{s['annual_return']*100:>7.2f}% "
              f"{s['annual_vol']*100:>7.2f}% "
              f"{s['sharpe']:>7.2f} "
              f"{abs(s['max_drawdown'])*100:>8.2f}% "
              f"{s['n_trades']:>7}")
    print(f"{'='*80}")


def print_correlation_table(corr: pd.DataFrame) -> None:
    print(f"\n{'='*60}")
    print("  日收益率相关性矩阵")
    print(f"{'='*60}")
    header = f"{'':20}" + "".join(f"{c[:12]:>13}" for c in corr.columns)
    print(f"  {header}")
    for idx in corr.index:
        row = f"{idx[:18]:<20}" + "".join(f"{corr.loc[idx, c]:>13.3f}" for c in corr.columns)
        print(f"  {row}")
    print(f"{'='*60}")


def print_allocation_table(weights_scenarios: dict, portfolio_stats: dict) -> None:
    print(f"\n{'='*80}")
    print("  资金分配优化结果")
    print(f"{'='*80}")

    for scenario, weights in weights_scenarios.items():
        pstats = portfolio_stats.get(scenario, {})
        print(f"\n  【{scenario}】")
        print(f"    年化收益: {pstats.get('annual_return', 0)*100:.2f}%  "
              f"波动率: {pstats.get('annual_vol', 0)*100:.2f}%  "
              f"夏普: {pstats.get('sharpe', 0):.3f}  "
              f"MDD: {abs(pstats.get('max_drawdown', 0))*100:.2f}%")
        print(f"    分配权重:")
        for s, w in sorted(weights.items(), key=lambda x: -x[1]):
            bar_len = int(w * 40)
            bar = "█" * bar_len + "░" * (40 - bar_len)
            print(f"      {s:<22} {w*100:5.1f}% |{bar}|")

    print(f"\n  注：以上分析不含 VWAP_MES（仅9个月数据）")
    print(f"  VWAP_MES 建议配置: 加入后预估年化 +{VWAP_NOTE['assumed_corr']*5:.1f}% 提升（ρ≈{VWAP_NOTE['assumed_corr']:.1f}假设）")
    print(f"{'='*80}")


# =============================================================================
# 主函数
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="cc_quant_horse 策略组合相关性分析")
    parser.add_argument("--start",  default="2021-01-01", help="公共分析起始（默认 2021-01-01）")
    parser.add_argument("--end",    default="2025-01-01", help="公共分析截止（默认 2025-01-01）")
    parser.add_argument("--no-run", action="store_true",  help="不重新运行回测，直接加载已有 equity CSV")
    parser.add_argument("--results-dir", default="results/portfolio_analysis", help="输出目录")
    parser.add_argument("--config",      default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    parser.add_argument("--min-weight",  type=float, default=0.05, help="Markowitz 最小单策略权重")
    parser.add_argument("--max-weight",  type=float, default=0.50, help="Markowitz 最大单策略权重")
    parser.add_argument("--no-plot",     action="store_true",  help="跳过所有 matplotlib 图表（适合无 GUI 环境或 DLL 崩溃时）")
    args = parser.parse_args()

    results_dir = args.results_dir
    os.makedirs(results_dir, exist_ok=True)

    # ------------------------------------------------------------------
    # Step 1: 运行各策略或加载缓存
    # ------------------------------------------------------------------
    equity_series: dict[str, pd.Series] = {}   # id → 日频净值
    all_stats: list = []

    for cfg in STRATEGY_CONFIGS:
        csv_cache = os.path.join(results_dir, f"{cfg['id']}_equity_daily.csv")

        if args.no_run and os.path.exists(csv_cache):
            logger.info("[%s] 加载缓存: %s", cfg["label"], csv_cache)
            s = pd.read_csv(csv_cache, index_col=0, parse_dates=True).squeeze()
            equity_series[cfg["id"]] = s
            continue

        portfolio = run_single_strategy(cfg, args.config, args.risk_config)
        if portfolio is None:
            logger.warning("[%s] 跳过（数据不足或运行失败）", cfg["label"])
            continue

        curve  = portfolio.get_equity_curve()
        eq_ser = equity_curve_to_daily_series(curve)

        # VIX 策略线性缩放（1% → 2% 风险）
        if cfg["vix_scale"] != 1.0:
            scale = cfg["vix_scale"]
            initial = portfolio.initial_equity
            eq_ser = (eq_ser - initial) * scale + initial
            logger.info("[%s] 应用 %.1fx 缩放（1%%→%.0f%% 风险）",
                        cfg["label"], scale, scale)

        equity_series[cfg["id"]] = eq_ser

        # 保存缓存
        eq_ser.to_csv(csv_cache)
        logger.info("[%s] 缓存已保存: %s", cfg["label"], csv_cache)

        # 收集统计
        pf_stats = portfolio.get_performance_stats()
        years = (eq_ser.index[-1] - eq_ser.index[0]).days / 365.25 if len(eq_ser) > 1 else 1
        daily_rets = eq_ser.pct_change().dropna()
        vol = daily_rets.std() * np.sqrt(252)

        total_ret = (eq_ser.iloc[-1] - portfolio.initial_equity) / portfolio.initial_equity
        if cfg["vix_scale"] != 1.0:
            total_ret *= 1  # 已通过 eq_ser 修正

        ann_ret = (1 + total_ret) ** (1 / max(years, 0.01)) - 1
        sharpe  = (ann_ret - 0.05) / vol if vol > 0 else 0

        all_stats.append({
            "label":        cfg["label"],
            "id":           cfg["id"],
            "total_return": total_ret,
            "annual_return": ann_ret,
            "annual_vol":   vol,
            "sharpe":       sharpe,
            "max_drawdown": pf_stats.get("max_drawdown", 0),
            "n_trades":     pf_stats.get("total_trades", 0),
        })

    if not equity_series:
        logger.error("没有任何策略数据，请检查数据库或先运行回测")
        sys.exit(1)

    # ------------------------------------------------------------------
    # Step 2: 对齐到公共分析区间，计算日收益率
    # ------------------------------------------------------------------
    common_start = pd.Timestamp(args.start)
    common_end   = pd.Timestamp(args.end)

    daily_returns: dict[str, pd.Series] = {}
    for sid, eq in equity_series.items():
        # 截取公共区间
        eq_window = eq.loc[
            (eq.index >= common_start) & (eq.index <= common_end)
        ]
        if len(eq_window) < 30:
            logger.warning("[%s] 公共区间内数据不足（%d天），跳过相关性分析", sid, len(eq_window))
            continue
        daily_returns[sid] = equity_to_daily_returns(eq_window)

    if len(daily_returns) < 2:
        logger.error("可用策略 < 2，无法计算相关性矩阵")
        sys.exit(1)

    returns_df = pd.DataFrame(daily_returns).dropna(how="all")
    # 用 0 填充各策略未开市的天（无持仓 = 无盈亏）
    returns_df = returns_df.fillna(0)

    # 重命名列为可读 label
    id_to_label = {c["id"]: c["label"] for c in STRATEGY_CONFIGS}
    returns_df.columns = [id_to_label.get(c, c) for c in returns_df.columns]

    logger.info("公共分析区间: %s ~ %s，%d个策略，%d个交易日",
                args.start, args.end, len(returns_df.columns), len(returns_df))

    # ------------------------------------------------------------------
    # Step 3: 相关性分析
    # ------------------------------------------------------------------
    corr = compute_correlation(returns_df)
    print_correlation_table(corr)

    if not args.no_plot:
        corr_path = os.path.join(results_dir, "correlation_heatmap.png")
        plot_correlation_heatmap(corr, corr_path)

    # ------------------------------------------------------------------
    # Step 4: 均值-方差优化
    # ------------------------------------------------------------------
    n_strategies = len(returns_df.columns)
    eq_weights = {col: 1.0 / n_strategies for col in returns_df.columns}

    ms_result = markowitz_optimize(
        returns_df, target_return=None,
        min_weight=args.min_weight, max_weight=args.max_weight,
    )
    rp_weights = risk_parity_weights(returns_df)

    weights_scenarios = {
        "等权组合": eq_weights,
        "最大夏普": ms_result.get("weights", eq_weights),
        "风险平价": rp_weights,
    }

    # 各场景绩效统计
    portfolio_stats_out = {}
    for scenario, weights in weights_scenarios.items():
        combined = simulate_combined_portfolio(
            returns_df, weights, initial_equity=100_000)
        portfolio_stats_out[scenario] = compute_portfolio_stats(combined)

    print_strategy_stats_table(all_stats)
    print_allocation_table(weights_scenarios, portfolio_stats_out)

    # ------------------------------------------------------------------
    # Step 5: 有效前沿
    # ------------------------------------------------------------------
    logger.info("计算有效前沿（30个点）...")
    frontier_df = compute_efficient_frontier(
        returns_df, n_points=30,
        min_weight=args.min_weight, max_weight=args.max_weight,
    )

    # 各策略个别 (ret, vol) 位置
    mu_daily  = returns_df.mean() * 252
    vol_daily = returns_df.std() * np.sqrt(252)
    current_points = {
        col: (float(mu_daily[col]), float(vol_daily[col]))
        for col in returns_df.columns
    }

    if not args.no_plot:
        frontier_path = os.path.join(results_dir, "efficient_frontier.png")
        plot_efficient_frontier(frontier_df, current_points, frontier_path)

    # ------------------------------------------------------------------
    # Step 6: 可视化
    # ------------------------------------------------------------------
    if not args.no_plot:
        equity_plot_path = os.path.join(results_dir, "combined_equity.png")
        plot_combined_equity(
            returns_df, STRATEGY_CONFIGS, weights_scenarios,
            equity_plot_path,
        )

        alloc_path = os.path.join(results_dir, "allocation_comparison.png")
        plot_allocation_bar(weights_scenarios, alloc_path)

    # ------------------------------------------------------------------
    # Step 7: 保存汇总 CSV
    # ------------------------------------------------------------------
    # 相关性矩阵
    corr.to_csv(os.path.join(results_dir, "correlation_matrix.csv"))

    # 各场景权重
    weights_rows = []
    for scenario, weights in weights_scenarios.items():
        for s, w in weights.items():
            weights_rows.append({"scenario": scenario, "strategy": s, "weight": w})
    pd.DataFrame(weights_rows).to_csv(
        os.path.join(results_dir, "allocation_weights.csv"), index=False)

    # 组合绩效汇总
    perf_rows = []
    for scenario, pstats in portfolio_stats_out.items():
        perf_rows.append({"scenario": scenario, **pstats})
    pd.DataFrame(perf_rows).to_csv(
        os.path.join(results_dir, "portfolio_performance.csv"), index=False)

    # ------------------------------------------------------------------
    # 最终推荐
    # ------------------------------------------------------------------
    best_scenario = max(portfolio_stats_out, key=lambda s: portfolio_stats_out[s].get("sharpe", 0))
    best_stats    = portfolio_stats_out[best_scenario]

    print(f"\n{'='*80}")
    print(f"  【推荐方案：{best_scenario}】")
    print(f"  年化收益: {best_stats.get('annual_return', 0)*100:.2f}%  "
          f"波动率: {best_stats.get('annual_vol', 0)*100:.2f}%  "
          f"夏普: {best_stats.get('sharpe', 0):.3f}  "
          f"MDD: {abs(best_stats.get('max_drawdown', 0))*100:.2f}%")
    print(f"\n  权重分配（含 VWAP_MES 预留 10%，其余等比缩减）：")

    best_weights = weights_scenarios[best_scenario]
    vwap_alloc   = 0.10
    for s, w in sorted(best_weights.items(), key=lambda x: -x[1]):
        adjusted = w * (1 - vwap_alloc)
        print(f"    {s:<22} {w*100:5.1f}%  (加入VWAP后→ {adjusted*100:4.1f}%)")
    print(f"    {'VWAP MES（预留）':<22} {vwap_alloc*100:5.1f}%  （待足够历史数据后优化）")
    print(f"\n  输出文件目录: {results_dir}/")
    print(f"{'='*80}\n")


if __name__ == "__main__":
    main()
