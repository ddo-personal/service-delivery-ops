"""Support / CRM simulator (minimal): customer tickets linked to jobs."""

from datetime import datetime, timedelta
from typing import List, Literal, Optional

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel

from simulators.common.service import iso, make_app, paginate, parse_ts
from simulators.world.store import get_store

RESOLVE_AFTER = timedelta(days=3)


class Ticket(BaseModel):
    ticket_id: str
    job_id: str
    customer_id: str
    created_at: str
    category: Literal["quality", "no_show", "late", "billing", "other"]
    severity: Literal["low", "medium", "high"]
    status: Literal["open", "resolved"]
    resolved_at: Optional[str]
    subject: str


class TicketPage(BaseModel):
    data: List[Ticket]
    has_more: bool
    next_cursor: Optional[str]


app = make_app(
    "crm", "Support / CRM API (simulator)",
    "Simulated support ticketing system: customer tickets linked to jobs. Synthetic data.",
    token_env="CRM_TOKEN", default_token="dev-crm-token")


def _view(t: dict, now: datetime) -> dict:
    res = parse_ts(t["created_at"]) + RESOLVE_AFTER
    done = res <= now
    return {**t, "status": "resolved" if done else "open", "resolved_at": iso(res) if done else None}


@app.get("/v1/tickets", response_model=TicketPage, tags=["crm"])
def list_tickets(request: Request, job_id: Optional[str] = None, customer_id: Optional[str] = None,
                 category: Optional[str] = None, created_from: Optional[str] = None,
                 created_to: Optional[str] = None, limit: int = Query(100, ge=1, le=2000),
                 cursor: Optional[str] = None):
    now = request.app.state.clock.now
    nows = iso(now)
    rows = [_view(t, now) for t in get_store().tickets
            if t["created_at"] <= nows and (not job_id or t["job_id"] == job_id)
            and (not customer_id or t["customer_id"] == customer_id) and (not category or t["category"] == category)
            and (not created_from or t["created_at"] >= created_from) and (not created_to or t["created_at"] <= created_to)]
    return paginate(rows, limit, cursor)


@app.get("/v1/tickets/{ticket_id}", response_model=Ticket, tags=["crm"])
def get_ticket(request: Request, ticket_id: str):
    now = request.app.state.clock.now
    for t in get_store().tickets:
        if t["ticket_id"] == ticket_id and t["created_at"] <= iso(now):
            return _view(t, now)
    raise HTTPException(404, detail={"error": "not_found"})
