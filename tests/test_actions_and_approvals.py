"""Phase 4: actions simulator, approvals (Rule 2), policies with caps, kill switch, audit chain,
code-built candidates, the Intervention agent's verifier, and the dashboard flow. No model calls:
the offline FakeIntervener / FakeAnalyst stand in."""

import pytest
from fastapi.testclient import TestClient

from ops import at_risk, monitoring
from ops.agents import analysis, intervention
from ops.agents.llm import FakeAnalyst
from ops.agents.tools import ToolContext
from ops.candidates import Builder
from ops.clients.actions import ActionsClient, ExecutionRefused
from ops.clients.base import ApiClient
from ops.engine import Engine
from ops.execution import Executor, NotAllowed, ProposalError
from ops.facts import FactRegistry
from ops.opsdb import OpsDB
from simulators.common.service import CLOCK

UNCLAIMED = {"requested", "priced", "offered"}
AH = {"Authorization": "Bearer dev-actions-token"}


@pytest.fixture
def env(all_http, fresh_world, full_replica):
    api = ApiClient("actions", "http://testserver", "dev-actions-token", http=all_http["actions"], sleep=lambda s: None)
    r = full_replica
    db = OpsDB(":memory:")
    ac = ActionsClient(api, simulated=True)
    return {"r": r, "e": Engine(r), "db": db, "ac": ac, "api": api, "http": all_http["actions"],
            "ex": Executor(db, ac, lambda: r.as_of)}


def open_job(r):
    today = r.as_of.strftime("%Y-%m-%d")
    return next(j for j in sorted(r.jobs.values(), key=lambda j: j["job_id"])
                if j["status"] in UNCLAIMED and j["scheduled_date"] > today)


def r1_risk(e):
    return next(x for x in at_risk.find(e)["jobs"] if "R1" in x["risk_rules"])


# ------------------------------------------------------------------ actions simulator + client
def test_actions_api_requires_authority_and_is_idempotent(env):
    j = open_job(env["r"])
    body = {"type": "offer_incentive", "job_id": j["job_id"], "params": {"amount": 10}}
    assert env["http"].post("/v1/actions", json=body, headers=AH).status_code == 403
    assert not env["ac"].dry_run({**body, "params": {"amount": 101}})["valid"]
    h = {**AH, "Idempotency-Key": "k-1"}
    a = env["http"].post("/v1/actions", json={**body, "approval_id": "PRP-T"}, headers=h)
    b = env["http"].post("/v1/actions", json={**body, "approval_id": "PRP-T"}, headers=h)
    assert a.status_code == 201 and a.json()["action_id"] == b.json()["action_id"]
    assert len(env["ac"].list(job_id=j["job_id"])) == 1
    env["r"].sync()
    assert env["r"].jobs[j["job_id"]]["incentive_total"] >= 10


def test_actions_client_refuses_unless_simulated_and_authorized(env):
    body = {"type": "offer_incentive", "job_id": open_job(env["r"])["job_id"], "params": {"amount": 10},
            "approval_id": "PRP-T"}
    with pytest.raises(ExecutionRefused):
        ActionsClient(env["api"], simulated=False).execute(body, "k")
    with pytest.raises(ExecutionRefused):
        env["ac"].execute({k: v for k, v in body.items() if k != "approval_id"}, "k")
    assert env["ac"].list(job_id=body["job_id"]) == []


def test_reassign_moves_the_job_in_the_simulated_world(env):
    r = env["r"]
    today = r.as_of.strftime("%Y-%m-%d")
    for j in sorted(r.jobs.values(), key=lambda j: j["job_id"]):
        if j["status"] != "claimed" or j["scheduled_date"] <= today:
            continue
        for pid, p in sorted(r.pros.items()):
            if pid == j["pro_id"] or p.get("churned_at") or j["region_id"] not in p["service_areas"] \
                    or j["service_type"] not in p["skills"]:
                continue
            body = {"type": "reassign_job", "job_id": j["job_id"], "params": {"to_pro_id": pid}}
            if env["ac"].dry_run(body)["valid"]:
                env["ac"].execute({**body, "approval_id": "PRP-T"}, "k-r")
                r.sync()
                assert r.jobs[j["job_id"]]["pro_id"] == pid
                return
    pytest.fail("no reassignable job found")


