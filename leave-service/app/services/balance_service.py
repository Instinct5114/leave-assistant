"""BalanceService：年假余额。

total 永远由 WorkdayCalculator 实时折算；库里只保存 used/frozen 两个计数器。
"""
from __future__ import annotations

from decimal import Decimal

from ..common.decimal_util import set_scale, Q1

from sqlalchemy.engine import Connection

from ..common.errors import ApiException, ErrorCode
from ..mappers import quota_mapper, quota_insert_if_absent
from ..schemas import BalanceResponse
from ..common.timeutil import now_local
from .employee_service import employee_service
from .workday_service import workday_service

ZERO = Decimal("0.0")


class BalanceService:
    def balance(self, conn: Connection, employee_id: int, year_param: int | None) -> BalanceResponse:
        # 对应 LocalDate.now()（JVM 默认时区 Asia/Shanghai）
        year = now_local().year if year_param is None else year_param
        if year < 2000 or year > 2100:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "year 取值不合法")
        employee = employee_service.require_by_id(conn, employee_id)
        quota = self.get_or_create(conn, employee_id, year)

        total = workday_service.calc().annual_quota(
            employee["hireDate"], int(employee["annualBaseDays"]), year
        )
        total = set_scale(total, Q1)
        used = set_scale(quota.get("usedDays") if quota.get("usedDays") is not None else ZERO, Q1)
        frozen = set_scale(quota.get("frozenDays") if quota.get("frozenDays") is not None else ZERO, Q1)
        available = set_scale(total - used - frozen, Q1)

        return BalanceResponse(year=year, total=total, used=used, frozen=frozen, available=available)

    def get_or_create(self, conn: Connection, employee_id: int, year: int) -> dict:
        quota = self.find(conn, employee_id, year)
        if quota is not None:
            return quota
        from sqlalchemy.exc import IntegrityError
        from ..common.timeutil import now_local
        now = now_local()
        fresh = {
            "employeeId": employee_id,
            "year": year,
            "usedDays": ZERO,
            "frozenDays": ZERO,
            "createdAt": now,
            "updatedAt": now,
        }
        try:
            # 插入零账行，靠唯一键冲突兜底并发；用 SAVEPOINT 隔离，
            # 冲突后外层事务仍可继续查询。
            with conn.begin_nested():
                quota_mapper.insert(conn, fresh)
            return fresh
        except IntegrityError:
            found = self.find(conn, employee_id, year)
            if found is None:
                # 兜底：显式 INSERT IGNORE 后再查（覆盖并发首访）
                quota_insert_if_absent(conn, employee_id, year)
                found = self.find(conn, employee_id, year)
            return found

    def find(self, conn: Connection, employee_id: int, year: int) -> dict | None:
        return quota_mapper.select_one(conn, {"employeeId": employee_id, "year": year})


balance_service = BalanceService()
