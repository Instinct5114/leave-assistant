from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field
from langchain_core.tools import StructuredTool

from .client import client
from .config import settings

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def get_current_time() -> dict:
    if settings.LEAVE_TODAY:
        today = date.fromisoformat(settings.LEAVE_TODAY)
        source = "LEAVE_TODAY"
    else:
        today = datetime.now(timezone(timedelta(hours=8))).date()
        source = "system"
    return {"date": today.isoformat(), "weekday": WEEKDAYS[today.weekday()], "source": source}


get_current_time.description = "返回北京时间今天的日期和星期；处理今天/明天/下周等相对日期前必须调用。"
get_current_time.parameters = {"type": "object", "properties": {}, "required": []}


def get_balance(token: str, year: int) -> dict:
    return client.get_balance(token, year)


get_balance.description = "查询当前员工指定年份的年假余额 total/used/frozen/available。"
get_balance.parameters = {
    "type": "object",
    "properties": {"year": {"type": "integer", "description": "年份"}},
    "required": ["year"],
}


def preview_leave(token: str, payload: dict) -> dict:
    return client.preview(token, payload)


preview_leave.description = "只计算不提交，返回 days/workdays/available/submittable/reasons。"
preview_leave.parameters = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["ANNUAL", "PERSONAL"]},
        "startDate": {"type": "string"},
        "startHalf": {"type": "string", "enum": ["AM", "PM"]},
        "endDate": {"type": "string"},
        "endHalf": {"type": "string", "enum": ["AM", "PM"]},
    },
    "required": ["type", "startDate", "startHalf", "endDate", "endHalf"],
}


def list_pending_approvals(token: str) -> dict:
    return client.pending_approvals(token)


list_pending_approvals.description = "查询当前主管的待审批申请数量与摘要。"
list_pending_approvals.parameters = {"type": "object", "properties": {}, "required": []}


def search_leave_policy(question: str) -> dict:
    """RAG 工具：从制度知识库检索条款并生成带引用的回答。

    这是 agent 的第五个工具，供 LLM 在「制度咨询」意图下自主选择调用。
    与业务工具的区别：它不访问 leave-service，走本地 RAG 引擎。
    """
    from .rag import rag_engine

    return rag_engine.answer(question)


search_leave_policy.description = (
    "查询公司请假制度条款：年假折算、余额规则、工作日与半天计算、跨年/重叠规则、"
    "审批流程、错误码等制度性问题。注意：查个人实时余额用 get_balance，制度规则用本工具。"
)
search_leave_policy.parameters = {
    "type": "object",
    "properties": {"question": {"type": "string", "description": "制度问题，如 年假怎么折算"}},
    "required": ["question"],
}


TOOLS = {
    "get_current_time": get_current_time,
    "get_balance": get_balance,
    "preview_leave": preview_leave,
    "list_pending_approvals": list_pending_approvals,
    "search_leave_policy": search_leave_policy,
}

TOOL_SPECS = [
    {"name": name, "description": fn.description, "parameters": fn.parameters}
    for name, fn in TOOLS.items()
]


class NoArgs(BaseModel):
    pass


class BalanceArgs(BaseModel):
    year: int = Field(description="查询哪一年的年假余额，例如 2026")


class PreviewArgs(BaseModel):
    type: Literal["ANNUAL", "PERSONAL"] = Field(description="年假 ANNUAL 或事假 PERSONAL")
    startDate: str = Field(description="开始日期，格式 YYYY-MM-DD")
    startHalf: Literal["AM", "PM"] = Field(description="开始半天")
    endDate: str = Field(description="结束日期，格式 YYYY-MM-DD")
    endHalf: Literal["AM", "PM"] = Field(description="结束半天")


class PolicyArgs(BaseModel):
    question: str = Field(description="制度问题，如 年假怎么折算、跨年能不能请年假")


def build_langchain_tools(token: str) -> list[StructuredTool]:
    """按当前请求 token 构造工具，模型只看到业务参数，看不到凭证。"""

    def current_time_wrapper() -> dict:
        return get_current_time()

    def balance_wrapper(year: int) -> dict:
        return get_balance(token, year)

    def preview_wrapper(
        type: str,
        startDate: str,
        startHalf: str,
        endDate: str,
        endHalf: str,
    ) -> dict:
        return preview_leave(token, {
            "type": type,
            "startDate": startDate,
            "startHalf": startHalf,
            "endDate": endDate,
            "endHalf": endHalf,
        })

    def pending_wrapper() -> dict:
        return list_pending_approvals(token)

    return [
        StructuredTool.from_function(
            func=current_time_wrapper,
            name="get_current_time",
            description=get_current_time.description,
            args_schema=NoArgs,
        ),
        StructuredTool.from_function(
            func=balance_wrapper,
            name="get_balance",
            description=get_balance.description,
            args_schema=BalanceArgs,
        ),
        StructuredTool.from_function(
            func=preview_wrapper,
            name="preview_leave",
            description=preview_leave.description,
            args_schema=PreviewArgs,
        ),
        StructuredTool.from_function(
            func=pending_wrapper,
            name="list_pending_approvals",
            description=list_pending_approvals.description,
            args_schema=NoArgs,
        ),
        StructuredTool.from_function(
            func=search_leave_policy,
            name="search_leave_policy",
            description=search_leave_policy.description,
            args_schema=PolicyArgs,
        ),
    ]
