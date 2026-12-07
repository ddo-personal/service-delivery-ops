"""Marketplace platform simulator.

Stands in for the marketplace's core platform API: customers, Pros, bookings, jobs (request →
price → offer → claim → complete → pay), payouts, and an event feed. Backed by the synthetic
world; reveals only what exists at the simulated "now".
"""

from datetime import datetime
from typing import List, Literal, Optional

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel

from simulators.common.service import decode_cursor, encode_cursor, make_app, paginate
from simulators.world.store import get_store


# ---------------------------------------------------------------- models (drive the OpenAPI spec)
class Region(BaseModel):
    region_id: str
    name: str
    neighbors: List[str]


class Vertical(BaseModel):
    vertical: str
    name: str


class ServiceType(BaseModel):
    service_type: str
    vertical: str
    name: str
    standard_duration_hours: float
    base_price: float


class Customer(BaseModel):
    customer_id: str
    region_id: str
    plan: Literal["recurring", "one_off"]
    created_at: str
    status: Literal["active", "churned"]
    churned_at: Optional[str]


class Pro(BaseModel):
    pro_id: str
    display_name: str
    home_region_id: str
    service_areas: List[str]
    skills: List[str]
    delivery_model: Literal["independent_1099", "employed_crew_w2"]
    crew_size: int
    stated_capacity_per_day: int
    onboarded_at: str
    status: Literal["active", "churned"]
    churned_at: Optional[str]


class Booking(BaseModel):
    booking_id: str
    customer_id: str
    service_type: str
    recurrence: Literal["weekly", "biweekly", "none"]
    created_at: str
    status: Literal["active", "cancelled"]


JobStatus = Literal["requested", "priced", "offered", "claimed", "in_progress", "completed", "paid", "cancelled"]


class Job(BaseModel):
    job_id: str
    booking_id: str
    customer_id: str
    region_id: str
    vertical: str
    service_type: str
    quoted_price: float
    pro_payout: float
    commission_rate: float
    requested_at: str
    original_scheduled_date: str
    scheduled_date: str
    window: str
    status: JobStatus
    pro_id: Optional[str]
    claimed_at: Optional[str]
    started_at: Optional[str]
    completed_at: Optional[str]
    paid_at: Optional[str]
    cancelled_at: Optional[str]
    cancelled_by: Optional[Literal["customer", "system", "pro"]]
    cancel_reason: Optional[str]
    reschedule_count: int
    pro_drop_count: int
    incentive_total: float
    updated_at: str


EventType = Literal["requested", "priced", "offered", "claimed", "pro_cancelled", "rescheduled", "started",
                    "completed", "paid", "cancelled", "incentive_applied", "reassigned", "customer_contacted",
                    "pro_contacted"]


class Event(BaseModel):
    event_id: int
    ts: str
    job_id: str
    type: EventType
    pro_id: Optional[str] = None
    scheduled_date: Optional[str] = None
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    initiated_by: Optional[str] = None
    reason: Optional[str] = None
    cancelled_by: Optional[str] = None
    quoted_price: Optional[float] = None
    pro_payout: Optional[float] = None
    amount: Optional[float] = None
    commission: Optional[float] = None
    on_site_minutes: Optional[float] = None
    new_pro_payout: Optional[float] = None
    action_id: Optional[str] = None
    from_pro_id: Optional[str] = None
    template: Optional[str] = None


class Payout(BaseModel):
    job_id: str
    pro_id: Optional[str]
    paid_at: str
    amount: float
    pro_payout: float
    commission: float


class Page(BaseModel):
    has_more: bool
    next_cursor: Optional[str]


class RegionList(BaseModel):
    data: List[Region]


class VerticalList(BaseModel):
    data: List[Vertical]


class ServiceTypeList(BaseModel):
    data: List[ServiceType]


class CustomerPage(Page):
    data: List[Customer]


class ProPage(Page):
    data: List[Pro]


class BookingPage(Page):
    data: List[Booking]


class JobPage(Page):
    data: List[Job]


class EventPage(Page):
    data: List[Event]


class PayoutPage(Page):
    data: List[Payout]


# ---------------------------------------------------------------- app
app = make_app(
    "marketplace", "Marketplace Platform API (simulator)",
    "Simulated marketplace platform: customers, Pros, bookings, jobs, payouts and a job event feed. "
    "Synthetic data. Stands in for the real platform API; swap the base URL to use a real system.",
    token_env="MARKETPLACE_TOKEN", default_token="dev-marketplace-token")

