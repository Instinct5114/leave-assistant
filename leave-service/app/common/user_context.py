"""当前登录员工上下文。

每个请求独占一个工作线程，用 threading.local 隔离：
FastAPI 的同步路由（def，非 async）运行在 Starlette 的线程池中，
每个请求独占一个工作线程，
由鉴权依赖在请求前写入、请求结束清理。
"""
import threading

from .errors import ApiException, ErrorCode

_current = threading.local()


class UserContext:
    @staticmethod
    def set(employee_id: int) -> None:
        _current.employee_id = employee_id

    @staticmethod
    def get_employee_id() -> int:
        emp = getattr(_current, "employee_id", None)
        if emp is None:
            raise ApiException(ErrorCode.UNAUTHORIZED)
        return emp

    @staticmethod
    def get_employee_id_or_none() -> int | None:
        return getattr(_current, "employee_id", None)

    @staticmethod
    def clear() -> None:
        if hasattr(_current, "employee_id"):
            del _current.employee_id
