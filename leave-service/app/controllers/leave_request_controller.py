"""LeaveRequestController：预览、提交、审批、列表。

提交接口返回 201（首次）/200（重复同体）。
"""
from __future__ import annotations

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse

from ..auth import authenticate, clear_context
from ..database import unit_of_work
from ..schemas import (
    ApproveRequest, PreviewRequest, PreviewResponse, RequestListResponse,
    ReviewResponse, SubmitRequest, SubmitResponse,
)
from ..services.leave_request_service import leave_request_service

router = APIRouter(prefix="/api/leave-requests", tags=["请假申请"])


@router.post("/preview", response_model=PreviewResponse)
def preview(request: PreviewRequest, authorization: str | None = Header(default=None)) -> PreviewResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return leave_request_service.preview(conn, request)
    finally:
        clear_context()


@router.post("", response_model=SubmitResponse)
def submit(
    request: SubmitRequest,
    response: Response,
    idem_key: str | None = Header(default=None, alias="Idempotency-Key"),
    authorization: str | None = Header(default=None),
) -> SubmitResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            result, created = leave_request_service.submit(conn, idem_key, request)
        response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return result
    finally:
        clear_context()


@router.post("/{id}/approve", response_model=ReviewResponse)
def approve(
    id: int,
    body: ApproveRequest | None = None,
    authorization: str | None = Header(default=None),
) -> ReviewResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return leave_request_service.approve(conn, id, body)
    finally:
        clear_context()


@router.post("/{id}/reject", response_model=ReviewResponse)
def reject(
    id: int,
    body: ApproveRequest | None = None,
    authorization: str | None = Header(default=None),
) -> ReviewResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return leave_request_service.reject(conn, id, body)
    finally:
        clear_context()


@router.get("", response_model=RequestListResponse)
def list_requests(
    scope: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1),
    size: int = Query(default=10),
    authorization: str | None = Header(default=None),
) -> RequestListResponse:
    authenticate(authorization)
    try:
        with unit_of_work() as conn:
            return leave_request_service.list(conn, scope, status_filter, page, size)
    finally:
        clear_context()
