"""StatsController：/api/leave-stats（仅主管可查）。"""
from __future__ import annotations

from fastapi import APIRouter, Header, Query

from ..auth import authenticate, clear_context
from ..database import unit_of_work
from ..schemas import StatsResponse
from ..services.stats_service import stats_service

router = APIRouter(prefix="/api/leave-stats", tags=["统计"])


@router.get("", response_model=list[StatsResponse])
def stats(
    month: str = Query(...),
    groupBy: str = Query(...),
    authorization: str | None = Header(default=None),
) -> list[StatsResponse]:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return stats_service.stats(conn, month, groupBy)
    finally:
        clear_context()
