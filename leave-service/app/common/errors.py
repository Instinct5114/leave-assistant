"""统一错误码表、业务异常与错误响应体。

错误码表与接口契约一致；name 即响应体里的 code。
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class _Code:
    name: str
    status: int
    default_message: str


class ErrorCode:
    VALIDATION_ERROR = _Code("VALIDATION_ERROR", 400, "请求参数不合法")
    UNAUTHORIZED = _Code("UNAUTHORIZED", 401, "未登录或 token 无效")
    FORBIDDEN = _Code("FORBIDDEN", 403, "无权执行该操作")
    NOT_FOUND = _Code("NOT_FOUND", 404, "资源不存在")
    OVERLAP = _Code("OVERLAP", 409, "与已有申请时间重叠")
    INVALID_STATE = _Code("INVALID_STATE", 409, "申请已被处理，不能再操作")
    CROSS_YEAR = _Code("CROSS_YEAR", 422, "年假不能跨自然年申请，请拆分")
    INSUFFICIENT_BALANCE = _Code("INSUFFICIENT_BALANCE", 422, "年假余额不足")
    NO_WORKDAY = _Code("NO_WORKDAY", 422, "所选区间内没有工作日")
    IDEMPOTENCY_CONFLICT = _Code("IDEMPOTENCY_CONFLICT", 422, "相同的幂等键对应了不同的请求内容")
    INTERNAL_ERROR = _Code("INTERNAL_ERROR", 500, "服务内部错误")


class ApiException(Exception):
    """业务异常：携带固定错误码，由全局异常处理器转成 {"code","message"}。"""

    def __init__(self, code: _Code, message: str | None = None):
        self.error_code = code
        self.message = message if message is not None else code.default_message
        super().__init__(self.message)


def api_error(code: _Code, message: str | None = None) -> ApiException:
    return ApiException(code, message)
