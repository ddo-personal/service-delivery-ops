"""Approvals and execution (Rule 2: humans authorize every action; agents never act).

  propose()      an agent or a person puts a proposal in the queue (sim actions are dry-run first)
  approve()      a named human approves one proposal:
                   action (T1) -> re-validated by dry-run, then executed against the simulator
                   policy (T2) -> becomes an active policy with explicit caps
                   task   (T0) -> assigned to its owner; code never executes it
                   experiment (T2) -> pre-registered (spec hash in the audit log) and starts enrolling
  reject()       a named human rejects it
  run_policies() executes matching actions under active policies, within caps, every sync cycle
  kill switch    stops all execution at once; policies can also be paused or killed one by one

Everything is written to the hash-chained audit log. Executions go only to the simulated actions
API (the client refuses otherwise).
"""

from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional

from ops import config
from ops.clients.actions import ActionsClient, ExecutionRefused
from ops.clients.base import ApiError
from ops.opsdb import OpsDB

TS = "%Y-%m-%dT%H:%M:%SZ"
UNCLAIMED = {"requested", "priced", "offered"}
AGENT_ACTORS = {"analysis_agent", "intervention_agent", "monitoring_agent", "fake", "offline", "system", "policy_runner",
                "experiment_runner", "executor", "actions_api"}


class ProposalError(Exception):
    pass


class NotAllowed(Exception):
    pass


def validate_policy(spec: dict, limits: dict, playbook: dict) -> List[str]:
    """A policy must state every cap explicitly and stay inside the hard limits."""
    errs = []
    need = ["action", "amount_usd", "max_amount_per_job_usd", "weekly_budget_usd", "max_actions_per_week",
            "expires_in_days", "eligibility"]
    missing = [k for k in need if spec.get(k) is None]
    if missing:
        return [f"policy must state {', '.join(missing)}"]
    if spec["action"] not in limits["action_types"]:
        errs.append(f"action {spec['action']} cannot run as a policy (allowed: {limits['action_types']})")
    if not (0 <= spec["amount_usd"] <= spec["max_amount_per_job_usd"] <= limits["max_amount_per_job_usd"]):
        errs.append(f"amount must be <= max per job <= {limits['max_amount_per_job_usd']} USD")
    if not (0 <= spec["weekly_budget_usd"] <= limits["max_weekly_budget_usd"]):
        errs.append(f"weekly budget must be <= {limits['max_weekly_budget_usd']} USD")
    if not (1 <= spec["max_actions_per_week"] <= 500):
        errs.append("max_actions_per_week must be between 1 and 500")
    if not (1 <= spec["expires_in_days"] <= limits["max_expiry_days"]):
        errs.append(f"expiry must be 1..{limits['max_expiry_days']} days")
    el = spec["eligibility"] or {}
    if not (el.get("service_type") or el.get("region_id")):
        errs.append("eligibility must narrow scope by service_type and/or region_id")
    if not el.get("within_hours"):
        errs.append("eligibility.within_hours is required")
    if spec["action"] == "offer_incentive" and spec["amount_usd"] < 1:
        errs.append("an incentive policy needs amount_usd >= 1")
    if spec["action"] == "contact_customer" and spec.get("template") not in playbook["contact_customer"]["templates"]:
        errs.append("contact_customer policy needs a valid template")
    return errs


