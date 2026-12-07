"""Retention and LTV (outcome KPIs). Every number is computed here, from API data only.

  customers   60-day retention for customers who experienced a failed job (north-star miss) vs those
              whose jobs all met the standard. Index date: first failure, or first judged job.
              Only customers indexed at least 60 days ago (full follow-up) are counted.
  pros        60-day retention for Pros in the bottom payout quartile (payout per standard hour over
              their first 28 days of jobs) vs the rest.
  ltv         contribution per customer-month (price - Pro payout - incentives) / monthly churn rate.
  at risk     customers with a failure in the last 28 days x excess 60-day churn after a failure x LTV.

All of it is observational (associations, not effects): customers with failures may differ in
other ways. The planted answer is never read here.
"""

import math
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from ops.engine import Engine
from ops.stats import diff_in_means, wilson

TS = "%Y-%m-%dT%H:%M:%SZ"
FOLLOW_UP_DAYS = 60
LTV_WINDOW_DAYS = 90
AT_RISK_DAYS = 28
PAYOUT_DAYS = 28
MONTH_DAYS = 30.4375
MAX_LIFETIME_MONTHS = 60
DONE = {"completed", "paid"}


def ts(s: str) -> datetime:
    return datetime.strptime(s, TS)


def _group(vals: List[int]) -> dict:
    n, k = len(vals), sum(vals)
    lo, hi = wilson(k, n) if n else (None, None)
    return {"n": n, "retained": k, "rate": (k / n) if n else None, "ci_low": lo, "ci_high": hi}


def _compare(a: List[int], b: List[int]) -> dict:
    """a = exposed group, b = reference; retention flags (1 = retained)."""
    d = diff_in_means([float(x) for x in a], [float(x) for x in b])
    ca = 1 - sum(a) / len(a) if a else None
    cb = 1 - sum(b) / len(b) if b else None
    return {"retention_difference": d["lift"], "ci_low": d["ci_low"], "ci_high": d["ci_high"], "p_value": d["p_value"],
            "churn_exposed": ca, "churn_reference": cb,
            "churn_multiplier": (ca / cb) if ca is not None and cb else None}


def customers(engine: Engine) -> dict:
    r, now = engine.replica, engine.now
    code = "NS" if "NS" in engine.standards() else "S1"
    first_seen, first_fail = {}, {}
    for o, j in sorted(engine.judged(code), key=lambda t: t[1].judged_at):
        first_seen.setdefault(o.customer_id, j.judged_at)
        if not j.ok:
            first_fail.setdefault(o.customer_id, j.judged_at)
    cutoff = now - timedelta(days=FOLLOW_UP_DAYS)
    groups = {"failed": [], "not_failed": []}
    index_range = []
    for cid, seen in first_seen.items():
        idx = first_fail.get(cid, seen)
        if idx > cutoff:
            continue
        c = r.customers.get(cid) or {}
        ch = ts(c["churned_at"]) if c.get("churned_at") else None
        if ch is not None and ch <= idx:
            continue
        retained = 0 if (ch is not None and ch <= idx + timedelta(days=FOLLOW_UP_DAYS)) else 1
        groups["failed" if cid in first_fail else "not_failed"].append(retained)
        index_range.append(idx)
    return {"standard_used": code, "follow_up_days": FOLLOW_UP_DAYS,
            "index_from": min(index_range).strftime(TS) if index_range else None,
            "index_to": max(index_range).strftime(TS) if index_range else None,
            "failed": _group(groups["failed"]), "not_failed": _group(groups["not_failed"]),
            "comparison": _compare(groups["failed"], groups["not_failed"]), "evidence_type": "observational"}


