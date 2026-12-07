"""At-risk jobs: open jobs likely to miss the standard, flagged before they fail.

Generic rules, thresholds in config/detection.yaml (at_risk):
  R1 unclaimed and scheduled within the next N calendar days (today counts as 0)
  R2 assigned Pro is booked above stated capacity on the job's date
  R3 assigned Pro's 28-day drop rate >= M x the fleet rate (min n)
  R4 region's unclaimed demand for the date exceeds open Pro slots (needs dispatch source)
  W1 severe weather forecast for the job's region and date (watch flag, needs weather source)
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Dict, List

from ops.engine import Engine
from ops.stats import binom_sf

TS = "%Y-%m-%dT%H:%M:%SZ"
OPEN = {"requested", "priced", "offered", "claimed"}
UNCLAIMED = {"requested", "priced", "offered"}


def pro_drop_rates(engine: Engine) -> Dict[str, tuple]:
    """28-day S3 drop rate per Pro and for the fleet, from judged jobs."""
    now = engine.now
    lo = now - timedelta(days=engine.std_cfg["window_days"])
    n, m = Counter(), Counter()
    for o, j in engine.judged("S3"):
        if lo < j.judged_at <= now and j.pro_id:
            n[j.pro_id] += 1
            m[j.pro_id] += 0 if j.ok else 1
    fleet_n, fleet_m = sum(n.values()), sum(m.values())
    rates = {p: (m[p], n[p], m[p] / n[p]) for p in n}
    rates["_fleet"] = (fleet_m, fleet_n, fleet_m / fleet_n if fleet_n else 0.0)
    return rates


def find(engine: Engine) -> dict:
    cfg = engine.det_cfg["at_risk"]
    r = engine.replica
    now = engine.now
    wsh = engine.std_cfg["service_window_start_hour"]
    horizon = now + timedelta(days=cfg["horizon_days"])
    booked = Counter()
    with r.lock:
        jobs = list(r.jobs.values())
        pros = dict(r.pros)
        extra = dict(r.extra)
    for j in jobs:
        if j["status"] in ("claimed", "in_progress") and j["pro_id"]:
            booked[(j["pro_id"], j["scheduled_date"])] += 1
    drops = pro_drop_rates(engine)
    fleet_rate = drops["_fleet"][2]
    have = engine.sources
    capacity = extra.get("capacity") if "dispatch" in have else None        # (pro_id, date) -> capacity_jobs
    open_slots = extra.get("open_slots") if "dispatch" in have else None    # (pro_id, date) -> open slots
    forecast = extra.get("severe_forecast") if "weather" in have else None  # {(region_id, date)} severe
    unclaimed_by_rd = Counter()
    for j in jobs:
        if j["status"] in UNCLAIMED:
            unclaimed_by_rd[(j["region_id"], j["scheduled_date"])] += 1
    slots_by_rd = Counter()
    if open_slots is not None:
        for (pid, d), n in open_slots.items():
            for g in pros.get(pid, {}).get("service_areas", []):
                slots_by_rd[(g, d)] += n
    out = []
    for j in jobs:
        if j["status"] not in OPEN:
            continue
        d = datetime.strptime(j["scheduled_date"], "%Y-%m-%d")
        ws = d.replace(hour=wsh)
        if not (now <= ws <= horizon):
            continue
        hours = (ws - now).total_seconds() / 3600
        rules = []
        days_out = (d.date() - now.date()).days
        if j["status"] in UNCLAIMED and days_out <= cfg["unclaimed_within_days"]:
            rules.append({"rule": "R1", "detail": "unclaimed", "hours_to_window": hours, "days_out": days_out,
                          "threshold_days": cfg["unclaimed_within_days"]})
        pid = j["pro_id"]
        if pid and j["status"] == "claimed":
            cap = capacity.get((pid, j["scheduled_date"])) if capacity is not None else pros.get(pid, {}).get("stated_capacity_per_day")
            b = booked[(pid, j["scheduled_date"])]
            if cap is not None and b > cap * cfg["pro_overbooked_ratio"]:
                rules.append({"rule": "R2", "detail": "Pro booked above capacity", "pro_id": pid,
                              "booked_jobs": b, "capacity_jobs": cap})
            dm, dn, dr = drops.get(pid, (0, 0, 0.0))
            p = binom_sf(dm, dn, fleet_rate) if dn and fleet_rate > 0 else 1.0
            if dn >= cfg["pro_cancel_min_n"] and fleet_rate > 0 and dr >= cfg["pro_cancel_rate_multiple"] * fleet_rate \
                    and p <= cfg["pro_cancel_max_p"]:
                rules.append({"rule": "R3", "detail": "Pro drop rate high", "pro_id": pid, "pro_drops": dm,
                              "pro_claims": dn, "pro_drop_rate": dr, "fleet_drop_rate": fleet_rate,
                              "p_value": p, "multiple": cfg["pro_cancel_rate_multiple"]})
        rd = (j["region_id"], j["scheduled_date"])
        if open_slots is not None and j["status"] in UNCLAIMED and \
                unclaimed_by_rd[rd] > slots_by_rd[rd] * cfg["region_demand_ratio"]:
            rules.append({"rule": "R4", "detail": "region short of open Pro slots",
                          "unclaimed_jobs": unclaimed_by_rd[rd], "open_slots": slots_by_rd[rd]})
        if forecast is not None and rd in forecast:
            rules.append({"rule": "W1", "detail": "severe weather forecast (watch)"})
        if rules:
            out.append({"job_id": j["job_id"], "region_id": j["region_id"], "service_type": j["service_type"],
                        "scheduled_date": j["scheduled_date"], "status": j["status"], "pro_id": pid,
                        "hours_to_window": hours, "pro_payout": j["pro_payout"], "rules": rules,
                        "risk_rules": [x["rule"] for x in rules if not x["rule"].startswith("W")]})
    out.sort(key=lambda x: (-len(x["risk_rules"]), x["hours_to_window"]))
    return {"as_of": now.strftime(TS), "horizon_days": cfg["horizon_days"], "thresholds": cfg,
            "fleet_drop_rate_28d": fleet_rate, "jobs": out,
            "counts": dict(Counter(rule for x in out for rule in [y["rule"] for y in x["rules"]]))}
