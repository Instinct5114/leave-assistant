from typing import Any

from fastapi import APIRouter, Header, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .agent import handle_chat
from .client import UpstreamError, client
from .drafts import drafts
from .observability import current_trace_id, emit, new_trace_id
from .policy_store import policy_store
from .rag import rag_engine

router = APIRouter(prefix="/api/agent")


class ChatRequest(BaseModel):
    sessionId: str
    message: str


class AgentCard(BaseModel):
    draftId: str = Field(description="草稿 ID，确认提交时作为幂等键")
    type: str = Field(description="ANNUAL 或 PERSONAL")
    startDate: str
    startHalf: str
    endDate: str
    endHalf: str
    reason: str = Field(default="", description="请假事由")
    days: float = Field(description="预览天数，来自后端工作日计算")
    submittable: bool = Field(description="是否可提交")
    reasons: list[str] = Field(default_factory=list, description="不可提交原因，如 OVERLAP/INSUFFICIENT_BALANCE")


class ToolCall(BaseModel):
    name: str = Field(description="工具名，如 get_balance / preview_leave / search_leave_policy")
    args: dict[str, Any] = Field(default_factory=dict, description="工具入参")


class ChatResponse(BaseModel):
    reply: str = Field(description="助手回复文本")
    card: AgentCard | None = Field(default=None, description="请假预览卡片；无预览时为 null")
    toolCalls: list[ToolCall] = Field(default_factory=list, description="本次调用的工具记录")
    modelUsed: bool = Field(default=False, description="是否由大模型决策；未配置或失败时为 false")
    traceId: str = Field(default="", description="链路追踪 ID，可用于日志检索与问题反馈")


# ---------- RAG 制度问答专用接口 ----------
class PolicyAskRequest(BaseModel):
    sessionId: str
    question: str


class PolicyRef(BaseModel):
    chunkId: str
    docId: str = ""
    chapter: str = ""
    title: str
    score: float
    excerpt: str


class PolicyAskResponse(BaseModel):
    answer: str = Field(description="基于制度条款生成的回答")
    references: list[PolicyRef] = Field(default_factory=list, description="引用的制度条款")
    confidence: float = Field(description="检索置信度（向量余弦）；低于门槛时拒答")
    lexicalCoverage: float = Field(default=0.0, description="查询有效词在条款中的命中比例，灰区判定依据")
    grounded: bool = Field(description="是否由 LLM 基于条款生成（false 为抽取式兜底）")
    rejected: bool = Field(description="是否因 knowledge base 未覆盖而拒答")
    clarify: bool = Field(default=False, description="是否因问题过于宽泛而先要求澄清")
    traceId: str
    rewrittenQuery: str = Field(description="结合历史改写后的检索问题")


class FeedbackRequest(BaseModel):
    traceId: str
    rating: int = Field(ge=1, le=5, description="1-5 分")
    comment: str = ""


def _token(authorization: str) -> str:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail={"code": "UNAUTHORIZED", "message": "token 缺失或无效"})
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail={"code": "UNAUTHORIZED", "message": "token 缺失或无效"})
    return token


def _upstream_response(ex: UpstreamError) -> JSONResponse:
    return JSONResponse(status_code=ex.status, content={"code": ex.code, "message": ex.message})


@router.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest, authorization: str = Header(default=""), response: Response = None):  # noqa: B008
    token = _token(authorization)
    try:
        employee_id = int(client.me(token)["id"])
    except UpstreamError as ex:
        return _upstream_response(ex)
    trace_id = new_trace_id()
    result = handle_chat(request.message, token, request.sessionId, employee_id, trace_id)
    if response is not None:
        response.headers["X-Trace-Id"] = trace_id
    return result


@router.post("/policy/ask", response_model=PolicyAskResponse)
def policy_ask(request: PolicyAskRequest, authorization: str = Header(default=""), response: Response = None):
    """RAG 制度问答：带长期记忆、引用溯源、置信度拒答。"""
    token = _token(authorization)
    try:
        employee_id = int(client.me(token)["id"])
    except UpstreamError as ex:
        return _upstream_response(ex)

    trace_id = new_trace_id()
    history = policy_store.history(employee_id, request.sessionId)
    result = rag_engine.answer(request.question, history)

    # 长期记忆：跨进程保留，支持「那它呢？」这类多轮指代
    policy_store.append_message(employee_id, request.sessionId, "user", request.question)
    policy_store.append_message(employee_id, request.sessionId, "assistant", result["answer"])
    policy_store.log_query(
        trace_id=trace_id, employee_id=employee_id, session_id=request.sessionId,
        question=request.question, rewritten=result["rewritten"], intent="policy",
        top_chunks=result["references"], confidence=result["confidence"], answer=result["answer"],
    )
    emit("policy_ask", question=request.question, confidence=result["confidence"],
         rejected=result["rejected"], refs=[r["chunkId"] for r in result["references"]])

    if response is not None:
        response.headers["X-Trace-Id"] = trace_id
    return {
        "answer": result["answer"],
        "references": result["references"],
        "confidence": result["confidence"],
        "lexicalCoverage": result.get("lexicalCoverage", 0.0),
        "grounded": result["grounded"],
        "rejected": result["rejected"],
        "clarify": result.get("clarify", False),
        "traceId": trace_id,
        "rewrittenQuery": result["rewritten"],
    }


@router.post("/policy/feedback")
def policy_feedback(request: FeedbackRequest, authorization: str = Header(default="")):
    """评测闭环：对某次回答打分，供后续 Evals 复盘。"""
    _token(authorization)
    policy_store.add_feedback(request.traceId, request.rating, request.comment)
    emit("policy_feedback", traceId=request.traceId, rating=request.rating)
    return {"ok": True}


@router.get("/policy/stats")
def policy_stats(authorization: str = Header(default="")):
    """知识库与问答运行统计（chunk 数、平均置信度、反馈数）。"""
    _token(authorization)
    return {**rag_engine.stats(), "store": policy_store.stats()}


@router.delete("/policy/session/{session_id}")
def policy_clear_session(session_id: str, authorization: str = Header(default="")):
    """清空长期会话记忆，便于用户主动重置上下文。"""
    token = _token(authorization)
    employee_id = int(client.me(token)["id"])
    policy_store.clear_session(employee_id, session_id)
    return {"ok": True}


@router.post("/drafts/{draft_id}/confirm")
def confirm(draft_id: str, authorization: str = Header(default="")):
    token = _token(authorization)
    try:
        employee_id = int(client.me(token)["id"])
    except UpstreamError as ex:
        return _upstream_response(ex)

    draft = drafts.get(draft_id, employee_id)
    if draft is None:
        return JSONResponse(
            status_code=404,
            content={"code": "DRAFT_NOT_FOUND", "message": "草稿不存在或不属于当前用户"},
        )

    if draft["requestId"] is not None and draft["result"] is not None:
        return draft["result"]

    try:
        result = client.submit(token, draft["payload"], draft_id)
    except UpstreamError as ex:
        return _upstream_response(ex)

    drafts.mark(draft_id, result["id"], result)
    return result
