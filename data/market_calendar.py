"""
data/market_calendar.py — 美股/CME 期货市场日历

提供交易日判断、半日交易检测、提前收盘时间查询。
不依赖外部库，内置 CME 期货主要节假日规则。

CME 期货（ES/MES）交易时间：
  - 常规交易时段（RTH）：周一至周五 9:30-16:00 ET
  - 电子盘（Globex）：几乎 24 小时（周日 18:00 ET 开盘）
  - 节假日全天休市或提前收盘

用法：
    from data.market_calendar import MarketCalendar
    cal = MarketCalendar()
    cal.is_trading_day(date(2026, 12, 25))  # False (Christmas)
    cal.get_early_close(date(2026, 11, 27)) # time(13, 0) (Black Friday)
"""
from __future__ import annotations

import logging
from datetime import date, time as dtime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """
    计算某月第 n 个星期几的日期。
    weekday: 0=Monday ... 6=Sunday
    n: 1=第一个, 2=第二个, ...
    """
    first = date(year, month, 1)
    # 该月第一个目标 weekday 的日期
    offset = (weekday - first.weekday()) % 7
    first_target = first + timedelta(days=offset)
    return first_target + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """计算某月最后一个星期几的日期"""
    # 从下月1号往前找
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    last_day = next_month_first - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _easter(year: int) -> date:
    """计算复活节日期（Anonymous Gregorian algorithm）"""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


class MarketCalendar:
    """
    美股/CME 期货市场日历。

    覆盖的节假日（NYSE + CME 共同休市日）：
      - New Year's Day (1/1, 周末顺延)
      - Martin Luther King Jr. Day (1月第3个周一)
      - Presidents' Day (2月第3个周一)
      - Good Friday (复活节前的周五)
      - Memorial Day (5月最后一个周一)
      - Juneteenth (6/19, 周末顺延)
      - Independence Day (7/4, 周末顺延)
      - Labor Day (9月第1个周一)
      - Thanksgiving Day (11月第4个周四)
      - Christmas Day (12/25, 周末顺延)

    半日交易（提前收盘）：
      - Thanksgiving 前一天：13:00 ET 收盘
      - Christmas Eve (12/24)：13:00 ET 收盘（若为工作日）
      - Independence Day 前一天（7/3）：13:00 ET 收盘（若为工作日）
    """

    # 提前收盘时间
    EARLY_CLOSE_TIME = dtime(13, 0)  # 13:00 ET

    def __init__(self) -> None:
        # 缓存已计算的年份 {year: {holidays set, early_closes dict}}
        self._cache: dict[int, dict] = {}

    def _ensure_year(self, year: int) -> None:
        """计算并缓存指定年份的节假日和半日交易日"""
        if year in self._cache:
            return

        holidays: set[date] = set()
        early_closes: dict[date, dtime] = {}

        # --- 固定日期（周末顺延） ---
        def observe(d: date) -> date:
            if d.weekday() == 5:   # Saturday → Friday
                return d - timedelta(days=1)
            elif d.weekday() == 6:  # Sunday → Monday
                return d + timedelta(days=1)
            return d

        # New Year's Day
        holidays.add(observe(date(year, 1, 1)))
        # Juneteenth
        holidays.add(observe(date(year, 6, 19)))
        # Independence Day
        july4 = observe(date(year, 7, 4))
        holidays.add(july4)
        # Christmas
        christmas = observe(date(year, 12, 25))
        holidays.add(christmas)

        # --- 浮动日期 ---
        # MLK Day: 1月第3个周一
        holidays.add(_nth_weekday(year, 1, 0, 3))
        # Presidents' Day: 2月第3个周一
        holidays.add(_nth_weekday(year, 2, 0, 3))
        # Good Friday: 复活节前的周五
        holidays.add(_easter(year) - timedelta(days=2))
        # Memorial Day: 5月最后一个周一
        holidays.add(_last_weekday(year, 5, 0))
        # Labor Day: 9月第1个周一
        holidays.add(_nth_weekday(year, 9, 0, 1))
        # Thanksgiving: 11月第4个周四
        thanksgiving = _nth_weekday(year, 11, 3, 4)
        holidays.add(thanksgiving)

        # --- 半日交易 ---
        # Thanksgiving 前一天
        day_before_thanksgiving = thanksgiving - timedelta(days=1)
        if day_before_thanksgiving.weekday() < 5:
            early_closes[day_before_thanksgiving] = self.EARLY_CLOSE_TIME

        # Christmas Eve (12/24) — 若为工作日且不是周末
        christmas_eve = date(year, 12, 24)
        if christmas_eve.weekday() < 5 and christmas_eve not in holidays:
            early_closes[christmas_eve] = self.EARLY_CLOSE_TIME

        # Independence Day 前一天 (7/3) — 若为工作日
        july3 = date(year, 7, 3)
        if july3.weekday() < 5 and july3 not in holidays:
            early_closes[july3] = self.EARLY_CLOSE_TIME

        self._cache[year] = {
            "holidays": holidays,
            "early_closes": early_closes,
        }

    def is_trading_day(self, d: date) -> bool:
        """
        判断指定日期是否为交易日。

        Returns:
            True = 交易日（含半日），False = 休市
        """
        # 周末
        if d.weekday() >= 5:
            return False

        self._ensure_year(d.year)
        return d not in self._cache[d.year]["holidays"]

    def is_early_close(self, d: date) -> bool:
        """判断是否为提前收盘日"""
        self._ensure_year(d.year)
        return d in self._cache[d.year]["early_closes"]

    def get_early_close_time(self, d: date) -> Optional[dtime]:
        """
        获取提前收盘时间（ET）。

        Returns:
            dtime 对象（如 13:00）或 None（非半日交易日）
        """
        self._ensure_year(d.year)
        return self._cache[d.year]["early_closes"].get(d)

    def get_holidays(self, year: int) -> list[date]:
        """获取指定年份所有节假日（排序）"""
        self._ensure_year(year)
        return sorted(self._cache[year]["holidays"])

    def get_early_close_days(self, year: int) -> list[date]:
        """获取指定年份所有半日交易日（排序）"""
        self._ensure_year(year)
        return sorted(self._cache[year]["early_closes"].keys())

    def next_trading_day(self, d: date) -> date:
        """获取下一个交易日"""
        current = d + timedelta(days=1)
        while not self.is_trading_day(current):
            current += timedelta(days=1)
        return current