# ------------------------------------------------------------------ approvals
def test_only_named_humans_approve_and_everything_is_audited(env):
    ex, db, risk = env["ex"], env["db"], r1_risk(env["e"])
    p = ex.propose("offer_incentive", risk["job_id"], {"amount": 10}, source="intervention_agent")
    assert p["status"] == "pending" and p["tier"] == "T1" and p["payload"]["dry_run"]["valid"]
    for who in ("intervention_agent", "", "  ", "agent-7", "system"):
        with pytest.raises(NotAllowed):
            ex.approve(p["id"], who)
    assert db.select("executions") == []                      # nothing ran before a human approved
    done = ex.approve(p["id"], "Dana (ops lead)", "ok")
    assert done["status"] == "executed" and done["decided_by"] == "Dana (ops lead)"
    with pytest.raises(NotAllowed):
        ex.approve(p["id"], "Dana (ops lead)")                 # not pending any more
    events = [a["event"] for a in reversed(db.audit_log())]
    assert events == ["proposed", "approved", "executed"]
    assert db.verify_chain() == {"ok": True, "entries": 3}
    env["r"].sync()
    assert env["r"].jobs[risk["job_id"]]["incentive_total"] >= 10


def test_reject_and_ops_tasks_never_execute(env):
    ex, db, risk = env["ex"], env["db"], r1_risk(env["e"])
    t = ex.propose("recruit_pros", risk["region_id"], {}, source="intervention_agent")
    assert t["tier"] == "T0" and ex.approve(t["id"], "Sam")["status"] == "approved"
    a = ex.propose("offer_incentive", risk["job_id"], {"amount": 10}, source="intervention_agent")
    assert ex.reject(a["id"], "Sam", "too early")["status"] == "rejected"
    assert db.select("executions") == []
    with pytest.raises(ProposalError):
        ex.propose("send_gift_card", risk["job_id"], {}, source="intervention_agent")   # not in the playbook


def policy(**kw):
    p = {"amount_usd": 10.0, "max_amount_per_job_usd": 10.0, "weekly_budget_usd": 30.0, "max_actions_per_week": 100,
         "expires_in_days": 14, "eligibility": {"within_hours": 96}}
    p.update(kw)
    return p


@pytest.mark.parametrize("bad", [
    {"amount_usd": 50.0, "max_amount_per_job_usd": 50.0},     # above the per-job hard limit
    {"weekly_budget_usd": 5000.0},                             # above the weekly hard limit
    {"expires_in_days": None},                                 # every cap must be stated
    {"expires_in_days": 90},                                   # expiry too far out
    {"eligibility": {"within_hours": 48}},                     # no scope
    {"amount_usd": 20.0},                                      # amount above the policy's own per-job cap
])
def test_policy_caps_are_validated(env, bad):
    spec = policy(eligibility={"service_type": "mowing", "within_hours": 48})
    spec.update(bad)
    with pytest.raises(ProposalError):
        env["ex"].propose("offer_incentive", "mowing", spec, source="intervention_agent", policy=True)


def test_reassign_cannot_be_a_policy(env):
    with pytest.raises(ProposalError):
        env["ex"].propose("reassign_job", "mowing", policy(eligibility={"service_type": "mowing", "within_hours": 48}),
                          source="intervention_agent", policy=True)


def best_scope(ex, r):
    """The service type with the most jobs a policy would act on now (so the test has work to do)."""
    counts = {st: len(ex.eligible_jobs({"action": "offer_incentive", "eligibility": {"service_type": st, "within_hours": 96}}, r))
              for st in r.service_types}
    st = max(counts, key=counts.get)
    assert counts[st] >= 3, counts
    return st


