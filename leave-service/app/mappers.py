"""数据访问层（SQLAlchemy Core 查询）。

保留 MyBatis-Plus 的核心语义：
  - selectById / selectOne / selectList / selectCount / insert / updateById
  - 原生 SQL：selectForUpdate(FOR UPDATE)、insertIfAbsent(INSERT IGNORE)、
    findByKey / updateRequestId，以及统计、列表、重叠校验的 JdbcTemplate 查询。

行 -> dict 使用 camelCase 键（对应 map-underscore-to-camel-case: true）。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.engine import Connection

# ---------------- 通用 BaseMapper 行为 ----------------

TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "department": ("id", "name", "created_at"),
    "employee": ("id", "name", "department_id", "manager_id", "hire_date",
                 "annual_base_days", "token", "created_at", "updated_at"),
    "holiday": ("id", "work_date", "type", "name", "created_at"),
    "leave_quota": ("id", "employee_id", "year", "used_days", "frozen_days",
                    "created_at", "updated_at"),
    "leave_request": ("id", "employee_id", "type", "start_date", "start_half",
                      "end_date", "end_half", "days", "status", "reason",
                      "reviewer_id", "review_comment", "reviewed_at", "created_at", "updated_at"),
    "leave_request_day": ("id", "request_id", "employee_id", "work_date", "half"),
    "idempotency_key": ("id", "employee_id", "idem_key", "body_hash", "request_id", "created_at"),
}

# camelCase -> snake_case 字段名映射（只列需要的，避免通用转换带来的歧义）
_C2S = {
    "departmentId": "department_id", "departmentName": "department_name",
    "managerId": "manager_id", "hireDate": "hire_date", "annualBaseDays": "annual_base_days",
    "workDate": "work_date", "employeeId": "employee_id", "usedDays": "used_days",
    "frozenDays": "frozen_days", "startDate": "start_date", "startHalf": "start_half",
    "endDate": "end_date", "endHalf": "end_half", "reviewerId": "reviewer_id",
    "reviewComment": "review_comment", "reviewedAt": "reviewed_at", "createdAt": "created_at",
    "updatedAt": "updated_at", "requestId": "request_id", "idemKey": "idem_key",
    "bodyHash": "body_hash", "days": "days",
}
_S2C = {v: k for k, v in _C2S.items()}


def _camel(col: str) -> str:
    return _S2C.get(col, col)


def _snake(key: str) -> str:
    return _C2S.get(key, key)


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    m = row._mapping
    return {_camel(k): v for k, v in m.items()}


def _rows_to_dicts(rows: Iterable[Any]) -> list[dict[str, Any]]:
    return [r for r in (_row_to_dict(x) for x in rows) if r is not None]


class BaseMapper:
    def __init__(self, table: str):
        self.table = table
        self.cols = TABLE_COLUMNS[table]

    def select_by_id(self, conn: Connection, pk: int) -> dict | None:
        return self.select_one(conn, {"id": pk})

    def select_one(self, conn: Connection, where: dict[str, Any]) -> dict | None:
        cols = ", ".join(self.cols)
        cond = " AND ".join(f"{_snake(k)} = :w_{i}" for i, k in enumerate(where))
        params = {f"w_{i}": v for i, v in enumerate(where.values())}
        sql = text(f"SELECT {cols} FROM {self.table} WHERE {cond} LIMIT 1")
        return _row_to_dict(conn.execute(sql, params).first())

    def select_list(self, conn: Connection, where: dict[str, Any] | None = None) -> list[dict]:
        cols = ", ".join(self.cols)
        sql_str = f"SELECT {cols} FROM {self.table}"
        params: dict[str, Any] = {}
        if where:
            cond = " AND ".join(f"{_snake(k)} = :w_{i}" for i, k in enumerate(where))
            sql_str += " WHERE " + cond
            params = {f"w_{i}": v for i, v in enumerate(where.values())}
        return _rows_to_dicts(conn.execute(text(sql_str), params).fetchall())

    def select_count(self, conn: Connection, where: dict[str, Any] | None = None) -> int:
        sql_str = f"SELECT COUNT(*) FROM {self.table}"
        params: dict[str, Any] = {}
        if where:
            cond = " AND ".join(f"{_snake(k)} = :w_{i}" for i, k in enumerate(where))
            sql_str += " WHERE " + cond
            params = {f"w_{i}": v for i, v in enumerate(where.values())}
        return int(conn.execute(text(sql_str), params).scalar_one())

    def _mapped_keys(self, entity: dict[str, Any]) -> list[str]:
        """取实体中能映射到本表列的键（MyBatis-Plus 插入/更新所有非 null 字段）。"""
        return [k for k in entity if _snake(k) in self.cols]

    def insert(self, conn: Connection, entity: dict[str, Any]) -> int:
        keys = self._mapped_keys(entity)
        cols = ", ".join(_snake(k) for k in keys)
        marks = ", ".join(f":v_{k}" for k in keys)
        params = {f"v_{k}": entity[k] for k in keys}
        result = conn.execute(text(f"INSERT INTO {self.table} ({cols}) VALUES ({marks})"), params)
        return int(result.lastrowid)

    def update_by_id(self, conn: Connection, entity: dict[str, Any]) -> int:
        settable = [k for k in self._mapped_keys(entity) if k != "id"]
        if not settable:
            return 0
        sets = ", ".join(f"{_snake(k)} = :v_{k}" for k in settable)
        params = {f"v_{k}": entity[k] for k in settable}
        params["pk"] = entity["id"]
        result = conn.execute(
            text(f"UPDATE {self.table} SET {sets} WHERE id = :pk"), params
        )
        return result.rowcount


# ---------------- 各实体 Mapper 实例 ----------------
department_mapper = BaseMapper("department")
employee_mapper = BaseMapper("employee")
holiday_mapper = BaseMapper("holiday")
quota_mapper = BaseMapper("leave_quota")
request_mapper = BaseMapper("leave_request")
day_mapper = BaseMapper("leave_request_day")
idem_mapper = BaseMapper("idempotency_key")


# ---------------- LeaveQuotaMapper 原生 SQL ----------------
def quota_insert_if_absent(conn: Connection, employee_id: int, year: int) -> int:
    """INSERT IGNORE INTO leave_quota (employee_id, year, used_days, frozen_days) VALUES (...,0.0,0.0)"""
    return conn.execute(
        text("INSERT IGNORE INTO leave_quota (employee_id, year, used_days, frozen_days) "
             "VALUES (:eid, :yr, 0.0, 0.0)"),
        {"eid": employee_id, "yr": year},
    ).rowcount


def quota_select_for_update(conn: Connection, employee_id: int, year: int) -> dict | None:
    """SELECT * FROM leave_quota WHERE employee_id=? AND year=? FOR UPDATE"""
    row = conn.execute(
        text("SELECT * FROM leave_quota WHERE employee_id = :eid AND year = :yr FOR UPDATE"),
        {"eid": employee_id, "yr": year},
    ).first()
    return _row_to_dict(row)


# ---------------- IdempotencyKeyMapper 原生 SQL ----------------
def idem_find_by_key(conn: Connection, employee_id: int, idem_key: str) -> dict | None:
    row = conn.execute(
        text("SELECT * FROM idempotency_key WHERE employee_id = :eid AND idem_key = :k"),
        {"eid": employee_id, "k": idem_key},
    ).first()
    return _row_to_dict(row)


def idem_update_request_id(conn: Connection, employee_id: int, idem_key: str, request_id: int) -> int:
    return conn.execute(
        text("UPDATE idempotency_key SET request_id = :rid WHERE employee_id = :eid AND idem_key = :k"),
        {"rid": request_id, "eid": employee_id, "k": idem_key},
    ).rowcount
