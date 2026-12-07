"""HTTP client base: bearer auth, retries with backoff (honours Retry-After), pagination, call log.

The call log records every request (service, path, params, status, request id) so facts can cite
the endpoint and query their numbers came from.
"""

import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import httpx

RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(Exception):
    def __init__(self, service: str, status: int, body: Any):
        super().__init__(f"{service} API error {status}: {body}")
        self.status, self.body = status, body


@dataclass
class CallRecord:
    service: str
    method: str
    path: str
    params: Dict[str, Any]
    status: int
    request_id: Optional[str]
    attempts: int


@dataclass
class ApiClient:
    service: str
    base_url: str
    token: str
    http: Optional[httpx.Client] = None       # injectable (tests pass a TestClient)
    retries: int = 4
    timeout: float = 10.0
    sleep: Callable[[float], None] = time.sleep
    calls: List[CallRecord] = field(default_factory=list)
    max_log: int = 500

    def __post_init__(self):
        if self.http is None:
            self.http = httpx.Client(base_url=self.base_url, timeout=self.timeout)
        self._rng = random.Random(0)

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def request(self, method: str, path: str, params: Optional[dict] = None, json: Any = None,
                headers: Optional[dict] = None) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        attempt = 0
        while True:
            attempt += 1
            try:
                r = self.http.request(method, path, params=params, json=json, headers={**self._headers(), **(headers or {})})
            except httpx.TransportError as e:
                if attempt > self.retries:
                    raise ApiError(self.service, 0, str(e))
                self.sleep(self._backoff(attempt))
                continue
            if r.status_code in RETRY_STATUS and attempt <= self.retries:
                ra = r.headers.get("Retry-After")
                wait = min(float(ra), 5.0) if ra and ra.replace(".", "", 1).isdigit() else self._backoff(attempt)
                self.sleep(wait)
                continue
            self._log(method, path, params, r.status_code, r.headers.get("X-Request-Id"), attempt)
            if r.status_code >= 400:
                try:
                    body = r.json()
                except ValueError:
                    body = r.text
                raise ApiError(self.service, r.status_code, body)
            return r.json()

    def _backoff(self, attempt: int) -> float:
        return min(4.0, 0.2 * 2 ** (attempt - 1)) * (0.5 + self._rng.random())

    def _log(self, method, path, params, status, rid, attempts):
        self.calls.append(CallRecord(self.service, method, path, dict(params), status, rid, attempts))
        if len(self.calls) > self.max_log:
            del self.calls[: len(self.calls) - self.max_log]

    def get(self, path: str, **params) -> Any:
        return self.request("GET", path, params)

    def post(self, path: str, body: Any, headers: Optional[dict] = None, **params) -> Any:
        return self.request("POST", path, params, json=body, headers=headers)

    def paginate(self, path: str, page_size: int = 1000, **params) -> List[dict]:
        out, cursor = [], None
        while True:
            page = self.get(path, limit=page_size, cursor=cursor, **params)
            out.extend(page["data"])
            if not page.get("has_more"):
                return out
            cursor = page["next_cursor"]
