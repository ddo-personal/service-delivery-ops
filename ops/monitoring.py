"""Monitoring agent (deterministic code, no LLM).

Runs after every sync: computes every enabled standard and runs generic detectors over every
dimension with the same thresholds (config/detection.yaml). Each finding carries its numbers and
evidence; every test run is logged as a check, flagged or not.
"""

from collections import defaultdict
from datetime import timedelta
from typing import Dict, List

from ops.engine import Engine
from ops.stats import bh_qvalues, binom_sf

TS = "%Y-%m-%dT%H:%M:%SZ"


def slice_concentration(engine: Engine, code: str) -> Dict[str, list]:
    cfg = engine.det_cfg["slice_concentration"]
    now = engine.now
    win = engine.std_cfg["window_days"]
    lo = now - timedelta(days=win)
    rows = [(o, j) for o, j in engine.judged(code) if lo < j.judged_at <= now]
    findings, checks = [], []
    for dim in cfg["dimensions"]:
        groups = defaultdict(list)
        for o, j in rows:
            v = engine.dim_value(o, j, dim)
            if v is not None:
                groups[v].append((o, j))
        total_n = sum(len(g) for g in groups.values())
        total_m = sum(1 for g in groups.values() for _, j in g if not j.ok)
        for val, g in sorted(groups.items()):
            n, m = len(g), sum(1 for _, j in g if not j.ok)
            rest_n, rest_m = total_n - n, total_m - m
            if n < cfg["min_n"] or rest_n == 0 or n / total_n > cfg["max_slice_share"]:
                continue
            rate, rest_rate = m / n, rest_m / rest_n
            ratio = (rate / rest_rate) if rest_rate > 0 else (float("inf") if rate > 0 else 1.0)
            p = binom_sf(m, n, rest_rate) if rest_rate > 0 else (0.0 if m else 1.0)
            flagged = ratio >= cfg["min_ratio"]          # final decision adds the FDR test in run()
            check = {"standard": code, "dimension": dim, "slice": val, "n": n, "misses": m, "miss_rate": rate,
                     "rest_n": rest_n, "rest_misses": rest_m, "rest_miss_rate": rest_rate, "ratio": ratio,
                     "p_value": p, "flagged": flagged}
            checks.append(check)
            if flagged:
                check["_finding"] = ({
                    "finding_id": f"FND-{code}-{dim}-{val}", "detector": "slice_concentration", **check,
                    "window": {"from": lo.strftime(TS), "to": now.strftime(TS), "days": win},
                    "thresholds": {k: cfg[k] for k in ("min_n", "min_ratio", "max_q_value", "max_slice_share")},
                    "sample_job_ids": sorted(o.job_id for o, j in g if not j.ok)[: cfg["sample_size"]],
                    "evidence": {
                        "service": "marketplace",
                        "endpoint": "GET /v1/jobs + GET /v1/events",
                        "query": {_dim_param(dim): val, "scheduled_from": lo.date().isoformat(),
                                  "scheduled_to": now.date().isoformat()},
                        "as_of": now.strftime(TS),
                    },
                })
    findings.sort(key=lambda f: (f["p_value"], -f["ratio"]))
    return {"findings": findings, "checks": checks}


def weekly_series(engine: Engine, code: str, dim: str = None, val: str = None, weeks: int = 13):
    """Weekly (n, misses) for a standard, optionally restricted to one slice; weeks end at 'now'."""
    now = engine.now
    out = []
    rows = engine.judged(code)
    for k in range(weeks - 1, -1, -1):
        hi = now - timedelta(days=7 * k)
        lo = hi - timedelta(days=7)
        n = m = 0
        for o, j in rows:
            if lo < j.judged_at <= hi and (dim is None or engine.dim_value(o, j, dim) == val):
                n += 1
                m += 0 if j.ok else 1
        out.append({"week_start": lo.strftime("%Y-%m-%d"), "week_end": hi.strftime("%Y-%m-%d"), "n": n, "misses": m})
    return out


