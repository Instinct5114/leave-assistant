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
        self.reload_holidays()

    def calc(self) -> WorkdayCalculator:
        return self.calculator


workday_service = WorkdayService()
