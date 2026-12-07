"""Intervention agent: choose among code-built candidates and write a cited rationale.

Input: an at-risk job, or an accepted diagnosis from the Analysis agent. Code builds the candidate
interventions (ops/candidates.py: every amount, budget and cap computed and dry-run). Claude may
check context with read-only tools, then calls submit_interventions with up to three choices (or
"no action"). The verifier checks it; accepted choices become proposals in the approval queue.
Nothing executes until a named person approves (Rule 2).
"""

import json
from typing import Dict, List, Optional

from ops import config
from ops.agents import recording
from ops.agents.llm import AnthropicLLM
from ops.agents.runner import run_loop
from ops.agents.tools import TOOL_SPECS, ToolContext
from ops.candidates import Builder
from ops.engine import Engine
from ops.execution import Executor, ProposalError
from ops.facts import FactRegistry
from ops.verify import PLACEHOLDER, check_text, render

TS = "%Y-%m-%dT%H:%M:%SZ"
READ_TOOLS = ["get_pro_profile", "get_region_capacity", "get_weather", "get_service_economics", "get_trend",
              "sample_jobs"]
MAX_SELECTIONS = 3

SYSTEM = """You are the Intervention agent in a service-delivery operations team for a two-sided home-services \
marketplace (synthetic data, simulated systems). You get one situation, either a job at risk of failing \
or a diagnosis of a recurring problem, and a list of candidate interventions that code has already built, \
sized and validated. Choose the candidates a sensible ops lead would approve, or choose no action. Your \
choices go to a human approval queue. You do not act and nothing has been done.

How to choose. Prefer the smallest intervention that addresses the cause the evidence points to. Weigh cost \
(incentive amounts, budgets) against the size of the problem. A policy (tier T2) runs automatically within \
its caps once approved, so propose one only for a recurring pattern, not a one-off. An experiment (also T2) \
randomizes eligible jobs or Pros between the action and no action and reads out the effect; propose one when \
whether the action works here is uncertain, and say if code marked it underpowered. Ops tasks (T0) are for \
people to carry out. Choose "no action" when the risk is explained (for example by weather the standard \
already excuses) or no candidate fits. You may pick up to three candidates that work together, never \
no-action with others. You may call the read-only tools to check context before deciding.

How numbers work. Code computes every number; each appears as a fact like {"fact": "F12", "display": "$20.00"}. \
In anything you write, put numbers only as placeholders such as {F12}, and list the facts you use in that \
item's cites. Never write digits or number words yourself and never calculate. Write ids (JOB-, PRO-, RGN-, \
service types, candidate ids) as given. Effects of interventions are not proven here: there has been no \
randomized test, so describe what an action is intended or expected to do, never that it will work.

Finish by calling submit_interventions once. A verifier checks it and returns errors to fix if any."""


def submit_schema() -> dict:
    cited = {"type": "object", "additionalProperties": False, "required": ["text", "cites"],
             "properties": {"text": {"type": "string"}, "cites": {"type": "array", "items": {"type": "string"}}}}
    sel = {"type": "object", "additionalProperties": False, "required": ["candidate_id", "priority", "rationale"],
           "properties": {"candidate_id": {"type": "string"},
                          "priority": {"type": "string", "enum": ["now", "this_week", "later"]},
                          "rationale": cited}}
    return {"type": "object", "additionalProperties": False, "required": ["summary", "selections"],
            "properties": {"summary": cited, "selections": {"type": "array", "items": sel}}}


def tool_defs() -> List[dict]:
    defs = [{"name": n, "description": TOOL_SPECS[n][0], "input_schema": TOOL_SPECS[n][1], "strict": True}
            for n in READ_TOOLS]
    defs.append({"name": "submit_interventions", "strict": True,
                 "description": "Submit your chosen candidate ids with cited rationale (verified).",
                 "input_schema": submit_schema()})
    return defs


KEY_FACTS = ("amount", "weekly_budget", "n_per_arm")   # the numbers that execute must be the ones cited


