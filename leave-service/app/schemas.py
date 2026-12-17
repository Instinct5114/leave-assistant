"""出入参模型。

日期统一 yyyy-MM-dd 字符串；金额统一 Decimal（序列化时按 0.5 步长输出为一位小数）。
字段校验放在 service 层完成，保证错误码与错误消息稳定。
"""
from __future__ import annotations

from decimal import Decimal
from pydantic import BaseModel, ConfigDict, field_serializer

# 说明：金额字段内部用 Decimal 计算（与定点数精度一致），
# 但对外 DTO 用 float——金额以 JSON 数字输出（如 2.0），
# FastAPI 若用 Decimal 字段会序列化成字符串，故此处用 float 对齐契约。


class _Out(BaseModel):
    """输出模型基类：金额字段用 Decimal 参与内部计算，序列化时输出为 JSON 数字
    （JSON 数字 2.0 而非字符串 "2.0"）。"""
    model_config = ConfigDict(from_attributes=True)

    @field_serializer("*", when_used="json")
    def _money_to_number(self, v):
        if isinstance(v, Decimal):
            return float(v)
        return v


class _In(BaseModel):
    """入参宽松解析：字段缺失传 None，避免 FastAPI 提前返回 422，交由 service 抛业务错误码。"""
    model_config = ConfigDict(extra="ignore")


class PreviewRequest(_In):
    type: str | None = None
    startDate: str | None = None
    startHalf: str | None = None
    endDate: str | None = None
    endHalf: str | None = None


class SubmitRequest(_In):
    type: str | None = None
    startDate: str | None = None
    startHalf: str | None = None
    endDate: str | None = None
    endHalf: str | None = None
    reason: str | None = None


class ApproveRequest(_In):
    comment: str | None = None


class HalfDayView(_Out):
    date: str
    half: str


class PreviewResponse(_Out):
    days: Decimal
    workdays: list[HalfDayView]
    available: Decimal
    submittable: bool
    reasons: list[str]


class SubmitResponse(_Out):
    id: int
    status: str
    days: Decimal
    type: str
    startDate: str
    startHalf: str
    endDate: str
    endHalf: str
    reason: str


class ReviewResponse(_Out):
    id: int
    status: str


class RequestItem(_Out):
    id: int
    employeeId: int
    employeeName: str
    type: str
    startDate: str
    startHalf: str
    endDate: str
    endHalf: str
    days: Decimal
    status: str
    reason: str
    reviewComment: str | None = None
    reviewedAt: str | None = None
    createdAt: str


class RequestListResponse(_Out):
    total: int
    items: list[RequestItem]


class BalanceResponse(_Out):
    year: int
    total: Decimal
    used: Decimal
    frozen: Decimal
    available: Decimal


class MeResponse(_Out):
    id: int
    name: str
    departmentId: int
    departmentName: str | None = None
    managerId: int | None = None
    isManager: bool


class StatsResponse(_Out):
    key: str
    name: str
    annualDays: Decimal
    personalDays: Decimal
    remainingAnnual: Decimal


# ---- DebugController 的返回结构 ----
class DebugHalfDayView(_Out):
    date: str
    half: str
    weekday: str
    holidayType: str | None = None
    holidayName: str | None = None


class WorkdayResult(_Out):
    startDate: str
    startHalf: str
    endDate: str
    endHalf: str
    days: Decimal
    halfDayCount: int
    workdays: list[DebugHalfDayView]


class DayView(_Out):
    date: str
    weekday: str
    workday: bool
    holidayType: str | None = None
    holidayName: str | None = None
