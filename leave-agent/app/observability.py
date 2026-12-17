"""可观测性：traceId + 结构化链路日志。

设计目标（对应岗位 JD「通过执行轨迹定位问题」）：
  - 每次 /chat 生成一个 traceId，贯穿 意图识别 → 工具调用 → 预览 → 草稿 全链路；
  - 以 JSON Lines 写入 logs/agent-trace.jsonl，便于检索与评测回放；
  - 响应头/响应体回传 traceId，前端可据此反馈问题；
  - 日志写入失败绝不影响业务（observability 是旁路，不是关键路径）。

train/prod 差异：
  - dev：LOG_DIR 可指向本地目录，逐条落盘，方便调试；
  - prod：建议把 sink 换成集中式日志（stdout → 采集器），并设置 LOG_TAIL=false。
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .config import settings

# 每个请求一个 traceId，用 ContextVar 隔离并发请求，不污染全局
_trace_var: ContextVar[str] = ContextVar("agent_trace_id", default="")
_write_lock = threading.Lock()


def new_trace_id() -> str:
    """生成并绑定本次请求的 traceId（8-4 短 UUID，便于人眼比对）。"""
    value = uuid.uuid4().hex[:12]
    _trace_var.set(value)
    return value


def current_trace_id() -> str:
    return _trace_var.get()


def bind_trace_id(trace_id: str) -> None:
    """供外部（如评测脚本）复用已有 traceId。"""
    _trace_var.set(trace_id)


def _log_path() -> Path:
    base = os.getenv("AGENT_LOG_DIR")
    if base:
        return Path(base) / "agent-trace.jsonl"
    return Path(__file__).resolve().parent.parent / "logs" / "agent-trace.jsonl"


def _now_iso() -> str:
    # 统一以北京时间打点，与业务时间口径一致
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")


def emit(event: str, **fields: Any) -> None:
    """追加一条结构化事件。任何异常都吞掉——日志不能让业务失败。"""
    if os.getenv("AGENT_TRACE_OFF", "").lower() in ("1", "true", "yes"):
        return
    record = {
        "ts": _now_iso(),
        "traceId": current_trace_id(),
        "event": event,
        **fields,
    }
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, default=str)
        with _write_lock:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass


def read_traces(trace_id: str | None = None, limit: int = 200) -> list[dict]:
    """读取链路日志，供评测/排障使用。"""
    path = _log_path()
    if not path.exists():
        return []
    rows: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if trace_id and item.get("traceId") != trace_id:
                    continue
                rows.append(item)
    except Exception:
        return []
    return rows[-limit:]
