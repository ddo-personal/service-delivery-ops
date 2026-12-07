"""EVALUATION SIDE ONLY. Run every experiment design and grade the readouts against the true effect.

For each seed:
 1. At the scenario "now", the ops code designs each experiment (offer_incentive, contact_customer,
    reassign_job, contact_pro) at the default scope. The eval harness approves each one, standing in
    for the human approver, inside this temporary simulated world only.
 2. The clock moves forward a day at a time; the ops experiment runner enrols, treats (against the
    simulated actions API) and reads out by its pre-registered rule.
 3. Truth by counterfactual replay: the generated world is exactly what happens with no action. The
    untouched world is reloaded at the same clock, and each treated unit's metric is read there too.
    True effect on the treated = mean(observed with the action) - mean(same units without it).
    Control units should be identical in both worlds (checked).

Graded per design (when it read out):
  sign_ok          estimated lift has the planted sign (incentive +, reassign +, contact_customer -)
  ci_covers_truth  the 95% CI contains the counterfactual true effect
  null_not_shipped contact_pro (planted null) is not recommended for shipping
Also reported: whether the design was underpowered, units enrolled, recommendation.

Usage: python -m eval.score_experiments --seeds 1-20   (hold-out: --holdout, once)
"""

import argparse
import tempfile
from datetime import datetime

from eval.harness import STAND_IN_APPROVER, SeedWorld, mean, seeds_from_args, write_result
from ops import experiments as X
from simulators.common.service import CLOCK
from simulators.world import physics as W

DESIGNS = ["offer_incentive", "contact_customer", "reassign_job", "contact_pro"]
PLANTED_SIGN = {"offer_incentive": 1, "reassign_job": 1, "contact_customer": -1, "contact_pro": 0}


def unit_values(engine, spec: dict, rows: list, metric: str) -> dict:
    out = {}
    for a in rows:
        if spec["unit"] == "pro":
            st, v = X.pro_value(engine, metric, a["unit_id"], X.ts(a["enrolled_sim"]), spec["pro_horizon_days"])
        else:
            st, v = X.job_value(engine, metric, a["unit_id"])
        out[a["unit_id"]] = v if st == "ok" else None
    return out


