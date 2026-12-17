import httpx

from .config import settings


class UpstreamError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class LeaveServiceClient:
    """每次调用都从当前请求传入 token，禁止全局保存用户凭证。"""

    def __init__(self):
        self._http = httpx.Client(base_url=settings.LEAVE_SERVICE_BASE, timeout=(3, 15))

    def request(self, token: str, method: str, path: str, body: dict | None = None,
                headers: dict | None = None) -> dict:
        request_headers = {"Authorization": "Bearer " + token}
        if headers:
            request_headers.update(headers)
        try:
            response = self._http.request(
                method,
                path,
                json=body,
                headers=request_headers,
            )
        except httpx.RequestError as exc:
            raise UpstreamError(502, "UPSTREAM_ERROR", f"无法连接 leave-service: {exc}") from exc
        if response.status_code >= 400:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            raise UpstreamError(
                response.status_code,
                payload.get("code", "UPSTREAM_ERROR"),
                payload.get("message", response.text),
            )
        return response.json()

    def me(self, token: str) -> dict:
        return self.request(token, "GET", "/api/me")

    def get_balance(self, token: str, year: int) -> dict:
        return self.request(token, "GET", f"/api/leave-balance?year={year}")

    def preview(self, token: str, payload: dict) -> dict:
        return self.request(token, "POST", "/api/leave-requests/preview", payload)

    def pending_approvals(self, token: str) -> dict:
        return self.request(token, "GET", "/api/leave-requests?scope=team&status=PENDING")

    def submit(self, token: str, payload: dict, idem_key: str) -> dict:
        return self.request(token, "POST", "/api/leave-requests", payload,
                            headers={"Idempotency-Key": idem_key})


client = LeaveServiceClient()