def candidate_cite_errors(where: str, cites: List[str], cand: dict, candidates: List[dict]) -> List[str]:
    """A rationale for candidate X must cite X's own key facts (so the number a person reads is the one
    that executes) and must not cite facts that belong only to other candidates (comparisons go in
    the summary)."""
    errs = []
    own = {v["fact"] for v in cand.get("facts", {}).values()}
    for k in KEY_FACTS:
        if k in cand.get("facts", {}) and cand["facts"][k]["fact"] not in cites:
            errs.append(f"{where}: must cite {cand['candidate_id']}'s {k} fact {cand['facts'][k]['fact']}")
    others = {v["fact"]: c["candidate_id"] for c in candidates if c is not cand for v in c.get("facts", {}).values()}
    for f in cites:
        if f in others and f not in own:
            errs.append(f"{where}: cites {f}, which belongs to {others[f]}, not {cand['candidate_id']} "
                        "(compare options in the summary instead)")
    return errs


def verify_interventions(out: dict, candidates: List[dict], reg: FactRegistry, known: set) -> List[str]:
    errs: List[str] = []
    ids = {c["candidate_id"]: c for c in candidates}
    sels = out.get("selections") or []
    if not sels:
        errs.append("selections: choose at least one candidate (the no-action candidate counts)")
    if len(sels) > MAX_SELECTIONS:
        errs.append(f"selections: at most {MAX_SELECTIONS}")
    seen = set()
    for i, s in enumerate(sels):
        cid = s.get("candidate_id")
        if cid not in ids:
            errs.append(f"selections[{i}]: unknown candidate_id {cid}; choose from {sorted(ids)}")
            continue
        if cid in seen:
            errs.append(f"selections[{i}]: {cid} chosen twice")
        seen.add(cid)
        r = s.get("rationale") or {}
        errs += check_text(f"selections[{i}].rationale", r.get("text", ""), r.get("cites", []), reg, known)
        errs += candidate_cite_errors(f"selections[{i}].rationale", list(r.get("cites", [])), ids[cid], candidates)
    if any(ids.get(s.get("candidate_id"), {}).get("kind") == "none" for s in sels) and len(sels) > 1:
        errs.append("selections: no action cannot be combined with other candidates")
    sm = out.get("summary") or {}
    errs += check_text("summary", sm.get("text", ""), sm.get("cites", []), reg, known)
    return errs


# ------------------------------------------------------------------ situations
def job_situation(ctx: ToolContext, risk: dict) -> dict:
    reg, jid = ctx.reg, risk["job_id"]
    s = {"service": "ops", "endpoint": "monitoring at-risk rules (GET /v1/jobs, /v1/availability, /v1/forecast)",
         "query": {"job_id": jid}, "as_of": ctx.engine.now.strftime(TS), "computation": "at_risk.find"}
    rules = []
    for x in risk["rules"]:
        f = {"rule": x["rule"], "detail": x["detail"]}
        for k, kind in (("hours_to_window", "hours"), ("booked_jobs", "count"), ("capacity_jobs", "count"),
                        ("pro_drop_rate", "rate"), ("fleet_drop_rate", "rate"), ("unclaimed_jobs", "count"),
                        ("open_slots", "count"), ("p_value", "p_value")):
            if x.get(k) is not None:
                f[k] = reg.ref(x[k], kind, f"{jid} {x['rule']} {k}", s)
        rules.append(f)
    ctx.note(jid, risk["region_id"], risk["service_type"], risk.get("pro_id"))
    return {"type": "at_risk_job", "job_id": jid, "region_id": risk["region_id"], "service_type": risk["service_type"],
            "scheduled_date": risk["scheduled_date"], "status": risk["status"], "pro_id": risk.get("pro_id"),
            "rules": rules}


def diagnosis_situation(ctx: ToolContext, analysis_result: dict) -> dict:
    d, f = analysis_result["diagnosis"], analysis_result["finding"]
    return {"type": "diagnosis", "finding_id": analysis_result["finding_id"], "finding": f,
            "summary": d["summary"], "root_cause": d["root_cause"],
            "hypotheses": [{k: h[k] for k in ("id", "status", "category", "text", "cites")} for h in d["hypotheses"]],
            "analysis_recommendations": d["recommendations"]}


