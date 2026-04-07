"""
risk/position_sizer.py — 仓位计算器

基于固定比例风险法（Fixed Fractional）计算合约手数。
迁移并规范化自旧系统 common/risk.py 的 size_by_risk() 函数。

公式：
    risk_budget   = equity × risk_pct
    stop_ticks    = stop_distance / tick_size
    cost_per_ct   = stop_ticks × tick_value + roundtrip_cost
    quantity      = floor(risk_budget / cost_per_ct)
    quantity      = clamp(quantity, min_qty, max_qty)
"""
from __future__ import annotations


def size_by_risk(
    equity: float,
    risk_pct: float,
    stop_distance: float,
    tick_size: float,
    tick_value: float,
    commission_per_side: float,
    slippage_ticks_per_side: int,
    min_qty: int = 1,
    max_qty: int = 10,
) -> int:
    """
    计算风险调整后的合约手数。

    Args:
        equity:                  当前账户净值（USD）
        risk_pct:                单笔风险比例，例 0.005 = 0.5%
        stop_distance:           入场价与止损价的距离（点数）
        tick_size:               合约最小跳动，例 MES=0.25
        tick_value:              每跳价值（USD），例 MES=1.25
        commission_per_side:     单边手续费（USD/手），例 2.05
        slippage_ticks_per_side: 单边滑点（跳数），例 1
        min_qty:                 最小手数（默认 1）
        max_qty:                 最大手数（默认 10）

    Returns:
        合约手数（int），0 表示不满足开仓条件
    """
    if stop_distance <= 0:
        return 0

    risk_budget  = equity * risk_pct
    roundtrip    = (commission_per_side * 2) + (slippage_ticks_per_side * tick_value * 2)
    stop_ticks   = max(1.0, stop_distance / tick_size)
    cost_per_ct  = stop_ticks * tick_value + roundtrip

    if cost_per_ct <= 0:
        return 0

    qty = int(risk_budget // cost_per_ct)
    if qty <= 0:
        return 0
    return max(min_qty, min(max_qty, qty))


def size_fixed(
    quantity: int,
    min_qty: int = 1,
    max_qty: int = 10,
) -> int:
    """固定手数（不使用风险计算，测试或特殊策略用）"""
    return max(min_qty, min(max_qty, quantity))