def test_policy_runs_within_caps_pause_kill_switch_and_expiry(env):
    ex, db, r = env["ex"], env["db"], env["r"]
    st = best_scope(ex, r)
    p = ex.propose("offer_incentive", st, policy(eligibility={"service_type": st, "within_hours": 96}),
                   source="intervention_agent", policy=True)
    assert p["tier"] == "T2" and ex.run_policies(r) == []                 # not active until approved
    pol_id = ex.approve(p["id"], "Dana (ops lead)")["result"]["policy_id"]
    first = ex.run_policies(r)
    spend = ex.policy_spend(pol_id)
    assert 1 <= len(first) <= 3 and spend["week_spend_usd"] <= 30.0 + 1e-9   # weekly budget is a hard cap
    assert ex.run_policies(r) == []                                         # budget used up this week
    assert all(e["policy_id"] == pol_id for e in db.select("executions"))

    # a second, larger policy: pause stops it, kill switch stops everything and blocks approvals
    p2 = ex.propose("offer_incentive", st, policy(weekly_budget_usd=500.0, eligibility={"service_type": st, "within_hours": 96}),
                    source="intervention_agent", policy=True)
    pol2 = ex.approve(p2["id"], "Dana (ops lead)")["result"]["policy_id"]
    ex.set_policy_status(pol2, "paused", "Dana (ops lead)", "check")
    assert ex.run_policies(r) == []
    ex.set_policy_status(pol2, "active", "Dana (ops lead)")
    ex.set_kill_switch(True, "Dana (ops lead)", "drill")
    assert ex.run_policies(r) == []
    p3 = ex.propose("offer_incentive", r1_risk(env["e"])["job_id"], {"amount": 10}, source="intervention_agent")
    with pytest.raises(NotAllowed):
        ex.approve(p3["id"], "Dana (ops lead)")
    with pytest.raises(NotAllowed):
        ex.set_kill_switch(False, "intervention_agent")                    # agents cannot lift it
    ex.set_kill_switch(False, "Dana (ops lead)")
    run2 = ex.run_policies(r)
    assert run2 and all(x["policy_id"] == pol2 for x in run2) and len(run2) <= ex.limits["max_actions_per_run"]
    ex.set_policy_status(pol2, "killed", "Dana (ops lead)")
    with pytest.raises(NotAllowed):
        ex.set_policy_status(pol2, "active", "Dana (ops lead)")             # killed is terminal

    CLOCK.advance(24 * 15)                                                  # past the 14-day expiry
    r.sync()
    ex.run_policies(r)
    assert db.get("policies", pol_id)["status"] == "expired"
    assert db.verify_chain()["ok"]


def test_audit_chain_detects_edits_and_deletions():
    db = OpsDB(":memory:")
    for i in range(4):
        db.audit("Dana", "approved", f"PRP-{i}", {"i": i})
    assert db.verify_chain() == {"ok": True, "entries": 4}
    db.conn.execute("UPDATE audit SET detail = '{\"i\": 9}' WHERE seq = 2")
    assert db.verify_chain() == {"ok": False, "entries": 1, "broken_at": 2}
    db2 = OpsDB(":memory:")
    for i in range(3):
        db2.audit("Dana", "approved", f"PRP-{i}", {"i": i})
    db2.conn.execute("DELETE FROM audit WHERE seq = 2")
    assert not db2.verify_chain()["ok"]


# ------------------------------------------------------------------ candidates + Intervention agent
def test_candidates_are_built_by_code_with_facts_and_dry_runs(env):
    ctx = ToolContext(env["e"])
    risk = r1_risk(env["e"])
    cands = Builder(ctx, env["ac"]).for_job(risk)
    assert cands[-1]["action"] == "no_action"
    inc = [c for c in cands if c["action"] == "offer_incentive"]
    assert inc and all(c["payload"]["amount"] <= env["ex"].limits["max_amount_per_job_usd"] for c in inc)
    for c in cands:
        assert all(v["fact"] in ctx.reg for v in c["facts"].values())
        if c["kind"] == "action":
            assert c["preview"]                                  # validated by the actions API


def test_intervention_run_queues_proposals_but_never_executes(env):
    res = intervention.intervene(env["e"], env["ex"], "offline", risk=r1_risk(env["e"]))
    assert res["status"] == "accepted"
    queued = [p for p in res["proposals"] if p["status"] == "queued"]
    assert queued and all(env["db"].get("proposals", p["proposal_id"])["status"] == "pending" for p in queued)
    assert env["db"].select("executions") == []


def test_intervention_verifier_rules(env):
    res = intervention.run(env["e"], intervention.FakeIntervener(), env["ac"], risk=r1_risk(env["e"]))
    cands, reg, known = res["candidates"], FactRegistry.from_json(res["facts"]), set(res["known_terms"])
    good = res["output"]
    assert intervention.verify_interventions(good, cands, reg, known) == []
    sel = good["selections"][0]
    none_id = next(c["candidate_id"] for c in cands if c["kind"] == "none")
    real = [c["candidate_id"] for c in cands if c["kind"] != "none"]
    bad = {
        "unknown id": {**good, "selections": [{**sel, "candidate_id": "C99"}]},
        "too many": {**good, "selections": [{**sel, "candidate_id": c} for c in (real * 4)[:4]]},
        "none plus other": {**good, "selections": [sel, {**sel, "candidate_id": none_id}]},
        "untraced number": {**good, "selections": [{**sel, "rationale": {"text": "Offer 25 dollars.", "cites": []}}]},
        "effect claim": {**good, "summary": {**good["summary"], "text": good["summary"]["text"] + " This is proven to work."}},
        "empty": {**good, "selections": []},
    }
    for name, out in bad.items():
        assert intervention.verify_interventions(out, cands, reg, known), name


