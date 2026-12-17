"""EmployeeService：员工信息与主管判定。"""
from __future__ import annotations

from sqlalchemy.engine import Connection

from ..common.errors import ApiException, ErrorCode
from ..mappers import department_mapper, employee_mapper
from ..schemas import MeResponse


class EmployeeService:
    def require_by_id(self, conn: Connection, employee_id: int) -> dict:
        employee = employee_mapper.select_by_id(conn, employee_id)
        if employee is None:
            raise ApiException(ErrorCode.UNAUTHORIZED)
        return employee

    def me(self, conn: Connection, employee_id: int) -> MeResponse:
        employee = self.require_by_id(conn, employee_id)
        department = department_mapper.select_by_id(conn, employee.get("departmentId"))
        return MeResponse(
            id=employee["id"],
            name=employee["name"],
            departmentId=employee["departmentId"],
            departmentName=None if department is None else department.get("name"),
            managerId=employee.get("managerId"),
            isManager=self.is_manager(conn, employee_id),
        )

    def is_manager(self, conn: Connection, employee_id: int) -> bool:
        return self.count_subordinates(conn, employee_id) > 0

    def count_subordinates(self, conn: Connection, employee_id: int) -> int:
        return employee_mapper.select_count(conn, {"managerId": employee_id})

    def find_by_department_id(self, conn: Connection, department_id: int) -> list[dict]:
        return employee_mapper.select_list(conn, {"departmentId": department_id})


employee_service = EmployeeService()
