"""WorkdayService：节假日配置的持有者。

启动时一次性把 holiday 表加载进内存；所有需要工作日/年假折算的地方都从这里取 calc。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..common.workday_calculator import HolidayRow, WorkdayCalculator
from ..database import engine


class WorkdayService:
    def __init__(self) -> None:
        self.calculator = WorkdayCalculator()

    def reload_holidays(self, conn: Connection | None = None) -> int:
        """重新加载节假日配置。可传事务外连接；不传则临时开连接。"""
        own = conn is None
        c = conn if conn is not None else engine.connect()
        try:
            rows = c.execute(text("SELECT work_date, type FROM holiday")).fetchall()
            holiday_rows = [
                HolidayRow(date=r._mapping["work_date"], type=r._mapping["type"])
                for r in rows
            ]
            self.calculator.load_holidays(holiday_rows)
            return len(holiday_rows)
        finally:
            if own:
                c.close()

    def init(self) -> None:
        """启动时加载节假日到内存。

        容器首次编排时存在竞态：MySQL 的 healthcheck(ping) 可能建表脚本未跑完就放行，
        此时查 holiday 表会抛异常导致进程 exit 3。这里做有界重试等待，最多约 90 秒，
        期间 MySQL 一旦就绪即成功；超时仍失败才放弃（避免把偶发时序问题变成启动崩溃）。
        """
        import time

        last_exc: Exception | None = None
        for attempt in range(30):
            try:
                self.reload_holidays()
                return
            except Exception as exc:  # noqa: BLE001 - 启动期需吞掉所有 DB/表未就绪异常并重试
                last_exc = exc
                time.sleep(3)
        # 超时：不再抑制，交给调用方/框架记录；但这种情况在正常编排下不会发生
        assert last_exc is not None
        raise last_exc

    def calc(self) -> WorkdayCalculator:
        return self.calculator


workday_service = WorkdayService()
