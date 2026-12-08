"""Diagnoses written in Claude Code (the root-cause subagent), checked and recorded like the app's own runs.

The subagent investigates through `ops.cli` tools in a CLI session, so every number it can cite is a
fact in that session's registry. It then submits a structured diagnosis (the same shape as the
Analysis agent's submit_diagnosis) with `ops.cli diagnose`. Here, server side:

  - the same verifier as the app's Analysis agent (`verify_diagnosis`) checks it;
  - Rule 4 is enforced as a hard gate: a rejected draft may be fixed and resubmitted at most
    `max_verifier_retries` times, then the diagnosis is dropped for this session;
  - an accepted diagnosis becomes an analysis result in the recording format, labelled as a
    Claude Code run (no API usage or cost is known for it), so replay mode shows it on /analysis.

It proposes nothing and executes nothing.
"""

from datetime import datetime, timezone
from typing import Dict, List, Optional

from ops import config
from ops.verify import verify_diagnosis

TS = "%Y-%m-%dT%H:%M:%SZ"
RUNNER = "Claude Code subagent (.claude/agents/root-cause.md)"

_ITEM_KEYS = {"summary": ("text", "cites"),
              "root_cause": ("category", "confidence", "evidence_type", "text", "cites")}
_LIST_KEYS = {"hypotheses": ("id", "category", "status", "text", "cites"),
              "recommendations": ("action", "target", "priority", "text", "cites")}


def structure_errors(d) -> List[str]:
    """Shape checks, so the verifier only ever sees a well-formed diagnosis."""
    if not isinstance(d, dict):
        return ["diagnosis: must be a JSON object"]
    errs = []
    for key, fields in _ITEM_KEYS.items():
        x = d.get(key)
        if not isinstance(x, dict):
            errs.append(f"{key}: missing, or not an object with {', '.join(fields)}")
            continue
        errs += [f"{key}: missing field '{f}'" for f in fields if f not in x]
    for key, fields in _LIST_KEYS.items():
        xs = d.get(key)
        if not isinstance(xs, list):
            errs.append(f"{key}: missing, or not a list")
            continue
        for i, x in enumerate(xs):
            if not isinstance(x, dict):
                errs.append(f"{key}[{i}]: not an object")
                continue
            errs += [f"{key}[{i}]: missing field '{f}'" for f in fields if f not in x]
    if not isinstance(d.get("sample_job_ids", []), list):
        errs.append("sample_job_ids: must be a list")
    for path, x in _cited_items(d):
        if not isinstance(x.get("text"), str) or not isinstance(x.get("cites"), list):
            errs.append(f"{path}: text must be a string and cites a list of fact ids")
    return errs


def _cited_items(d: dict):
    for key in _ITEM_KEYS:
        if isinstance(d.get(key), dict):
            yield key, d[key]
    for key in _LIST_KEYS:
        for i, x in enumerate(d.get(key) or []):
            if isinstance(x, dict):
                yield f"{key}[{i}]", x


def submit(sess: dict, sid: str, finding: dict, block_fn, diagnosis, model: str, now: datetime,
           playbook: Optional[Dict[str, dict]] = None) -> dict:
    """Verify one submitted draft for `finding`; return the outcome and, when accepted, the result.

    block_fn(ctx) registers the finding's own numbers in the session and returns the finding block
    (analysis.register_finding), called only once a draft is accepted."""
    playbook = playbook or config.playbook()["actions"]
    retries = int(config.agents()["analysis"].get("max_verifier_retries", 2))
    fid = finding["finding_id"]
    model = (model or "").strip()
    if not model:
        return {"status": "error", "error": "model is required (the Claude model the subagent ran on)"}
    if now.strftime(TS) != sess["created_sim"]:
        return {"status": "error", "error": "the simulated clock moved since this session started, so its facts "
                                             "are from another time: run `ops.cli session new` and investigate again"}
    runs = sess.setdefault("diagnoses", {})
    run = runs.setdefault(fid, {"drafts": [], "status": "open"})
    if run["status"] != "open":
        return {"status": "dropped" if run["status"] == "dropped" else "error", "error": f"this session's diagnosis for {fid} is already {run['status']}; "
                                                  "start a new session to investigate again",
                "drafts": len(run["drafts"])}
    ctx = sess["ctx"]
    errs = structure_errors(diagnosis)
    if not errs:
        errs = verify_diagnosis(diagnosis, ctx.reg, playbook, ctx.known_terms)
    run["drafts"].append({"diagnosis": diagnosis, "errors": errs})
    n = len(run["drafts"])
    if errs:
        if n > retries:
            run["status"] = "dropped"
            return {"status": "dropped", "errors": errs, "drafts": n,
                    "note": f"rejected {n} times (max {retries} retries, Rule 4): the diagnosis is dropped"}
        return {"status": "rejected", "errors": errs, "drafts": n, "retries_left": retries - n + 1}
    run["status"] = "accepted"
    block = block_fn(ctx)
    calls = sess.get("tool_calls", [])
    result = {
        "kind": "analysis", "finding_id": fid, "finding": block,
        "recorded_at": datetime.now(timezone.utc).strftime(TS), "mode": "claude_code",
        "model_requested": model, "models_used": [model],
        "settings": {"runner": RUNNER, "max_verifier_retries": retries},
        "status": "accepted", "error": None, "diagnosis": diagnosis, "drafts": run["drafts"],
        "tool_calls": calls, "turns": [], "usage": {}, "cost_usd": None, "elapsed_s": None,
        "system_prompt": RUNNER, "brief": None, "tools": sorted({c["name"] for c in calls}),
        "facts": ctx.reg.to_json(), "known_terms": sorted(ctx.known_terms), "as_of": sess["created_sim"],
        "cli_session": sid,
        "note": "Investigated in Claude Code through ops.cli tools; verified server side by the same verifier as "
                "the app's Analysis agent. Token usage and cost are not available for Claude Code runs.",
    }
    return {"status": "accepted", "drafts": n, "result": result}
