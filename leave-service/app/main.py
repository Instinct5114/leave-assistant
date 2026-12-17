"""FastAPI 应用入口应用入口。

启动行为对齐：
  - 进程默认时区设为 Asia/Shanghai（对应 TimeZone.setDefault(Asia/Shanghai)）
  - 启动时加载节假日配置（对应 WorkdayService.@PostConstruct init()）
  - 全局异常统一输出 {"code","message"} + 固定 HTTP 状态码
  - CORS 全放开（对应 WebMvcConfig.addCorsMappings）
"""
from __future__ import annotations

import os
import time

# 对应 LeaveServiceApplication.main 里的 TimeZone.setDefault(Asia/Shanghai)。
# 必须在任何 LocalDateTime.now()/LocalDate.now() 调用前设置。
os.environ.setdefault("TZ", "Asia/Shanghai")
try:
    time.tzset()
except AttributeError:
    pass  # 非 Unix 平台无 tzset，timeutil 里已显式用 ZoneInfo 兜底

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .common.errors import ApiException, ErrorCode
from .controllers import debug_controller, employee_controller, leave_request_controller, stats_controller
from .services.workday_service import workday_service

app = FastAPI(
    title="智能请假助手 leave-service",
    description="业务规则唯一权威：工作日计算、余额冻结、幂等、审批权限（Python 版）",
    version="1.0.0",
    docs_url="/docs",
    openapi_url="/v3/api-docs",
)

# 对应 WebMvcConfig.addCorsMappings：
# allowedOriginPatterns("*") / allowedMethods(GET,POST,PUT,DELETE,OPTIONS)
# allowedHeaders("*") / maxAge(3600)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    max_age=3600,
)

# ---------------- 全局异常处理（对应 GlobalExceptionHandler） ----------------


@app.exception_handler(ApiException)
async def handle_api_exception(request: Request, exc: ApiException) -> JSONResponse:
    return JSONResponse(status_code=exc.error_code.status,
                        content={"code": exc.error_code.name, "message": exc.message})


@app.exception_handler(RequestValidationError)
async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    # 对应 MethodArgumentNotValidException / handleBadRequest：
    # 参数缺失、类型不匹配、JSON 解析失败 -> 400 VALIDATION_ERROR
    return JSONResponse(status_code=400,
                        content={"code": ErrorCode.VALIDATION_ERROR.name, "message": "请求参数格式错误"})


@app.exception_handler(StarletteHTTPException)
async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code == 404:
        # 对应 NoHandlerFoundException -> 404 NOT_FOUND "接口不存在"
        return JSONResponse(status_code=404,
                            content={"code": ErrorCode.NOT_FOUND.name, "message": "接口不存在"})
    return JSONResponse(status_code=exc.status_code,
                        content={"code": ErrorCode.VALIDATION_ERROR.name, "message": str(exc.detail)})


@app.exception_handler(Exception)
async def handle_other(request: Request, exc: Exception) -> JSONResponse:
    # 对应 handleOther：任何未预期异常 -> 500 INTERNAL_ERROR，且不泄漏堆栈
    return JSONResponse(status_code=500,
                        content={"code": ErrorCode.INTERNAL_ERROR.name, "message": "服务内部错误"})


# ---------------- 注册路由 ----------------
app.include_router(employee_controller.router)
app.include_router(leave_request_controller.router)
app.include_router(stats_controller.router)
app.include_router(debug_controller.router)

# Swagger UI：兼容 /swagger-ui.html 别名
@app.get("/swagger-ui.html", include_in_schema=False)
def swagger_alias():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/docs")


@app.get("/debug/index.html", include_in_schema=False)
def debug_page():
    return FileResponse(os.path.join(os.path.dirname(__file__), "..", "static", "debug", "index.html"))


@app.on_event("startup")
def on_startup() -> None:
    # 对应 WorkdayService 的 @PostConstruct init()
    workday_service.init()
