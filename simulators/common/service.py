"""Shared simulator plumbing: clock, auth, latency, faults, request ids, pagination, /_sim controls.

Every simulator is built with make_app() so they all behave like real services:
  - Authorization: Bearer <token> required on /v1/* (401 otherwise)
  - seeded latency and seeded transient faults (503, 429 + Retry-After); SIM_FAULTS=off / SIM_LATENCY=off
  - X-Request-Id and X-Sim-Now response headers
  - cursor pagination helpers
  - simulation-only /_sim/* controls (clock, faults), excluded from the OpenAPI spec
"""

import asyncio
import base64
import os
import random
import threading
import uuid
from datetime import datetime, timedelta
from typing import Callable, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from simulators.world import physics as W


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


class SimClock:
    """One simulated clock shared by all simulators in the process."""

    def __init__(self, now: datetime = W.NOW0):
        self._now = now
        self._lock = threading.Lock()

    @property
    def now(self) -> datetime:
        with self._lock:
            return self._now

    def set(self, t: datetime):
        with self._lock:
            self._now = t

    def advance(self, hours: float):
        with self._lock:
            limit = datetime.combine(W.END, datetime.min.time()) + timedelta(days=1)
            self._now = min(self._now + timedelta(hours=hours), limit)


CLOCK = SimClock()


class Faults:
    def __init__(self, service: str, seed: int = 7):
        self.rng = random.Random(f"{service}:{seed}")
        self.lock = threading.Lock()
        self.enabled = os.environ.get("SIM_FAULTS", "on") != "off"
        self.latency = os.environ.get("SIM_LATENCY", "on") != "off"
        self.p_503 = 0.02
        self.p_429 = 0.01

    def draw(self):
        with self.lock:
            return self.rng.random(), self.rng.uniform(0.02, 0.12)


# ---------------------------------------------------------------- pagination
def encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        pad = "=" * (-len(cursor) % 4)
        return base64.urlsafe_b64decode(cursor + pad).decode()
    except Exception:
        raise HTTPException(400, detail={"error": "invalid_cursor"})


def paginate(items: List, limit: int, cursor: Optional[str]):
    """Offset-backed opaque cursor pagination over a stable, sorted list."""
    offset = int(decode_cursor(cursor)[2:]) if cursor else 0
    page = items[offset:offset + limit]
    nxt = offset + len(page)
    has_more = nxt < len(items)
    return {"data": page, "has_more": has_more, "next_cursor": encode_cursor(f"o:{nxt}") if has_more else None}


# ---------------------------------------------------------------- app factory
def make_app(service: str, title: str, description: str, token_env: str, default_token: str,
             clock: SimClock = CLOCK, faults: Optional[Faults] = None) -> FastAPI:
    app = FastAPI(title=title, description=description, version="1.0.0",
                  openapi_tags=[{"name": service}])
    app.state.clock = clock
    app.state.faults = faults or Faults(service)
    app.state.token = os.environ.get(token_env, default_token)

    @app.exception_handler(HTTPException)
    async def error_shape(request: Request, exc: HTTPException):
        """All errors use the documented {\"error\": ..., \"message\": ...} shape."""
        d = exc.detail if isinstance(exc.detail, dict) else {"error": "http_error", "message": str(exc.detail)}
        return JSONResponse(d, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def validation_shape(request: Request, exc: RequestValidationError):
        return JSONResponse({"error": "invalid_request", "message": str(exc.errors()[:3])}, status_code=400)

    @app.middleware("http")
    async def realism(request: Request, call_next: Callable):
        rid = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        path = request.url.path
        if path.startswith("/v1"):
            auth = request.headers.get("Authorization", "")
            if auth != f"Bearer {app.state.token}":
                return JSONResponse({"error": "unauthorized", "message": "missing or invalid bearer token"},
                                    status_code=401, headers={"X-Request-Id": rid})
            f = app.state.faults
            roll, delay = f.draw()
            if f.latency:
                await asyncio.sleep(delay)
            if f.enabled and roll < f.p_503:
                return JSONResponse({"error": "service_unavailable", "message": "transient upstream error"},
                                    status_code=503, headers={"X-Request-Id": rid})
            if f.enabled and roll < f.p_503 + f.p_429:
                return JSONResponse({"error": "rate_limited", "message": "too many requests"},
                                    status_code=429, headers={"X-Request-Id": rid, "Retry-After": "1"})
        resp = await call_next(request)
        resp.headers["X-Request-Id"] = rid
        resp.headers["X-Sim-Now"] = iso(app.state.clock.now)
        return resp

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True, "service": service}

    @app.get("/_sim/clock", include_in_schema=False)
    def get_clock():
        return {"now": iso(app.state.clock.now), "simulated": True,
                "start": W.START.isoformat(), "end": W.END.isoformat()}

    @app.post("/_sim/clock/advance", include_in_schema=False)
    def advance(hours: float = 24.0):
        if hours <= 0 or hours > 24 * 14:
            raise HTTPException(400, detail={"error": "hours must be in (0, 336]"})
        app.state.clock.advance(hours)
        return {"now": iso(app.state.clock.now), "simulated": True}

    @app.post("/_sim/faults", include_in_schema=False)
    def set_faults(enabled: bool):
        app.state.faults.enabled = enabled
        return {"faults": enabled}

    return app
