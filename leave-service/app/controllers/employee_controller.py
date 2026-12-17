"""EmployeeController：/api/me、/api/leave-balance、/api/health。"""
from __future__ import annotations

from fastapi import APIRouter, Header, Query

from ..auth import authenticate, clear_context
from ..common.user_context import UserContext
from ..database import unit_of_work
from ..schemas import BalanceResponse, MeResponse
from ..services.balance_service import balance_service
from ..services.employee_service import employee_service

router = APIRouter(tags=["员工与余额"])


@router.get("/api/me", response_model=MeResponse)
def me(authorization: str | None = Header(default=None)) -> MeResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return employee_service.me(conn, UserContext.get_employee_id())
    finally:
        clear_context()


@router.get("/api/leave-balance", response_model=BalanceResponse)
def balance(
    year: int | None = Query(default=None, description="年份，默认今年"),
    authorization: str | None = Header(default=None),
) -> BalanceResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return balance_service.balance(conn, UserContext.get_employee_id(), year)
    finally:
        clear_context()


@router.get("/api/health")
def health() -> dict:
    """健康检查，不需要 token（对应 WebMvcConfig.excludePathPatterns('/api/health')）。"""
    return {"status": "UP"}
