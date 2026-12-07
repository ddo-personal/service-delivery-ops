"""Candidate interventions, built by code (Rule 3: code computes every number).

For an at-risk job or an accepted diagnosis, enumerate the playbook options that fit, with every
amount, budget, cap and count computed here and registered as a fact. Sim actions are dry-run
against the actions API so the preview and validity are real. The Intervention agent only chooses
among these candidates (or "no action") and explains why.
"""

import math
import statistics
from collections import Counter
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from ops import config
from ops.agents.tools import ToolContext
from ops.clients.actions import ActionsClient
from ops.clients.base import ApiError

TS = "%Y-%m-%dT%H:%M:%SZ"
UNCLAIMED = {"requested", "priced", "offered"}


def reassign_targets(replica, job: dict, k: int) -> List[tuple]:
    """Up to k (open_slots, pro_id) for Pros who serve the job's region and skill and have open slots
    that day, most open slots first."""
    slots = replica.extra.get("open_slots", {})
    opts = []
    for pid, p in replica.pros.items():
        if pid == job.get("pro_id") or p.get("churned_at") or job["region_id"] not in p["service_areas"] \
                or job["service_type"] not in p["skills"]:
            continue
        n = slots.get((pid, job["scheduled_date"]), 0)
        if n > 0:
            opts.append((n, pid))
    return sorted(opts, reverse=True)[:k]


