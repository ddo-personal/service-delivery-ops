"""Model clients for the agents. Both return the same normalized response:

  {"model", "stop_reason", "content": [block dicts], "raw_content": <what to send back>, "usage": {...}}

AnthropicLLM   live calls through the official `anthropic` SDK (costs Console credits).
FakeAnalyst    deterministic offline stand-in used by tests and AGENT_MODE=fake; no network.
"""

import json
import re
from typing import Any, Dict, List, Optional


class LLMError(Exception):
    pass


class AnthropicLLM:
    """Claude via the Messages API. Credentials resolve the SDK's usual way: ANTHROPIC_API_KEY, or
    an `ant auth login` profile. Adaptive thinking, explicit effort, prompt caching, and the
    server-side refusal fallback are on."""

    name = "anthropic"

    def __init__(self, model: str, effort: str, max_tokens: int, fallbacks: Optional[str] = "default"):
        import anthropic   # imported only for live runs
        self._anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model, self.effort, self.max_tokens, self.fallbacks = model, effort, max_tokens, fallbacks

    def create(self, system: str, tools: List[dict], messages: List[dict]) -> Dict[str, Any]:
        a = self._anthropic
        kw: Dict[str, Any] = dict(
            model=self.model, max_tokens=self.max_tokens, system=system, tools=tools, messages=messages,
            thinking={"type": "adaptive"}, output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},
        )
        if self.fallbacks:
            kw.update(betas=["server-side-fallback-2026-07-01"], fallbacks=self.fallbacks)
        try:
            resp = self.client.beta.messages.create(**kw)
        except a.AuthenticationError as e:
            raise LLMError("authentication failed: run `ant auth login` (or set ANTHROPIC_API_KEY)") from e
        except a.PermissionDeniedError as e:
            raise LLMError(f"permission denied: {e.message}") from e
        except a.NotFoundError as e:
            raise LLMError(f"model or endpoint not found: {e.message}") from e
        except a.RateLimitError as e:
            raise LLMError("rate limited after SDK retries; try again later") from e
        except a.BadRequestError as e:
            raise LLMError(f"bad request: {e.message}") from e
        except a.APIStatusError as e:
            raise LLMError(f"API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise LLMError("network error reaching the Claude API") from e
        d = resp.model_dump(mode="json", exclude_none=True)
        return {"model": d.get("model", self.model), "stop_reason": d.get("stop_reason"),
                "content": d.get("content", []), "raw_content": resp.content, "usage": d.get("usage", {}),
                "request_id": getattr(resp, "_request_id", None)}


# ------------------------------------------------------------------ offline stand-in
_FINDING = re.compile(r"<finding>\s*(\{.*?\})\s*</finding>", re.S)


def _block(i: int, name: str, args: dict) -> dict:
    return {"type": "tool_use", "id": f"toolu_fake_{i}_{name}", "name": name, "input": args}


class FakeAnalyst:
    """A scripted analyst with no model behind it. Turn 1 calls a few tools chosen by the finding's
    dimension; turn 2 submits a diagnosis built only from facts the tools returned. It exists to
    exercise the loop, tools, verifier and UI offline. Its text says it is a stand-in."""

    name = "fake"
    model = "fake-analyst"

    def __init__(self, bad_drafts: int = 0):
        self.bad_drafts = bad_drafts   # submit this many invalid drafts first (tests the retry path)
        self.calls = 0

    @staticmethod
    def _results(messages: List[dict]) -> Dict[str, dict]:
        out = {}
        for m in messages:
            if m["role"] != "user" or isinstance(m["content"], str):
                continue
            for b in m["content"]:
                if b.get("type") == "tool_result" and not b.get("is_error"):
                    try:
                        out[b["tool_use_id"].split("_", 3)[-1]] = json.loads(b["content"])
                    except (ValueError, TypeError):
                        pass
        return out

    def create(self, system: str, tools: List[dict], messages: List[dict]) -> Dict[str, Any]:
        self.calls += 1
        brief = messages[0]["content"]
        f = json.loads(_FINDING.search(brief).group(1))
        std, dim, sl = f["standard"], f["dimension"], f["slice"]
        turn = sum(1 for m in messages if m["role"] == "assistant")
        if turn == 0:
            calls = [_block(1, "get_trend", {"standard": std, "dimension": dim, "slice": sl, "weeks": 13})]
            if dim == "region":
                calls.append(_block(2, "get_weather", {"region_id": sl}))
                calls.append(_block(3, "get_region_capacity", {"region_id": sl, "weeks": 8}))
            elif dim == "pro_id":
                calls.append(_block(2, "get_pro_profile", {"pro_id": sl}))
            elif dim in ("service_type", "vertical"):
                calls.append(_block(2, "get_service_economics", {}))
            return self._resp(calls, "tool_use")
        res = self._results(messages)
        ff = f["facts"]
        trend = res.get("get_trend", {}).get("change_point") or {}
        onset = (trend.get("onset_week_start") or {}).get("fact")
        rate, rest = ff["miss_rate"]["fact"], ff["rest_miss_rate"]["fact"]
        n = ff["jobs"]["fact"]
        where = "all jobs" if dim == "all" else sl
        draft = {
            "summary": {"text": f"Offline stand-in analysis (no model call) of {std} for {where}: miss rate {{{rate}}} "
                                f"vs {{{rest}}} for comparison, over {{{n}}} judged jobs.", "cites": [rate, rest, n]},
            "hypotheses": [
                {"id": "H1", "category": {"region": "capacity", "pro_id": "pro_behavior", "service_type": "pricing",
                                          "vertical": "pricing"}.get(dim, "other"),
                 "status": "inconclusive",
                 "text": f"A cause specific to {where} raised its miss rate to {{{rate}}}"
                         + (f" from the week of {{{onset}}}." if onset else "."),
                 "cites": [rate] + ([onset] if onset else [])},
                {"id": "H2", "category": "seasonality", "status": "rejected",
                 "text": f"A fleet-wide seasonal change; the comparison group's rate is {{{rest}}}.", "cites": [rest]},
            ],
            "root_cause": {"category": "other", "confidence": "low", "evidence_type": "observational",
                           "text": f"Not determined by the offline stand-in; the concentration in {where} is real "
                                   f"({{{rate}}} vs {{{rest}}}).", "cites": [rate, rest]},
            "recommendations": [{"action": "monitor", "target": sl, "priority": "this_week",
                                 "text": f"Have an analyst review {where} with a live run before intervening.",
                                 "cites": [rate]}],
            "sample_job_ids": f.get("sample_job_ids", [])[:3],
        }
        if self.bad_drafts > 0:
            self.bad_drafts -= 1
            draft = {**draft, "summary": {"text": "Misses roughly doubled to 25% and we have contacted the Pro.",
                                          "cites": []}}
        return self._resp([_block(9 + self.calls, "submit_diagnosis", draft)], "tool_use")

    def _resp(self, blocks: List[dict], stop: str) -> Dict[str, Any]:
        return {"model": self.model, "stop_reason": stop, "content": blocks, "raw_content": blocks,
                "usage": {"input_tokens": 0, "output_tokens": 0}}
