from ops import at_risk, monitoring
import pytest

from ops.agents.tools import ToolContext, ToolError, compare_slices
from ops.engine import Engine
from ops.stats import binom_sf


def test_binom_sf_hand_values():
    assert abs(binom_sf(1, 1, 0.3) - 0.3) < 1e-12
    assert abs(binom_sf(2, 3, 0.5) - 0.5) < 1e-12        # P(X>=2), n=3: (3+1)/8
    assert binom_sf(0, 5, 0.1) == 1.0


def test_monitoring_findings_meet_thresholds(replica):
    eng = Engine(replica)
    res = monitoring.run(eng)
    cfg = eng.det_cfg["slice_concentration"]
    assert res["checks_run"] > 0
    for f in [f for f in res["findings"] if f["detector"] == "slice_concentration"]:
        assert f["n"] >= cfg["min_n"] and f["ratio"] >= cfg["min_ratio"] and f["q_value"] <= cfg["max_q_value"]
        assert f["q_value"] >= f["p_value"]
        assert f["evidence"]["endpoint"].startswith("GET /v1/")
        assert f["sample_job_ids"]


def test_compare_slices_facts_match_engine(replica):
    eng = Engine(replica)
    ctx = ToolContext(eng)
    out = compare_slices(ctx, "S1", "region")
    st = eng.status("S1")
    overall = ctx.reg.get(out["overall"]["miss_rate"]["fact"])
    assert abs(overall.value - st["miss_rate"]) < 1e-12
    for s in out["slices"]:
        n = ctx.reg.get(s["jobs"]["fact"]).value
        m = ctx.reg.get(s["misses"]["fact"]).value
        assert abs(ctx.reg.get(s["miss_rate"]["fact"]).value - m / n) < 1e-12
        assert ctx.reg.get(s["miss_rate"]["fact"]).source["query"]["region_id"] == s["slice"]
    with pytest.raises(ToolError):
        compare_slices(ctx, "S9", "region")


def test_at_risk_rules_have_evidence(replica):
    res = at_risk.find(Engine(replica))
    for j in res["jobs"]:
        for r in j["rules"]:
            if r["rule"] == "R2":
                assert r["booked_jobs"] > r["capacity_jobs"]
            if r["rule"] == "R3":
                assert r["pro_drop_rate"] >= 2 * r["fleet_drop_rate"] and r["p_value"] <= 0.05
