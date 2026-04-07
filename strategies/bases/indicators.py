"""
strategies/bases/indicators.py — 共享指标函数库

无状态纯函数，所有机制基类和工厂策略共用。
输入：list[Bar] 或 list[float]
输出：计算结果（float / list / tuple）
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from core.events import Bar


def ema(prices: list[float], period: int) -> list[Optional[float]]:
    """指数移动平均。前 period-1 个值为 None。"""
    result: list[Optional[float]] = [None] * len(prices)
    if len(prices) < period:
        return result
    # 初始 SMA
    result[period - 1] = sum(prices[:period]) / period
    k = 2.0 / (period + 1)
    for i in range(period, len(prices)):
        result[i] = prices[i] * k + result[i - 1] * (1 - k)
    return result


def sma(prices: list[float], period: int) -> list[Optional[float]]:
    """简单移动平均。前 period-1 个值为 None。"""
    result: list[Optional[float]] = [None] * len(prices)
    if len(prices) < period:
        return result
    window_sum = sum(prices[:period])
    result[period - 1] = window_sum / period
    for i in range(period, len(prices)):
        window_sum += prices[i] - prices[i - period]
        result[i] = window_sum / period
    return result


def vwap(bars: list[Bar]) -> float:
    """当日累积 VWAP = sum(typical_price * volume) / sum(volume)"""
    cum_tp_vol = 0.0
    cum_vol = 0.0
    for b in bars:
        tp = (b.high + b.low + b.close) / 3.0
        cum_tp_vol += tp * b.volume
        cum_vol += b.volume
    return cum_tp_vol / cum_vol if cum_vol > 0 else 0.0


def vwap_std(bars: list[Bar]) -> tuple[float, float]:
    """返回 (VWAP, 标准差)。标准差 = sqrt(sum(vol*(tp-vwap)^2) / sum(vol))"""
    v = vwap(bars)
    cum_vol = 0.0
    cum_var = 0.0
    for b in bars:
        tp = (b.high + b.low + b.close) / 3.0
        cum_var += b.volume * (tp - v) ** 2
        cum_vol += b.volume
    std = (cum_var / cum_vol) ** 0.5 if cum_vol > 0 else 0.0
    return v, std


def atr(bars: list[Bar], period: int) -> float:
    """平均真实波幅（ATR）。返回最新值。"""
    if len(bars) < 2:
        return bars[0].range if bars else 0.0
    trs = []
    for i in range(1, len(bars)):
        tr = max(
            bars[i].high - bars[i].low,
            abs(bars[i].high - bars[i - 1].close),
            abs(bars[i].low - bars[i - 1].close),
        )
        trs.append(tr)
    if len(trs) < period:
        return sum(trs) / len(trs) if trs else 0.0
    # Wilder 平滑
    atr_val = sum(trs[:period]) / period
    for i in range(period, len(trs)):
        atr_val = (atr_val * (period - 1) + trs[i]) / period
    return atr_val


def bollinger_bands(
    prices: list[float], period: int, mult: float
) -> tuple[list[Optional[float]], list[Optional[float]], list[Optional[float]]]:
    """布林带。返回 (upper, mid, lower)。"""
    mid = sma(prices, period)
    upper: list[Optional[float]] = [None] * len(prices)
    lower: list[Optional[float]] = [None] * len(prices)
    for i in range(period - 1, len(prices)):
        window = prices[i - period + 1 : i + 1]
        m = mid[i]
        std = (sum((x - m) ** 2 for x in window) / period) ** 0.5
        upper[i] = m + mult * std
        lower[i] = m - mult * std
    return upper, mid, lower


def rsi(prices: list[float], period: int) -> float:
    """相对强弱指标（RSI）。返回最新值（0~100）。"""
    if len(prices) < period + 1:
        return 50.0
    gains, losses = 0.0, 0.0
    for i in range(1, period + 1):
        diff = prices[i] - prices[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(prices)):
        diff = prices[i] - prices[i - 1]
        if diff > 0:
            avg_gain = (avg_gain * (period - 1) + diff) / period
            avg_loss = (avg_loss * (period - 1)) / period
        else:
            avg_gain = (avg_gain * (period - 1)) / period
            avg_loss = (avg_loss * (period - 1) - diff) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def adx(bars: list[Bar], period: int) -> float:
    """平均趋向指标（ADX）。返回最新值。"""
    if len(bars) < period * 2:
        return 0.0
    plus_dm_list, minus_dm_list, tr_list = [], [], []
    for i in range(1, len(bars)):
        up = bars[i].high - bars[i - 1].high
        down = bars[i - 1].low - bars[i].low
        plus_dm_list.append(up if up > down and up > 0 else 0.0)
        minus_dm_list.append(down if down > up and down > 0 else 0.0)
        tr = max(bars[i].high - bars[i].low,
                 abs(bars[i].high - bars[i - 1].close),
                 abs(bars[i].low - bars[i - 1].close))
        tr_list.append(tr)
    # Wilder 平滑
    atr_val = sum(tr_list[:period]) / period
    plus_dm = sum(plus_dm_list[:period]) / period
    minus_dm = sum(minus_dm_list[:period]) / period
    dx_list = []
    for i in range(period, len(tr_list)):
        atr_val = (atr_val * (period - 1) + tr_list[i]) / period
        plus_dm = (plus_dm * (period - 1) + plus_dm_list[i]) / period
        minus_dm = (minus_dm * (period - 1) + minus_dm_list[i]) / period
        plus_di = (plus_dm / atr_val * 100) if atr_val > 0 else 0
        minus_di = (minus_dm / atr_val * 100) if atr_val > 0 else 0
        di_sum = plus_di + minus_di
        dx = abs(plus_di - minus_di) / di_sum * 100 if di_sum > 0 else 0
        dx_list.append(dx)
    if not dx_list:
        return 0.0
    adx_val = sum(dx_list[:period]) / min(period, len(dx_list))
    for i in range(period, len(dx_list)):
        adx_val = (adx_val * (period - 1) + dx_list[i]) / period
    return adx_val


def momentum(prices: list[float], period: int) -> float:
    """动量 = 当前价 / N期前价 - 1"""
    if len(prices) <= period:
        return 0.0
    return prices[-1] / prices[-period - 1] - 1.0 if prices[-period - 1] != 0 else 0.0


def opening_range(bars: list[Bar], minutes: int) -> tuple[float, float]:
    """开盘区间的高低点。bars 必须按时间排序，取前 N 分钟内的 bar。"""
    if not bars:
        return 0.0, 0.0
    start_ts = bars[0].timestamp
    or_high = -float("inf")
    or_low = float("inf")
    cutoff = start_ts + timedelta(minutes=minutes)
    for b in bars:
        if b.timestamp >= cutoff:
            break
        or_high = max(or_high, b.high)
        or_low = min(or_low, b.low)
    return or_high, or_low


def high_of_day(bars: list[Bar]) -> float:
    """日内最高价"""
    return max(b.high for b in bars) if bars else 0.0


def low_of_day(bars: list[Bar]) -> float:
    """日内最低价"""
    return min(b.low for b in bars) if bars else 0.0


def prev_day_high_low(bars: list[Bar]) -> tuple[float, float]:
    """前一个交易日的高低点。bars 应包含多日数据，按时间排序。"""
    if not bars:
        return 0.0, 0.0
    last_date = bars[-1].timestamp.date()
    prev_bars = [b for b in bars if b.timestamp.date() < last_date]
    if not prev_bars:
        return 0.0, 0.0
    prev_last_date = prev_bars[-1].timestamp.date()
    day_bars = [b for b in prev_bars if b.timestamp.date() == prev_last_date]
    return max(b.high for b in day_bars), min(b.low for b in day_bars)


def equal_levels(values: list[float], tolerance: float) -> list[float]:
    """检测重复出现的价格水平（等高/等低点）。tolerance 为相对容差。"""
    if not values:
        return []
    levels = []
    for i in range(len(values)):
        for j in range(i + 1, len(values)):
            if values[i] == 0:
                continue
            if abs(values[i] - values[j]) / values[i] <= tolerance:
                levels.append((values[i] + values[j]) / 2)
    return levels


def volume_ratio(bars: list[Bar], period: int) -> float:
    """当前 bar 成交量 / 前 N 根均量"""
    if len(bars) < period + 1:
        return 1.0
    avg = sum(b.volume for b in bars[-(period + 1):-1]) / period
    return bars[-1].volume / avg if avg > 0 else 1.0


def volume_spike(bars: list[Bar], period: int, threshold: float) -> bool:
    """成交量是否放量（> threshold × 均量）"""
    return volume_ratio(bars, period) > threshold


def stddev(values: list[float], period: int) -> float:
    """滚动标准差，返回最新值。"""
    if len(values) < period:
        return 0.0
    window = values[-period:]
    mean = sum(window) / period
    return (sum((x - mean) ** 2 for x in window) / period) ** 0.5


def atr_percentile(bars: list[Bar], atr_period: int, lookback: int) -> float:
    """当前 ATR 在历史 lookback 个 ATR 值中的百分位（0~1）。

    O(n) 单次遍历计算 ATR 序列，替代之前 O(n²) 的重复 atr() 调用。
    """
    if len(bars) < atr_period + lookback:
        return 0.5

    # 一次遍历计算所有 TR
    trs = []
    for i in range(1, len(bars)):
        tr = max(
            bars[i].high - bars[i].low,
            abs(bars[i].high - bars[i - 1].close),
            abs(bars[i].low - bars[i - 1].close),
        )
        trs.append(tr)

    if len(trs) < atr_period:
        return 0.5

    # Wilder 平滑计算 ATR 序列
    atr_val = sum(trs[:atr_period]) / atr_period
    atr_values = [atr_val]
    for i in range(atr_period, len(trs)):
        atr_val = (atr_val * (atr_period - 1) + trs[i]) / atr_period
        atr_values.append(atr_val)

    current = atr_values[-1]
    recent = atr_values[-lookback:] if len(atr_values) >= lookback else atr_values
    rank = sum(1 for v in recent if v <= current)
    return rank / len(recent)