LIMIT = Query(100, ge=1, le=2000)


def now_of(request: Request) -> datetime:
    return request.app.state.clock.now


def _iso_le(s: Optional[str], now: datetime) -> bool:
    return s is not None and s <= now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _customer(c, now):
    churned = _iso_le(c.get("churned_at"), now)
    return {**c, "status": "churned" if churned else "active", "churned_at": c["churned_at"] if churned else None}


def _pro(p, now):
    churned = _iso_le(p.get("churned_at"), now)
    return {**p, "status": "churned" if churned else "active", "churned_at": p["churned_at"] if churned else None}


@app.get("/v1/regions", response_model=RegionList, tags=["marketplace"])
def list_regions():
    return {"data": get_store().regions}


@app.get("/v1/verticals", response_model=VerticalList, tags=["marketplace"])
def list_verticals():
    return {"data": get_store().verticals}


@app.get("/v1/service-types", response_model=ServiceTypeList, tags=["marketplace"])
def list_service_types():
    return {"data": get_store().service_types}


@app.get("/v1/customers", response_model=CustomerPage, tags=["marketplace"])
def list_customers(request: Request, region_id: Optional[str] = None, status: Optional[str] = None,
                   limit: int = LIMIT, cursor: Optional[str] = None):
    now, s = now_of(request), get_store()
    nows = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [_customer(c, now) for cid, c in sorted(s.customers.items()) if c["created_at"] <= nows]
    rows = [c for c in rows if (not region_id or c["region_id"] == region_id) and (not status or c["status"] == status)]
    return paginate(rows, limit, cursor)


@app.get("/v1/customers/{customer_id}", response_model=Customer, tags=["marketplace"])
def get_customer(request: Request, customer_id: str):
    now, s = now_of(request), get_store()
    c = s.customers.get(customer_id)
    if not c or c["created_at"] > now.strftime("%Y-%m-%dT%H:%M:%SZ"):
        raise HTTPException(404, detail={"error": "not_found"})
    return _customer(c, now)


@app.get("/v1/pros", response_model=ProPage, tags=["marketplace"])
def list_pros(request: Request, region_id: Optional[str] = None, status: Optional[str] = None,
              delivery_model: Optional[str] = None, limit: int = LIMIT, cursor: Optional[str] = None):
    now, s = now_of(request), get_store()
    rows = [_pro(p, now) for pid, p in sorted(s.pros.items()) if p["onboarded_at"] <= now.date().isoformat()]
    rows = [p for p in rows if (not region_id or region_id in p["service_areas"])
            and (not status or p["status"] == status)
            and (not delivery_model or p["delivery_model"] == delivery_model)]
    return paginate(rows, limit, cursor)


@app.get("/v1/pros/{pro_id}", response_model=Pro, tags=["marketplace"])
def get_pro(request: Request, pro_id: str):
    now, s = now_of(request), get_store()
    p = s.pros.get(pro_id)
    if not p or p["onboarded_at"] > now.date().isoformat():
        raise HTTPException(404, detail={"error": "not_found"})
    return _pro(p, now)


@app.get("/v1/bookings", response_model=BookingPage, tags=["marketplace"])
def list_bookings(request: Request, customer_id: Optional[str] = None, limit: int = LIMIT,
                  cursor: Optional[str] = None):
    now, s = now_of(request), get_store()
    nows = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for bid, b in sorted(s.bookings.items()):
        if b["created_at"] > nows or (customer_id and b["customer_id"] != customer_id):
            continue
        churned = _iso_le(s.customers[b["customer_id"]].get("churned_at"), now)
        rows.append({**b, "status": "cancelled" if churned else "active"})
    return paginate(rows, limit, cursor)


@app.get("/v1/bookings/{booking_id}", response_model=Booking, tags=["marketplace"])
def get_booking(request: Request, booking_id: str):
    now, s = now_of(request), get_store()
    b = s.bookings.get(booking_id)
    if not b or b["created_at"] > now.strftime("%Y-%m-%dT%H:%M:%SZ"):
        raise HTTPException(404, detail={"error": "not_found"})
    churned = _iso_le(s.customers[b["customer_id"]].get("churned_at"), now)
    return {**b, "status": "cancelled" if churned else "active"}