def test_accepted_diagnosis_can_become_a_policy_proposal(env):
    e = env["e"]
    for f in monitoring.run(e)["findings"]:
        if f.get("dimension") not in ("region", "service_type"):
            continue
        dx = analysis.run(f, e, FakeAnalyst())
        if dx["status"] != "accepted":
            continue
        res = intervention.intervene(e, env["ex"], "offline", analysis_result=dx)
        pol = [env["db"].get("proposals", p["proposal_id"]) for p in res["proposals"] if p["status"] == "queued"]
        pol = [p for p in pol if p["kind"] == "policy"]
        if pol:
            spec = pol[0]["payload"]
            assert spec["amount_usd"] <= env["ex"].limits["max_amount_per_job_usd"]
            assert spec["weekly_budget_usd"] <= env["ex"].limits["max_weekly_budget_usd"]
            assert pol[0]["rationale"]["cites"]
            return
    pytest.fail("no finding produced a policy proposal")


# ------------------------------------------------------------------ dashboard
def test_dashboard_approval_flow(all_http, fresh_world, monkeypatch):
    from ops.web.app import create_app
    monkeypatch.setenv("AGENT_MODE", "offline")
    with TestClient(create_app(http=all_http, background=False)) as c:
        jid = next(j["job_id"] for j in c.get("/api/at-risk").json()["jobs"] if "R1" in j["risk_rules"])
        assert c.post(f"/interventions/job/{jid}", follow_redirects=False).status_code == 303
        page = c.get(f"/interventions/{jid}").text
        assert "queued" in page and "accepted by the verifier" in page
        pending = c.get("/api/queue").json()["pending"]
        pid = pending[0]["id"]
        assert "Approve" in c.get("/queue").text
        r = c.post(f"/queue/{pid}/approve", data={"who": "intervention_agent"}, follow_redirects=False)
        assert "err=" in r.headers["location"]
        r = c.post(f"/queue/{pid}/approve", data={"who": "Dana (ops lead)", "note": "ok"}, follow_redirects=False)
        assert r.status_code == 303 and r.cookies.get("approver")
        decided = c.get("/api/queue").json()["decided"]
        assert decided[0]["id"] == pid and decided[0]["status"] in ("executed", "approved")
        audit = c.get("/api/audit").json()
        assert audit["chain"]["ok"] and {"proposed", "approved"} <= {a["event"] for a in audit["entries"]}
        assert "Chain verified" in c.get("/audit").text
        c.post("/kill-switch", data={"on": "on", "who": "Dana (ops lead)", "reason": "drill"})
        assert c.get("/api/policies").json()["kill_switch"] is True
        assert "Kill switch is ON" in c.get("/").text
        r = c.post("/kill-switch", data={"on": "off", "who": "agent"}, follow_redirects=False)
        assert "err=" in r.headers["location"] and c.get("/api/policies").json()["kill_switch"] is True


def test_stale_ops_db_is_archived_not_edited(tmp_path):
    from ops.web.app import open_db
    path = str(tmp_path / "ops.sqlite3")
    db = OpsDB(path)
    db.audit("Dana", "approved", "PRP-00001", {}, "2026-07-06T07:00:00Z")
    db.insert("executions", {"sim_action_id": "ACT-1", "action": "offer_incentive", "status": "executed"})
    db.conn.close()
    same = open_db(path, "2026-07-06T07:00:00Z", lambda: ["ACT-1"])       # world still knows ACT-1: keep
    assert same.verify_chain()["entries"] == 1
    same.conn.close()
    fresh = open_db(path, "2026-07-06T07:00:00Z", lambda: [])             # world was reset: archive
    assert [a["event"] for a in fresh.audit_log()] == ["state_archived"]
    archived = list(tmp_path.glob("ops.sqlite3.*.archived"))
    assert len(archived) == 1 and OpsDB(str(archived[0])).verify_chain() == {"ok": True, "entries": 1}