class Executor:
    def __init__(self, db: OpsDB, actions: ActionsClient, now: Callable[[], datetime],
                 playbook_cfg: Optional[dict] = None, window_start_hour: Optional[int] = None):
        pb = playbook_cfg or config.playbook()
        self.db, self.actions, self._now = db, actions, now
        self.playbook, self.limits = pb["actions"], pb["policy_limits"]
        self.wsh = window_start_hour if window_start_hour is not None else config.standards()["service_window_start_hour"]

    def now_s(self) -> str:
        return self._now().strftime(TS)

    @property
    def kill_switch(self) -> bool:
        return bool(self.db.setting("kill_switch", False))

    # ---------------------------------------------------------------- queue
    def propose(self, action: str, target: str, payload: dict, source: str, rationale: Optional[dict] = None,
                policy: bool = False, origin_ref: Optional[str] = None, run_ref: Optional[str] = None,
                experiment: bool = False) -> dict:
        spec = self.playbook.get(action)
        if not spec:
            raise ProposalError(f"{action} is not a playbook action")
        if experiment:
            from ops import experiments
            errs = experiments.validate(payload, self.limits)
            if errs:
                raise ProposalError("; ".join(errs))
            kind, tier = "experiment", "T2"
        elif policy:
            errs = validate_policy({**payload, "action": action}, self.limits, self.playbook)
            if errs:
                raise ProposalError("; ".join(errs))
            kind, tier = "policy", "T2"
        elif spec["kind"] == "ops_task":
            kind, tier = "task", "T0"
        else:
            kind, tier = "action", "T1"
            dr = self.actions.dry_run(self._body(action, target, payload))
            if not dr["valid"]:
                raise ProposalError("dry-run failed: " + "; ".join(dr["errors"]))
            payload = {**payload, "dry_run": dr}
        pid = self.db.new_id("PRP")
        row = {"id": pid, "kind": kind, "action": action, "tier": tier, "target": target, "payload": payload,
               "rationale": rationale, "source": source, "origin_ref": origin_ref, "run_ref": run_ref,
               "status": "pending", "created_sim": self.now_s(), "created_wall": datetime.now(timezone.utc).strftime(TS)}
        self.db.insert("proposals", row)
        self.db.audit(source, "proposed", pid, {"kind": kind, "action": action, "target": target, "tier": tier,
                                                "payload": payload, "origin": origin_ref}, self.now_s())
        return self.db.get("proposals", pid)

    def _body(self, action: str, target: str, payload: dict, **auth) -> dict:
        b = {"type": action, "params": {k: payload[k] for k in ("amount", "to_pro_id", "template") if k in payload}}
        if self.playbook[action]["target"] == "pro":
            b["pro_id"] = target
            if payload.get("job_id"):
                b["job_id"] = payload["job_id"]
        else:
            b["job_id"] = target
        b.update({k: v for k, v in auth.items() if v})
        return b

    def _check_human(self, who: str):
        if not who or not who.strip():
            raise NotAllowed("an approver name is required")
        if who.strip().lower() in AGENT_ACTORS or who.strip().lower().startswith("agent"):
            raise NotAllowed("agents cannot approve or reject; a named person must")

    def approve(self, pid: str, who: str, note: str = "") -> dict:
        self._check_human(who)
        p = self.db.get("proposals", pid)
        if not p:
            raise NotAllowed(f"no proposal {pid}")
        if p["status"] != "pending":
            raise NotAllowed(f"{pid} is {p['status']}, not pending")
        if p["kind"] in ("action", "policy", "experiment") and self.kill_switch:
            raise NotAllowed("kill switch is on: no actions or policies can be approved until it is turned off")
        now = self.now_s()
        self.db.audit(who, "approved", pid, {"kind": p["kind"], "action": p["action"], "note": note}, now)
        self.db.update("proposals", pid, status="approved", decided_by=who, decided_sim=now, decision_note=note)
        if p["kind"] == "task":
            return self.db.get("proposals", pid)
        if p["kind"] == "experiment":
            from ops.experiments import spec_hash
            spec = {k: v for k, v in p["payload"].items() if k != "errors"}
            eid = self.db.new_id("EXP")
            start = self._now()
            enrol_end = start + timedelta(days=spec["enrol_days"])
            wait = spec["max_wait_days"] + (spec["pro_horizon_days"] + 1 if spec["unit"] == "pro" else 0)
            h = spec_hash(spec)
            self.db.insert("experiments", {"id": eid, "proposal_id": pid, "action": p["action"], "spec": spec,
                                           "spec_hash": h, "status": "running", "approved_by": who, "started_sim": now,
                                           "enrol_end_sim": enrol_end.strftime(TS),
                                           "readout_due_sim": (enrol_end + timedelta(days=wait)).strftime(TS)})
            self.db.update("proposals", pid, result={"experiment_id": eid})
            self.db.audit(who, "experiment_preregistered", eid, {"proposal_id": pid, "spec_hash": h, "spec": spec}, now)
            return self.db.get("proposals", pid)
        if p["kind"] == "policy":
            pol = self.db.new_id("POL")
            spec = {**p["payload"], "action": p["action"]}
            exp = (self._now() + timedelta(days=spec["expires_in_days"])).strftime(TS)
            self.db.insert("policies", {"id": pol, "proposal_id": pid, "action": p["action"], "spec": spec,
                                        "status": "active", "approved_by": who, "created_sim": now, "expires_sim": exp})
            self.db.update("proposals", pid, result={"policy_id": pol})
            self.db.audit(who, "policy_activated", pol, {"proposal_id": pid, "spec": spec, "expires": exp}, now)
            return self.db.get("proposals", pid)
        res = self._execute(p["action"], p["target"], p["payload"], proposal_id=pid, actor=who)
        self.db.update("proposals", pid, status="executed" if res["status"] == "executed" else "failed", result=res)
        return self.db.get("proposals", pid)

    def reject(self, pid: str, who: str, note: str = "") -> dict:
        self._check_human(who)
        p = self.db.get("proposals", pid)
        if not p or p["status"] != "pending":
            raise NotAllowed(f"{pid} is not pending")
        now = self.now_s()
        self.db.update("proposals", pid, status="rejected", decided_by=who, decided_sim=now, decision_note=note)
        self.db.audit(who, "rejected", pid, {"note": note}, now)
        return self.db.get("proposals", pid)

    # ---------------------------------------------------------------- execution
    def _execute(self, action: str, target: str, payload: dict, proposal_id: Optional[str] = None,
                 policy_id: Optional[str] = None, actor: str = "system") -> dict:
        now = self.now_s()
        if self.kill_switch:
            return self._record(action, target, payload, proposal_id, policy_id, "blocked", None, "kill switch on")
        key = proposal_id or f"{policy_id}:{target}"
        body = self._body(action, target, payload, approval_id=proposal_id, policy_id=policy_id)
        body["requested_by"] = actor
        try:
            dr = self.actions.dry_run(body)
            if not dr["valid"]:
                return self._record(action, target, payload, proposal_id, policy_id, "failed", None,
                                    "dry-run failed at execution time: " + "; ".join(dr["errors"]))
            rec = self.actions.execute(body, idempotency_key=key)
        except (ApiError, ExecutionRefused) as e:
            return self._record(action, target, payload, proposal_id, policy_id, "failed", None, str(e))
        out = self._record(action, target, payload, proposal_id, policy_id, "executed", rec, None)
        self.db.audit("actions_api", "executed", rec["action_id"],
                      {"proposal_id": proposal_id, "policy_id": policy_id, "action": action, "target": target,
                       "cost_usd": rec["cost_usd"], "result": rec["result"]}, now)
        return out

    def _record(self, action, target, payload, proposal_id, policy_id, status, rec, error) -> dict:
        job = target if self.playbook[action]["target"] == "job" else payload.get("job_id")
        pro = target if self.playbook[action]["target"] == "pro" else \
            payload.get("to_pro_id") or (rec or {}).get("pro_id")    # a reassignment records the new Pro
        row = {"sim_action_id": (rec or {}).get("action_id"), "proposal_id": proposal_id, "policy_id": policy_id,
               "action": action, "job_id": job, "pro_id": pro,
               "params": {k: payload[k] for k in ("amount", "to_pro_id", "template") if k in payload},
               "cost_usd": (rec or {}).get("cost_usd", 0.0), "executed_sim": self.now_s(), "status": status,
               "error": error}
        self.db.insert("executions", row)
        if status != "executed":
            self.db.audit("executor", f"execution_{status}", proposal_id or policy_id,
                          {"action": action, "target": target, "error": error}, self.now_s())
        return {"status": status, "error": error, "sim_action": rec}

    # ---------------------------------------------------------------- kill switch / policy control
    def set_kill_switch(self, on: bool, who: str, reason: str = ""):
        self._check_human(who)
        self.db.set_setting("kill_switch", bool(on))
        self.db.audit(who, "kill_switch_on" if on else "kill_switch_off", None, {"reason": reason}, self.now_s())

    def set_policy_status(self, pol_id: str, status: str, who: str, note: str = ""):
        self._check_human(who)
        pol = self.db.get("policies", pol_id)
        if not pol:
            raise NotAllowed(f"no policy {pol_id}")
        if pol["status"] in ("killed", "expired"):
            raise NotAllowed(f"{pol_id} is {pol['status']} (terminal)")
        if status not in ("active", "paused", "killed"):
            raise NotAllowed("status must be active, paused or killed")
        self.db.update("policies", pol_id, status=status, status_note=note)
        self.db.audit(who, f"policy_{status}", pol_id, {"note": note}, self.now_s())

    def week_start(self, t: datetime) -> datetime:
        d = t.date() - timedelta(days=t.weekday())
        return datetime(d.year, d.month, d.day)

    def policy_spend(self, pol_id: str) -> Dict[str, float]:
        ws = self.week_start(self._now()).strftime(TS)
        tried = self.db.select("executions", "policy_id = ?", (pol_id,), limit=100000)
        rows = [r for r in tried if r["status"] == "executed"]
        wk = [r for r in rows if r["executed_sim"] >= ws]
        return {"week_spend_usd": sum(r["cost_usd"] or 0 for r in wk), "week_actions": len(wk),
                "total_spend_usd": sum(r["cost_usd"] or 0 for r in rows), "total_actions": len(rows),
                "done_targets": {r["job_id"] for r in tried}}

    def eligible_jobs(self, spec: dict, replica) -> List[dict]:
        el, now = spec["eligibility"], self._now()
        horizon = timedelta(hours=float(el["within_hours"]))
        severe = replica.extra.get("severe_forecast", set()) if spec["action"] == "contact_customer" else None
        out = []
        with replica.lock:
            for j in replica.jobs.values():
                if el.get("service_type") and j["service_type"] != el["service_type"]:
                    continue
                if el.get("region_id") and j["region_id"] != el["region_id"]:
                    continue
                d = datetime.strptime(j["scheduled_date"], "%Y-%m-%d")
                start = d + timedelta(hours=self.wsh)
                if not (now + timedelta(hours=float(el.get("min_hours", 2))) < start <= now + horizon):
                    continue
                if spec["action"] == "offer_incentive" and j["status"] not in UNCLAIMED:
                    continue
                if spec["action"] == "contact_customer":
                    if j["status"] in ("completed", "paid", "cancelled") or (j["region_id"], j["scheduled_date"]) not in severe:
                        continue
                out.append(j)
        return sorted(out, key=lambda j: (j["scheduled_date"], j["job_id"]))

    def run_policies(self, replica) -> List[dict]:
        """Execute matching actions under each active policy, within its caps. Called every sync."""
        done = []
        if self.kill_switch:
            return done
        now = self.now_s()
        for pol in self.db.select("policies", "status = 'active'", order="id"):
            if now >= pol["expires_sim"]:
                self.db.update("policies", pol["id"], status="expired")
                self.db.audit("policy_runner", "policy_expired", pol["id"], {}, now)
                continue
            spec = pol["spec"]
            if spec["amount_usd"] > min(spec["max_amount_per_job_usd"], self.limits["max_amount_per_job_usd"]):
                self.db.update("policies", pol["id"], status="paused", status_note="amount above cap")
                continue
            spent = self.policy_spend(pol["id"])
            # jobs enrolled in an experiment (either arm) are left alone, so control stays untreated
            spent["done_targets"] |= {r["unit_id"] for r in self.db.conn.execute("SELECT unit_id FROM assignments")}
            n_run = 0
            for j in self.eligible_jobs(spec, replica):
                if j["job_id"] in spent["done_targets"]:
                    continue
                if n_run >= self.limits["max_actions_per_run"]:
                    break
                if spent["week_actions"] >= spec["max_actions_per_week"]:
                    break
                if spent["week_spend_usd"] + spec["amount_usd"] > spec["weekly_budget_usd"] + 1e-9:
                    break
                payload = {"amount": spec["amount_usd"]} if spec["action"] == "offer_incentive" else \
                    {"template": spec["template"]}
                res = self._execute(spec["action"], j["job_id"], payload, policy_id=pol["id"], actor="policy_runner")
                spent["done_targets"].add(j["job_id"])
                if res["status"] == "executed":
                    spent["week_actions"] += 1
                    spent["week_spend_usd"] += res["sim_action"]["cost_usd"]
                    n_run += 1
                    done.append({"policy_id": pol["id"], "job_id": j["job_id"], **res})
        return done