@app.get("/v1/jobs", response_model=JobPage, tags=["marketplace"])
def list_jobs(request: Request, region_id: Optional[str] = None, vertical: Optional[str] = None,
              service_type: Optional[str] = None, status: Optional[str] = None, pro_id: Optional[str] = None,
              customer_id: Optional[str] = None, scheduled_from: Optional[str] = None,
              scheduled_to: Optional[str] = None, updated_since: Optional[str] = None,
              limit: int = LIMIT, cursor: Optional[str] = None):
    now, s = now_of(request), get_store()
    rows = []
    for jid in s.job_ids_sorted:
        j = s.jobs[jid]
        if (region_id and j["region_id"] != region_id) or (vertical and j["vertical"] != vertical) or \
           (service_type and j["service_type"] != service_type) or (customer_id and j["customer_id"] != customer_id):
            continue
        st = s.job_state(jid, now)
        if st is None:
            continue
        if (status and st["status"] != status) or (pro_id and st["pro_id"] != pro_id) or \
           (scheduled_from and st["scheduled_date"] < scheduled_from) or \
           (scheduled_to and st["scheduled_date"] > scheduled_to) or \
           (updated_since and st["updated_at"] < updated_since):
            continue
        rows.append(st)
    return paginate(rows, limit, cursor)


@app.get("/v1/jobs/{job_id}", response_model=Job, tags=["marketplace"])
def get_job(request: Request, job_id: str):
    s = get_store()
    st = s.job_state(job_id, now_of(request)) if job_id in s.jobs else None
    if st is None:
        raise HTTPException(404, detail={"error": "not_found"})
    return st


@app.get("/v1/jobs/{job_id}/events", response_model=EventPage, tags=["marketplace"])
def get_job_events(request: Request, job_id: str):
    s = get_store()
    if job_id not in s.jobs or s.job_state(job_id, now_of(request)) is None:
        raise HTTPException(404, detail={"error": "not_found"})
    evs = [{k: v for k, v in e.items() if k != "_t"} for e in s.job_events(job_id, now_of(request))]
    return {"data": evs, "has_more": False, "next_cursor": None}


@app.get("/v1/events", response_model=EventPage, tags=["marketplace"])
def list_events(request: Request, after: Optional[str] = Query(None, description="Opaque cursor from a previous page"),
                types: Optional[str] = Query(None, description="Comma-separated event types"),
                limit: int = Query(500, ge=1, le=2000)):
    """Job event feed in occurrence order. Poll with the returned cursor to receive new events."""
    now, s = now_of(request), get_store()
    key = None
    if after:
        raw = decode_cursor(after)
        try:
            ts, eid = raw.split("|")
            key = (datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"), int(eid))
        except ValueError:
            raise HTTPException(400, detail={"error": "invalid_cursor"})
    tset = set(types.split(",")) if types else None
    evs, more = s.visible_events_after(key, now, limit, tset)
    if evs:
        last = evs[-1]
        cur = encode_cursor(f"{last['ts']}|{last['event_id']}")
    else:
        cur = after
    return {"data": [{k: v for k, v in e.items() if k != "_t"} for e in evs], "has_more": more, "next_cursor": cur}


@app.get("/v1/payouts", response_model=PayoutPage, tags=["marketplace"])
def list_payouts(request: Request, pro_id: Optional[str] = None, paid_from: Optional[str] = None,
                 paid_to: Optional[str] = None, limit: int = LIMIT, cursor: Optional[str] = None):
    now, s = now_of(request), get_store()
    evs, _ = s.visible_events_after(None, now, 10 ** 9, {"paid"})
    rows = []
    for e in evs:
        st_pro = None
        for je in s.by_job[e["job_id"]]:
            if je["type"] == "completed":
                st_pro = je.get("pro_id")
        if (pro_id and st_pro != pro_id) or (paid_from and e["ts"] < paid_from) or (paid_to and e["ts"] > paid_to):
            continue
        rows.append({"job_id": e["job_id"], "pro_id": st_pro, "paid_at": e["ts"], "amount": e["amount"],
                     "pro_payout": e["pro_payout"], "commission": e["commission"]})
    return paginate(rows, limit, cursor)
