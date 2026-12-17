"""StatsService：A8 月度统计。

数据只来自 leave_request_day 明细；仅主管可查。
原样保留 N+1 查询（byDepartment 对每个部门逐员工查余额）。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from ..common.decimal_util import set_scale, Q1

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..common.user_context import UserContext
from ..common.errors import ApiException, ErrorCode
from ..schemas import StatsResponse
from .balance_service import balance_service
from .employee_service import employee_service


class StatsService:
    def stats(self, conn: Connection, month: str | None, group_by: str | None) -> list[StatsResponse]:
        me = UserContext.get_employee_id()
        subordinates = employee_service.count_subordinates(conn, me)
        if subordinates == 0:
            raise ApiException(ErrorCode.FORBIDDEN)
        ym = self._parse_month(month)
        dimension = "" if group_by is None else group_by.strip().lower()
        if dimension not in ("department", "employee"):
            raise ApiException(ErrorCode.VALIDATION_ERROR, "groupBy 只能是 department 或 employee")
        first = date(ym[0], ym[1], 1)
        last = self._end_of_month(ym[0], ym[1])
        if dimension == "department":
            return self._by_department(conn, first, last, ym[0])
        return self._by_employee(conn, first, last, ym[0])

    def _by_department(self, conn: Connection, first: date, last: date, year: int) -> list[StatsResponse]:
        sql = (
            "SELECT d.id AS statKey, d.name AS name, "
            "COALESCE(SUM(CASE WHEN r.type='ANNUAL' THEN 0.5 ELSE 0 END),0) AS annualDays, "
            "COALESCE(SUM(CASE WHEN r.type='PERSONAL' THEN 0.5 ELSE 0 END),0) AS personalDays "
            "FROM department d "
            "LEFT JOIN employee e ON e.department_id = d.id "
            "LEFT JOIN leave_request_day rd ON rd.employee_id = e.id "
            " AND rd.work_date BETWEEN :first AND :last "
            "LEFT JOIN leave_request r ON r.id = rd.request_id AND r.status='APPROVED' "
            "GROUP BY d.id, d.name ORDER BY d.id"
        )
        rows = conn.execute(text(sql), {"first": first, "last": last}).fetchall()
        out: list[StatsResponse] = []
        for row in rows:
            m = row._mapping
            remaining = Decimal("0.0")
            # N+1：逐部门 -> 逐员工查余额（原样保留）
            for e in employee_service.find_by_department_id(conn, int(m["statKey"])):
                remaining += balance_service.balance(conn, e["id"], year).available
            out.append(StatsResponse(
                key=str(m["statKey"]), name=m["name"],
                annualDays=self._scale1(m["annualDays"]),
                personalDays=self._scale1(m["personalDays"]),
                remainingAnnual=self._scale1(remaining),
            ))
        return out

    def _by_employee(self, conn: Connection, first: date, last: date, year: int) -> list[StatsResponse]:
        sql = (
            "SELECT e.id AS statKey, e.name AS name, "
            "COALESCE(SUM(CASE WHEN r.type='ANNUAL' THEN 0.5 ELSE 0 END),0) AS annualDays, "
            "COALESCE(SUM(CASE WHEN r.type='PERSONAL' THEN 0.5 ELSE 0 END),0) AS personalDays "
            "FROM employee e "
            "LEFT JOIN leave_request_day rd ON rd.employee_id = e.id "
            " AND rd.work_date BETWEEN :first AND :last "
            "LEFT JOIN leave_request r ON r.id = rd.request_id AND r.status='APPROVED' "
            "GROUP BY e.id, e.name ORDER BY e.id"
        )
        rows = conn.execute(text(sql), {"first": first, "last": last}).fetchall()
        out: list[StatsResponse] = []
        for row in rows:
            m = row._mapping
            b = balance_service.balance(conn, int(m["statKey"]), year)
            out.append(StatsResponse(
                key=str(m["statKey"]), name=m["name"],
                annualDays=self._scale1(m["annualDays"]),
                personalDays=self._scale1(m["personalDays"]),
                remainingAnnual=b.available,
            ))
        return out

    @staticmethod
    def _parse_month(month: str | None) -> tuple[int, int]:
        if month is None or not month.strip():
            raise ApiException(ErrorCode.VALIDATION_ERROR, "month 不能为空")
        try:
            # 严格校验：严格 yyyy-MM（年份4位、月份两位补零）
            s = month.strip()
            if len(s) != 7 or s[4] != "-" or not s[:4].isdigit() or not s[5:7].isdigit():
                raise ValueError
            y, mo = int(s[:4]), int(s[5:7])
            if not (1 <= mo <= 12):
                raise ValueError
            return y, mo
        except Exception:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "month 格式必须是 yyyy-MM")

    @staticmethod
    def _end_of_month(year: int, month: int) -> date:
        if month == 12:
            return date(year, 12, 31)
        return date(year, month + 1, 1).fromordinal(
            date(year, month + 1, 1).toordinal() - 1
        )

    @staticmethod
    def _scale1(value) -> Decimal:
        if value is None:
            return Decimal("0.0")
        if not isinstance(value, Decimal):
            value = Decimal(str(value))
        return set_scale(value, Q1)


stats_service = StatsService()
