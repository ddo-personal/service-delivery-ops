"""EVALUATION SIDE ONLY. Score the at-risk rules against what actually happened.

For each seed, at the scenario "now":
  population  open jobs whose service window starts within the at-risk horizon (same as ops.at_risk)
  flagged     jobs the rules flag (R1-R4; W1 is a watch flag, scored separately)
Then the clock moves forward (no actions taken) until the jobs' north-star outcomes are known, and
each flagged set is compared with the jobs that actually failed (north-star miss).

  precision   share of flagged jobs that failed
  recall      share of failed jobs that were flagged
  lift        precision / base failure rate of the population
Baseline: claim-only (R1 alone: unclaimed close to the window), as in the proposal.

Usage: python -m eval.score_at_risk --seeds 1-20   (hold-out: --holdout, once)
"""

import argparse
import tempfile
from datetime import datetime, timedelta

from eval.harness import SeedWorld, mean, seeds_from_args, write_result
from ops import at_risk

FOLLOW_DAYS = 14          # long enough for every job in the horizon to be judged (NS matures 7 days after)
RULE_SETS = {"all_rules": {"R1", "R2", "R3", "R4"}, "claim_only_R1": {"R1"}, "R2": {"R2"}, "R3": {"R3"},
             "R4": {"R4"}, "W1_watch": {"W1"}}


def population(engine) -> set:
    cfg = engine.det_cfg["at_risk"]
    wsh = engine.std_cfg["service_window_start_hour"]
    now, horizon = engine.now, engine.now + timedelta(days=cfg["horizon_days"])
    out = set()
    for j in engine.replica.jobs.values():
        if j["status"] in at_risk.OPEN:
            ws = datetime.strptime(j["scheduled_date"], "%Y-%m-%d").replace(hour=wsh)
            if now <= ws <= horizon:
                out.add(j["job_id"])
    return out


def prf(flagged: set, failed: set, judged: set) -> dict:
    f = flagged & judged
    tp = len(f & failed)
    base = len(failed) / len(judged) if judged else None
    prec = tp / len(f) if f else None
    return {"flagged": len(f), "true_positives": tp, "precision": prec,
            "recall": tp / len(failed) if failed else None,
            "lift": prec / base if prec is not None and base else None}


def score_seed(sw: SeedWorld) -> dict:
    sw.serve()
    eng = sw.connect()
    pop = population(eng)
    ar = at_risk.find(eng)
    rules = {j["job_id"]: {x["rule"] for x in j["rules"]} for j in ar["jobs"]}
    sw.advance(24 * FOLLOW_DAYS)
    ns = {o.job_id: j.ok for o, j in eng.judged("NS")}
    judged = pop & set(ns)
    failed = {jid for jid in judged if not ns[jid]}
    res = {"population": len(pop), "judged": len(judged), "failed": len(failed),
           "base_failure_rate": len(failed) / len(judged) if judged else None,
           "not_judged": len(pop - judged)}
    for name, rs in RULE_SETS.items():
        flagged = {jid for jid, r in rules.items() if r & rs}
        res[name] = prf(flagged, failed, judged)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1-20")
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    seeds = seeds_from_args(a.seeds, a.holdout, "at_risk")
    per = {}
    with tempfile.TemporaryDirectory() as tmp:
        for s in seeds:
            r = per[s] = score_seed(SeedWorld(s, tmp))
            print(f"seed {s}: base {r['base_failure_rate']:.3f}  all rules P={r['all_rules']['precision']}"
                  f" R={r['all_rules']['recall']}  claim-only P={r['claim_only_R1']['precision']}"
                  f" R={r['claim_only_R1']['recall']}")
    SeedWorld.reset_default()
    summary = {"base_failure_rate": mean([per[s]["base_failure_rate"] for s in seeds])}
    for name in RULE_SETS:
        summary[name] = {k: mean([per[s][name][k] for s in seeds]) for k in ("precision", "recall", "lift", "flagged")}
    # pooled over seeds (each job counted once), less noisy than the mean of per-seed ratios
    tp = {n: sum(per[s][n]["true_positives"] for s in seeds) for n in RULE_SETS}
    fl = {n: sum(per[s][n]["flagged"] for s in seeds) for n in RULE_SETS}
    fail = sum(per[s]["failed"] for s in seeds)
    summary["pooled"] = {n: {"precision": tp[n] / fl[n] if fl[n] else None, "recall": tp[n] / fail if fail else None}
                         for n in RULE_SETS}
    out = write_result("at_risk", seeds, a.holdout, summary, per, {"follow_days": FOLLOW_DAYS})
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
