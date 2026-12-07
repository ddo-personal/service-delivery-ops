"""Phase 5: experiments engine (design, pre-registration, seeded assignment, enrolment, readout,
decision), effectiveness (randomized vs observational), retention/LTV, and the pages. No model calls."""

import json
import math

import pytest
from fastapi.testclient import TestClient

from ops import at_risk, effectiveness, experiments, retention
from ops.agents import intervention
from ops.agents.tools import ToolContext
from ops.candidates import Builder
from ops.clients.actions import ActionsClient
from ops.clients.base import ApiClient
from ops.engine import Engine
from ops.execution import Executor, NotAllowed, ProposalError
from ops.opsdb import OpsDB
from ops.stats import diff_in_means, n_per_arm_binary, n_per_arm_mean
from simulators.common.service import CLOCK

LIMITS = {"action_types": ["offer_incentive", "contact_customer"], "max_amount_per_job_usd": 30,
          "max_weekly_budget_usd": 1500, "max_expiry_days": 28, "max_actions_per_run": 25}


@pytest.fixture
def env(all_http, fresh_world, full_replica):
    api = ApiClient("actions", "http://testserver", "dev-actions-token", http=all_http["actions"], sleep=lambda s: None)
    r = full_replica
    db = OpsDB(":memory:")
    ex = Executor(db, ActionsClient(api, simulated=True), lambda: r.as_of)
    return {"r": r, "e": Engine(r), "db": db, "ex": ex, "xp": experiments.Experiments(db, ex)}


def advance(env, days):
    for _ in range(days):
        CLOCK.advance(24)
        env["r"].sync()
        env["xp"].step(env["e"])


# ------------------------------------------------------------------ statistics
def test_sample_size_and_difference_in_means():
    assert n_per_arm_binary(0.5, 0.10) == 388          # textbook two-proportion value (alpha .05, power .8)
    assert n_per_arm_binary(0.5, -0.10) == 388
    assert n_per_arm_mean(1.0, 0.5) == 63
    d = diff_in_means([1, 1, 0, 1], [0, 0, 1, 0])
    assert d["lift"] == pytest.approx(0.5)
    assert d["se"] == pytest.approx(math.sqrt(0.25 / 4 + 0.25 / 4))
    assert d["ci_low"] < 0 < d["ci_high"] and 0 < d["p_value"] < 1
    assert diff_in_means([1], [0])["lift"] is None      # too few units


def test_assignment_is_seeded_deterministic_and_balanced():
    arms = [experiments.arm_of(7, "EXP-00001", f"JOB-{i:06d}") for i in range(4000)]
    assert arms == [experiments.arm_of(7, "EXP-00001", f"JOB-{i:06d}") for i in range(4000)]
    assert 0.47 < arms.count("treatment") / len(arms) < 0.53
    assert arms != [experiments.arm_of(8, "EXP-00001", f"JOB-{i:06d}") for i in range(4000)]


def res(lift, lo, hi, p, direction="max", se=0.05):
    good = (lift > 0) if direction == "max" else (lift < 0)
    return {"lift": lift, "ci_low": lo, "ci_high": hi, "p_value": p, "se": se, "metric": "x", "direction": direction,
            "significant_good": p < 0.05 and good, "significant_bad": p < 0.05 and not good and lift != 0}


@pytest.mark.parametrize("prim,guards,direction,expected", [
    (res(0.15, 0.05, 0.25, 0.003), [], "max", "ship"),
    (res(0.15, 0.05, 0.25, 0.003), [res(-0.05, -0.09, -0.01, 0.01)], "max", "iterate"),   # guardrail worse
    (res(-0.12, -0.2, -0.04, 0.004), [], "max", "stop"),                                  # significantly worse
    (res(0.01, -0.03, 0.05, 0.6), [], "max", "stop"),                                     # CI rules out MDE
    (res(0.05, -0.05, 0.15, 0.3), [], "max", "iterate"),                                  # inconclusive
    (res(-0.04, -0.07, -0.01, 0.01, "min"), [], "min", "ship"),                           # lower is better
    (res(0.0, 0.0, 0.0, 1.0, se=0.0), [], "max", "iterate"),                              # no variation
])
def test_pre_registered_decision_rule(prim, guards, direction, expected):
    assert experiments.recommend(prim, guards, {"mde": 0.10 if direction == "max" else 0.05, "direction": direction})[0] == expected


# ------------------------------------------------------------------ design + validation
@pytest.mark.parametrize("action", ["offer_incentive", "contact_customer", "reassign_job", "contact_pro"])
def test_every_design_is_sized_by_code(env, action):
    spec = experiments.design(env["e"], action, {})
    for k in ("baseline", "n_per_arm", "enrol_days", "expected_n_per_arm", "treatment_budget_usd", "decision_rule",
              "primary", "guardrails", "seed", "hypothesis"):
        assert k in spec
    assert spec["baseline"]["n_history_units"] > 0
    assert spec["errors"] == [] and 2 <= spec["n_per_arm"] <= 400
    assert spec["treatment_budget_usd"] <= LIMITS["max_weekly_budget_usd"] * max(1, math.ceil(spec["enrol_days"] / 7))