def pros(engine: Engine) -> dict:
    r, now = engine.replica, engine.now
    first_job: Dict[str, datetime] = {}
    jobs_by_pro = defaultdict(list)
    for j in r.jobs.values():
        if j.get("pro_id"):
            d = datetime.strptime(j["scheduled_date"], "%Y-%m-%d")
            jobs_by_pro[j["pro_id"]].append((d, j))
            first_job[j["pro_id"]] = min(first_job.get(j["pro_id"], d), d)
    cutoff = now - timedelta(days=FOLLOW_UP_DAYS)
    rows = []
    for pid, p in r.pros.items():
        if pid not in first_job:
            continue
        idx = max(datetime.strptime(p["onboarded_at"], "%Y-%m-%d"), first_job[pid])
        if idx > cutoff:
            continue
        pph = [j["pro_payout"] / r.service_types[j["service_type"]]["standard_duration_hours"]
               for d, j in jobs_by_pro[pid] if idx <= d < idx + timedelta(days=PAYOUT_DAYS)
               and r.service_types.get(j["service_type"], {}).get("standard_duration_hours")]
        if len(pph) < 3:
            continue
        ch = ts(p["churned_at"]) if p.get("churned_at") else None
        retained = 0 if (ch is not None and idx < ch <= idx + timedelta(days=FOLLOW_UP_DAYS)) else 1
        rows.append((statistics.fmean(pph), retained))
    if len(rows) < 8:
        return {"n": len(rows), "note": "too few Pros with full follow-up", "evidence_type": "observational"}
    q1 = statistics.quantiles([x for x, _ in rows], n=4)[0]
    low = [ret for x, ret in rows if x <= q1]
    rest = [ret for x, ret in rows if x > q1]
    return {"follow_up_days": FOLLOW_UP_DAYS, "payout_days": PAYOUT_DAYS, "low_payout_threshold_per_hour": q1,
            "low_payout": _group(low), "rest": _group(rest), "comparison": _compare(low, rest),
            "evidence_type": "observational"}


def ltv(engine: Engine) -> dict:
    r, now = engine.replica, engine.now
    lo = now - timedelta(days=LTV_WINDOW_DAYS)
    contrib = 0.0
    for j in r.jobs.values():
        d = datetime.strptime(j["scheduled_date"], "%Y-%m-%d")
        if j["status"] in DONE and lo < d <= now:
            contrib += j["quoted_price"] - j["pro_payout"] - (j.get("incentive_total") or 0.0)
    months, churns = 0.0, 0
    for c in r.customers.values():
        start = max(ts(c["created_at"]), lo)
        ch = ts(c["churned_at"]) if c.get("churned_at") else None
        end = min(ch, now) if ch else now
        if end > start:
            months += (end - start).total_seconds() / 86400 / MONTH_DAYS
        if ch and lo < ch <= now:
            churns += 1
    per_month = contrib / months if months else None
    churn_m = churns / months if months else None
    life = min(1 / churn_m, MAX_LIFETIME_MONTHS) if churn_m else MAX_LIFETIME_MONTHS
    return {"window_days": LTV_WINDOW_DAYS, "contribution_usd": contrib, "customer_months": months, "churns": churns,
            "contribution_per_customer_month_usd": per_month, "monthly_churn_rate": churn_m,
            "expected_lifetime_months": life, "lifetime_capped": churn_m is None or 1 / churn_m > MAX_LIFETIME_MONTHS,
            "ltv_usd": per_month * life if per_month is not None else None}


def ltv_at_risk(engine: Engine, cust: dict, value: dict) -> dict:
    code = cust["standard_used"]
    now = engine.now
    lo = now - timedelta(days=AT_RISK_DAYS)
    failed_by_region = defaultdict(set)
    for o, j in engine.judged(code):
        if not j.ok and lo < j.judged_at <= now:
            c = engine.replica.customers.get(o.customer_id) or {}
            if not c.get("churned_at"):
                failed_by_region[o.region_id].add(o.customer_id)
    f, nf = cust["failed"]["rate"], cust["not_failed"]["rate"]
    excess = max(0.0, nf - f) if f is not None and nf is not None else None
    per_cust = excess * value["ltv_usd"] if excess is not None and value["ltv_usd"] is not None else None
    regions = [{"region_id": g, "customers": len(c), "ltv_at_risk_usd": len(c) * per_cust if per_cust is not None else None}
               for g, c in sorted(failed_by_region.items())]
    total = sum(len(c) for c in failed_by_region.values())
    return {"window_days": AT_RISK_DAYS, "customers_with_recent_failure": total, "excess_churn_60d": excess,
            "ltv_at_risk_per_customer_usd": per_cust,
            "ltv_at_risk_usd": total * per_cust if per_cust is not None else None,
            "by_region": sorted(regions, key=lambda x: -(x["ltv_at_risk_usd"] or 0)),
            "method": "active customers with a failed job in the window x (60-day churn after a failure - churn "
                      "without one) x LTV", "evidence_type": "observational"}


def summary(engine: Engine) -> dict:
    cust = customers(engine)
    value = ltv(engine)
    return {"as_of": engine.now.strftime(TS), "customers": cust, "pros": pros(engine), "ltv": value,
            "at_risk": ltv_at_risk(engine, cust, value),
            "caveat": "Observational associations, not causal effects: customers with failed jobs, or Pros with low "
                      "payouts, may differ in other ways."}