class Builder:
    def __init__(self, ctx: ToolContext, actions: Optional[ActionsClient], playbook_cfg: Optional[dict] = None):
        pb = playbook_cfg or config.playbook()
        self.ctx, self.eng, self.reg = ctx, ctx.engine, ctx.reg
        self.actions = actions
        self.pb, self.limits, self.cc = pb["actions"], pb["policy_limits"], pb["candidates"]
        self.out: List[dict] = []

    # ------------------------------------------------------------ helpers
    def src(self, endpoint: str, computation: str, query: Optional[dict] = None, service: str = "marketplace") -> dict:
        return {"service": service, "endpoint": endpoint, "query": query or {}, "as_of": self.eng.now.strftime(TS),
                "computation": computation}

    def add(self, kind: str, action: str, target: str, payload: dict, facts: Dict[str, dict], note: str):
        cid = f"C{len(self.out) + 1}"
        c = {"candidate_id": cid, "kind": kind, "action": action, "tier": {"policy": "T2", "action": "T1",
                                                                             "task": "T0", "none": "-",
                                                                             "experiment": "T2"}[kind],
             "target": target, "payload": payload, "facts": facts, "note": note}
        if kind == "action" and self.actions is not None:
            body = {"type": action, "params": {k: payload[k] for k in ("amount", "to_pro_id", "template") if k in payload}}
            body["pro_id" if self.pb[action]["target"] == "pro" else "job_id"] = target
            try:
                dr = self.actions.dry_run(body)
            except ApiError as e:
                dr = {"valid": False, "errors": [str(e)], "would_do": None}
            if not dr["valid"]:
                return None      # not offered: the system would refuse it
            c["preview"] = dr["would_do"]
        self.ctx.note(target)
        self.out.append(c)
        return c

    def fleet_pph(self, service_type: str) -> Optional[float]:
        """Median payout per standard hour over jobs requested in the last 28 days (all services)."""
        r, now = self.eng.replica, self.eng.now
        vals = []
        for j in r.jobs.values():
            t = datetime.strptime(j["requested_at"], TS)
            dur = r.service_types.get(j["service_type"], {}).get("standard_duration_hours")
            if dur and now - timedelta(days=28) < t <= now:
                vals.append(j["pro_payout"] / dur)
        return statistics.median(vals) if vals else None

    def gap_amount(self, job_or_service: dict) -> Optional[float]:
        """USD that brings a job's payout per standard hour up to the fleet median (rounded up)."""
        r = self.eng.replica
        dur = r.service_types.get(job_or_service["service_type"], {}).get("standard_duration_hours")
        fpph = self.fleet_pph(job_or_service["service_type"])
        if not dur or not fpph:
            return None
        gap = fpph * dur - job_or_service["pro_payout"]
        return float(math.ceil(gap)) if gap >= 1 else None

    def task_note(self, action: str, prefix: str = "") -> str:
        d = self.pb[action]["description"]
        return prefix + (d[len("Ops task. "):] if d.startswith("Ops task. ") else d)

    def none(self):
        self.add("none", "no_action", "-", {}, {}, "Do nothing now.")

    # ------------------------------------------------------------ at-risk job
    def for_job(self, risk: dict) -> List[dict]:
        r, now = self.eng.replica, self.eng.now
        j = r.jobs[risk["job_id"]]
        jid = j["job_id"]
        self.ctx.note(jid, j["region_id"], j["service_type"], j.get("pro_id"))
        s = self.src(f"GET /v1/jobs/{jid}", f"at-risk candidates for {jid}")
        base = {"hours_to_window": self.reg.ref(risk["hours_to_window"], "hours", f"{jid} hours until window", s),
                "pro_payout": self.reg.ref(j["pro_payout"], "usd", f"{jid} current Pro payout", s)}
        rules = {x["rule"] for x in risk["rules"]}
        if j["status"] in UNCLAIMED:
            gap = self.gap_amount(j)
            amounts = sorted({a for a in ([gap] if gap else []) + list(self.cc["incentive_tiers_usd"])
                              if a and a <= self.limits["max_amount_per_job_usd"]})
            for a in amounts:
                lab = "payout-gap amount (to fleet median payout per standard hour)" if a == gap else "standard tier"
                self.add("action", "offer_incentive", jid, {"amount": a},
                         {**base, "amount": self.reg.ref(a, "usd", f"incentive for {jid}: {lab}", s),
                          "new_payout": self.reg.ref(j["pro_payout"] + a, "usd", f"{jid} payout with incentive", s)},
                         f"Incentive, {lab}.")
        if j["status"] == "claimed" and rules & {"R2", "R3"}:
            for n, pid in reassign_targets(r, j, self.cc["reassign_max_options"]):
                ds = self.src("GET /v1/availability", f"open slots of {pid} on {j['scheduled_date']}",
                              {"date": j["scheduled_date"]}, service="dispatch")
                self.add("action", "reassign_job", jid, {"to_pro_id": pid},
                         {**base, "open_slots": self.reg.ref(n, "count", f"{pid} open slots on {j['scheduled_date']}", ds)},
                         f"Move the job to {pid}, which has open slots that day.")
            tpl = "capacity_check" if "R2" in rules else "reliability_check"
            self.add("action", "contact_pro", j["pro_id"], {"template": tpl, "job_id": jid}, base,
                     f"Message the current Pro ({tpl}).")
        if "W1" in rules or (j["status"] in UNCLAIMED and risk["hours_to_window"] < 36):
            tpl = "weather_reschedule_offer" if "W1" in rules else "at_risk_notice"
            self.add("action", "contact_customer", jid, {"template": tpl}, base, f"Message the customer ({tpl}).")
        if "R4" in rules:
            self.add("task", "recruit_pros", j["region_id"], {}, base, "Ops task: region is short of Pro slots.")
        self.none()
        return self.out

    # ------------------------------------------------------------ diagnosis
    def for_diagnosis(self, analysis_result: dict) -> List[dict]:
        f, d = analysis_result["finding"], analysis_result["diagnosis"]
        dim, sl = f["dimension"], f["slice"]
        cat = d["root_cause"]["category"]
        self.ctx.note(sl)
        if dim in ("region", "service_type") and cat in ("capacity", "pricing", "demand_mix", "other", "seasonality"):
            self.incentive_policy(dim, sl)
        if dim == "region" and cat == "weather":
            self.weather_policy(sl)
        # a randomized test of the matching action, for when its effect here is uncertain
        if dim in ("region", "service_type") and cat in ("capacity", "pricing", "demand_mix", "other", "seasonality"):
            self.experiment("offer_incentive", {("region_id" if dim == "region" else "service_type"): sl})
        if dim == "region" and cat == "weather":
            self.experiment("contact_customer", {"region_id": sl})
        if dim == "pro_id":
            tpl = {"quality": "quality_followup", "capacity": "capacity_check"}.get(cat, "reliability_check")
            s = self.src(f"GET /v1/pros/{sl}", "diagnosis follow-up")
            self.add("action", "contact_pro", sl, {"template": tpl}, {}, f"Message {sl} ({tpl}).")
            self.add("task", "limit_pro_capacity", sl, {}, {}, f"Ops task: agree a daily claim cap with {sl}.")
            self.experiment("contact_pro", {})
        task_for = {"region": "recruit_pros", "service_type": "pricing_review"}
        if dim in task_for:
            self.add("task", task_for[dim], sl, {}, {}, self.task_note(task_for[dim]))
        for rec in d.get("recommendations", []):
            spec = self.pb.get(rec["action"])
            if spec and spec["kind"] == "ops_task" and not any(c["action"] == rec["action"] and c["target"] == rec["target"]
                                                               for c in self.out):
                self.add("task", rec["action"], rec["target"], {}, {}, self.task_note(rec["action"], "From the diagnosis. "))
        self.none()
        return self.out

    def incentive_policy(self, dim: str, sl: str):
        """Auto-offer an incentive to jobs in the slice still unclaimed close to their window."""
        r, now = self.eng.replica, self.eng.now
        key = "region_id" if dim == "region" else "service_type"
        win_h = self.cc["policy_window_hours"]
        wsh = self.eng.std_cfg["service_window_start_hour"]
        jobs = [j for j in r.jobs.values() if j[key] == sl]
        recent = [j for j in jobs if now - timedelta(days=28) < datetime.strptime(j["requested_at"], TS) <= now]
        if not recent:
            return
        # how many jobs per week were still unclaimed win_h before their window (last 4 weeks)
        late = 0
        for j in jobs:
            d = datetime.strptime(j["original_scheduled_date"], "%Y-%m-%d") + timedelta(hours=wsh)
            if not (now - timedelta(days=28) < d <= now):
                continue
            cut = d - timedelta(hours=win_h)
            claim = next((e["ts"] for e in r.events.get(j["job_id"], []) if e["type"] == "claimed"), None)
            if claim is None or datetime.strptime(claim, TS) > cut:
                late += 1
        per_week = late / 4
        gaps = [g for g in (self.gap_amount(j) for j in recent) if g]
        amount = float(min(max(5.0, statistics.median(gaps) if gaps else 10.0), self.limits["max_amount_per_job_usd"]))
        budget = float(min(math.ceil(amount * per_week * 1.5 / 50) * 50 or 50, self.limits["max_weekly_budget_usd"]))
        max_actions = max(1, min(500, math.ceil(per_week * 1.5)))
        s = self.src("GET /v1/jobs + GET /v1/events", f"incentive policy sizing for {dim}={sl}",
                     {key: sl, "weeks": 4})
        facts = {
            "late_claims_per_week": self.reg.ref(per_week, "number",
                                                 f"jobs per week still unclaimed {win_h} h before window, {dim}={sl}, last 4 weeks", s),
            "amount": self.reg.ref(amount, "usd", f"policy incentive per job, {dim}={sl} (median payout gap, min 5)", s),
            "weekly_budget": self.reg.ref(budget, "usd", f"policy weekly budget, {dim}={sl} (amount x 1.5 x weekly volume)", s),
            "max_actions_per_week": self.reg.ref(max_actions, "count", f"policy max actions per week, {dim}={sl}", s),
            "within_hours": self.reg.ref(win_h, "hours", "policy acts on jobs unclaimed within this many hours of window", s),
            "expires_in_days": self.reg.ref(self.cc["policy_expiry_days"], "count", "policy expiry (days)", s),
        }
        payload = {"amount_usd": amount, "max_amount_per_job_usd": amount, "weekly_budget_usd": budget,
                   "max_actions_per_week": max_actions, "expires_in_days": self.cc["policy_expiry_days"],
                   "eligibility": {key: sl, "within_hours": win_h}}
        self.add("policy", "offer_incentive", sl, payload, facts,
                 f"Policy: auto-offer an incentive to {dim}={sl} jobs still unclaimed close to their window.")

    def experiment(self, action: str, scope: dict):
        """Experiment candidate, sized by the experiments engine; offered only if it can be proposed."""
        from ops import experiments
        try:
            spec = experiments.design(self.eng, action, scope)
        except ValueError:
            return None
        if spec["errors"] or not spec["n_per_arm"]:
            return None
        s = self.src("GET /v1/jobs + GET /v1/events", f"experiment design: {action} ({experiments.scope_label(spec['scope'])})",
                     dict(spec["scope"]))
        lab = experiments.scope_label(spec["scope"])
        facts = {
            "baseline": self.reg.ref(spec["baseline"]["mean"], "rate", f"experiment baseline, {spec['primary_label']}, {lab}", s),
            "mde": self.reg.ref(spec["mde"], "rate", "experiment minimum detectable effect (absolute)", s),
            "n_per_arm": self.reg.ref(spec["n_per_arm"], "count", f"experiment sample size per arm, {lab}", s),
            "expected_n_per_arm": self.reg.ref(spec["expected_n_per_arm"], "count",
                                               f"experiment expected enrolment per arm, {lab}", s),
            "enrol_days": self.reg.ref(spec["enrol_days"], "count", "experiment enrolment days (max)", s),
            "treatment_budget": self.reg.ref(spec["treatment_budget_usd"], "usd", f"experiment treatment budget cap, {lab}", s),
        }
        if spec["params"].get("amount"):
            facts["amount"] = self.reg.ref(spec["params"]["amount"], "usd", "experiment incentive per treated job", s)
        note = (f"Experiment: randomized test of {action} ({lab}); primary metric {spec['primary_label']}"
                + ("; underpowered at the expected enrolment." if spec["underpowered"] else "."))
        return self.add("experiment", action, lab, spec, facts, note)

    def weather_policy(self, region: str):
        s = self.src("GET /v1/forecast", "weather contact policy", {"region_id": region}, service="weather")
        payload = {"amount_usd": 0, "max_amount_per_job_usd": 0, "weekly_budget_usd": 0, "max_actions_per_week": 200,
                   "expires_in_days": self.cc["policy_expiry_days"], "template": "weather_reschedule_offer",
                   "eligibility": {"region_id": region, "within_hours": 72}}
        self.add("policy", "contact_customer", region, payload,
                 {"max_actions_per_week": self.reg.ref(200, "count", "policy max messages per week", s)},
                 f"Policy: message customers in {region} before severe-weather days, offering a new date.")
