"""Effectiveness: what do interventions do? Two kinds of evidence, never mixed (Rule 5).

  proven         randomized experiments with a pre-registered primary metric (ops/experiments.py)
  observational  approved one-off actions and policy runs: each treated job vs comparable untreated
                 jobs (same service type, and region when there are enough, nearby dates, the same
                 condition at the same lead time). Labelled observational: who got treated was chosen,
                 not randomized, so differences may reflect selection, not the action.

Every number is computed here.
"""

import statistics
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from ops.engine import Engine
from ops.experiments import job_value
from ops.opsdb import OpsDB

TS = "%Y-%m-%dT%H:%M:%SZ"
OBS_METRIC = {"offer_incentive": "S1", "reassign_job": "S2", "contact_customer": "customer_cancel"}
DIRECTION = {"S1": "max", "S2": "max", "customer_cancel": "min"}
MAX_COMPARATORS = 20
DATE_RANGE_DAYS = 7
MIN_SAME_REGION = 5


def ts(s: str) -> datetime:
    return datetime.strptime(s, TS)


def proven(db: OpsDB) -> List[dict]:
    rows = []
    for e in db.select("experiments", "readout IS NOT NULL", order="id"):
        ro = e["readout"]
        rows.append({"experiment_id": e["id"], "action": e["action"], "scope": e["spec"]["scope"],
                     "unit": e["spec"]["unit"], "params": e["spec"]["params"], "metric": e["spec"]["primary_label"],
                     "direction": e["spec"]["direction"], "mde": e["spec"]["mde"], **{k: ro["primary"][k] for k in (
                         "n_treat", "n_control", "mean_treat", "mean_control", "lift", "ci_low", "ci_high", "p_value")},
                     "recommendation": ro["recommendation"], "decision": e["decision"], "decided_by": e["decided_by"],
                     "status": e["status"], "evidence_type": "randomized"})
    return rows


def observational(engine: Engine, db: OpsDB) -> List[dict]:
    r = engine.replica
    outs = engine.outcomes()
    execs = [x for x in db.select("executions", "status = 'executed' AND job_id IS NOT NULL", order="id", limit=100000)
             if not (x["policy_id"] or "").startswith("EXP-")]
    excluded = {x["job_id"] for x in db.select("executions", "job_id IS NOT NULL", limit=100000)}
    excluded |= {row["unit_id"] for row in db.conn.execute("SELECT unit_id FROM assignments")}
    with r.lock:
        first_claim = {jid: next((ts(e["ts"]) for e in evs if e["type"] == "claimed"), None)
                       for jid, evs in r.events.items()}
        jobs = dict(r.jobs)
        pros = dict(r.pros)
    booked: Dict[tuple, int] = {}
    for j in jobs.values():
        if j.get("pro_id"):
            booked[(j["pro_id"], j["scheduled_date"])] = booked.get((j["pro_id"], j["scheduled_date"]), 0) + 1

    def condition(action: str, jid: str, lead_h: float) -> bool:
        o, j = outs.get(jid), jobs.get(jid)
        if o is None or j is None:
            return False
        t = o.window_start - timedelta(hours=lead_h)
        if action == "offer_incentive":
            fc = first_claim.get(jid)
            return ts(j["requested_at"]) <= t and (fc is None or fc > t)
        if action == "reassign_job":
            pid = j.get("pro_id")
            cap = pros.get(pid, {}).get("stated_capacity_per_day") if pid else None
            return bool(cap) and booked.get((pid, j["scheduled_date"]), 0) > cap
        if action == "contact_customer":
            return bool(o.excused)
        return False

    by_action: Dict[str, dict] = {}
    for x in execs:
        action = x["action"]
        metric = OBS_METRIC.get(action)
        agg = by_action.setdefault(action, {"action": action, "metric": metric, "direction": DIRECTION.get(metric),
                                            "executed": 0, "matured": 0, "unmatched": 0, "treated": [], "matched": [],
                                            "n_comparators": 0, "sources": set()})
        agg["executed"] += 1
        agg["sources"].add("policy" if x["policy_id"] else "one-off approval")
        if metric is None:
            continue
        st, v = job_value(engine, metric, x["job_id"])
        o = outs.get(x["job_id"])
        if st != "ok" or o is None:
            continue
        agg["matured"] += 1
        lead_h = (o.window_start - ts(x["executed_sim"])).total_seconds() / 3600
        pool = [jid for jid, j in jobs.items() if jid not in excluded and j["service_type"] == jobs[x["job_id"]]["service_type"]
                and jid in outs and abs((outs[jid].window_start - o.window_start).days) <= DATE_RANGE_DAYS]
        same_region = [jid for jid in pool if jobs[jid]["region_id"] == jobs[x["job_id"]]["region_id"]]
        comps = []
        for jid in sorted(same_region if len(same_region) >= MIN_SAME_REGION else pool,
                          key=lambda k: (abs((outs[k].window_start - o.window_start).total_seconds()), k)):
            if len(comps) >= MAX_COMPARATORS:
                break
            if not condition(action, jid, lead_h):
                continue
            cs, cv = job_value(engine, metric, jid)
            if cs == "ok":
                comps.append(cv)
        if not comps:
            agg["unmatched"] += 1
            continue
        agg["treated"].append(v)
        agg["matched"].append(statistics.fmean(comps))
        agg["n_comparators"] += len(comps)
    rows = []
    for a in by_action.values():
        n = len(a["treated"])
        tm = statistics.fmean(a["treated"]) if n else None
        cm = statistics.fmean(a["matched"]) if n else None
        rows.append({"action": a["action"], "metric": a["metric"], "direction": a["direction"], "executed": a["executed"],
                     "matured": a["matured"], "matched": n, "unmatched": a["unmatched"], "n_comparators": a["n_comparators"],
                     "treated_rate": tm, "comparator_rate": cm, "difference": (tm - cm) if n else None,
                     "sources": sorted(a["sources"]), "evidence_type": "observational",
                     "method": f"each treated job vs up to {MAX_COMPARATORS} untreated jobs of the same service type "
                               f"(same region when at least {MIN_SAME_REGION}), window within {DATE_RANGE_DAYS} days, "
                               "in the same condition at the same lead time"})
    return sorted(rows, key=lambda x: x["action"])


def summary(engine: Engine, db: OpsDB) -> dict:
    return {"as_of": engine.now.strftime(TS), "proven": proven(db), "observational": observational(engine, db),
            "caveat": "Observational comparisons are not randomized: the treated jobs were chosen, so a difference "
                      "may reflect who was treated rather than the action. Only randomized tests count as proven."}
