"""鉴权依赖（Bearer Token）。

规则：
  - 拦截 /api/**，排除 /api/health；OPTIONS 预检由 CORS 中间件放行
  - Authorization: Bearer <token>；token 与 employee.token 一一对应，缺失/无效 -> 401
  - 成功后把 employee.id 写入 UserContext，请求结束清理

由 Controller 在路由函数体内显式调用 authenticate()/clear()，
保证鉴权与业务处理处于同一工作线程（等价 Interceptor.preHandle / afterCompletion）。
"""
from __future__ import annotations

from .common.user_context import UserContext
from .common.errors import ApiException, ErrorCode
from .database import unit_of_work
from .mappers import employee_mapper

BEARER = "Bearer "


def authenticate(authorization: str | None) -> int:
    if authorization is None or not authorization.startswith(BEARER):
        raise ApiException(ErrorCode.UNAUTHORIZED)
    token = authorization[len(BEARER):].strip()
    if not token:
        raise ApiException(ErrorCode.UNAUTHORIZED)
    with unit_of_work() as conn:
        employee = employee_mapper.select_one(conn, {"token": token})
    if employee is None:
        raise ApiException(ErrorCode.UNAUTHORIZED)
    UserContext.set(employee["id"])
    return employee["id"]


def clear_context() -> None:
    UserContext.clear()