def brief(situation: dict, candidates: List[dict], now) -> str:
    shown = [{k: c[k] for k in ("candidate_id", "kind", "tier", "action", "target", "payload", "facts", "note")
              if k in c} | ({"dry_run_preview": "validated by the actions API"} if c.get("preview") else {})
             for c in candidates]
    for c in shown:
        c["payload"] = {k: v for k, v in c["payload"].items()
                        if k in ("template", "to_pro_id", "job_id", "eligibility", "scope", "primary_label", "unit")}
        for k in ("eligibility", "scope"):      # strings only: every number reaches the model as a fact
            if k in c["payload"]:
                c["payload"][k] = {a: v for a, v in c["payload"][k].items() if isinstance(v, str)}
    return ("Decide what to propose for this situation.\n\n"
            f"<situation>\n{json.dumps(situation, separators=(',', ':'), default=str)}\n</situation>\n\n"
            f"<candidates>\n{json.dumps(shown, separators=(',', ':'), default=str)}\n</candidates>\n\n"
            f"Simulated now (data as of): {now.strftime(TS)}")


# ------------------------------------------------------------------ offline stand-in
class FakeIntervener:
    """Scripted stand-in (no model): picks the first real candidate and cites its facts."""
    name, model = "offline", "offline-stand-in"

    def __init__(self, prefer: str = "auto"):
        self.prefer = prefer

    def create(self, system, tools, messages):
        text = messages[0]["content"]
        cands = json.loads(text.split("<candidates>")[1].split("</candidates>")[0])
        sit = json.loads(text.split("<situation>")[1].split("</situation>")[0])
        order = ["action", "policy", "experiment", "task", "none"] if sit["type"] == "at_risk_job" \
            else ["policy", "experiment", "action", "task", "none"]
        pick = sorted(cands, key=lambda c: order.index(c["kind"]))[0]
        facts = [v["fact"] for v in pick.get("facts", {}).values()]
        if not facts:
            facts = PLACEHOLDER.findall(json.dumps(sit)) or [m for m in json.dumps(sit).split('"') if
                                                             m.startswith("F") and m[1:].isdigit()][:1]
        f0 = facts[0]
        out = {"summary": {"text": f"Offline stand-in choice (no model call): {pick['candidate_id']} "
                                   f"({pick['action']} on {pick['target']}), see {{{f0}}}.", "cites": [f0]},
               "selections": [{"candidate_id": pick["candidate_id"], "priority": "this_week",
                               "rationale": {"text": f"Stand-in pick of {pick['candidate_id']}; context "
                                                     + ", ".join("{" + f + "}" for f in facts) + ".",
                                             "cites": list(facts)}}]}
        blk = {"type": "tool_use", "id": "toolu_fake_submit", "name": "submit_interventions", "input": out}
        return {"model": self.model, "stop_reason": "tool_use", "content": [blk], "raw_content": [blk],
                "usage": {"input_tokens": 0, "output_tokens": 0}}


# ------------------------------------------------------------------ run + propose
def run(engine: Engine, llm, actions, risk: Optional[dict] = None, analysis_result: Optional[dict] = None,
        settings: Optional[dict] = None) -> dict:
    settings = settings or config.agents()["analysis"]
    if analysis_result is not None:
        ctx = ToolContext(engine, FactRegistry.from_json(analysis_result["facts"]))
        ctx.known_terms |= set(analysis_result.get("known_terms", []))
        subject = f"DX-{analysis_result['finding_id']}"
    else:
        ctx = ToolContext(engine)
        subject = risk["job_id"]
    with engine.replica.lock:
        b = Builder(ctx, actions)
        if analysis_result is not None:
            situation = diagnosis_situation(ctx, analysis_result)
            cands = b.for_diagnosis(analysis_result)
        else:
            situation = job_situation(ctx, risk)
            cands = b.for_job(risk)
    for c in cands:
        ctx.note(c["candidate_id"])
    res = run_loop(ctx, SYSTEM, brief(situation, cands, engine.now), tool_defs(), "submit_interventions",
                   lambda o: verify_interventions(o, cands, ctx.reg, ctx.known_terms), llm, settings)
    return {"kind": "intervention", "subject_id": subject, "finding_id": subject, "situation": situation,
            "candidates": cands, **res}


