"""Actions simulator: the systems an ops team acts through (incentives, dispatch reassignment,
customer and Pro messaging), simulated.

POST /v1/actions/dry-run   validate and preview, changes nothing
POST /v1/actions           execute; REQUIRES approval_id or policy_id (defence in depth: the ops
                           app also checks approvals, caps and the kill switch before calling)
GET  /v1/actions[/{id}]    executed action records

An executed action changes the simulated world from "now" on (simulators/actions/response.py).
The response shows only the immediate, observable result, never the hidden outcome.
"""

import threading
import uuid
from datetime import date, timedelta
from typing import List, Literal, Optional

from fastapi import Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from simulators.actions.response import UNCLAIMED, World, respond
from simulators.common.service import iso, make_app, paginate
from simulators.world import physics as W
from simulators.world.store import get_store

ActionType = Literal["offer_incentive", "reassign_job", "contact_customer", "contact_pro"]
CUSTOMER_TEMPLATES = ("at_risk_notice", "weather_reschedule_offer", "delay_apology")
PRO_TEMPLATES = ("reliability_check", "capacity_check", "quality_followup")
MAX_INCENTIVE_USD = 100.0      # the incentive system's own hard limit
_LOCK = threading.Lock()


class ActionParams(BaseModel):
    amount: Optional[float] = Field(None, description="offer_incentive: USD added to the Pro payout")
    to_pro_id: Optional[str] = Field(None, description="reassign_job: Pro to move the job to")
    template: Optional[str] = Field(None, description="contact_*: message template")


class ActionRequest(BaseModel):
    type: ActionType
    job_id: Optional[str] = None
    pro_id: Optional[str] = None
    params: ActionParams = ActionParams()
    approval_id: Optional[str] = Field(None, description="Id of the human approval for this action")
    policy_id: Optional[str] = Field(None, description="Id of the approved policy this action runs under")
    requested_by: Optional[str] = None


class DryRunResult(BaseModel):
    valid: bool
    errors: List[str]
    would_do: Optional[str]
    estimated_cost_usd: float
    as_of: str


class ActionRecord(BaseModel):
    action_id: str
    type: ActionType
    job_id: Optional[str]
    pro_id: Optional[str]
    params: ActionParams
    approval_id: Optional[str]
    policy_id: Optional[str]
    requested_by: Optional[str]
    status: Literal["executed"]
    executed_at: str
    cost_usd: float
    result: dict


class ActionPage(BaseModel):
    data: List[ActionRecord]
    has_more: bool
    next_cursor: Optional[str]


app = make_app(
    "actions", "Actions API (simulator)",
    "Simulated incentive, dispatch and messaging systems. Executing requires an approval_id or a "
    "policy_id. Synthetic world only; nothing reaches a real person or system.",
    token_env="ACTIONS_TOKEN", default_token="dev-actions-token")


def validate(req: ActionRequest, now) -> tuple:
    """Return (errors, state, would_do, cost)."""
    s = get_store()
    errs, state, would, cost = [], None, None, 0.0
    p = req.params
    if req.job_id:
        if req.job_id not in s.jobs:
            return [f"unknown job {req.job_id}"], None, None, 0.0
        state = s.job_state(req.job_id, now)
        if state is None:
            return [f"job {req.job_id} does not exist yet"], None, None, 0.0
    elif req.type != "contact_pro":
        return ["job_id is required"], None, None, 0.0
    if req.type == "offer_incentive":
        if state["status"] not in UNCLAIMED:
            errs.append(f"job is {state['status']}; incentives apply only to unclaimed jobs")
        if W.window_start(date.fromisoformat(state["scheduled_date"])) - timedelta(hours=2) <= now:
            errs.append("too late: the job's claim deadline has passed")
        if p.amount is None or not (1.0 <= p.amount <= MAX_INCENTIVE_USD):
            errs.append(f"amount must be between 1 and {MAX_INCENTIVE_USD:.0f} USD")
        else:
            cost = p.amount
            would = (f"add ${p.amount:.2f} to {req.job_id}'s Pro payout (${state['pro_payout']:.2f} -> "
                     f"${state['pro_payout'] + p.amount:.2f}) and re-offer it")
    elif req.type == "reassign_job":
        if state["status"] != "claimed":
            errs.append(f"job is {state['status']}; only claimed, not-started jobs can be reassigned")
        to = p.to_pro_id
        if not to or to not in s.pros:
            errs.append("params.to_pro_id must be a known Pro")
        elif state["status"] == "claimed":
            if to == state["pro_id"]:
                errs.append("job is already with that Pro")
            else:
                d = date.fromisoformat(state["scheduled_date"])
                w = World(s, now, None)
                ok = dict(w.eligible(s.jobs[req.job_id], d, now, w.booked(d, req.job_id)))
                if to not in ok:
                    errs.append(f"{to} cannot take this job (service area, skill, availability or capacity)")
                else:
                    would = f"move {req.job_id} from {state['pro_id']} to {to} ({ok[to]} open slot(s) that day)"
    elif req.type == "contact_customer":
        if state["status"] in ("completed", "paid", "cancelled"):
            errs.append(f"job is {state['status']}")
        if p.template not in CUSTOMER_TEMPLATES:
            errs.append(f"params.template must be one of {list(CUSTOMER_TEMPLATES)}")
        else:
            would = f"send '{p.template}' to customer of {req.job_id}"
    elif req.type == "contact_pro":
        pid = req.pro_id or (state or {}).get("pro_id")
        if not pid or pid not in s.pros:
            errs.append("pro_id must be a known Pro (or job_id of a claimed job)")
        if p.template not in PRO_TEMPLATES:
            errs.append(f"params.template must be one of {list(PRO_TEMPLATES)}")
        elif pid in s.pros:
            would = f"send '{p.template}' to {pid}"
    return errs, state, (None if errs else would), (0.0 if errs else cost)