def score_seed(sw: SeedWorld) -> dict:
    sw.serve()
    eng = sw.connect()
    db, ex = sw.executor()
    xp = X.Experiments(db, ex)
    res, exps = {}, {}
    for action in DESIGNS:
        spec = X.design(eng, action, {})
        r = res[action] = {"n_per_arm": spec["n_per_arm"], "expected_n_per_arm": spec["expected_n_per_arm"],
                           "underpowered": spec["underpowered"], "mde": spec["mde"], "primary": spec["primary"],
                           "baseline": spec["baseline"]["mean"], "design_errors": spec["errors"]}
        if spec["errors"]:
            r["status"] = "not_run"
            continue
        p = ex.propose(action, "all", spec, source="eval harness", experiment=True)
        exps[action] = ex.approve(p["id"], STAND_IN_APPROVER)["result"]["experiment_id"]
    end = datetime(W.END.year, W.END.month, W.END.day, 7)     # the generated world's last day
    while CLOCK.now < end:
        sw.advance(24)
        xp.step(eng)
        if all(db.get("experiments", e)["status"] not in ("running", "enrolled") for e in exps.values()):
            break
    stop_at = CLOCK.now
    observed = {}
    for action, eid in exps.items():
        e = db.get("experiments", eid)
        rows = xp.assignments(eid)
        r = res[action]
        r["status"] = e["status"]
        ro = e.get("readout")
        if not ro and rows:                           # world ended before the wait limit: read out now
            ro = xp.readout(e, eng)
            r["forced_readout_at_world_end"] = True
        r["enrolled"] = {arm: sum(a["arm"] == arm for a in rows) for arm in ("treatment", "control")}
        if ro:
            pm = ro["primary"]
            r.update(lift=pm["lift"], ci_low=pm["ci_low"], ci_high=pm["ci_high"], p_value=pm["p_value"],
                     n_treat=pm.get("n_treat"), n_control=pm.get("n_control"),
                     recommendation=ro["recommendation"], reason=ro["reason"], cost_usd=ro["cost_usd"])
        observed[action] = (e["spec"], rows, unit_values(eng, e["spec"], rows, e["spec"]["primary"]))
    # counterfactual: the untouched world at the same clock
    sw.serve(at=stop_at)
    eng0 = sw.connect()
    for action, (spec, rows, obs) in observed.items():
        r = res[action]
        cf = unit_values(eng0, spec, rows, spec["primary"])
        t = [(obs[a["unit_id"]], cf[a["unit_id"]]) for a in rows if a["arm"] == "treatment"
             and obs[a["unit_id"]] is not None and cf[a["unit_id"]] is not None]
        c = [(obs[a["unit_id"]], cf[a["unit_id"]]) for a in rows if a["arm"] == "control"
             and obs[a["unit_id"]] is not None and cf[a["unit_id"]] is not None]
        r["true_effect_on_treated"] = mean([o - z for o, z in t]) if t else None
        r["truth_units"] = len(t)
        r["control_unchanged_share"] = (sum(1 for o, z in c if abs(o - z) < 1e-12) / len(c)) if c else None
        sign = PLANTED_SIGN[action]
        if r.get("lift") is not None:
            r["sign_ok"] = (r["lift"] > 0) if sign > 0 else (r["lift"] < 0) if sign < 0 else None
            tr = r["true_effect_on_treated"]
            r["ci_covers_truth"] = (r["ci_low"] <= tr <= r["ci_high"]) if tr is not None and r["ci_low"] is not None else None
            r["shipped"] = r["recommendation"] == "ship"
            if sign == 0:
                r["null_not_shipped"] = not r["shipped"]
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1-20")
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    seeds = seeds_from_args(a.seeds, a.holdout, "experiments")
    per = {}
    with tempfile.TemporaryDirectory() as tmp:
        for s in seeds:
            per[s] = score_seed(SeedWorld(s, tmp))
            print(f"seed {s}: " + "  ".join(
                f"{k}: {v.get('recommendation', v['status'])} lift={v.get('lift') if v.get('lift') is None else round(v['lift'], 3)}"
                f" truth={None if v.get('true_effect_on_treated') is None else round(v['true_effect_on_treated'], 3)}"
                f" cover={v.get('ci_covers_truth')}" for k, v in per[s].items()))
    SeedWorld.reset_default()
    summary = {}
    for k in DESIGNS:
        rows = [per[s][k] for s in seeds]
        ran = [r for r in rows if r.get("lift") is not None]
        summary[k] = {
            "read_out": len(ran), "of_seeds": len(rows),
            "underpowered_share": mean([float(r["underpowered"]) for r in rows]),
            "mean_lift": mean([r["lift"] for r in ran]),
            "mean_true_effect": mean([r["true_effect_on_treated"] for r in ran]),
            "sign_ok_rate": mean([float(r["sign_ok"]) for r in ran if r.get("sign_ok") is not None]),
            "ci_coverage": mean([float(r["ci_covers_truth"]) for r in ran if r.get("ci_covers_truth") is not None]),
            "recommendations": {rec: sum(1 for r in ran if r["recommendation"] == rec) for rec in ("ship", "iterate", "stop")},
            "control_unchanged_share": mean([r.get("control_unchanged_share") for r in ran]),
        }
        if PLANTED_SIGN[k] == 0:
            summary[k]["null_not_shipped_rate"] = mean([float(r["null_not_shipped"]) for r in ran])
    out = write_result("experiments", seeds, a.holdout, summary, per, {"planted_sign": PLANTED_SIGN})
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
