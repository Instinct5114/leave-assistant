"""工作日计算组件（HR 系统公共组件）。

职责：
  1. 判断某天是否工作日（周末、节假日、调休补班）
  2. 计算请假区间内的工作日天数（支持半天）
  3. 计算入职当年按在职天数折算的年假额度

实现上注意的 6 个要点（均有回归用例覆盖）：
 ① key 统一 ISO yyyy-MM-dd  ② 线程安全容器  ③ 入参校验
 ④ 按半天语义裁剪首尾  ⑤ 空值/非法参数保护  ⑥ 统一保留 1 位小数
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN

from .decimal_util import set_scale, Q1
from typing import Iterable

AM = "AM"
PM = "PM"
TYPE_HOLIDAY = "HOLIDAY"
TYPE_WORKDAY = "WORKDAY"


@dataclass(frozen=True)
class HolidayRow:
    date: date
    type: str


@dataclass(frozen=True)
class HalfDay:
    date: date
    half: str

    def __str__(self) -> str:
        return f"{self.date} {self.half}"


class WorkdayCalculator:
    def __init__(self) -> None:
        # 修复②：启动加载后多线程只读，用字典（CPython GIL + 只读，语义等价 ConcurrentHashMap）
        self._holiday_types: dict[str, str] = {}

    def load_holidays(self, rows: Iterable[HolidayRow] | None) -> None:
        if rows is None:
            return
        for row in rows:
            if row is None or row.date is None or row.type is None:
                continue
            t = row.type.strip().upper()
            if t not in (TYPE_HOLIDAY, TYPE_WORKDAY):
                continue
            # 修复①：存与取用同一个 key()（ISO yyyy-MM-dd）
            self._holiday_types[self._key(row.date)] = t

    def clear_holidays(self) -> None:
        self._holiday_types.clear()

    def loaded_holiday_count(self) -> int:
        return len(self._holiday_types)

    def is_workday(self, day: date | None) -> bool:
        if day is None:
            return False
        t = self._holiday_types.get(self._key(day))
        if t == TYPE_HOLIDAY:
            return False
        if t == TYPE_WORKDAY:
            return True
        # Python weekday(): Monday=0 ... Sunday=6
        return day.weekday() < 5

    def holiday_type_of(self, day: date | None) -> str | None:
        return None if day is None else self._holiday_types.get(self._key(day))

    def list_workdays(self, start: date, start_half: str, end: date, end_half: str) -> list[HalfDay]:
        # 修复③：入参校验
        if start is None or end is None:
            raise ValueError("start/end 不能为空")
        sh = self._normalize_half(start_half, "startHalf")
        eh = self._normalize_half(end_half, "endHalf")
        if end < start:
            raise ValueError("invalid range")
        # 同一天 PM->AM 等价于「结束早于开始」，非法区间而不是 0 天
        if start == end and sh == PM and eh == AM:
            raise ValueError("invalid range")

        result: list[HalfDay] = []
        d = start
        while d <= end:
            if not self.is_workday(d):
                d += timedelta(days=1)
                continue
            # 修复④：按半天语义裁剪首尾
            if d > start or sh == AM:
                result.append(HalfDay(d, AM))
            if d < end or eh == PM:
                result.append(HalfDay(d, PM))
            d += timedelta(days=1)
        return result

    def count_workdays(self, start: date, start_half: str, end: date, end_half: str) -> Decimal:
        halves = self.list_workdays(start, start_half, end, end_half)
        # BigDecimal.valueOf(n).divide(2, 1, UNNECESSARY)
        return set_scale(Decimal(len(halves)) / Decimal(2), Q1)

    def annual_quota(self, hire_date: date | None, base_days: int, year: int) -> Decimal:
        # 修复⑤：空值与非法参数保护
        if hire_date is None:
            raise ValueError("hireDate 不能为空")
        if base_days < 0:
            raise ValueError(f"baseDays 不能为负数: {base_days}")
        if hire_date.year < year:
            return set_scale(Decimal(base_days), Q1)
        if hire_date.year > year:
            return set_scale(Decimal(0), Q1)

        year_end = date(year, 12, 31)
        days_employed = (year_end - hire_date).days + 1
        quota = (
            Decimal(base_days) * Decimal(days_employed) / Decimal(self._days_in_year(year))
        ).quantize(Decimal("0.0000000001"), rounding=ROUND_DOWN)  # divide(..., 10, DOWN)
        # 向下取整到 0.5：先乘 2 向下取整，再除以 2
        halves = (quota * 2).quantize(Decimal("1"), rounding=ROUND_DOWN)
        # 修复⑥：统一保留 1 位小数
        return set_scale(halves / 2, Q1)

    @staticmethod
    def _normalize_half(half: str | None, field: str) -> str:
        if half is None:
            raise ValueError(f"{field} 不能为空")
        v = half.strip().upper()
        if v not in (AM, PM):
            raise ValueError(f"{field} 只能是 AM 或 PM，实际: {half}")
        return v

    @staticmethod
    def _key(d: date) -> str:
        return d.isoformat()  # yyyy-MM-dd，含补零

    @staticmethod
    def _days_in_year(year: int) -> int:
        return 366 if calendar.isleap(year) else 365
