"""DebugController：/api/dev/workdays、/api/dev/calendar（需鉴权，对应 /api/** 拦截）。"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Header, Query
from sqlalchemy import text

from ..auth import authenticate, clear_context
from ..common.timeutil import format_date
from ..database import unit_of_work
from ..schemas import DayView, DebugHalfDayView, WorkdayResult
from ..services.workday_service import workday_service

router = APIRouter(prefix="/api/dev", tags=["调试：工作日计算"])


@router.get("/workdays", response_model=WorkdayResult)
def workdays(
    start: str = Query(...),
    end: str = Query(...),
    startHalf: str = Query(default="AM"),
    endHalf: str = Query(default="PM"),
    authorization: str | None = Header(default=None),
) -> WorkdayResult:
    authenticate(authorization)
    try:
        s = date.fromisoformat(start)
        e = date.fromisoformat(end)
        calc = workday_service.calc()
        with unit_of_work() as conn:
            holiday_names = {
                row._mapping["work_date"]: row._mapping["name"]
                for row in conn.execute(text("SELECT work_date, name FROM holiday"))
            }
        views = []
        for h in calc.list_workdays(s, startHalf, e, endHalf):
            views.append(DebugHalfDayView(
                date=h.date.isoformat(),
                half=h.half,
                weekday=h.date.strftime("%A").upper(),
                holidayType=calc.holiday_type_of(h.date),
                holidayName=holiday_names.get(h.date),
            ))
        return WorkdayResult(
            startDate=start,
            startHalf=startHalf.upper(),
            endDate=end,
            endHalf=endHalf.upper(),
            days=calc.count_workdays(s, startHalf, e, endHalf),
            halfDayCount=len(views),
            workdays=views,
        )
    finally:
        clear_context()


@router.get("/calendar", response_model=list[DayView])
def calendar(
    month: str = Query(...),
    authorization: str | None = Header(default=None),
) -> list[DayView]:
    authenticate(authorization)
    try:
        # 严格校验：严格 yyyy-MM（年份4位、月份两位补零），
        # 非法格式抛异常（由全局异常处理器转为 500）
        if (len(month) != 7 or month[4] != "-" or not month[:4].isdigit()
                or not month[5:7].isdigit() or not (1 <= int(month[5:7]) <= 12)):
            raise ValueError("invalid month: " + str(month))
        y, mo = int(month[:4]), int(month[5:7])
        calc = workday_service.calc()
        with unit_of_work() as conn:
            holiday_names = {
                row._mapping["work_date"]: row._mapping["name"]
                for row in conn.execute(text("SELECT work_date, name FROM holiday"))
            }
        import calendar as cal
        result = []
        for d in range(1, cal.monthrange(y, mo)[1] + 1):
            day = date(y, mo, d)
            result.append(DayView(
                date=day.isoformat(),
                weekday=day.strftime("%A").upper(),
                workday=calc.is_workday(day),
                holidayType=calc.holiday_type_of(day),
                holidayName=holiday_names.get(day),
            ))
        return result
    finally:
        clear_context()
