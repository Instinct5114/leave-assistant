"""请假申请业务规则：预览、提交、审批与列表（）。

忠实保留的行为（包括原实现的既有取舍）：
  - 提交：按员工 threading.RLock 串行化 + 事务 + 额度账 SELECT FOR UPDATE 防超卖
  - 幂等：先 INSERT 幂等键，撞唯一键则重查；异体 422；处理中 500
  - preview 的余额判断用 start.getYear()，跨年年假仍用起始年余额（原样保留）
  - 重叠校验用无锁 SELECT（跨实例 TOCTOU 窗口原样保留）
  - 审批在事务外读 snapshot，事务内用原子 UPDATE ... WHERE status=PENDING
"""
from __future__ import annotations

import hashlib
import threading
from datetime import date
from decimal import Decimal

from ..common.decimal_util import set_scale, Q1
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from ..common.user_context import UserContext
from ..common.errors import ApiException, ErrorCode
from ..common.timeutil import now_local, format_datetime, format_date
from ..common.workday_calculator import HalfDay, WorkdayCalculator
from ..mappers import (
    day_mapper, employee_mapper, idem_find_by_key, idem_mapper,
    idem_update_request_id, quota_insert_if_absent, quota_mapper,
    quota_select_for_update, request_mapper,
)
from ..schemas import (
    ApproveRequest, PreviewRequest, PreviewResponse, HalfDayView,
    RequestItem, RequestListResponse, ReviewResponse, SubmitRequest, SubmitResponse,
)
from .balance_service import balance_service
from .workday_service import workday_service

ANNUAL = "ANNUAL"
PERSONAL = "PERSONAL"
PENDING = "PENDING"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
ZERO = Decimal("0.0")

# 对应 ConcurrentHashMap<Long, ReentrantLock> employeeLocks
_employee_locks: dict[int, threading.RLock] = {}
_locks_guard = threading.Lock()


def _lock_for(employee_id: int) -> threading.RLock:
    # computeIfAbsent 语义
    with _locks_guard:
        lock = _employee_locks.get(employee_id)
        if lock is None:
            lock = threading.RLock()
            _employee_locks[employee_id] = lock
        return lock