@pytest.mark.parametrize("bad", [{"n_per_arm": 0}, {"n_per_arm": 5000}, {"enrol_days": 30}, {"params": {"amount": 50.0}},
                                 {"treatment_budget_usd": 99999.0}, {"primary": "made_up"}, {"seed": None}])
def test_invalid_designs_cannot_be_proposed(env, bad):
    spec = {**experiments.design(env["e"], "offer_incentive", {}), **bad}
    assert experiments.validate(spec, LIMITS)
    with pytest.raises(ProposalError):
        env["ex"].propose("offer_incentive", "all", spec, source="Dana", experiment=True)


# ------------------------------------------------------------------ lifecycle
def test_experiment_lifecycle_preregistration_enrolment_readout_decision(env):
    ex, db, xp, e = env["ex"], env["db"], env["xp"], env["e"]
    spec = experiments.design(e, "contact_pro", {})
    p = ex.propose("contact_pro", "all", spec, source="Dana", experiment=True)
    assert p["tier"] == "T2" and p["kind"] == "experiment"
    with pytest.raises(NotAllowed):
        ex.approve(p["id"], "intervention_agent")
    eid = ex.approve(p["id"], "Dana (ops lead)")["result"]["experiment_id"]
    exp = db.get("experiments", eid)
    pre = next(a for a in db.audit_log() if a["event"] == "experiment_preregistered")
    assert pre["detail"]["spec_hash"] == exp["spec_hash"] == experiments.spec_hash(exp["spec"])
    xp.step(e)
    rows = xp.assignments(eid)
    assert rows and all(r["arm"] == experiments.arm_of(spec["seed"], eid, r["unit_id"]) for r in rows)
    assert all(r["exec_status"] == "executed" for r in rows if r["arm"] == "treatment")
    assert all(r["exec_status"] is None and not r["sim_action_id"] for r in rows if r["arm"] == "control")
    assert {x["pro_id"] for x in db.select("executions", "policy_id = ?", (eid,))} == \
        {r["unit_id"] for r in rows if r["arm"] == "treatment"}             # only treatment was touched
    assert db.get("experiments", eid)["status"] == "enrolled"
    assert db.get("experiments", eid)["readout"] is None                   # nothing shown before outcomes mature
    advance(env, spec["pro_horizon_days"] + 2)
    exp = db.get("experiments", eid)
    assert exp["status"] == "ready"
    ro = exp["readout"]
    assert ro["evidence_type"] == "randomized" and ro["recommendation"] in experiments.DECISIONS
    assert ro["primary"]["n_treat"] + ro["primary"]["n_control"] > 0 and ro["spec_hash"] == exp["spec_hash"]
    with pytest.raises(NotAllowed):
        xp.decide(eid, "ship", "experiment_runner")
    assert xp.decide(eid, ro["recommendation"], "Dana (ops lead)", "as recommended")["status"] == "decided"
    proven = effectiveness.proven(db)
    assert proven and proven[0]["experiment_id"] == eid and proven[0]["evidence_type"] == "randomized"
    assert db.verify_chain()["ok"]


def test_job_experiment_respects_kill_switch_budget_and_keeps_control_clean(env):
    ex, db, xp, e, r = env["ex"], env["db"], env["xp"], env["e"], env["r"]
    spec = experiments.design(e, "offer_incentive", {})
    eid = ex.approve(ex.propose("offer_incentive", "all", spec, source="Dana", experiment=True)["id"], "Dana")["result"]["experiment_id"]
    ex.set_kill_switch(True, "Dana", "drill")
    xp.step(e)
    assert xp.assignments(eid) == []                                       # no enrolment in either arm
    ex.set_kill_switch(False, "Dana")
    # a policy over the same jobs must leave enrolled jobs alone
    pol = ex.propose("offer_incentive", "all-mow", {"amount_usd": 10.0, "max_amount_per_job_usd": 10.0,
                                                     "weekly_budget_usd": 1500.0, "max_actions_per_week": 500,
                                                     "expires_in_days": 14,
                                                     "eligibility": {"service_type": "mow", "within_hours": 72}},
                     source="Dana", policy=True)
    ex.approve(pol["id"], "Dana")
    for _ in range(3):
        xp.step(e)
        ex.run_policies(r)
        CLOCK.advance(24)
        r.sync()
    rows = xp.assignments(eid)
    assert rows
    control = {x["unit_id"] for x in rows if x["arm"] == "control"}
    treated_by_anyone = {x["job_id"] for x in db.select("executions", "status = 'executed'", limit=100000)}
    assert not (control & treated_by_anyone)
    spend = sum(x["cost_usd"] or 0 for x in rows)
    assert spend <= spec["treatment_budget_usd"] + 1e-9
    assert all(x["cost_usd"] == spec["params"]["amount"] for x in rows if x["exec_status"] == "executed")


