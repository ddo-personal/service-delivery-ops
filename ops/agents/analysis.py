"""Analysis agent: root cause of one monitoring finding, with every claim cited.

Loop (manual, so the verifier sits inside it):
  brief (finding numbers registered as facts) -> Claude calls tools (code computes every number)
  -> Claude calls submit_diagnosis -> verifier -> accepted, or errors returned for a retry
  (max 2 retries, Rule 4), then dropped. The agent recommends playbook actions; it never acts.

Modes (AGENT_MODE): replay replays a recording; offline uses the scripted stand-in; live calls Claude
and records the run. CLI:
  python -m ops.agents.analysis --list
  python -m ops.agents.analysis --finding FND-S1-region-RGN-04 [--mode offline|replay|live --allow-spend]
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ops import config
from ops.agents import recording
from ops.agents.llm import AnthropicLLM, FakeAnalyst, LLMError
from ops.agents.runner import cost_usd, run_loop  # noqa: F401 (cost_usd re-exported)
from ops.agents.tools import TOOL_SPECS, ToolContext
from ops.engine import Engine
from ops.facts import FactRegistry
from ops.verify import HYP_CATEGORIES, PLACEHOLDER, render, verify_diagnosis

TS = "%Y-%m-%dT%H:%M:%SZ"

SYSTEM = """You are the Analysis agent in a service-delivery operations team for a two-sided home-services \
marketplace (customers book outdoor jobs such as lawn mowing; independent Pros claim and complete them). All \
data is synthetic and comes from simulated systems. Monitoring has flagged one finding: a service standard is \
missing more often in one slice of jobs (or overall since some week). Find the most likely root cause, and \
recommend actions from the playbook for a human to approve.

How numbers work here. Code computes every number. Each number a tool returns is a fact shaped like \
{"fact": "F12", "display": "21.4%"}. In anything you write, put a number only as its placeholder, e.g. \
"the miss rate rose to {F12}", and list each fact you use in that item's cites. Never write digits, \
percentages, dates or number words ("doubled", "three times", "half") yourself, and never calculate or \
estimate a value; if you need a number no tool gave you, call a tool or describe it qualitatively. \
Identifiers a tool returned (JOB-, PRO-, RGN- ids, service types, standard codes such as S1) may be \
written as they are; do not mention any id a tool did not return.

