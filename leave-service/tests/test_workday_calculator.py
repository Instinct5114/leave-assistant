"""WorkdayCalculator 回归测试（工作日组件回归）。
用例设计原则：每个缺陷至少一个「修复前必红」的用例。
"""
from datetime import date
from decimal import Decimal

import pytest

from app.common.workday_calculator import HolidayRow, WorkdayCalculator

# 与 holiday.csv 完全一致的 2026 年配置
HOLIDAYS = [
    ("2026-01-01", "HOLIDAY"), ("2026-02-14", "WORKDAY"),
    ("2026-02-16", "HOLIDAY"), ("2026-02-17", "HOLIDAY"),
    ("2026-02-18", "HOLIDAY"), ("2026-02-19", "HOLIDAY"),
    ("2026-02-20", "HOLIDAY"), ("2026-02-28", "WORKDAY"),
    ("2026-04-06", "HOLIDAY"), ("2026-05-01", "HOLIDAY"),
    ("2026-06-19", "HOLIDAY"), ("2026-09-25", "HOLIDAY"),
    ("2026-09-27", "WORKDAY"), ("2026-10-01", "HOLIDAY"),
    ("2026-10-02", "HOLIDAY"), ("2026-10-05", "HOLIDAY"),
    ("2026-10-06", "HOLIDAY"), ("2026-10-07", "HOLIDAY"),
    ("2026-10-10", "WORKDAY"), ("2027-01-01", "HOLIDAY"),
]


@pytest.fixture
def calc():
    c = WorkdayCalculator()
    c.load_holidays([HolidayRow(date.fromisoformat(d), t) for d, t in HOLIDAYS])
    return c


def days(calc, start, sh, end, eh):
    return calc.count_workdays(date.fromisoformat(start), sh, date.fromisoformat(end), eh)


# 缺陷①
def test_holiday_not_counted(calc):
    assert calc.is_workday(date.fromisoformat("2026-01-01")) is False
    assert days(calc, "2026-01-01", "AM", "2026-01-01", "PM") == Decimal("0.0")


def test_holiday_key_padding(calc):
    assert calc.is_workday(date.fromisoformat("2026-05-01")) is False
    assert calc.is_workday(date.fromisoformat("2026-04-06")) is False
    assert calc.holiday_type_of(date.fromisoformat("2026-06-19")) == "HOLIDAY"


# 缺陷④
def test_half_day_both_ends(calc):
    assert days(calc, "2026-10-14", "PM", "2026-10-16", "AM") == Decimal("2.0")


def test_same_day_halves(calc):
    assert days(calc, "2026-10-14", "AM", "2026-10-14", "AM") == Decimal("0.5")
    assert days(calc, "2026-10-14", "AM", "2026-10-14", "PM") == Decimal("1.0")
    assert days(calc, "2026-10-14", "PM", "2026-10-14", "PM") == Decimal("0.5")


def test_last_day_afternoon_excluded(calc):
    assert days(calc, "2026-10-12", "AM", "2026-10-13", "AM") == Decimal("1.5")


def test_start_from_afternoon_with_makeup_workday(calc):
    assert days(calc, "2026-10-09", "PM", "2026-10-12", "AM") == Decimal("2.0")


# 缺陷③
def test_national_day_week(calc):
    assert days(calc, "2026-10-01", "AM", "2026-10-07", "PM") == Decimal("0.0")


def test_makeup_workdays(calc):
    assert calc.is_workday(date.fromisoformat("2026-02-14")) is True
    assert calc.is_workday(date.fromisoformat("2026-10-10")) is True
    assert calc.is_workday(date.fromisoformat("2026-09-27")) is True
    assert days(calc, "2026-02-14", "AM", "2026-02-14", "PM") == Decimal("1.0")


def test_friday_plus_saturday_makeup(calc):
    assert days(calc, "2026-02-13", "AM", "2026-02-14", "PM") == Decimal("2.0")


# 跨年
def test_cross_year(calc):
    assert days(calc, "2026-12-31", "AM", "2027-01-04", "PM") == Decimal("2.0")


def test_cross_year_half_day(calc):
    assert days(calc, "2026-12-31", "PM", "2027-01-04", "AM") == Decimal("1.0")


# 非法入参
def test_invalid_range(calc):
    with pytest.raises(ValueError):
        days(calc, "2026-10-16", "AM", "2026-10-14", "PM")


def test_same_day_pm_to_am(calc):
    with pytest.raises(ValueError):
        days(calc, "2026-10-14", "PM", "2026-10-14", "AM")


def test_invalid_half(calc):
    with pytest.raises(ValueError):
        days(calc, "2026-10-14", "XX", "2026-10-15", "AM")
    with pytest.raises(ValueError):
        calc.count_workdays(None, "AM", date.fromisoformat("2026-10-15"), "AM")


# 年假折算
def test_quota_first_year(calc):
    assert calc.annual_quota(date.fromisoformat("2026-07-15"), 5, 2026) == Decimal("2.0")


def test_quota_full_year(calc):
    assert calc.annual_quota(date.fromisoformat("2026-01-01"), 5, 2026) == Decimal("5.0")


def test_quota_other_years(calc):
    assert calc.annual_quota(date.fromisoformat("2019-04-01"), 15, 2026) == Decimal("15.0")
    assert calc.annual_quota(date.fromisoformat("2026-07-15"), 5, 2025) == Decimal("0.0")


def test_quota_null_hire_date(calc):
    with pytest.raises(ValueError):
        calc.annual_quota(None, 5, 2026)


def test_quota_always_half_step(calc):
    for month in range(1, 13):
        q = calc.annual_quota(date(2026, month, 15), 7, 2026)
        assert q % Decimal("0.5") == 0, f"月份 {month} 的额度 {q} 不是 0.5 的整数倍"
