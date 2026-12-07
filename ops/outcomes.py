"""Fold each job's event history (from the replica) into the facts the standards judge.

Pure functions of API data. Weather excusal and quality complaints are filled in only when the
weather / CRM sources are connected (otherwise None = unknown).
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

TS = "%Y-%m-%dT%H:%M:%SZ"


def ts(s: str) -> datetime:
    return datetime.strptime(s, TS)


@dataclass
class JobOutcome:
    job_id: str
    region_id: str
    vertical: str
    service_type: str
    customer_id: str
    promised_date: date
    window_start: datetime
    cutoff: datetime
    held_at_cutoff: Optional[str]
    claimed_ever: bool
    first_claimer: Optional[str]
    dropped_by: List[str]
    cust_cancelled_at: Optional[datetime]
    sys_cancelled_at: Optional[datetime]
    completed_at: Optional[datetime]
    completing_pro: Optional[str]
    current_pro: Optional[str]
    pro_reschedules: List[Tuple[str, str]] = field(default_factory=list)   # (reason, from_date)
    excused: Optional[bool] = None               # severe weather on promised date (needs weather source)
    quality_complaint_at: Optional[datetime] = None
    quality_known: bool = False                  # CRM source connected


def fold(job: dict, events: List[dict], window_start_hour: int, claim_lead_hours: float) -> JobOutcome:
    promised = date.fromisoformat(job["original_scheduled_date"])
    hist, dropped, resched = [], [], []
    cust_c = sys_c = completed = None
    completing = current = first = None
    for e in sorted(events, key=lambda e: (e["ts"], e["event_id"])):
        t = e["type"]
        if t == "rescheduled":
            if e.get("initiated_by") == "customer":
                promised = date.fromisoformat(e["to_date"])
            else:
                resched.append((e.get("reason") or "", e.get("from_date") or ""))
        elif t == "claimed":
            hist.append((ts(e["ts"]), "claim", e["pro_id"]))
            first = first or e["pro_id"]
            current = e["pro_id"]
        elif t == "reassigned":
            hist.append((ts(e["ts"]), "claim", e["pro_id"]))
            current = e["pro_id"]
        elif t == "pro_cancelled":
            hist.append((ts(e["ts"]), "drop", e["pro_id"]))
            dropped.append(e["pro_id"])
            current = None
        elif t == "cancelled":
            if e.get("cancelled_by") == "customer":
                cust_c = ts(e["ts"])
            else:
                sys_c = ts(e["ts"])
        elif t == "completed":
            completed = ts(e["ts"])
            completing = e.get("pro_id")
    ws = datetime(promised.year, promised.month, promised.day, window_start_hour)
    cutoff = ws - timedelta(hours=claim_lead_hours)
    held = None
    for t, kind, pid in hist:
        if t <= cutoff:
            held = pid if kind == "claim" else None
    return JobOutcome(job["job_id"], job["region_id"], job["vertical"], job["service_type"], job["customer_id"],
                      promised, ws, cutoff, held, bool(hist), first, dropped, cust_c, sys_c, completed,
                      completing, current, resched)


def attach_weather(o: JobOutcome, severe_days: Set[Tuple[str, str]]):
    o.excused = (o.region_id, o.promised_date.isoformat()) in severe_days


def attach_quality(o: JobOutcome, quality_ticket_times: Dict[str, List[datetime]]):
    o.quality_known = True
    if o.completed_at:
        for t in sorted(quality_ticket_times.get(o.job_id, [])):
            if t <= o.completed_at + timedelta(days=7):
                o.quality_complaint_at = t
                break
