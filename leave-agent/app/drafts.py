import uuid
from datetime import datetime, timedelta
from threading import Lock


class DraftStore:
    def __init__(self, ttl_minutes: int = 30):
        self.ttl = timedelta(minutes=ttl_minutes)
        self._data = {}
        self._lock = Lock()

    def _prune(self):
        now = datetime.now()
        expired = [k for k, v in self._data.items() if now - v["createdAt"] > self.ttl]
        for key in expired:
            self._data.pop(key, None)

    def create(self, employee_id: int, payload: dict, preview: dict | None = None, reason: str = "") -> str:
        draft_id = uuid.uuid4().hex
        card = {
            "draftId": draft_id,
            **payload,
            "reason": reason,
            "days": preview.get("days") if preview else None,
            "submittable": preview.get("submittable", False) if preview else False,
            "reasons": preview.get("reasons", []) if preview else [],
        }
        with self._lock:
            self._prune()
            self._data[draft_id] = {
                "employeeId": employee_id,
                "payload": {**payload, "reason": reason},
                "card": card,
                "createdAt": datetime.now(),
                "requestId": None,
                "result": None,
            }
        return draft_id

    def get(self, draft_id: str, employee_id: int) -> dict | None:
        with self._lock:
            self._prune()
            draft = self._data.get(draft_id)
            if draft is None or draft["employeeId"] != employee_id:
                return None
            return draft

    def latest(self, employee_id: int) -> dict | None:
        with self._lock:
            self._prune()
            owned = [draft for draft in self._data.values() if draft["employeeId"] == employee_id]
            if not owned:
                return None
            return max(owned, key=lambda item: item["createdAt"])

    def mark(self, draft_id: str, request_id: int, result: dict):
        with self._lock:
            if draft_id in self._data:
                self._data[draft_id]["requestId"] = request_id
                self._data[draft_id]["result"] = result


drafts = DraftStore()
