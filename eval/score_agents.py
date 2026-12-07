"""EVALUATION SIDE ONLY. Score the Analysis and Intervention agents on each seed's planted problems.

For each seed: run Monitoring, take the finding that matches each plant (and a trap, if the detector
flagged one), run the Analysis agent on it, then the Intervention agent on the diagnosis, and queue
its picks (code-side checks only; nothing is approved or executed here).

Analysis, per finding:
  accepted          the verifier accepted a draft (Rule 4), within the retry limit
  retries           rejected drafts before the accepted one
  final_errors      verifier errors when the accepted diagnosis is re-checked (must be 0: no untraced
                    numbers, no uncited claims)
  root_cause_ok     the root-cause category is one that names the planted cause
  trap_ok           for traps: no Pro or region action recommended (T1), cause not blamed on the region (T2)
Intervention, per accepted diagnosis:
  accepted, retries, final_errors as above
  queued_ok         every pick became a proposal: in the playbook and inside the policy caps
  fit_ok            the picks fit the cause (e.g. a Pro action targets the planted Pro; no Pro or region
                    action for weather)
  experiments_ok    every experiment pick has a valid pre-registrable spec

Modes (--mode):
  offline  the scripted stand-in agents. No cost. Scores only the mechanics (loop, verifier, queueing);
           the stand-in never names a root cause, so root_cause_ok is expected to be false.
  live     Claude (claude-opus-5-5). Billed, so it needs --max-runs (agent runs allowed) and
        prints the measured cost per run. Run --seeds 1 --max-runs 8 first and look at the cost.

Usage: python -m eval.score_agents --mode offline --seeds 1-20   (hold-out: --holdout, once)
"""

import argparse
import re
import sys
import tempfile

from eval.harness import SeedWorld, mean, seeds_from_args, write_result
from ops import config, experiments as X, monitoring
from ops.agents import analysis, intervention
from ops.facts import FactRegistry
from ops.verify import verify_diagnosis

EXPECTED_CAUSE = {"P1": {"capacity"}, "P2": {"pro_behavior"}, "P3": {"capacity", "pro_behavior"},
                  "P4": {"pricing"}, "T1": {"weather"}, "T2": {"pricing", "demand_mix"}}
PRO_ACTIONS = {"contact_pro", "limit_pro_capacity", "reassign_job"}
REGION_ACTIONS = {"recruit_pros"}
STANDARD_ORDER = ["S1", "S3", "S2", "S5", "S4", "NS"]


# API errors that would fail every later run too (billing, sign-in, access, model name): stop at the first.
FATAL_API_ERROR = re.compile(r"credit balance|billing|authentication failed|permission denied|"
                             r"model or endpoint not found", re.I)


class FatalApiError(Exception):
    """The Claude API refused a run for a reason no retry fixes. Carries the seed's partial results."""

    def __init__(self, reason: str, partial: dict):
        super().__init__(reason)
        self.reason, self.partial = reason, partial


def reached_model(res: dict) -> bool:
    """Did this run get a response from the model (so it was billed and its result is meaningful)?"""
    return res.get("status") != "error" or bool(res.get("cost_usd")) or bool(res.get("tool_calls"))


def check_fatal(res: dict, partial: dict):
    err = res.get("error") or ""
    if res.get("status") == "error" and FATAL_API_ERROR.search(err):
        raise FatalApiError(err, partial)


class Budget:
    def __init__(self, max_runs):
        self.left, self.cost, self.reached = max_runs, 0.0, 0

    def take(self):
        if self.left is not None:
            if self.left <= 0:
                return False
            self.left -= 1
        return True


def targets(sw: SeedWorld, mon: dict) -> list:
    """(label, finding) pairs: the best finding for each plant, and a trap if it was flagged."""
    fs = [f for f in mon["findings"] if f["detector"] == "slice_concentration"]
    out = []
    for pid in ("P1", "P2", "P3", "P4"):
        p = sw.plant(pid)
        hits = [f for f in fs if f["dimension"] == p["dimension"] and f["slice"] == p["entity"]]
        hits.sort(key=lambda f: STANDARD_ORDER.index(f["standard"]) if f["standard"] in STANDARD_ORDER else 99)
        if hits:
            out.append((pid, hits[0]))
    t1 = [f for f in fs if f["dimension"] == "region" and f["slice"] in sw.trap("T1")["regions"]
          and f["standard"] in ("S2", "S4")]
    t2 = [f for f in fs if f["dimension"] == "region" and f["slice"] == sw.trap("T2")["region"]]
    if t1:
        out.append(("T1", t1[0]))
    if t2:
        out.append(("T2", t2[0]))
    return out


