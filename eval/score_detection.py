"""EVALUATION SIDE ONLY. Score the Monitoring agent's findings against each seed's answer key.

For each seed: generate the world, point the simulators at it, sync the ops replica through the
APIs (in-process transport), run monitoring at the scenario "now", and compare to the answer key.

  plant detected   a finding on the planted slice for one of the plant's standards
  onset strict     the finding's onset week starts within 7 days of the planted onset
  onset lag-ok     onset from 7 days before to 14 days after the planted onset. Standards are judged only
                   once outcomes are known, and plants act on new requests/claims, so the observable
                   onset trails the mechanism; both numbers are reported.
  trap tripped     T1: a weather-region finding on S2/S4; T2: a region finding on the mix-shift region
  derivative       a finding explained by a plant (e.g. the vertical containing the P4 service,
                   a region served by the P2/P3 Pro); counted separately, not as false
  false finding    anything else

Usage: python -m eval.score_detection --seeds 1-20 [--out eval/results/detection_dev.json]
Hold-out seeds (1001-1005) are run once, at the end, with --holdout.
"""

import argparse
import importlib
import json
import os
import tempfile
from datetime import date
from pathlib import Path

os.environ.setdefault("SIM_FAULTS", "off")
os.environ.setdefault("SIM_LATENCY", "off")

from fastapi.testclient import TestClient  # noqa: E402

from datagen.generate import World  # noqa: E402
from simulators.common.service import CLOCK  # noqa: E402
from simulators.world import physics as W  # noqa: E402
from simulators.world import store as store_mod  # noqa: E402

SERVICES = ["marketplace", "weather", "dispatch", "crm"]
PLANT_STANDARDS = {"P1": {"S1", "NS"}, "P2": {"S3", "NS"}, "P3": {"S2", "S5", "NS"}, "P4": {"S1", "NS"}}


def parse_seeds(s: str):
    out = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def run_monitoring(data_dir: Path):
    store_mod.get_store(data_dir)          # simulators now serve this seed's world
    CLOCK.set(W.NOW0)
    from ops.clients.base import ApiClient
    from ops.clients.marketplace import MarketplaceClient, SimClockClient
    from ops.clients.others import CrmClient, DispatchClient, WeatherClient
    from ops.engine import Engine
    from ops.replica import Replica
    from ops.sources import CrmSource, DispatchSource, WeatherSource
    from ops import monitoring
    http = {}
    for n in SERVICES:
        app = importlib.import_module(f"simulators.{n}.app").app
        app.state.faults.enabled = False
        app.state.faults.latency = False
        http[n] = TestClient(app)
    if hasattr(importlib.import_module("simulators.dispatch.app"), "_by_orig_date"):
        importlib.import_module("simulators.dispatch.app")._by_orig_date.clear()
    api = lambda n: ApiClient(n, "http://testserver", f"dev-{n}-token", http=http[n], sleep=lambda s: None)
    mk = api("marketplace")
    rep = Replica(MarketplaceClient(mk), SimClockClient(mk), [
        WeatherSource(WeatherClient(api("weather"))), CrmSource(CrmClient(api("crm"))),
        DispatchSource(DispatchClient(api("dispatch")))])
    rep.sync()
    return monitoring.run(Engine(rep)), rep


