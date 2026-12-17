from threading import Lock
from time import time

_TTL_SECONDS = 1800
_MAX_MESSAGES = 20
_sessions: dict[tuple[int, str], dict] = {}
_lock = Lock()


def _prune_locked(now: float) -> None:
    expired = [key for key, value in _sessions.items()
               if now - value["updatedAt"] > _TTL_SECONDS]
    for key in expired:
        _sessions.pop(key, None)


def history(employee_id: int, session_id: str) -> list[dict]:
    key = (employee_id, session_id or "default")
    with _lock:
        _prune_locked(time())
        session = _sessions.get(key)
        return [dict(item) for item in session["messages"]] if session else []


def append(employee_id: int, session_id: str, role: str, content: str) -> None:
    key = (employee_id, session_id or "default")
    with _lock:
        _prune_locked(time())
        session = _sessions.setdefault(key, {"messages": [], "updatedAt": time()})
        session["messages"].append({"role": role, "content": content})
        session["messages"] = session["messages"][-_MAX_MESSAGES:]
        session["updatedAt"] = time()


def clear(employee_id: int, session_id: str) -> None:
    key = (employee_id, session_id or "default")
    with _lock:
        _sessions.pop(key, None)