# ------------------------------------------------------------------ effectiveness + retention
def test_observational_effects_are_labelled_and_computed(env):
    ex, e = env["ex"], env["e"]
    for j in [x for x in at_risk.find(e)["jobs"] if "R1" in x["risk_rules"]]:
        ex.approve(ex.propose("offer_incentive", j["job_id"], {"amount": 20}, source="Dana")["id"], "Dana")
    advance(env, 4)
    rows = effectiveness.observational(e, env["db"])
    inc = next(x for x in rows if x["action"] == "offer_incentive")
    assert inc["evidence_type"] == "observational" and inc["executed"] >= 1
    if inc["matched"]:
        assert inc["difference"] == pytest.approx(inc["treated_rate"] - inc["comparator_rate"])
    assert effectiveness.proven(env["db"]) == []                           # nothing randomized, nothing proven


def test_retention_and_ltv_are_consistent(env):
    s = retention.summary(env["e"])
    c, v, r = s["customers"], s["ltv"], s["at_risk"]
    for g in (c["failed"], c["not_failed"]):
        assert g["n"] > 0 and 0 <= g["rate"] <= 1 and g["ci_low"] <= g["rate"] <= g["ci_high"]
    cmp_ = c["comparison"]
    assert cmp_["churn_multiplier"] == pytest.approx(cmp_["churn_exposed"] / cmp_["churn_reference"])
    assert v["ltv_usd"] == pytest.approx(v["contribution_per_customer_month_usd"] * v["expected_lifetime_months"])
    assert r["ltv_at_risk_usd"] == pytest.approx(r["customers_with_recent_failure"] * r["excess_churn_60d"] * v["ltv_usd"])
    assert sum(x["customers"] for x in r["by_region"]) == r["customers_with_recent_failure"]
    assert c["evidence_type"] == s["pros"]["evidence_type"] == "observational"


# ------------------------------------------------------------------ Intervention agent + pages
def test_diagnosis_candidates_include_a_sized_experiment(env):
    from ops import monitoring
    from ops.agents import analysis
    from ops.agents.llm import FakeAnalyst
    e = env["e"]
    for f in monitoring.run(e)["findings"]:
        if f.get("dimension") not in ("region", "service_type"):
            continue
        dx = analysis.run(f, e, FakeAnalyst())
        if dx["status"] != "accepted":
            continue
        res = intervention.run(e, intervention.FakeIntervener(), env["ex"].actions, analysis_result=dx)
        exps = [c for c in res["candidates"] if c["kind"] == "experiment"]
        if not exps:
            continue
        c = exps[0]
        assert c["tier"] == "T2" and all(v["fact"] in res["facts"] for v in c["facts"].values())
        shown = json.loads(intervention.brief(res["situation"], [c], e.now).split("<candidates>")[1].split("</candidates>")[0])

        def numbers(x):
            if isinstance(x, dict):
                return [n for v in x.values() for n in numbers(v)]
            if isinstance(x, list):
                return [n for v in x for n in numbers(v)]
            return [x] if isinstance(x, (int, float)) and not isinstance(x, bool) else []
        assert numbers(shown[0]["payload"]) == []          # numbers reach the model only as facts
        res["output"]["selections"] = [{**res["output"]["selections"][0], "candidate_id": c["candidate_id"]}]
        made = intervention.to_proposals(res, env["ex"])
        prop = env["db"].get("proposals", made[0]["proposal_id"])
        assert prop["kind"] == "experiment" and prop["tier"] == "T2"
        return
    pytest.fail("no diagnosis produced an experiment candidate")


def test_experiment_pages(all_http, fresh_world):
    from ops.web.app import create_app
    with TestClient(create_app(http=all_http, background=False)) as cl:
        page = cl.get("/experiments", params={"action": "contact_pro"}).text
        assert "Sample size" in page and "Send for approval" in page
        r = cl.post("/experiments/propose", data={"action": "contact_pro", "who": "Dana (ops lead)"}, follow_redirects=False)
        assert r.status_code == 303 and "proposed" in r.headers["location"]
        pid = cl.get("/api/queue").json()["pending"][0]["id"]
        assert "Experiment:" in cl.get("/queue").text
        cl.post(f"/queue/{pid}/approve", data={"who": "Dana (ops lead)"})
        exps = cl.get("/api/experiments").json()["experiments"]
        assert exps and exps[0]["status"] in ("running", "enrolled")
        assert "Enrolment" in cl.get(f"/experiments/{exps[0]['id']}").text
        assert "Nothing is proven" in cl.get("/effectiveness").text
        ret = cl.get("/retention").text
        assert "LTV at risk" in ret and "Customer 60-day retention" in ret
        assert cl.get("/api/retention").json()["customers"]["evidence_type"] == "observational"
        assert cl.get("/api/experiments/design", params={"action": "nope"}).status_code == 400