def best_split(series, min_side: int, min_n: int):
    """Two-segment change point on weekly miss rates (weeks with n < min_n are skipped).
    Picks the split minimising weighted squared error; returns before/after pooled rates."""
    pts = [w for w in series if w["n"] >= min_n]
    best = None
    for k in range(min_side, len(pts) - min_side + 1):
        a, b = pts[:k], pts[k:]
        na, ma = sum(w["n"] for w in a), sum(w["misses"] for w in a)
        nb, mb = sum(w["n"] for w in b), sum(w["misses"] for w in b)
        ra, rb = ma / na, mb / nb
        sse = sum(w["n"] * (w["misses"] / w["n"] - ra) ** 2 for w in a) + \
            sum(w["n"] * (w["misses"] / w["n"] - rb) ** 2 for w in b)
        if best is None or sse < best["sse"]:
            best = {"sse": sse, "onset_week_start": b[0]["week_start"], "before_n": na, "before_misses": ma,
                    "before_rate": ra, "after_n": nb, "after_misses": mb, "after_rate": rb}
    if best:
        r = best
        r["ratio"] = (r["after_rate"] / r["before_rate"]) if r["before_rate"] > 0 else float("inf")
        r["p_value"] = binom_sf(r["after_misses"], r["after_n"], r["before_rate"]) if r["before_rate"] > 0 else 0.0
    return best


def level_shifts(engine: Engine, code: str) -> Dict[str, list]:
    cfg = engine.det_cfg["level_shift"]
    series = weekly_series(engine, code)
    sp = best_split(series, cfg["min_side_weeks"], cfg["min_n_per_week"])
    findings, checks = [], []
    if sp:
        flagged = sp["ratio"] >= cfg["min_ratio"] and sp["p_value"] <= cfg["max_p_value"]
        checks.append({"standard": code, "detector": "level_shift", "flagged": flagged, **sp})
        if flagged:
            findings.append({"finding_id": f"FND-{code}-level_shift", "detector": "level_shift", "standard": code,
                             "dimension": "all", "slice": "all", **sp, "weekly": series, "thresholds": cfg,
                             "n": sp["after_n"], "misses": sp["after_misses"], "miss_rate": sp["after_rate"],
                             "rest_miss_rate": sp["before_rate"], "comparison": "before onset",
                             "onset": {k: sp[k] for k in ("onset_week_start", "before_rate", "after_rate",
                                                          "before_n", "after_n", "ratio")},
                             "sample_job_ids": []})
    return {"findings": findings, "checks": checks}


def _dim_param(dim: str) -> str:
    return {"region": "region_id", "service_type": "service_type", "vertical": "vertical",
            "pro_id": "pro_id", "delivery_model": "delivery_model"}[dim]


def run(engine: Engine) -> dict:
    status = engine.all_status()
    findings, checks = [], []
    ls_cfg = engine.det_cfg["level_shift"]
    sc_cfg = engine.det_cfg["slice_concentration"]
    slice_checks = []
    for code in engine.standards():
        slice_checks += slice_concentration(engine, code)["checks"]
    qs = bh_qvalues([c["p_value"] for c in slice_checks])
    sc_findings = []
    for c, q in zip(slice_checks, qs):
        c["q_value"] = q
        f = c.pop("_finding", None)
        c["flagged"] = bool(f) and q <= sc_cfg["max_q_value"]
        if c["flagged"]:
            f["q_value"] = q
            f["flagged"] = True
            sc_findings.append(f)
    sc_findings.sort(key=lambda f: (f["q_value"], -f["ratio"]))
    checks += slice_checks
    for code in engine.standards():
        res = {"findings": [f for f in sc_findings if f["standard"] == code]}
        for f in res["findings"]:
            sp = best_split(weekly_series(engine, code, f["dimension"], f["slice"]), ls_cfg["min_side_weeks"], 1)
            f["onset"] = None if sp is None else {k: sp[k] for k in ("onset_week_start", "before_rate", "after_rate",
                                                                      "before_n", "after_n", "ratio")}
        findings += res["findings"]
        ls = level_shifts(engine, code)
        findings += ls["findings"]
        checks += ls["checks"]
    return {"as_of": engine.now.strftime(TS), "standards": status, "findings": findings,
            "checks_run": len(checks), "checks": checks,
            "config": {"detection": engine.det_cfg, "window_days": engine.std_cfg["window_days"]}}
