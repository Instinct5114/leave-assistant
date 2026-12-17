"""并发提交测试（并发提交回归）。

10 个线程竞争某员工 2 天年假余额：其额度恰好够 2 个单日，预期
2 个成功、8 个 INSUFFICIENT_BALANCE，且 used+frozen 恰好 2.0。
依赖真实 MySQL（用环境变量配置），无 DB 时会 skip。
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from app.common.user_context import UserContext
from app.common.errors import ApiException, ErrorCode
from app.database import engine, unit_of_work
from app.schemas import SubmitRequest
from app.services.leave_request_service import leave_request_service
from app.services.balance_service import balance_service
from sqlalchemy import text

EMP_ID = 3
DAYS = [2, 3, 4, 5, 6, 9, 10, 11, 12, 13]


@pytest.fixture
def db_available():
    if not os.getenv("RUN_DB_TESTS"):
        pytest.skip("需要真实 MySQL：设置 RUN_DB_TESTS=1 并配置 DB_* 环境变量")
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:
        pytest.skip(f"MySQL 不可用: {e}")
    return True


def cleanup(conn):
    conn.execute(text("DELETE FROM idempotency_key WHERE idem_key LIKE 's7-%'"))
    conn.execute(text("DELETE FROM leave_request_day WHERE request_id IN "
                      "(SELECT id FROM leave_request WHERE reason LIKE 's7-test%')"))
    conn.execute(text("DELETE FROM leave_request WHERE reason LIKE 's7-test%'"))
    conn.execute(text("UPDATE leave_quota SET used_days=0.0, frozen_days=0.0 "
                      "WHERE employee_id=3 AND year=2026"))


def test_ten_threads_compete_for_two_day_balance(db_available):
    with unit_of_work() as conn:
        cleanup(conn)

    start = threading.Barrier(10)
    results = []

    def worker(i):
        date_str = f"2026-11-{DAYS[i]:02d}"
        # 每个线程独立设置线程局部上下文
        UserContext.set(EMP_ID)
        try:
            start.wait()
            with unit_of_work() as conn:
                leave_request_service.submit(
                    conn, f"s7-{i}",
                    SubmitRequest(type="ANNUAL", startDate=date_str, startHalf="AM",
                                  endDate=date_str, endHalf="PM", reason="s7-test concurrent"),
                )
            results.append("OK")
        except ApiException as ex:
            results.append(ex.error_code.name)
        finally:
            UserContext.clear()

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(worker, range(10)))

    assert results.count("OK") == 2, results
    assert results.count("INSUFFICIENT_BALANCE") == 8, results

    with unit_of_work() as conn:
        used = conn.execute(text("SELECT used_days FROM leave_quota WHERE employee_id=3 AND year=2026")).scalar_one()
        frozen = conn.execute(text("SELECT frozen_days FROM leave_quota WHERE employee_id=3 AND year=2026")).scalar_one()
        assert Decimal(str(used)) + Decimal(str(frozen)) == Decimal("2.0")
        cleanup(conn)
