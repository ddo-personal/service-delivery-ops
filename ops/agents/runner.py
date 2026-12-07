"""Shared tool-use loop for the Claude agents (manual loop so the verifier sits inside it).

  first message -> model calls tools (code computes every number, as facts) -> model calls the
  submit tool -> verifier -> accepted, or the errors go back for a fix (max N retries, Rule 4),
  then dropped. Usage, cost, every turn, tool call and draft are kept for the recording.
"""

import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from ops import config
from ops.agents.llm import LLMError
from ops.agents.tools import ToolContext, ToolError, run_tool

TS = "%Y-%m-%dT%H:%M:%SZ"


def cost_usd(usage: Dict[str, int], model: str) -> Optional[float]:
    price = config.agents().get("pricing_usd_per_mtok", {}).get(model)
    if not price:
        return None
    return (usage.get("input_tokens", 0) * price["input"] + usage.get("output_tokens", 0) * price["output"]
            + usage.get("cache_creation_input_tokens", 0) * price["cache_write"]
            + usage.get("cache_read_input_tokens", 0) * price["cache_read"]) / 1e6


def _add_usage(total: Dict[str, int], u: Dict[str, Any]):
    for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
        total[k] = total.get(k, 0) + int(u.get(k) or 0)


def run_loop(ctx: ToolContext, system: str, first_message: str, tools: List[dict], submit_name: str,
             verify: Callable[[dict], List[str]], llm, settings: dict) -> Dict[str, Any]:
    messages: List[dict] = [{"role": "user", "content": first_message}]
    turns, calls, drafts = [], [], []
    usage: Dict[str, int] = {}
    models: List[str] = []
    status, output, error = "dropped", None, None
    retries = int(settings.get("max_verifier_retries", 2))
    t0 = time.time()
    for rnd in range(int(settings.get("max_tool_rounds", 14))):
        try:
            resp = llm.create(system, tools, messages)
        except LLMError as e:
            status, error = "error", str(e)
            break
        _add_usage(usage, resp.get("usage", {}))
        if resp["model"] not in models:
            models.append(resp["model"])
        turns.append({"round": rnd, "model": resp["model"], "stop_reason": resp["stop_reason"],
                      "usage": resp.get("usage", {}), "request_id": resp.get("request_id"),
                      "content": resp["content"]})
        if resp["stop_reason"] == "refusal":
            status, error = "refused", "the model declined the request"
            break
        if resp["stop_reason"] == "max_tokens":
            status, error = "error", "response hit max_tokens"
            break
        messages.append({"role": "assistant", "content": resp["raw_content"]})
        uses = [b for b in resp["content"] if b.get("type") == "tool_use"]
        if not uses:
            drafts.append({"output": None, "errors": [f"no {submit_name} call"]})
            if len(drafts) > retries:
                break
            messages.append({"role": "user", "content": f"Please finish by calling {submit_name}."})
            continue
        results, done = [], False
        for b in uses:
            name, args = b["name"], b.get("input") or {}
            if name == submit_name:
                errs = verify(args)
                drafts.append({"output": args, "errors": errs})
                if not errs:
                    status, output, done = "accepted", args, True
                    results.append({"type": "tool_result", "tool_use_id": b["id"], "content": "Accepted."})
                elif len(drafts) > retries:
                    status, done = "dropped", True
                    results.append({"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                                    "content": "Rejected; retry limit reached. " + "; ".join(errs)})
                else:
                    results.append({"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                                    "content": "Rejected by the verifier. Fix these and submit again:\n- "
                                               + "\n- ".join(errs)})
                continue
            try:
                out = run_tool(ctx, name, args)
                text = json.dumps(out, separators=(",", ":"), default=str)
                calls.append({"round": rnd, "name": name, "input": args, "ok": True, "result_chars": len(text)})
                results.append({"type": "tool_result", "tool_use_id": b["id"], "content": text})
            except (ToolError, TypeError, ValueError) as e:
                calls.append({"round": rnd, "name": name, "input": args, "ok": False, "error": str(e)})
                results.append({"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                                "content": f"Error: {e}"})
        messages.append({"role": "user", "content": results})
        if done:
            break
    else:
        error = "tool-round limit reached without an accepted output"
    return {
        "recorded_at": datetime.now(timezone.utc).strftime(TS), "mode": getattr(llm, "name", "unknown"),
        "model_requested": getattr(llm, "model", None), "models_used": models,
        "settings": {k: settings.get(k) for k in ("model", "effort", "max_tokens", "max_tool_rounds",
                                                  "max_verifier_retries", "fallbacks")},
        "status": status, "error": error, "output": output, "drafts": drafts, "tool_calls": calls,
        "turns": turns, "usage": usage, "cost_usd": cost_usd(usage, models[0]) if models else None,
        "elapsed_s": round(time.time() - t0, 1), "system_prompt": system, "brief": first_message,
        "tools": [t["name"] for t in tools], "facts": ctx.reg.to_json(), "known_terms": sorted(ctx.known_terms),
        "as_of": ctx.engine.now.strftime(TS),
    }
