"""PreviewService 单元测试（预览服务回归）。
用轻量桩替代 DB / WorkdayService，验证核心业务规则。
无需真实 MySQL。
"""
from datetime import date
from decimal import Decimal

import pytest

from app.common.user_context import UserContext
from app.common.errors import ApiException, ErrorCode
from app.common.workday_calculator import HalfDay
from app.schemas import BalanceResponse, PreviewRequest
from app.services import leave_request_service as lrs_mod
from app.services.leave_request_service import LeaveRequestService


class FakeCalc:
    def __init__(self, days: Decimal, halves: list[HalfDay]):
        self.days = days
        self.halves = halves

    def list_workdays(self, start, sh, end, eh):
        return self.halves

    def count_workdays(self, start, sh, end, eh):
        return self.days


class FakeWorkdayService:
    def __init__(self, calc):
        self._calc = calc

    def calc(self):
        return self._calc


class FakeBalanceService:
    def __init__(self, available: Decimal):
        self.available = available

    def balance(self, conn, employee_id, year):
        return BalanceResponse(year=year, total=Decimal("10.0"), used=Decimal("0.0"),
                               frozen=Decimal("0.0"), available=self.available)


@pytest.fixture(autouse=True)
def context():
    UserContext.set(2)
    yield
    UserContext.clear()


def half_days():
    return [
        HalfDay(date.fromisoformat("2026-10-09"), "PM"),
        HalfDay(date.fromisoformat("2026-10-10"), "AM"),
        HalfDay(date.fromisoformat("2026-10-10"), "PM"),
        HalfDay(date.fromisoformat("2026-10-12"), "AM"),
    ]


def make_service(calc, balance, overlap=None):
    svc = LeaveRequestService.__new__(LeaveRequestService)
    svc._has_overlap = lambda *a, **k: overlap if overlap is not None else False
    old_ws, old_bs = lrs_mod.workday_service, lrs_mod.balance_service
    lrs_mod.workday_service = FakeWorkdayService(calc)
    lrs_mod.balance_service = balance
    return svc, old_ws, old_bs


def restore(old_ws, old_bs):
    lrs_mod.workday_service, lrs_mod.balance_service = old_ws, old_bs


def req(type_, s, sh, e, eh):
    return PreviewRequest(type=type_, startDate=s, startHalf=sh, endDate=e, endHalf=eh)


def test_normal_annual_is_submittable():
    svc, ws, bs = make_service(FakeCalc(Decimal("2.0"), half_days()),
                               FakeBalanceService(Decimal("10.0")))
    try:
        r = svc.preview(None, req("ANNUAL", "2026-10-09", "PM", "2026-10-12", "AM"))
        assert r.days == 2.0
        assert len(r.workdays) == 4
        assert r.available == 10.0
        assert r.submittable is True
        assert r.reasons == []
    finally:
        restore(ws, bs)


def test_no_workday_reason():
    svc, ws, bs = make_service(FakeCalc(Decimal("0.0"), []),
                               FakeBalanceService(Decimal("10.0")))
    try:
        r = svc.preview(None, req("ANNUAL", "2026-10-01", "AM", "2026-10-07", "PM"))
        assert r.days == 0.0
        assert "NO_WORKDAY" in r.reasons
        assert r.submittable is False
    finally:
        restore(ws, bs)


def test_cross_year_only_for_annual():
    svc, ws, bs = make_service(FakeCalc(Decimal("1.0"), half_days()[:2]),
                               FakeBalanceService(Decimal("10.0")))
    try:
        r = svc.preview(None, req("ANNUAL", "2026-12-31", "AM", "2027-01-01", "AM"))
        assert "CROSS_YEAR" in r.reasons
        p = svc.preview(None, req("PERSONAL", "2026-12-31", "AM", "2027-01-01", "AM"))
        assert "CROSS_YEAR" not in p.reasons
    finally:
        restore(ws, bs)


def test_insufficient_balance_only_for_annual():
    svc, ws, bs = make_service(FakeCalc(Decimal("4.0"), half_days()),
                               FakeBalanceService(Decimal("2.0")))
    try:
        r = svc.preview(None, req("ANNUAL", "2026-10-12", "AM", "2026-10-15", "PM"))
        assert "INSUFFICIENT_BALANCE" in r.reasons
        p = svc.preview(None, req("PERSONAL", "2026-10-12", "AM", "2026-10-15", "PM"))
        assert "INSUFFICIENT_BALANCE" not in p.reasons
    finally:
        restore(ws, bs)


def test_overlap_by_half_days():
    svc, ws, bs = make_service(FakeCalc(Decimal("2.0"), half_days()),
                               FakeBalanceService(Decimal("10.0")), overlap=True)
    try:
        r = svc.preview(None, req("ANNUAL", "2026-10-09", "PM", "2026-10-12", "AM"))
        assert "OVERLAP" in r.reasons
    finally:
        restore(ws, bs)


def test_invalid_type_returns_validation_error():
    svc, ws, bs = make_service(FakeCalc(Decimal("2.0"), half_days()),
                               FakeBalanceService(Decimal("10.0")))
    try:
        with pytest.raises(ApiException) as ei:
            svc.preview(None, req(None, "2026-10-09", "PM", "2026-10-12", "AM"))
        assert ei.value.error_code is ErrorCode.VALIDATION_ERROR
    finally:
        restore(ws, bs)


def test_invalid_range_returns_validation_error():
    class BadCalc(FakeCalc):
        def list_workdays(self, *a):
            raise ValueError("invalid range")
    svc, ws, bs = make_service(BadCalc(Decimal("2.0"), []),
                               FakeBalanceService(Decimal("10.0")))
    try:
        with pytest.raises(ApiException) as ei:
            svc.preview(None, req("ANNUAL", "2026-10-14", "PM", "2026-10-14", "AM"))
        assert ei.value.error_code is ErrorCode.VALIDATION_ERROR
        assert ei.value.message == "invalid range"
    finally:
        restore(ws, bs)