def fit(label: str, sw: SeedWorld, picks: list) -> bool:
    acts = [(c["action"], c["target"]) for c in picks if c["kind"] != "none"]
    if label == "T1":
        return not any(a in PRO_ACTIONS | REGION_ACTIONS for a, _ in acts)
    if label in ("P2", "P3"):
        pro = sw.plant(label)["entity"]
        return all(t == pro for a, t in acts if a in PRO_ACTIONS) and not any(a in REGION_ACTIONS for a, _ in acts)
    if label == "T2":
        return not any(a in REGION_ACTIONS for a, _ in acts)
    return True


def score_seed(sw: SeedWorld, mode: str, budget: Budget) -> dict:
    sw.serve()
    eng = sw.connect()
    db, ex = sw.executor()
    playbook = config.playbook()["actions"]
    mon = monitoring.run(eng)
    out = {}
    for label, f in targets(sw, mon):
        if not budget.take():
            out[label] = {"skipped": "run budget used up"}
            continue
        a = analysis.run(f, eng, analysis.make_llm(mode))
        budget.cost += a.get("cost_usd") or 0.0
        budget.reached += reached_model(a)
        d = a["diagnosis"]
        r = out[label] = {"finding": f["finding_id"], "analysis": {
            "status": a["status"], "accepted": a["status"] == "accepted", "retries": max(0, len(a["drafts"]) - 1),
            "cost_usd": a.get("cost_usd"), "tool_calls": len(a.get("tool_calls", []))}}
        if a.get("error"):
            r["analysis"]["error"] = a["error"]
        check_fatal(a, out)
        if not d:
            continue
        reg = FactRegistry.from_json(a["facts"])
        r["analysis"]["final_errors"] = len(verify_diagnosis(d, reg, playbook, set(a.get("known_terms", []))))
        r["analysis"]["root_cause"] = d["root_cause"]["category"]
        r["analysis"]["root_cause_ok"] = d["root_cause"]["category"] in EXPECTED_CAUSE[label]
        recs = {x["action"] for x in d.get("recommendations", [])}
        if label == "T1":
            r["analysis"]["trap_ok"] = not (recs & (PRO_ACTIONS | REGION_ACTIONS))
        if label == "T2":
            r["analysis"]["trap_ok"] = d["root_cause"]["category"] in EXPECTED_CAUSE["T2"] and not (recs & REGION_ACTIONS)
        if a["status"] != "accepted" or not budget.take():
            continue
        i = intervention.run(eng, intervention.make_llm(mode), ex.actions, analysis_result=a)
        budget.cost += i.get("cost_usd") or 0.0
        budget.reached += reached_model(i)
        ri = r["intervention"] = {"status": i["status"], "accepted": i["status"] == "accepted",
                                  "retries": max(0, len(i["drafts"]) - 1), "cost_usd": i.get("cost_usd"),
                                  "candidates": len(i["candidates"])}
        if i.get("error"):
            ri["error"] = i["error"]
        check_fatal(i, out)
        if i["status"] != "accepted":
            continue
        cands = {c["candidate_id"]: c for c in i["candidates"]}
        picks = [cands[s["candidate_id"]] for s in i["output"]["selections"]]
        ireg = FactRegistry.from_json(i["facts"])
        ri["final_errors"] = len(intervention.verify_interventions(i["output"], i["candidates"], ireg,
                                                                   set(i.get("known_terms", []))))
        ri["picks"] = [f"{c['action']}:{c['target']}" for c in picks]
        made = intervention.to_proposals(i, ex)
        ri["queued_ok"] = all(m["status"] in ("queued", "no_action") for m in made)
        ri["fit_ok"] = fit(label, sw, picks)
        exps = [c for c in picks if c["kind"] == "experiment"]
        ri["experiments_ok"] = all(not X.validate(c["payload"], config.playbook()["policy_limits"]) for c in exps) if exps else None
    return out