class LeaveRequestService:
    # ---------------- S3 预览 ----------------
    def preview(self, conn: Connection, req: PreviewRequest) -> PreviewResponse:
        if req is None:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "请求体不能为空")
        req_type = self._normalize_type(req.type)
        start = self._parse_date(req.startDate, "startDate")
        end = self._parse_date(req.endDate, "endDate")
        start_half = self._normalize_half(req.startHalf, "startHalf")
        end_half = self._normalize_half(req.endHalf, "endHalf")

        calc = workday_service.calc()
        try:
            half_days = calc.list_workdays(start, start_half, end, end_half)
            days = set_scale(calc.count_workdays(start, start_half, end, end_half), Q1)
        except ValueError as ex:
            msg = str(ex) if str(ex).strip() else "invalid range"
            raise ApiException(ErrorCode.VALIDATION_ERROR, msg)

        employee_id = UserContext.get_employee_id()
        available = balance_service.balance(conn, employee_id, start.year).available

        reasons: list[str] = []
        # 金额零值比较
        if days == ZERO:
            reasons.append("NO_WORKDAY")
        if ANNUAL == req_type and start.year != end.year:
            reasons.append("CROSS_YEAR")
        if ANNUAL == req_type and available < days:
            reasons.append("INSUFFICIENT_BALANCE")
        if self._has_overlap(conn, employee_id, start, start_half, end, end_half, calc, half_days):
            reasons.append("OVERLAP")

        return PreviewResponse(
            days=days,
            workdays=[HalfDayView(date=h.date.isoformat(), half=h.half) for h in half_days],
            available=available,
            submittable=len(reasons) == 0,
            reasons=reasons,
        )

    # ---------------- S4 提交 ----------------
    def submit(self, conn: Connection, idem_key: str | None, req: SubmitRequest) -> tuple[SubmitResponse, bool]:
        if idem_key is None or not idem_key.strip():
            raise ApiException(ErrorCode.VALIDATION_ERROR, "Idempotency-Key 不能为空")
        if req is None:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "请求体不能为空")
        reason = "" if req.reason is None else req.reason.strip()
        if not reason or len(reason) > 200:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "reason 必须为 1~200 字")
        req_type = self._normalize_type(req.type)
        start = self._parse_date(req.startDate, "startDate")
        end = self._parse_date(req.endDate, "endDate")
        start_half = self._normalize_half(req.startHalf, "startHalf")
        end_half = self._normalize_half(req.endHalf, "endHalf")
        key = idem_key.strip()
        employee_id = UserContext.get_employee_id()
        body_hash = self._body_hash(req_type, start, start_half, end, end_half, reason)

        lock = _lock_for(employee_id)
        with lock:
            return self._do_submit(conn, employee_id, key, body_hash,
                                    req_type, start, start_half, end, end_half, reason)

    def _do_submit(self, conn: Connection, employee_id: int, key: str, body_hash: str,
                   req_type: str, start: date, start_half: str, end: date,
                   end_half: str, reason: str) -> tuple[SubmitResponse, bool]:
        idem = {"employeeId": employee_id, "idemKey": key, "bodyHash": body_hash}
        try:
            # 先 INSERT 幂等键（request_id 留空，最后回填）；撞唯一键 -> 重查
            # SAVEPOINT 隔离：冲突后外层事务仍可用（等价 MyBatis 捕获 DuplicateKeyException）
            with conn.begin_nested():
                idem_mapper.insert(conn, idem)
        except IntegrityError:
            first = idem_find_by_key(conn, employee_id, key)
            if first is None:
                raise ApiException(ErrorCode.INTERNAL_ERROR, "幂等键读取失败")
            if body_hash != first.get("bodyHash"):
                raise ApiException(ErrorCode.IDEMPOTENCY_CONFLICT)
            if first.get("requestId") is None:
                raise ApiException(ErrorCode.INTERNAL_ERROR, "上一次提交尚在处理中")
            existed = request_mapper.select_by_id(conn, first["requestId"])
            if existed is None:
                raise ApiException(ErrorCode.INTERNAL_ERROR, "首次提交结果不存在")
            return self._to_response(existed), False

        quota_insert_if_absent(conn, employee_id, start.year)
        quota = quota_select_for_update(conn, employee_id, start.year)
        if quota is None:
            raise ApiException(ErrorCode.INTERNAL_ERROR, "额度账加载失败")

        preview_req = PreviewRequest(
            type=req_type, startDate=start.isoformat(), startHalf=start_half,
            endDate=end.isoformat(), endHalf=end_half,
        )
        p = self.preview(conn, preview_req)
        if p.reasons:
            raise self._to_business_exception(p.reasons[0])

        now = now_local()
        request = {
            "employeeId": employee_id,
            "type": req_type,
            "startDate": start,
            "startHalf": start_half,
            "endDate": end,
            "endHalf": end_half,
            "days": p.days,
            "status": PENDING,
            "reason": reason,
            "createdAt": now,
            "updatedAt": now,
        }
        request_id = request_mapper.insert(conn, request)

        for h in p.workdays:
            day_mapper.insert(conn, {
                "requestId": request_id,
                "employeeId": employee_id,
                "workDate": date.fromisoformat(h.date),
                "half": h.half,
            })

        if ANNUAL == req_type:
            frozen = quota.get("frozenDays") if quota.get("frozenDays") is not None else ZERO
            quota["frozenDays"] = set_scale(frozen + p.days, Q1)
            quota_mapper.update_by_id(conn, quota)

        idem_update_request_id(conn, employee_id, key, request_id)
        request["id"] = request_id
        return self._to_response(request), True

    # ---------------- S5 审批 ----------------
    def approve(self, conn: Connection, request_id: int, body: ApproveRequest | None) -> ReviewResponse:
        return self._review(conn, request_id, APPROVED, body)

    def reject(self, conn: Connection, request_id: int, body: ApproveRequest | None) -> ReviewResponse:
        return self._review(conn, request_id, REJECTED, body)

    def _review(self, conn: Connection, request_id: int, target: str,
                body: ApproveRequest | None) -> ReviewResponse:
        reviewer_id = UserContext.get_employee_id()
        current = request_mapper.select_by_id(conn, request_id)
        if current is None:
            raise ApiException(ErrorCode.NOT_FOUND)
        applicant = employee_mapper.select_by_id(conn, current["employeeId"])
        if applicant is None:
            raise ApiException(ErrorCode.NOT_FOUND)
        if current["employeeId"] == reviewer_id:
            raise ApiException(ErrorCode.FORBIDDEN)
        if applicant.get("managerId") is None or applicant["managerId"] != reviewer_id:
            raise ApiException(ErrorCode.FORBIDDEN)
        comment = None if body is None else body.comment
        return self._do_review(conn, request_id, target, reviewer_id, comment, current)

    def _do_review(self, conn: Connection, request_id: int, target: str, reviewer_id: int,
                   comment: str | None, snapshot: dict) -> ReviewResponse:
        # 原子状态机：UPDATE ... WHERE id=? AND status=PENDING
        result = conn.execute(
            text("UPDATE leave_request SET status = :st, reviewer_id = :rid, "
                 "review_comment = :cm, reviewed_at = :rt "
                 "WHERE id = :id AND status = 'PENDING'"),
            {"st": target, "rid": reviewer_id, "cm": comment, "rt": now_local(), "id": request_id},
        )
        if result.rowcount == 0:
            latest = request_mapper.select_by_id(conn, request_id)
            if latest is None:
                raise ApiException(ErrorCode.NOT_FOUND)
            if latest.get("status") != PENDING:
                raise ApiException(ErrorCode.INVALID_STATE)
            raise ApiException(ErrorCode.FORBIDDEN)

        if ANNUAL == snapshot.get("type"):
            year = snapshot["startDate"].year
            quota_insert_if_absent(conn, snapshot["employeeId"], year)
            quota = quota_select_for_update(conn, snapshot["employeeId"], year)
            if quota is None:
                raise ApiException(ErrorCode.INTERNAL_ERROR, "额度账加载失败")
            frozen = quota.get("frozenDays") if quota.get("frozenDays") is not None else ZERO
            quota["frozenDays"] = set_scale(frozen - snapshot["days"], Q1)
            if APPROVED == target:
                used = quota.get("usedDays") if quota.get("usedDays") is not None else ZERO
                quota["usedDays"] = set_scale(used + snapshot["days"], Q1)
            quota_mapper.update_by_id(conn, quota)

        return ReviewResponse(id=request_id, status=target)

    # ---------------- S5 列表 ----------------
    def list(self, conn: Connection, scope: str | None, status: str | None,
             page: int, size: int) -> RequestListResponse:
        if page < 1:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "page 从 1 开始")
        if size < 1 or size > 100:
            raise ApiException(ErrorCode.VALIDATION_ERROR, "size 必须在 1~100 之间")
        me = UserContext.get_employee_id()
        subordinates = employee_mapper.select_count(conn, {"managerId": me})
        is_manager = subordinates > 0
        effective_scope = (("team" if is_manager else "mine")
                           if scope is None or not scope.strip()
                           else scope.strip().lower())
        if effective_scope not in ("team", "mine"):
            raise ApiException(ErrorCode.VALIDATION_ERROR, "scope 只能是 team 或 mine")
        effective_status = None if status is None or not status.strip() else status.strip().upper()
        if effective_status is not None and effective_status not in (PENDING, APPROVED, REJECTED):
            raise ApiException(ErrorCode.VALIDATION_ERROR, "status 取值不合法")

        where = " WHERE 1=1 "
        args: list[Any] = []
        if effective_scope == "mine":
            where += " AND r.employee_id = ? "
            args.append(me)
        else:
            where += " AND r.employee_id IN (SELECT id FROM employee WHERE manager_id = ?) "
            args.append(me)
        if effective_status is not None:
            where += " AND r.status = ? "
            args.append(effective_status)

        # SQLAlchemy 用 :pN 占位，按序绑定参数。
        parts: list[str] = []
        ai = 0
        for ch in where:
            if ch == "?":
                parts.append(f":p{ai}")
                ai += 1
            else:
                parts.append(ch)
        w_sql = "".join(parts)
        params: dict[str, Any] = {f"p{i}": a for i, a in enumerate(args)}

        count = conn.execute(text("SELECT COUNT(*) FROM leave_request r" + w_sql), params).scalar_one()

        sql = (
            "SELECT r.id, r.employee_id AS employeeId, e.name AS employeeName, r.type, "
            "r.start_date AS startDate, r.start_half AS startHalf, r.end_date AS endDate, "
            "r.end_half AS endHalf, r.days, r.status, r.reason, "
            "r.review_comment AS reviewComment, r.reviewed_at AS reviewedAt, "
            "r.created_at AS createdAt "
            "FROM leave_request r JOIN employee e ON e.id = r.employee_id "
            + w_sql + " ORDER BY r.created_at DESC, r.id DESC LIMIT :lim OFFSET :off"
        )
        qp = dict(params)
        qp["lim"] = size
        qp["off"] = (page - 1) * size
        rows = conn.execute(text(sql), qp).fetchall()

        items: list[RequestItem] = []
        for r in rows:
            m = r._mapping
            items.append(RequestItem(
                id=m["id"],
                employeeId=m["employeeId"],
                employeeName=m["employeeName"],
                type=m["type"],
                startDate=format_date(m["startDate"]),
                startHalf=m["startHalf"],
                endDate=format_date(m["endDate"]),
                endHalf=m["endHalf"],
                days=m["days"],
                status=m["status"],
                reason=m["reason"],
                reviewComment=m["reviewComment"],
                reviewedAt=format_datetime(m["reviewedAt"]),
                createdAt=format_datetime(m["createdAt"]),
            ))
        return RequestListResponse(total=int(count or 0), items=items)

    # ---------------- 内部工具 ----------------
    @staticmethod
    def _to_business_exception(reason: str) -> ApiException:
        mapping = {
            "OVERLAP": ErrorCode.OVERLAP,
            "CROSS_YEAR": ErrorCode.CROSS_YEAR,
            "INSUFFICIENT_BALANCE": ErrorCode.INSUFFICIENT_BALANCE,
            "NO_WORKDAY": ErrorCode.NO_WORKDAY,
        }
        return ApiException(mapping.get(reason, ErrorCode.VALIDATION_ERROR))

    @staticmethod
    def _to_response(r: dict) -> SubmitResponse:
        sd, ed = r["startDate"], r["endDate"]
        return SubmitResponse(
            id=r["id"], status=r["status"], days=r["days"], type=r["type"],
            startDate=sd.isoformat() if isinstance(sd, date) else str(sd),
            startHalf=r["startHalf"],
            endDate=ed.isoformat() if isinstance(ed, date) else str(ed),
            endHalf=r["endHalf"], reason=r["reason"],
        )

    @staticmethod
    def _normalize_type(value: str | None) -> str:
        v = "" if value is None else value.strip().upper()
        if v not in (ANNUAL, PERSONAL):
            raise ApiException(ErrorCode.VALIDATION_ERROR, "type 只能是 ANNUAL 或 PERSONAL")
        return v

    @staticmethod
    def _body_hash(req_type: str, start: date, start_half: str,
                   end: date, end_half: str, reason: str) -> str:
        normalized = f"{req_type}|{start}|{start_half}|{end}|{end_half}|{reason}"
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    @staticmethod
    def _parse_date(value: str | None, field: str) -> date:
        if value is None or not value.strip():
            raise ApiException(ErrorCode.VALIDATION_ERROR, f"{field} 不能为空")
        try:
            return date.fromisoformat(value.strip())
        except Exception:
            raise ApiException(ErrorCode.VALIDATION_ERROR, f"{field} 格式必须是 yyyy-MM-dd")

    @staticmethod
    def _normalize_half(value: str | None, field: str) -> str:
        if value is None or not value.strip():
            raise ApiException(ErrorCode.VALIDATION_ERROR, f"{field} 不能为空")
        v = value.strip().upper()
        if v not in ("AM", "PM"):
            raise ApiException(ErrorCode.VALIDATION_ERROR, f"{field} 只能是 AM 或 PM")
        return v

    def _has_overlap(self, conn: Connection, employee_id: int, start: date, start_half: str,
                     end: date, end_half: str, calc: WorkdayCalculator,
                     current_half_days: list[HalfDay]) -> bool:
        # 无锁 SELECT（原样保留跨实例 TOCTOU 窗口）
        rows = conn.execute(
            text("SELECT start_date, start_half, end_date, end_half "
                 "FROM leave_request WHERE employee_id = :eid AND status <> 'REJECTED' "
                 "AND start_date <= :end AND end_date >= :start"),
            {"eid": employee_id, "end": end.isoformat(), "start": start.isoformat()},
        ).fetchall()
        if not rows:
            return False
        current = self._half_keys(current_half_days)
        for row in rows:
            m = row._mapping
            s = date.fromisoformat(str(m["start_date"]))
            e = date.fromisoformat(str(m["end_date"]))
            sh = str(m["start_half"]).strip().upper()
            eh = str(m["end_half"]).strip().upper()
            existing = self._half_keys(calc.list_workdays(s, sh, e, eh))
            if existing & current:
                return True
        return False

    @staticmethod
    def _half_keys(half_days: list[HalfDay]) -> set[str]:
        return {h.date.isoformat() + "|" + h.half for h in half_days}


leave_request_service = LeaveRequestService()
