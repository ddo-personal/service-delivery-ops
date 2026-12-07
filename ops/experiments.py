"""Experiments engine (Rule 5: "proven" means a randomized test with a pre-registered primary metric).

  design()     code sizes a test from history: baseline, sample size per arm (power calculation),
               expected enrolment time, treatment budget cap, decision rule. Every number here.
  approval     a named person approves the design (a T2 proposal in the queue). The spec and its
               hash are written to the audit log at approval: that is the pre-registration.
  enrol()      each sync, newly eligible units (jobs, or Pros) are assigned to treatment or control by
               a seeded hash; only treatment gets the action, executed against the simulated world.
               Policies skip enrolled jobs, so the control arm stays untreated.
  readout()    once every unit's outcome is known (or the wait limit passes): lift, 95% CI and p-value
               for the primary metric and guardrails, plus the pre-registered recommendation
               (ship / iterate / stop). Effects are not shown before then (no peeking).
  decide()     a named person records the decision.

Outcomes reuse the standards' per-job judgement (ops/standards.py), maturity rules included.
"""

import hashlib
import json
import math
import statistics
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ops import at_risk, config
from ops.candidates import reassign_targets
from ops.engine import Engine
from ops.opsdb import OpsDB
from ops.standards import judge
from ops.stats import diff_in_means, n_per_arm_binary, n_per_arm_mean

TS = "%Y-%m-%dT%H:%M:%SZ"
UNCLAIMED = {"requested", "priced", "offered"}
ACTION_LABEL = {"offer_incentive": "Incentive offer", "contact_customer": "Customer message",
                "reassign_job": "Reassignment", "contact_pro": "Pro message"}
DECISIONS = ("ship", "iterate", "stop")
PENDING, NO_DATA = "pending", "no_data"


def ts(s: str) -> datetime:
    return datetime.strptime(s, TS)