def seed_line(s, rows: dict, mode: str, budget: Budget) -> str:
    line = f"seed {s}: " + "  ".join(
        f"{k}: rc={v.get('analysis', {}).get('root_cause')} ok={v.get('analysis', {}).get('accepted')}"
        f" iv={v.get('intervention', {}).get('picks')} fit={v.get('intervention', {}).get('fit_ok')}"
        for k, v in rows.items()) + (f"  cost so far ${budget.cost:.2f}" if mode == "live" else "")
    errs = [f"  {k} {part}: {v[part]['error']}" for k, v in rows.items()
            for part in ("analysis", "intervention") if v.get(part, {}).get("error")]
    return "\n".join([line, *errs])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["offline", "live"], default="offline")
    ap.add_argument("--seeds", default="1-20")
    ap.add_argument("--max-runs", type=int, help="live: maximum agent runs (each is billed)")
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args(argv)
    if a.mode == "live" and not a.max_runs:
        raise SystemExit("live mode is billed: pass --max-runs N (start with --seeds 1 --max-runs 8)")
    seeds = seeds_from_args(a.seeds, a.holdout, f"agents_{a.mode}")
    budget = Budget(a.max_runs if a.mode == "live" else None)
    per, stopped = {}, None
    with tempfile.TemporaryDirectory() as tmp:
        for s in seeds:
            try:
                per[s] = score_seed(SeedWorld(s, tmp), a.mode, budget)
            except FatalApiError as e:
                per[s], stopped = e.partial, e.reason
            print(seed_line(s, per[s], a.mode, budget))
            if stopped:
                break
    SeedWorld.reset_default()
    if stopped:
        print(f"stopped: the Claude API refused the run, and every later run would fail the same way:\n  {stopped}")
        if not budget.reached:
            # Nothing reached the model: no result is written and a hold-out run is not used up.
            print(f"no run reached the model (cost ${budget.cost:.2f}); nothing written"
                  + ("; the hold-out run is still available" if a.holdout else ""), file=sys.stderr)
            raise SystemExit(2)
        seeds = [s for s in seeds if s in per]
    an = [v["analysis"] for s in seeds for v in per[s].values() if "analysis" in v]
    iv = [v["intervention"] for s in seeds for v in per[s].values() if "intervention" in v]
    labels = sorted({k for s in seeds for k in per[s]})
    summary = {
        "mode": a.mode,
        "analysis": {"runs": len(an), "accepted_rate": mean([float(x["accepted"]) for x in an]),
                     "mean_retries": mean([x["retries"] for x in an]),
                     "final_errors_total": sum(x.get("final_errors", 0) for x in an),
                     "root_cause_ok_rate": mean([float(x["root_cause_ok"]) for x in an if "root_cause_ok" in x]),
                     "root_cause_ok_by_plant": {k: mean([float(per[s][k]["analysis"]["root_cause_ok"]) for s in seeds
                                                         if k in per[s] and "root_cause_ok" in per[s][k].get("analysis", {})])
                                                for k in labels},
                     "trap_ok_rate": mean([float(x["trap_ok"]) for x in an if "trap_ok" in x])},
        "intervention": {"runs": len(iv), "accepted_rate": mean([float(x["accepted"]) for x in iv]),
                         "mean_retries": mean([x["retries"] for x in iv]),
                         "final_errors_total": sum(x.get("final_errors", 0) for x in iv),
                         "queued_ok_rate": mean([float(x["queued_ok"]) for x in iv if "queued_ok" in x]),
                         "fit_ok_rate": mean([float(x["fit_ok"]) for x in iv if "fit_ok" in x]),
                         "experiments_ok_rate": mean([float(x["experiments_ok"]) for x in iv if x.get("experiments_ok") is not None])},
        "cost_usd": budget.cost,
    }
    if stopped:
        summary["stopped"] = f"stopped early after a fatal API error: {stopped}"
    if a.mode == "offline":
        summary["note"] = ("offline stand-in agents: mechanics only. The stand-in never names a cause, so root-cause "
                           "and fit scores say nothing about Claude; they need --mode live.")
    out = write_result(f"agents_{a.mode}", seeds, a.holdout, summary, per)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
