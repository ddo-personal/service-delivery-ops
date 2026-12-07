"""EVALUATION SIDE ONLY. Compare the retention estimates with the planted churn mechanics (P5).

The ops side (ops/retention.py) estimates, from API data only:
  - the 60-day churn multiplier for customers after a failed job vs customers without one;
  - excess 60-day churn after a failure, and LTV at risk = customers with a recent failure x excess x LTV;
  - Pro 60-day retention, bottom payout quartile vs the rest.

Truth, from the generator (never visible to ops): base churn applies only to recurring customers
(weekly hazard w), and each customer-visible failure adds a churn chance P. For each customer in the
ops "failed" cohort (same cohort rule as ops), the true 60-day churn probability is
    with failures:    1 - (1-w)^(60/7) * (1-P)^k      (k = generator failures from 10 days before index to 60 after)
    without them:     1 - (1-w)^(60/7)
    (0 for non-recurring customers in both cases)
  true causal multiplier = mean(with) / mean(without), true excess = mean(with - without),
  true LTV at risk = customers with a recent failure x true excess x the ops LTV (to isolate the churn part).
The ops estimate compares against *other* customers, so it also carries selection (for example, how many
are on a recurring plan); the recurring share of each cohort is reported to show that.

Usage: python -m eval.score_retention --seeds 1-20   (hold-out: --holdout, once)
"""

import argparse
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta

from eval.harness import SeedWorld, mean, seeds_from_args, write_result
from ops import retention
from simulators.world import physics as W

TS = "%Y-%m-%dT%H:%M:%SZ"
LOOKBACK_DAYS = 10   # a failure is judged up to 8 days after it happens (quality matures after 7 days)


def cohorts(engine):
    """Same cohort rule as ops.retention.customers: index = first failure, else first judged job;
    full 60-day follow-up; not churned before index."""
    code = "NS" if "NS" in engine.standards() else "S1"
    first_seen, first_fail = {}, {}
    for o, j in sorted(engine.judged(code), key=lambda t: t[1].judged_at):
        first_seen.setdefault(o.customer_id, j.judged_at)
        if not j.ok:
            first_fail.setdefault(o.customer_id, j.judged_at)
    cutoff = engine.now - timedelta(days=retention.FOLLOW_UP_DAYS)
    out = {"failed": {}, "not_failed": {}}
    for cid, seen in first_seen.items():
        idx = first_fail.get(cid, seen)
        if idx > cutoff:
            continue
        c = engine.replica.customers.get(cid) or {}
        ch = datetime.strptime(c["churned_at"], TS) if c.get("churned_at") else None
        if ch is not None and ch <= idx:
            continue
        out["failed" if cid in first_fail else "not_failed"][cid] = idx
    return out