@app.post("/v1/actions/dry-run", response_model=DryRunResult, tags=["actions"])
def dry_run(request: Request, req: ActionRequest):
    """Validate an action and preview it. Changes nothing."""
    now = request.app.state.clock.now
    errs, _, would, cost = validate(req, now)
    return {"valid": not errs, "errors": errs, "would_do": would, "estimated_cost_usd": cost, "as_of": iso(now)}


@app.post("/v1/actions", response_model=ActionRecord, status_code=201, tags=["actions"])
def execute(request: Request, req: ActionRequest, idempotency_key: Optional[str] = Header(None)):
    """Execute an approved action against the simulated world."""
    if not (req.approval_id or req.policy_id):
        raise HTTPException(403, detail={"error": "authorization_required",
                                         "message": "execute requires approval_id or policy_id"})
    s = get_store()
    with _LOCK:
        if idempotency_key and idempotency_key in s.idempotency:
            return s.idempotency[idempotency_key]
        now = request.app.state.clock.now
        errs, state, would, cost = validate(req, now)
        if errs:
            raise HTTPException(422, detail={"error": "invalid_action", "message": "; ".join(errs)})
        rec = {"action_id": f"ACT-{uuid.uuid4().hex[:10]}", "type": req.type, "job_id": req.job_id,
               "pro_id": req.pro_id or (state or {}).get("pro_id"), "params": req.params.model_dump(),
               "approval_id": req.approval_id, "policy_id": req.policy_id, "requested_by": req.requested_by,
               "status": "executed", "executed_at": iso(now), "cost_usd": cost}
        events, tickets, result = respond(s, rec, state, now)
        if events:
            events[0]["action_id"] = rec["action_id"]     # the action's own event
        # a single event (message sent, no change to what happens next) is appended; otherwise the
        # job's future is replaced by the new branch
        if len(events) > 1 or tickets is not None:
            s.replace_future_events(req.job_id, now, events)
            if tickets is not None:
                s.replace_future_tickets(req.job_id, now, tickets)
        elif events:
            s.replace_future_events(events[0]["job_id"], now,
                                    [events[0]] + [{k: v for k, v in e.items() if k not in ("_t", "event_id")}
                                                   for e in s.by_job.get(events[0]["job_id"], []) if e["_t"] > now])
        rec["result"] = {**result, "would_do": would}
        s.actions.append(rec)
        if idempotency_key:
            s.idempotency[idempotency_key] = rec
        return rec


@app.get("/v1/actions", response_model=ActionPage, tags=["actions"])
def list_actions(request: Request, job_id: Optional[str] = None, policy_id: Optional[str] = None,
                 type: Optional[ActionType] = None, limit: int = Query(100, ge=1, le=1000),
                 cursor: Optional[str] = None):
    rows = [a for a in get_store().actions if (not job_id or a["job_id"] == job_id)
            and (not policy_id or a["policy_id"] == policy_id) and (not type or a["type"] == type)]
    return paginate(rows, limit, cursor)


@app.get("/v1/actions/{action_id}", response_model=ActionRecord, tags=["actions"])
def get_action(action_id: str):
    a = next((a for a in get_store().actions if a["action_id"] == action_id), None)
    if not a:
        raise HTTPException(404, detail={"error": "not_found", "message": f"no action {action_id}"})
    return a
