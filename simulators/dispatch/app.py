"""Pro app / dispatch simulator (minimal): Pro availability, capacity, workload and service areas.

Availability is published ahead (Pros set their schedules), so future days are visible up to
14 days out. Booked counts come from the marketplace's current job states.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel

from simulators.common.service import make_app
from simulators.world.store import get_store

PUBLISH_AHEAD_DAYS = 14
BOOKED_STATUSES = {"claimed", "in_progress", "completed", "paid"}


class ProDay(BaseModel):
    pro_id: str
    date: str
    available: bool
    capacity_jobs: int
    booked_jobs: int
    open_slots: int


class ProDayList(BaseModel):
    data: List[ProDay]


class ServiceArea(BaseModel):
    pro_id: str
    region_ids: List[str]
    skills: List[str]
    status: str


class ServiceAreaList(BaseModel):
    data: List[ServiceArea]


app = make_app(
    "dispatch", "Pro Dispatch API (simulator)",
    "Simulated Pro app / dispatch system: availability, stated capacity, booked workload and service areas. "
    "Synthetic data.", token_env="DISPATCH_TOKEN", default_token="dev-dispatch-token")

_by_orig_date: Dict[str, List[str]] = {}


def _jobs_near(d: date) -> List[str]:
    s = get_store()
    if not _by_orig_date:
        idx = defaultdict(list)
        for jid, j in s.jobs.items():
            idx[j["original_scheduled_date"]].append(jid)
        _by_orig_date.update(idx)
    out = []
    for k in range(0, 10):   # reschedules move a job at most a few days later
        out += _by_orig_date.get((d - timedelta(days=k)).isoformat(), [])
    return out


def _booked(d: date, now: datetime) -> Dict[str, int]:
    s, counts = get_store(), defaultdict(int)
    for jid in _jobs_near(d):
        st = s.job_state(jid, now)
        if st and st["pro_id"] and st["scheduled_date"] == d.isoformat() and st["status"] in BOOKED_STATUSES:
            counts[st["pro_id"]] += 1
    return counts


def _active(p: dict, d: date, now: datetime) -> bool:
    nows = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if p["onboarded_at"] > d.isoformat():
        return False
    return not (p.get("churned_at") and p["churned_at"] <= nows)


def _row(pid: str, d: date, now: datetime, booked: Dict[str, int]) -> dict:
    s = get_store()
    pd = s.pro_days.get((pid, d.isoformat()), {"available": False, "capacity_jobs": 0})
    avail = pd["available"] and _active(s.pros[pid], d, now)
    cap = pd["capacity_jobs"] if avail else 0
    b = booked.get(pid, 0)
    return {"pro_id": pid, "date": d.isoformat(), "available": avail, "capacity_jobs": cap, "booked_jobs": b,
            "open_slots": max(0, cap - b)}


def _check_date(s: str, now: datetime) -> date:
    try:
        d = date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, detail={"error": "invalid_date"})
    if d > now.date() + timedelta(days=PUBLISH_AHEAD_DAYS):
        raise HTTPException(400, detail={"error": "not_published_yet", "max_days_ahead": PUBLISH_AHEAD_DAYS})
    return d


@app.get("/v1/availability", response_model=ProDayList, tags=["dispatch"])
def availability(request: Request, date_: str = Query(..., alias="date"), region_id: Optional[str] = None):
    """Every Pro's availability, capacity and booked workload for one date (optionally one region)."""
    now = request.app.state.clock.now
    d = _check_date(date_, now)
    s = get_store()
    booked = _booked(d, now)
    pids = [pid for pid, p in sorted(s.pros.items())
            if (not region_id or region_id in p["service_areas"]) and p["onboarded_at"] <= now.date().isoformat()]
    return {"data": [_row(pid, d, now, booked) for pid in pids]}


@app.get("/v1/pros/{pro_id}/availability", response_model=ProDayList, tags=["dispatch"])
def pro_availability(request: Request, pro_id: str, date_from: str = Query(..., alias="from"),
                     date_to: str = Query(..., alias="to")):
    now = request.app.state.clock.now
    s = get_store()
    if pro_id not in s.pros or s.pros[pro_id]["onboarded_at"] > now.date().isoformat():
        raise HTTPException(404, detail={"error": "not_found"})
    lo, hi = _check_date(date_from, now), _check_date(date_to, now)
    if (hi - lo).days > 120:
        raise HTTPException(400, detail={"error": "range_too_large"})
    out, d = [], lo
    while d <= hi:
        out.append(_row(pro_id, d, now, _booked(d, now)))
        d += timedelta(days=1)
    return {"data": out}


@app.get("/v1/pros/{pro_id}/workload", response_model=ProDay, tags=["dispatch"])
def workload(request: Request, pro_id: str, date_: str = Query(..., alias="date")):
    now = request.app.state.clock.now
    s = get_store()
    if pro_id not in s.pros:
        raise HTTPException(404, detail={"error": "not_found"})
    d = _check_date(date_, now)
    return _row(pro_id, d, now, _booked(d, now))


@app.get("/v1/service-areas", response_model=ServiceAreaList, tags=["dispatch"])
def service_areas(request: Request):
    now = request.app.state.clock.now
    nows = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    s = get_store()
    return {"data": [{"pro_id": pid, "region_ids": p["service_areas"], "skills": p["skills"],
                      "status": "churned" if p.get("churned_at") and p["churned_at"] <= nows else "active"}
                     for pid, p in sorted(s.pros.items()) if p["onboarded_at"] <= now.date().isoformat()]}