def to_proposals(result: dict, executor: Executor) -> List[dict]:
    """Turn an accepted run's selections into queue proposals (deterministic code)."""
    if result.get("status") != "accepted":
        return []
    reg = FactRegistry.from_json(result["facts"])
    cands = {c["candidate_id"]: c for c in result["candidates"]}
    made = []
    for s in result["output"]["selections"]:
        c = cands[s["candidate_id"]]
        if c["kind"] == "none":
            made.append({"candidate_id": c["candidate_id"], "status": "no_action"})
            continue
        r = s["rationale"]
        rationale = {"text": render(r["text"], reg), "raw": r["text"], "priority": s["priority"],
                     "summary": render(result["output"]["summary"]["text"], reg),
                     "cites": [{"id": f, "display": reg.get(f).display, "label": reg.get(f).label,
                                "source": reg.get(f).source} for f in r["cites"] if f in reg],
                     "candidate_note": c["note"], "models": result.get("models_used")}
        payload = {k: v for k, v in c["payload"].items()}
        try:
            p = executor.propose(c["action"], c["target"], payload, source="intervention_agent", rationale=rationale,
                                 policy=c["kind"] == "policy", experiment=c["kind"] == "experiment",
                                 origin_ref=result["subject_id"],
                                 run_ref=result.get("recording_file") or result.get("recorded_at"))
            made.append({"candidate_id": c["candidate_id"], "status": "queued", "proposal_id": p["id"]})
        except ProposalError as e:
            made.append({"candidate_id": c["candidate_id"], "status": "not_queued", "error": str(e)})
    return made


def make_llm(mode: str):
    s = config.agents()["analysis"]
    if mode == "offline":
        return FakeIntervener()
    if mode == "live":
        return AnthropicLLM(s["model"], s["effort"], s["max_tokens"], s.get("fallbacks"))
    raise ValueError(mode)


def intervene(engine: Engine, executor: Executor, mode: Optional[str] = None, risk: Optional[dict] = None,
              analysis_result: Optional[dict] = None) -> Optional[dict]:
    """Run per mode, then queue proposals. replay replays the recorded choice (proposals are re-created
    and re-validated now); offline runs the stand-in; live calls Claude and records the run."""
    mode = mode or config.agent_mode()
    subject = risk["job_id"] if risk else f"DX-{analysis_result['finding_id']}"
    if mode == "replay":
        res = recording.find(subject, engine.now.strftime(TS), kind="intervention")
        if not res:
            return None
        res = {**res, "replayed": True}
    else:
        res = run(engine, make_llm(mode), executor.actions, risk=risk, analysis_result=analysis_result)
        if mode == "live" and res["status"] != "error":
            res["recording_file"] = str(recording.save(res, kind="intervention"))
    res["proposals"] = to_proposals(res, executor)
    return res


def rendered(result: dict) -> dict:
    """Selections with cited facts resolved, plus every candidate (chosen or not) for the page."""
    from ops.agents.analysis import fact_list, segments
    reg = FactRegistry.from_json(result.get("facts") or {})
    out = result.get("output")
    cands = result.get("candidates", [])
    chosen = {s["candidate_id"]: s for s in (out or {}).get("selections", [])}
    props = {p["candidate_id"]: p for p in result.get("proposals", [])}

    def item(x):
        return {**x, "segments": segments(x["text"], reg), "facts": fact_list(x.get("cites", []), reg)}

    view_c = []
    for c in cands:
        s = chosen.get(c["candidate_id"])
        view_c.append({**c, "fact_items": [{"name": k, **fact_list([v["fact"]], reg)[0]}
                                           for k, v in c.get("facts", {}).items() if v.get("fact") in reg],
                       "selected": bool(s), "priority": s["priority"] if s else None,
                       "rationale": item(s["rationale"]) if s else None, "proposal": props.get(c["candidate_id"])})
    return {"status": result.get("status"), "error": result.get("error"),
            "summary": item(out["summary"]) if out else None, "candidates": view_c,
            "last_errors": (result.get("drafts") or [{}])[-1].get("errors") if not out else None}