def score_seed(sw: SeedWorld) -> dict:
    sw.serve()
    eng = sw.connect()
    est = retention.summary(eng)
    w = sw.world
    weeks = retention.FOLLOW_UP_DAYS / 7
    p_base = 1 - (1 - W.CUSTOMER_WEEKLY_CHURN) ** weeks
    fails = defaultdict(list)
    for f in w.failures:
        fails[f["customer_id"]].append(datetime.strptime(f["at"], TS))
    co = cohorts(eng)
    rec = w.recurring_customer
    with_f, without_f, zero_k = [], [], 0
    for cid, idx in co["failed"].items():
        k = sum(1 for t in fails[cid] if idx - timedelta(days=LOOKBACK_DAYS) <= t < idx + timedelta(days=retention.FOLLOW_UP_DAYS))
        zero_k += k == 0
        if rec.get(cid):
            with_f.append(1 - (1 - p_base) * (1 - W.P_CHURN_AFTER_FAILURE) ** k)
            without_f.append(p_base)
        else:
            with_f.append(0.0)
            without_f.append(0.0)
    true_mult = mean(with_f) / mean(without_f) if without_f and mean(without_f) else None
    true_excess = mean([a - b for a, b in zip(with_f, without_f)]) if with_f else None
    cmp_ = est["customers"]["comparison"]
    est_excess = est["at_risk"]["excess_churn_60d"]
    ltv = est["ltv"]["ltv_usd"]
    n_recent = est["at_risk"]["customers_with_recent_failure"]
    true_at_risk = n_recent * true_excess * ltv if None not in (true_excess, ltv) else None
    est_at_risk = est["at_risk"]["ltv_at_risk_usd"]
    pros = est["pros"]
    pc = pros.get("comparison", {})
    share = lambda ids: mean([float(bool(rec.get(c))) for c in ids]) if ids else None
    return {
        "customers": {
            "estimated_churn_multiplier": cmp_["churn_multiplier"],
            "true_causal_multiplier_failed_cohort": true_mult,
            "multiplier_ratio_est_to_true": (cmp_["churn_multiplier"] / true_mult) if cmp_["churn_multiplier"] and true_mult else None,
            "estimated_excess_churn": est_excess, "true_excess_churn": true_excess,
            "estimate_ci": [cmp_["ci_low"], cmp_["ci_high"]],
            "excess_in_ci": (-cmp_["ci_high"] <= true_excess <= -cmp_["ci_low"]) if true_excess is not None and cmp_["ci_low"] is not None else None,
            "failed_without_generator_failure_share": zero_k / len(co["failed"]) if co["failed"] else None,
            "n_failed": len(co["failed"]), "n_not_failed": len(co["not_failed"]),
            "recurring_share_failed": share(co["failed"]), "recurring_share_not_failed": share(co["not_failed"]),
        },
        "ltv": {"ltv_usd": ltv, "estimated_ltv_at_risk_usd": est_at_risk, "true_ltv_at_risk_usd": true_at_risk,
                "ratio_est_to_true": (est_at_risk / true_at_risk) if est_at_risk and true_at_risk else None,
                "customers_with_recent_failure": n_recent},
        "pros": {"estimated_churn_multiplier": pc.get("churn_multiplier"),
                 "retention_difference_ci": [pc.get("ci_low"), pc.get("ci_high")],
                 "direction_ok": (pc["churn_multiplier"] > 1) if pc.get("churn_multiplier") else None,
                 "ci_excludes_zero": (pc["ci_high"] < 0) if pc.get("ci_high") is not None else None,
                 "planted_weekly_hazard_multiplier": W.PRO_LOW_EARNER_MULT,
                 "note": "planted on total 28-day earnings among active 1099 Pros each week; ops measures payout per "
                         "standard hour over a Pro's first 28 days, so the two groups only partly overlap"},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1-20")
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    seeds = seeds_from_args(a.seeds, a.holdout, "retention")
    per = {}
    with tempfile.TemporaryDirectory() as tmp:
        for s in seeds:
            r = per[s] = score_seed(SeedWorld(s, tmp))
            c, l = r["customers"], r["ltv"]
            print(f"seed {s}: churn mult est {c['estimated_churn_multiplier']:.2f} vs true {c['true_causal_multiplier_failed_cohort']:.2f}"
                  f"  excess est {c['estimated_excess_churn']:.3f} vs true {c['true_excess_churn']:.3f}"
                  f"  LTV@risk ratio {l['ratio_est_to_true']}  pro mult {r['pros']['estimated_churn_multiplier']}")
    SeedWorld.reset_default()
    g = lambda part, k: [per[s][part][k] for s in seeds]
    summary = {
        "customer_multiplier": {"estimated_mean": mean(g("customers", "estimated_churn_multiplier")),
                                "true_mean": mean(g("customers", "true_causal_multiplier_failed_cohort")),
                                "ratio_mean": mean(g("customers", "multiplier_ratio_est_to_true"))},
        "excess_churn": {"estimated_mean": mean(g("customers", "estimated_excess_churn")),
                         "true_mean": mean(g("customers", "true_excess_churn")),
                         "true_in_ci_rate": mean([float(x) for x in g("customers", "excess_in_ci") if x is not None])},
        "recurring_share": {"failed": mean(g("customers", "recurring_share_failed")),
                            "not_failed": mean(g("customers", "recurring_share_not_failed"))},
        "ltv_at_risk": {"ratio_mean": mean(g("ltv", "ratio_est_to_true"))},
        "pros": {"direction_ok_rate": mean([float(x) for x in g("pros", "direction_ok") if x is not None]),
                 "significant_rate": mean([float(x) for x in g("pros", "ci_excludes_zero") if x is not None]),
                 "estimated_multiplier_mean": mean(g("pros", "estimated_churn_multiplier"))},
    }
    out = write_result("retention", seeds, a.holdout, summary, per,
                       {"planted": {"customer_weekly_churn": W.CUSTOMER_WEEKLY_CHURN,
                                    "p_churn_after_failure": W.P_CHURN_AFTER_FAILURE,
                                    "pro_low_earner_mult": W.PRO_LOW_EARNER_MULT}})
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