How to investigate. Treat the finding as a symptom. Write down the competing explanations (lost Pro \
capacity in a region, one Pro's behaviour or overbooking, Pro pay for a service, weather, a shift in the \
mix of services or demand, quality problems, seasonality, a data artefact), then use the tools to test \
them, accepting what the evidence supports and rejecting what it contradicts. A slice can look bad \
because of its mix or because of weather that the standard already excuses, so check before blaming it. \
Date the onset with get_trend. Size customer impact with get_retention_impact when it matters. Several \
tool calls in one turn are fine. A focused investigation is usually a handful of calls.

Evidence standard. Everything here is observational: there has been no randomized test, so never say an \
action is proven or that it will fix something; say what it is expected or intended to do. You do not \
take actions and nothing has been done; write recommendations for a human to approve.

Finish by calling submit_diagnosis exactly once with: a summary; at least two hypotheses, each marked \
supported, rejected or inconclusive (at least one rejected alternative); the root cause with \
evidence_type "observational" and a confidence; and recommendations, each a playbook action with a \
target id. Use "monitor" when no intervention is warranted. A verifier checks your submission. If it \
returns errors, fix exactly those and call submit_diagnosis again."""


def _cited(text_desc: str) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["text", "cites"],
            "properties": {"text": {"type": "string", "description": text_desc},
                           "cites": {"type": "array", "items": {"type": "string"},
                                     "description": "Fact ids (e.g. F12) used or relied on"}}}


def submit_schema(playbook: Dict[str, dict]) -> dict:
    hyp = {"type": "object", "additionalProperties": False,
           "required": ["id", "category", "status", "text", "cites"],
           "properties": {"id": {"type": "string", "description": "H1, H2, ..."},
                          "category": {"type": "string", "enum": sorted(HYP_CATEGORIES)},
                          "status": {"type": "string", "enum": ["supported", "rejected", "inconclusive"]},
                          "text": {"type": "string"},
                          "cites": {"type": "array", "items": {"type": "string"}}}}
    rc = {"type": "object", "additionalProperties": False,
          "required": ["category", "confidence", "evidence_type", "text", "cites"],
          "properties": {"category": {"type": "string", "enum": sorted(HYP_CATEGORIES)},
                         "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                         "evidence_type": {"type": "string", "enum": ["observational"]},
                         "text": {"type": "string"},
                         "cites": {"type": "array", "items": {"type": "string"}}}}
    rec = {"type": "object", "additionalProperties": False,
           "required": ["action", "target", "priority", "text", "cites"],
           "properties": {"action": {"type": "string", "enum": sorted(playbook)},
                          "target": {"type": "string", "description": "Id the action applies to (JOB-, PRO-, RGN-, "
                                                                      "a service type, or the slice for monitor)"},
                          "priority": {"type": "string", "enum": ["now", "this_week", "later"]},
                          "text": {"type": "string", "description": "What to do and why, for the approver"},
                          "cites": {"type": "array", "items": {"type": "string"}}}}
    return {"type": "object", "additionalProperties": False,
            "required": ["summary", "hypotheses", "root_cause", "recommendations", "sample_job_ids"],
            "properties": {"summary": _cited("Two or three sentences for an ops lead"),
                           "hypotheses": {"type": "array", "items": hyp},
                           "root_cause": rc,
                           "recommendations": {"type": "array", "items": rec},
                           "sample_job_ids": {"type": "array", "items": {"type": "string"},
                                              "description": "A few job ids that illustrate the problem"}}}


def tool_defs(playbook: Dict[str, dict]) -> List[dict]:
    defs = [{"name": n, "description": d, "input_schema": s, "strict": True} for n, (d, s) in TOOL_SPECS.items()]
    defs.append({"name": "submit_diagnosis", "strict": True,
                 "description": "Submit the final diagnosis. It is verified; if rejected you get the errors back.",
                 "input_schema": submit_schema(playbook)})
    return defs


# ------------------------------------------------------------------ brief
def register_finding(ctx: ToolContext, f: dict) -> dict:
    """Register the finding's numbers as facts and return the brief's finding block."""
    reg, eng = ctx.reg, ctx.engine
    src = dict(f.get("evidence") or {"service": "marketplace", "endpoint": "GET /v1/jobs + GET /v1/events",
                                      "query": {}, "as_of": eng.now.strftime(TS)})
    src["computation"] = f"monitoring finding {f['finding_id']} ({f['detector']})"
    sl = "all jobs" if f["dimension"] == "all" else f"{f['dimension']}={f['slice']}"
    samples = list(f.get("sample_job_ids") or [])
    ctx.note(f["slice"], *samples)
    comp = "before onset" if f["detector"] == "level_shift" else "all other jobs"
    facts = {
        "jobs": reg.ref(f["n"], "count", f"{f['standard']} judged jobs, {sl}", src),
        "misses": reg.ref(f["misses"], "count", f"{f['standard']} misses, {sl}", src, samples),
        "miss_rate": reg.ref(f["miss_rate"], "rate", f"{f['standard']} miss rate, {sl}", src, samples),
        "rest_miss_rate": reg.ref(f["rest_miss_rate"], "rate", f"{f['standard']} miss rate, {comp}", src),
        "ratio": reg.ref(f["ratio"], "ratio", f"{f['standard']} miss-rate ratio, {sl} vs {comp}", src),
        "p_value": reg.ref(f["p_value"], "p_value", f"one-sided binomial p, {sl}", src),
    }
    if f.get("q_value") is not None:
        facts["q_value"] = reg.ref(f["q_value"], "p_value", f"Benjamini-Hochberg q, {sl}", src)
    if f.get("onset"):
        facts["onset_week_start"] = reg.ref(f["onset"]["onset_week_start"], "date", f"detected onset week, {sl}", src)
    std = eng.std_cfg["standards"][f["standard"]]
    return {"finding_id": f["finding_id"], "detector": f["detector"], "standard": f["standard"],
            "standard_name": std["name"], "definition": std["definition"], "owner": std["owner"],
            "dimension": f["dimension"], "slice": f["slice"], "compared_with": comp,
            "window": f.get("window") and {k: reg.ref(v, "count" if k == "days" else "date", f"finding window {k}", src)
                                           for k, v in f["window"].items()},
            "facts": facts, "sample_job_ids": samples,
            "detector_thresholds": {k: reg.ref(v, "number", f"detector threshold {k} (config/detection.yaml)", src)
                                    for k, v in (f.get("thresholds") or {}).items()}}


def brief(block: dict, playbook: Dict[str, dict], now: datetime) -> str:
    pb = {k: v["description"] + f" (target: {v['target']})" for k, v in playbook.items()}
    return ("Investigate this monitoring finding and submit a diagnosis.\n\n"
            f"<finding>\n{json.dumps(block, separators=(',', ':'))}\n</finding>\n\n"
            f"<playbook>\n{json.dumps(pb, indent=0)}\n</playbook>\n\n"
            f"Simulated now (data as of): {now.strftime(TS)}")


# ------------------------------------------------------------------ the loop
def run(finding: dict, engine: Engine, llm, settings: Optional[dict] = None,
        playbook: Optional[Dict[str, dict]] = None) -> dict:
    settings = settings or config.agents()["analysis"]
    playbook = playbook or config.playbook()["actions"]
    ctx = ToolContext(engine)
    with engine.replica.lock:
        block = register_finding(ctx, finding)
    res = run_loop(ctx, SYSTEM, brief(block, playbook, engine.now), tool_defs(playbook), "submit_diagnosis",
                   lambda d: verify_diagnosis(d, ctx.reg, playbook, ctx.known_terms), llm, settings)
    res = {"kind": "analysis", "finding_id": finding["finding_id"], "finding": block, **res}
    res["diagnosis"] = res.pop("output")
    for d in res["drafts"]:
        d["diagnosis"] = d.pop("output")
    return res


# ------------------------------------------------------------------ modes, replay, rendering
def make_llm(mode: str):
    s = config.agents()["analysis"]
    if mode == "offline":
        return FakeAnalyst()
    if mode == "live":
        return AnthropicLLM(s["model"], s["effort"], s["max_tokens"], s.get("fallbacks"))
    raise ValueError(mode)


def analyze(finding: dict, engine: Engine, mode: Optional[str] = None, save: bool = True) -> dict:
    """Run per mode. replay -> the recording (None if none); offline -> stand-in run (not saved);
    live -> Claude run, recorded."""
    mode = mode or config.agent_mode()
    if mode == "replay":
        rec = recording.find(finding["finding_id"], engine.now.strftime(TS))
        if rec:
            rec = {**rec, "replayed": True}
        return rec
    result = run(finding, engine, make_llm(mode))
    if mode == "live" and save and result["status"] != "error":
        result["recording_file"] = str(recording.save(result))
    return result


def segments(text: str, reg: FactRegistry) -> List[dict]:
    """Split text into plain and fact segments, so the page can show each cited number with its source."""
    out, pos = [], 0
    for m in PLACEHOLDER.finditer(text):
        out.append({"text": text[pos:m.start()]})
        fid = m.group(1)
        f = reg.get(fid) if fid in reg else None
        out.append({"text": f.display if f else m.group(0), "fact": fid,
                    "title": f"{fid}: {f.label} · {f.source.get('service')} {f.source.get('endpoint')}" if f else ""})
        pos = m.end()
    out.append({"text": text[pos:]})
    return out


def fact_list(cites: List[str], reg: FactRegistry) -> List[dict]:
    return [{"id": c, "display": reg.get(c).display, "label": reg.get(c).label,
             "source": reg.get(c).source, "sample_ids": reg.get(c).sample_ids} for c in cites if c in reg]


def rendered(result: dict) -> dict:
    """Diagnosis with placeholders replaced by display values, and each cited fact resolved."""
    reg = FactRegistry.from_json(result["facts"])
    d = result.get("diagnosis")
    if not d:
        return {"status": result["status"], "error": result.get("error"),
                "last_errors": (result.get("drafts") or [{}])[-1].get("errors")}

    def item(x):
        return {**x, "html_text": render(x["text"], reg), "segments": segments(x["text"], reg),
                "facts": fact_list(x.get("cites", []), reg)}
    return {"status": result["status"], "summary": item(d["summary"]),
            "hypotheses": [item(h) for h in d["hypotheses"]], "root_cause": item(d["root_cause"]),
            "recommendations": [item(r) for r in d["recommendations"]], "sample_job_ids": d.get("sample_job_ids", [])}


def to_text(result: dict) -> str:
    r = rendered(result)
    lines = [f"{result['finding_id']}  status={result['status']}  models={result.get('models_used')}  "
             f"cost=${(result.get('cost_usd') or 0):.4f}  drafts={len(result.get('drafts', []))}  "
             f"tool calls={len(result.get('tool_calls', []))}"]
    if result["status"] != "accepted":
        lines.append(f"  {r.get('error') or ''} {r.get('last_errors') or ''}")
        return "\n".join(lines)
    lines.append("SUMMARY  " + r["summary"]["html_text"])
    for h in r["hypotheses"]:
        lines.append(f"  [{h['status']:>12}] {h['id']} ({h['category']}) {h['html_text']}")
    rc = r["root_cause"]
    lines.append(f"ROOT CAUSE ({rc['category']}, {rc['confidence']} confidence, {rc['evidence_type']}): {rc['html_text']}")
    for x in r["recommendations"]:
        lines.append(f"  -> {x['action']} {x['target']} [{x['priority']}]: {x['html_text']}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Analysis agent (root cause of a monitoring finding)")
    ap.add_argument("--list", action="store_true", help="list current findings and recordings")
    ap.add_argument("--finding", help="finding id, e.g. FND-S1-region-RGN-04")
    ap.add_argument("--mode", choices=["replay", "offline", "live"], help="default: AGENT_MODE or replay")
    ap.add_argument("--allow-spend", action="store_true", help="required for --mode live (calls the Claude API, billed)")
    ap.add_argument("--json", action="store_true", help="print the full result JSON")
    a = ap.parse_args(argv)
    mode = a.mode or config.agent_mode()
    if mode == "live" and not a.allow_spend:
        sys.exit("live mode calls the Claude API (billed); re-run with --allow-spend")
    from ops import monitoring
    from ops.web.app import OpsState      # same API-only replica the dashboard uses
    st = OpsState()
    st.sync()
    if st.last_error:
        sys.exit(f"sync failed (is the launcher running?): {st.last_error}")
    findings = {f["finding_id"]: f for f in monitoring.run(st.engine)["findings"]}
    if a.list or not a.finding:
        print(f"as of {st.engine.now.strftime(TS)}; findings:")
        for fid in findings:
            print("  ", fid)
        print("recordings:")
        for r in recording.list_recordings():
            print("  ", r)
        return
    f = findings.get(a.finding)
    if not f:
        sys.exit(f"no current finding {a.finding}; see --list")
    res = analyze(f, st.engine, mode)
    if res is None:
        sys.exit(f"no recording for {a.finding}; replay mode replays recordings only (try --mode offline)")
    print(json.dumps(res, indent=1, default=str) if a.json else to_text(res))
    if res.get("recording_file"):
        print("recorded:", res["recording_file"])


if __name__ == "__main__":
    main()