def spec_hash(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()


def arm_of(seed: int, exp_id: str, unit_id: str) -> str:
    h = int(hashlib.sha256(f"{seed}:{exp_id}:{unit_id}".encode()).hexdigest()[:12], 16) / 16 ** 12
    return "treatment" if h < 0.5 else "control"


def in_scope(job: dict, scope: dict) -> bool:
    return all(job.get(k) == v for k, v in scope.items() if v)


def scope_label(scope: dict) -> str:
    parts = [f"{k}={v}" for k, v in sorted(scope.items()) if v]
    return ", ".join(parts) or "all"


# ------------------------------------------------------------------ outcome values
def job_value(engine: Engine, metric: str, job_id: str) -> Tuple[str, Optional[float]]:
    o = engine.outcomes().get(job_id)
    if o is None:
        return PENDING, None
    if metric == "customer_cancel":
        d = o.promised_date + timedelta(days=1)
        if datetime(d.year, d.month, d.day) > engine.now:
            return PENDING, None
        return "ok", 1.0 if o.cust_cancelled_at is not None else 0.0
    j = judge(metric, o, engine.now, engine.std_cfg)
    if j is None:
        # customer-cancelled jobs are never judged on S2-S5/NS: they leave the analysis
        return (NO_DATA, None) if o.cust_cancelled_at is not None and o.cust_cancelled_at <= engine.now else (PENDING, None)
    return "ok", float(j.ok)


def pro_value(engine: Engine, metric: str, pro_id: str, start: datetime, horizon_days: int) -> Tuple[str, Optional[float]]:
    end = start + timedelta(days=horizon_days)
    if engine.now < end + timedelta(days=1):
        return PENDING, None
    code = metric.split("@")[0]
    oks = [j.ok for o, j in engine.judged(code) if j.pro_id == pro_id and start < j.judged_at <= end]
    if not oks:
        return NO_DATA, None
    if code == "S3":                     # S3@pro is the share of the Pro's jobs the Pro dropped
        return "ok", sum(1 for ok in oks if not ok) / len(oks)
    return "ok", sum(oks) / len(oks)


# ------------------------------------------------------------------ eligibility (live) and history
def pro_candidates(engine: Engine, el: dict, scope: dict) -> List[str]:
    rates = at_risk.pro_drop_rates(engine)
    fleet = rates["_fleet"][2]
    out = []
    for pid, (m, n, rate) in rates.items():
        if pid == "_fleet":
            continue
        p = engine.replica.pros.get(pid, {})
        if p.get("churned_at") or n < el["min_n"] or rate < el["drop_rate_multiple"] * fleet:
            continue
        if scope.get("region_id") and scope["region_id"] not in p.get("service_areas", []):
            continue
        out.append(pid)
    return sorted(out)


def eligible_units(engine: Engine, executor, spec: dict) -> List[Tuple[str, dict]]:
    """(unit_id, extra) for units eligible now, before excluding ones already taken."""
    action, el, scope = spec["action"], spec["eligibility"], spec["scope"]
    r = engine.replica
    if spec["unit"] == "pro":
        return [(pid, {}) for pid in pro_candidates(engine, el, scope)]
    now = engine.now
    wsh = engine.std_cfg["service_window_start_hour"]
    if action == "reassign_job":
        out = []
        for x in at_risk.find(engine)["jobs"]:
            if "R2" not in x["risk_rules"] or not (el["min_hours"] <= x["hours_to_window"] <= el["within_hours"]):
                continue
            j = r.jobs[x["job_id"]]
            if not in_scope(j, scope):
                continue
            t = reassign_targets(r, j, 1)
            if t:
                out.append((j["job_id"], {"to_pro_id": t[0][1]}))
        return out
    jobs = executor.eligible_jobs({"action": action, "eligibility": {**scope, **el}}, r)
    out = []
    for j in jobs:
        ws = datetime.strptime(j["scheduled_date"], "%Y-%m-%d") + timedelta(hours=wsh)
        if (ws - now).total_seconds() / 3600 >= el["min_hours"]:
            out.append((j["job_id"], {}))
    return out


def history(engine: Engine, spec: dict, days: int) -> Dict:
    """Primary-metric values for units like the eligible ones over the last `days` (job designs), or
    for the currently eligible Pros over the last horizon (Pro designs)."""
    r, now = engine.replica, engine.now
    lo = now - timedelta(days=days)
    action, el, scope, primary = spec["action"], spec["eligibility"], spec["scope"], spec["primary"]
    vals: List[float] = []
    if spec["unit"] == "pro":
        hz = spec["pro_horizon_days"]
        start = now - timedelta(days=hz + 1)
        pros = pro_candidates(engine, el, scope)
        for pid in pros:
            st, v = pro_value(engine, primary, pid, start, hz)
            if st == "ok":
                vals.append(v)
        return {"values": vals, "units_available": len(pros), "units_per_week": None}
    outs = engine.outcomes()
    if action == "offer_incentive":
        mid = (el["within_hours"] + el["min_hours"]) / 2
        for o, j in engine.judged("S1"):
            job = r.jobs.get(o.job_id)
            if not job or not in_scope(job, scope) or not (lo < o.window_start <= now):
                continue
            t_star = o.window_start - timedelta(hours=mid)
            claim = next((e["ts"] for e in r.events.get(o.job_id, []) if e["type"] == "claimed"), None)
            if ts(job["requested_at"]) <= t_star and (claim is None or ts(claim) > t_star):
                vals.append(float(j.ok))
    elif action == "contact_customer":
        for jid, o in outs.items():
            job = r.jobs.get(jid)
            if not job or not in_scope(job, scope) or not o.excused or not (lo < o.window_start <= now):
                continue
            st, v = job_value(engine, "customer_cancel", jid)
            if st == "ok":
                vals.append(v)
    elif action == "reassign_job":
        booked: Dict[tuple, int] = {}
        for j in r.jobs.values():
            if j.get("pro_id"):
                booked[(j["pro_id"], j["scheduled_date"])] = booked.get((j["pro_id"], j["scheduled_date"]), 0) + 1
        for o, jd in engine.judged("S2"):
            job = r.jobs.get(o.job_id)
            pid = job and job.get("pro_id")
            if not pid or not in_scope(job, scope) or not (lo < o.window_start <= now):
                continue
            cap = r.pros.get(pid, {}).get("stated_capacity_per_day")
            if cap and booked.get((pid, job["scheduled_date"]), 0) > cap:
                vals.append(float(jd.ok))
    return {"values": vals, "units_available": None, "units_per_week": len(vals) * 7 / days}


# ------------------------------------------------------------------ design
def design(engine: Engine, action: str, scope: Optional[dict] = None, amount: Optional[float] = None,
           cfg: Optional[dict] = None, limits: Optional[dict] = None) -> dict:
    """A complete, pre-registrable experiment spec. Every number is computed here."""
    cfg = cfg or config.experiments()
    limits = limits or config.playbook()["policy_limits"]
    if action not in cfg["designs"]:
        raise ValueError(f"no experiment design for {action}; designs: {sorted(cfg['designs'])}")
    d = cfg["designs"][action]
    scope = {k: v for k, v in (scope or {}).items() if v and k in ("region_id", "service_type")}
    if d["unit"] == "pro":
        scope.pop("service_type", None)
    m = cfg["metrics"][d["primary"]]
    params = {}
    if action == "offer_incentive":
        params["amount"] = float(amount if amount is not None else d["default_amount_usd"])
    if d.get("template"):
        params["template"] = d["template"]
    spec = {"action": action, "unit": d["unit"], "scope": scope, "eligibility": dict(d["eligibility"]),
            "params": params, "primary": d["primary"], "primary_label": m["label"], "direction": m["direction"],
            "guardrails": [{"metric": g, "label": cfg["metrics"][g]["label"], "direction": cfg["metrics"][g]["direction"]}
                           for g in d["guardrails"]],
            "mde": d["mde"], "alpha": cfg["alpha"], "power": cfg["power"], "seed": cfg["seed"],
            "pro_horizon_days": cfg["pro_horizon_days"], "max_wait_days": cfg["max_wait_days"],
            "history_days": cfg["history_days"]}
    h = history(engine, spec, cfg["history_days"])
    extended = False
    if d["unit"] == "job" and len(h["values"]) < 30:      # too little recent history: use all of it
        first = min((ts(j["requested_at"]) for j in engine.replica.jobs.values()), default=engine.now)
        days_all = max(1, (engine.now - first).days)
        h, extended = history(engine, spec, days_all), True
        spec["history_days"] = days_all
    vals = h["values"]
    base = statistics.fmean(vals) if vals else None
    sd = statistics.pstdev(vals) if len(vals) > 1 else None
    if d["unit"] == "job":
        signed = d["mde"] if m["direction"] == "max" else -d["mde"]
        n_needed = n_per_arm_binary(base, signed, cfg["alpha"], cfg["power"]) if base is not None else None
    else:
        n_needed = n_per_arm_mean(sd, d["mde"], cfg["alpha"], cfg["power"]) if sd else None
    n = min(n_needed, cfg["max_units_per_arm"]) if n_needed else None
    spec["baseline"] = {"mean": base, "sd": sd, "n_history_units": len(vals), "history_extended": extended,
                        "units_per_week": h["units_per_week"], "units_available": h["units_available"]}
    spec["n_per_arm_needed"] = n_needed
    spec["n_per_arm"] = n
    if d["unit"] == "job":
        upw = h["units_per_week"] or 0
        exp_days = math.ceil(2 * n / upw * 7) if n and upw else None
        spec["expected_enrol_days"] = exp_days
        spec["enrol_days"] = min(cfg["max_enrol_days"], exp_days) if exp_days else cfg["max_enrol_days"]
        spec["expected_n_per_arm"] = min(n or 0, math.floor(upw * spec["enrol_days"] / 7 / 2))
    else:
        avail = h["units_available"] or 0
        spec["expected_enrol_days"] = 0
        spec["enrol_days"] = 0
        spec["expected_n_per_arm"] = avail // 2
    spec["underpowered"] = not n or spec["expected_n_per_arm"] < n
    # cap on treatment spend: the units the design can actually enrol, with 25% headroom, never above n
    reachable = min(n or 0, math.ceil(spec["expected_n_per_arm"] * 1.25))
    spec["treatment_budget_usd"] = float(params.get("amount", 0.0) * reachable)
    who = "jobs" if d["unit"] == "job" else "Pros"
    spec["hypothesis"] = (f"{ACTION_LABEL[action]} for eligible {who} ({scope_label(scope)}) "
                          f"{'raises' if m['direction'] == 'max' else 'lowers'} the share: {m['label']}.")
    spec["decision_rule"] = {
        "ship": "primary metric moves in the intended direction with p < alpha, and no guardrail is significantly worse",
        "stop": "the 95% CI rules out an effect as large as the MDE in the intended direction, or the primary is significantly worse",
        "iterate": "otherwise (inconclusive)"}
    spec["errors"] = validate(spec, limits, cfg)
    return spec


def validate(spec: dict, limits: dict, cfg: Optional[dict] = None) -> List[str]:
    cfg = cfg or config.experiments()
    errs = []
    if spec.get("action") not in cfg["designs"]:
        return [f"no experiment design for {spec.get('action')}"]
    for k in ("unit", "primary", "mde", "alpha", "seed", "n_per_arm", "enrol_days", "eligibility", "guardrails"):
        if spec.get(k) is None:
            errs.append(f"experiment must state {k}")
    if errs:
        return errs
    if spec["primary"] not in cfg["metrics"] or any(g["metric"] not in cfg["metrics"] for g in spec["guardrails"]):
        errs.append("unknown metric")
    if not (2 <= spec["n_per_arm"] <= cfg["max_units_per_arm"]):
        errs.append(f"n_per_arm must be 2..{cfg['max_units_per_arm']}")
    if not (0 <= spec["enrol_days"] <= cfg["max_enrol_days"]):
        errs.append(f"enrolment must be within {cfg['max_enrol_days']} days")
    amt = spec.get("params", {}).get("amount")
    if amt is not None and not (1 <= amt <= limits["max_amount_per_job_usd"]):
        errs.append(f"incentive must be 1..{limits['max_amount_per_job_usd']} USD")
    weeks = max(1, math.ceil(spec["enrol_days"] / 7))
    if spec.get("treatment_budget_usd", 0) > limits["max_weekly_budget_usd"] * weeks + 1e-9:
        errs.append(f"treatment budget above {limits['max_weekly_budget_usd']} USD per week of enrolment")
    return errs


# ------------------------------------------------------------------ decision rule (pre-registered)
def recommend(prim: dict, guards: List[dict], spec: dict) -> Tuple[str, str]:
    """ship / iterate / stop from the primary and guardrail results, by the rule written in the spec."""
    breached = [g["metric"] for g in guards if g["significant_bad"]]
    mde = spec["mde"]
    if prim["lift"] is None:
        return "iterate", "not enough units with a known outcome in both arms"
    if not prim["se"]:
        return "iterate", "no variation in outcomes in either arm, so the effect cannot be bounded"
    if prim["significant_good"] and not breached:
        return "ship", "primary moved in the intended direction (p < alpha) and no guardrail is significantly worse"
    if prim["significant_good"]:
        return "iterate", f"primary improved but guardrail {', '.join(breached)} is significantly worse"
    if prim["significant_bad"]:
        return "stop", "primary is significantly worse"
    if (spec["direction"] == "max" and prim["ci_high"] < mde) or (spec["direction"] == "min" and prim["ci_low"] > -mde):
        return "stop", "the 95% CI rules out an effect as large as the MDE"
    return "iterate", "inconclusive: the CI includes both no effect and the MDE"


# ------------------------------------------------------------------ runner
class Experiments:
    def __init__(self, db: OpsDB, executor, cfg: Optional[dict] = None):
        self.db, self.ex = db, executor
        self.cfg = cfg or config.experiments()

    def assignments(self, exp_id: str) -> List[dict]:
        return self.db.select("assignments", "experiment_id = ?", (exp_id,), order="id", limit=100000)

    def taken_units(self) -> set:
        rows = self.db.conn.execute("SELECT unit_id FROM assignments").fetchall()
        done = self.db.conn.execute("SELECT job_id FROM executions WHERE job_id IS NOT NULL").fetchall()
        return {r["unit_id"] for r in rows} | {r["job_id"] for r in done}

    def step(self, engine: Engine) -> dict:
        """Enrol and read out every active experiment. Called after each sync."""
        out = {"enrolled": 0, "treated": 0, "readouts": 0}
        for e in self.db.select("experiments", "status IN ('running', 'enrolled')", order="id"):
            if e["status"] == "running":
                n, t = self.enrol(e, engine)
                out["enrolled"] += n
                out["treated"] += t
                e = self.db.get("experiments", e["id"])
            if e["status"] == "enrolled" and self.ready(e, engine):
                ro = self.readout(e, engine)
                now = engine.now.strftime(TS)
                self.db.update("experiments", e["id"], status="ready", readout=ro)
                self.db.audit("experiment_runner", "experiment_readout", e["id"],
                              {"recommendation": ro["recommendation"], "reason": ro["reason"],
                               "primary": {k: ro["primary"][k] for k in ("lift", "ci_low", "ci_high", "p_value",
                                                                          "n_treat", "n_control")}}, now)
                out["readouts"] += 1
        return out

    def _close_enrolment(self, e: dict, now: str, note: str):
        self.db.update("experiments", e["id"], status="enrolled", status_note=note, enrol_end_sim=now)
        self.db.audit("experiment_runner", "experiment_enrolment_closed", e["id"], {"note": note}, now)

    def enrol(self, e: dict, engine: Engine) -> Tuple[int, int]:
        if self.ex.kill_switch:          # no enrolment in either arm while execution is stopped
            return 0, 0
        spec, now, nows = e["spec"], engine.now, engine.now.strftime(TS)
        if spec["unit"] == "job" and nows >= e["enrol_end_sim"]:
            self._close_enrolment(e, nows, "enrolment period ended")
            return 0, 0
        rows = self.assignments(e["id"])
        count = {"treatment": sum(r["arm"] == "treatment" for r in rows), "control": sum(r["arm"] == "control" for r in rows)}
        spent = sum(r["cost_usd"] or 0 for r in rows)
        n = spec["n_per_arm"]
        amount = spec["params"].get("amount", 0.0)
        taken = self.taken_units()
        enrolled = treated = 0
        note = None
        for uid, extra in eligible_units(engine, self.ex, spec):
            if min(count.values()) >= n:
                break
            if uid in taken:
                continue
            arm = arm_of(spec["seed"], e["id"], uid)
            if count[arm] >= n:
                continue
            if arm == "treatment" and spent + amount > spec["treatment_budget_usd"] + 1e-9:
                note = "treatment budget reached"
                break
            row = {"experiment_id": e["id"], "unit_id": uid, "arm": arm, "enrolled_sim": nows, "cost_usd": 0.0,
                   "detail": extra}
            if arm == "treatment":
                payload = {**spec["params"], **extra}
                target = uid
                if spec["action"] == "contact_pro":
                    payload = {"template": spec["params"]["template"]}
                res = self.ex._execute(spec["action"], target, payload, policy_id=e["id"], actor="experiment_runner")
                row.update(exec_status=res["status"], sim_action_id=(res.get("sim_action") or {}).get("action_id"),
                           cost_usd=(res.get("sim_action") or {}).get("cost_usd", 0.0))
                spent += row["cost_usd"]
                treated += 1
            self.db.insert("assignments", row)
            taken.add(uid)
            count[arm] += 1
            enrolled += 1
        if spec["unit"] == "pro":
            note = note or "all eligible Pros enrolled at start"
        elif min(count.values()) >= n:
            note = note or "sample size reached"
        if note:
            self._close_enrolment(e, nows, note)
        return enrolled, treated

    def values(self, e: dict, metric: str, engine: Engine) -> Dict[str, List[Tuple[str, Optional[float]]]]:
        spec = e["spec"]
        by = {"treatment": [], "control": []}
        for a in self.assignments(e["id"]):
            if spec["unit"] == "pro":
                v = pro_value(engine, metric, a["unit_id"], ts(a["enrolled_sim"]), spec["pro_horizon_days"])
            else:
                v = job_value(engine, metric, a["unit_id"])
            by[a["arm"]].append(v)
        return by

    def ready(self, e: dict, engine: Engine) -> bool:
        if not self.assignments(e["id"]):
            return engine.now.strftime(TS) >= e["readout_due_sim"]
        vals = self.values(e, e["spec"]["primary"], engine)
        pending = sum(1 for arm in vals.values() for st, _ in arm if st == PENDING)
        return pending == 0 or engine.now.strftime(TS) >= e["readout_due_sim"]

    def interim(self, e: dict, engine: Engine) -> dict:
        """Counts only (no effect estimates before the readout)."""
        rows = self.assignments(e["id"])
        vals = self.values(e, e["spec"]["primary"], engine) if rows else {"treatment": [], "control": []}
        return {arm: {"enrolled": sum(r["arm"] == arm for r in rows),
                      "treated": sum(1 for r in rows if r["arm"] == arm and r["exec_status"] == "executed"),
                      "outcome_known": sum(1 for st, _ in vals[arm] if st == "ok"),
                      "pending": sum(1 for st, _ in vals[arm] if st == PENDING),
                      "cost_usd": sum(r["cost_usd"] or 0 for r in rows if r["arm"] == arm)}
                for arm in ("treatment", "control")}

    def metric_result(self, e: dict, metric: str, direction: str, engine: Engine) -> dict:
        vals = self.values(e, metric, engine)
        t = [v for st, v in vals["treatment"] if st == "ok"]
        c = [v for st, v in vals["control"] if st == "ok"]
        res = diff_in_means(t, c, e["spec"]["alpha"])
        res.update(metric=metric, direction=direction,
                   excluded={arm: sum(1 for st, _ in vals[arm] if st != "ok") for arm in vals})
        good = res["lift"] is not None and ((res["lift"] > 0) if direction == "max" else (res["lift"] < 0))
        sig = res["p_value"] is not None and res["p_value"] < e["spec"]["alpha"]
        res["significant_good"] = bool(sig and good)
        res["significant_bad"] = bool(sig and res["lift"] is not None and res["lift"] != 0 and not good)
        return res

    def readout(self, e: dict, engine: Engine) -> dict:
        spec = e["spec"]
        prim = self.metric_result(e, spec["primary"], spec["direction"], engine)
        guards = [{**self.metric_result(e, g["metric"], g["direction"], engine), "label": g["label"]}
                  for g in spec["guardrails"]]
        rec, reason = recommend(prim, guards, spec)
        rows = self.assignments(e["id"])
        treated = [r for r in rows if r["arm"] == "treatment" and r["exec_status"] == "executed"]
        cost = sum(r["cost_usd"] or 0 for r in rows)
        return {"as_of": engine.now.strftime(TS), "evidence_type": "randomized", "primary": prim, "guardrails": guards,
                "recommendation": rec, "reason": reason, "cost_usd": cost, "treated": len(treated),
                "cost_per_treated_usd": cost / len(treated) if treated else None,
                "treatment_exec_failed": sum(1 for r in rows if r["arm"] == "treatment" and r["exec_status"] != "executed"),
                "spec_hash": e["spec_hash"], "intent_to_treat": True}

    def decide(self, exp_id: str, decision: str, who: str, note: str = "") -> dict:
        self.ex._check_human(who)
        e = self.db.get("experiments", exp_id)
        if not e or e["status"] != "ready":
            raise ValueError(f"{exp_id} has no readout to decide on")
        if decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}")
        now = self.ex.now_s()
        self.db.update("experiments", exp_id, status="decided", decision=decision, decided_by=who, decided_sim=now,
                       decision_note=note)
        self.db.audit(who, "experiment_decided", exp_id, {"decision": decision, "recommended": e["readout"]["recommendation"],
                                                         "note": note}, now)
        return self.db.get("experiments", exp_id)

    def stop(self, exp_id: str, who: str, note: str = "") -> dict:
        self.ex._check_human(who)
        e = self.db.get("experiments", exp_id)
        if not e or e["status"] not in ("running", "enrolled"):
            raise ValueError(f"{exp_id} is not active")
        now = self.ex.now_s()
        self.db.update("experiments", exp_id, status="stopped", status_note=note)
        self.db.audit(who, "experiment_stopped", exp_id, {"note": note}, now)
        return self.db.get("experiments", exp_id)