def score(mon: dict, ak: dict, pros: dict):
    plants = {p["id"]: p for p in ak["plants"]}
    traps = {t["id"]: t for t in ak["traps"]}
    findings = [f for f in mon["findings"] if f["detector"] == "slice_concentration"]
    res, used = {}, set()
    for pid, stds in PLANT_STANDARDS.items():
        p = plants[pid]
        hits = [f for f in findings if f["dimension"] == p["dimension"] and f["slice"] == p["entity"]
                and f["standard"] in stds]
        onset_ok = onset_lag = None
        deltas = []
        if hits:
            deltas = [(date.fromisoformat(f["onset"]["onset_week_start"]) - date.fromisoformat(p["onset"])).days
                      for f in hits if f.get("onset")]
            onset_ok = any(abs(d) <= 7 for d in deltas)
            onset_lag = any(-7 <= d <= 14 for d in deltas)
        res[pid] = {"entity": p["entity"], "detected": bool(hits), "standards": sorted({f["standard"] for f in hits}),
                    "onset_within_1_week": onset_ok, "onset_lag_ok": onset_lag, "onset_delta_days": deltas}
        used |= {f["finding_id"] for f in hits}
    t1 = [f for f in findings if f["dimension"] == "region" and f["slice"] in traps["T1"]["regions"]
          and f["standard"] in ("S2", "S4")]
    t2 = [f for f in findings if f["dimension"] == "region" and f["slice"] == traps["T2"]["region"]]
    res["T1"] = {"tripped": bool(t1), "findings": [f["finding_id"] for f in t1]}
    res["T2"] = {"flagged_by_detector": bool(t2), "findings": [f["finding_id"] for f in t2],
                 "note": "expected to need the Analysis agent to attribute it to service mix"}
    used |= {f["finding_id"] for f in t1 + t2}
    p4_vertical = W.SERVICE_TYPES[plants["P4"]["entity"]][0]
    deriv_regions = set(pros[plants["P2"]["entity"]]["service_areas"]) | set(pros[plants["P3"]["entity"]]["service_areas"])
    derivative, false = [], []
    for f in findings:
        if f["finding_id"] in used:
            continue
        if (f["dimension"] == "vertical" and f["slice"] == p4_vertical) or \
           (f["dimension"] == "region" and f["slice"] in deriv_regions | {plants["P1"]["entity"]}):
            derivative.append(f["finding_id"])
        else:
            false.append(f["finding_id"])
    res["derivative_findings"] = derivative
    res["false_findings"] = false
    res["n_findings"] = len(findings)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1-20")
    ap.add_argument("--out", help="default eval/results/detection_{dev|holdout}.json")
    ap.add_argument("--holdout", action="store_true", help="hold-out run (seeds 1001-1005); run once")
    a = ap.parse_args()
    from eval.harness import record_holdout, seeds_from_args
    seeds = seeds_from_args(a.seeds, a.holdout, "detection")
    a.out = a.out or f"eval/results/detection_{'holdout' if a.holdout else 'dev'}.json"
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        for seed in seeds:
            d = Path(tmp) / f"seed{seed}"
            w = World(seed)
            w.run()
            w.write(d, d / "answer_key.json")
            ak = json.loads((d / "answer_key.json").read_text())
            mon, rep = run_monitoring(d)
            results[seed] = score(mon, ak, {p["pro_id"]: p for p in w.pros})
            r = results[seed]
            print(f"seed {seed}: " + "  ".join(
                f"{k}={'Y' if r[k]['detected'] else 'n'}{'' if not r[k]['detected'] else ('/onset ok' if r[k]['onset_within_1_week'] else '/onset lag' if r[k]['onset_lag_ok'] else '/onset off')}"
                for k in PLANT_STANDARDS) + f"  T1 tripped={r['T1']['tripped']}  T2 flagged={r['T2']['flagged_by_detector']}"
                f"  derivative={len(r['derivative_findings'])} false={r['false_findings']}")
    store_mod.get_store(store_mod.DEFAULT_DATA)
    n = len(seeds)
    summary = {k: {"recall": sum(results[s][k]["detected"] for s in seeds) / n,
                   "onset_strict": sum(bool(results[s][k]["onset_within_1_week"]) for s in seeds) / n,
                   "onset_lag_ok": sum(bool(results[s][k]["onset_lag_ok"]) for s in seeds) / n}
               for k in PLANT_STANDARDS}
    summary["T1_tripped_rate"] = sum(results[s]["T1"]["tripped"] for s in seeds) / n
    summary["false_findings_per_seed"] = sum(len(results[s]["false_findings"]) for s in seeds) / n
    total = sum(results[s]["n_findings"] for s in seeds)
    summary["share_of_findings_false"] = sum(len(results[s]["false_findings"]) for s in seeds) / total if total else 0
    out = {"seeds": seeds, "holdout": a.holdout, "as_of": W.NOW0.isoformat(), "summary": summary,
           "per_seed": results}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=2))
    if a.holdout:
        from datetime import datetime, timezone
        record_holdout("detection", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
