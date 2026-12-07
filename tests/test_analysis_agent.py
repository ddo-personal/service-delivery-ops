"""Analysis agent: tools, verifier v2, loop with retries, recording and replay. No API key, no cost:
the model is the offline FakeAnalyst or a scripted client."""

import json

import pytest

from ops import monitoring
from ops.agents import analysis, recording
from ops.agents.llm import FakeAnalyst
from ops.agents.tools import TOOL_SPECS, ToolContext, ToolError, run_tool
from ops.engine import Engine
from ops.facts import FactRegistry
from ops.verify import untraced_numbers, verify_diagnosis

PLAYBOOK = {"monitor": {"target": "any", "description": ""}, "contact_pro": {"target": "pro", "description": ""},
            "recruit_pros": {"target": "region", "description": ""}}


@pytest.fixture
def eng(full_replica):
    return Engine(full_replica)


@pytest.fixture
def findings(eng):
    return monitoring.run(eng)["findings"]


def test_every_tool_returns_only_fact_refs_for_numbers(eng):
    ctx = ToolContext(eng)
    args = {"get_standard_status": {"standard": "S1"},
            "compare_slices": {"standard": "S1", "dimension": "region", "window_days": 28, "max_slices": 3},
            "get_trend": {"standard": "S1", "dimension": "all", "slice": "all", "weeks": 8},
            "get_mix_adjusted": {"standard": "S1", "dimension": "region", "slice": "RGN-07", "by": "service_type"},
            "get_pro_profile": {"pro_id": "PRO-0001"}, "get_region_capacity": {"region_id": "RGN-01", "weeks": 4},
            "get_weather": {"region_id": "RGN-01"}, "get_complaints": {"dimension": "region", "slice": "RGN-01"},
            "get_service_economics": {}, "get_retention_impact": {"dimension": "all", "slice": "all"},
            "sample_jobs": {"standard": "S1", "dimension": "all", "slice": "all", "misses_only": True, "limit": 2}}
    assert set(args) == set(TOOL_SPECS)

    def walk(x, path):
        if isinstance(x, dict):
            if set(x) == {"fact", "display"}:
                assert x["fact"] in ctx.reg
                return
            for k, v in x.items():
                walk(v, f"{path}.{k}")
        elif isinstance(x, list):
            for v in x:
                walk(v, path)
        else:
            assert not isinstance(x, (int, float)) or isinstance(x, bool), f"raw number at {path}"

    for name, a in args.items():
        out = run_tool(ctx, name, a)
        if name == "sample_jobs":      # timelines are qualitative evidence (timestamps, ids)
            out = {k: v for k, v in out.items() if k != "jobs"}
        walk(out, name)


def test_tool_input_errors(eng):
    ctx = ToolContext(eng)
    with pytest.raises(ToolError):
        run_tool(ctx, "get_pro_profile", {"pro_id": "PRO-9999"})
    with pytest.raises(ToolError):
        run_tool(ctx, "compare_slices", {"standard": "S9", "dimension": "region", "window_days": 28, "max_slices": 3})
    with pytest.raises(ToolError):
        run_tool(ctx, "get_trend", {"standard": "S1", "dimension": "pro_id", "slice": "nope", "weeks": 8})
    with pytest.raises(ToolError):
        run_tool(ctx, "get_weather", {"region_id": "RGN-01", "extra": 1})


def test_tool_schemas_are_strict_compatible():
    for name, (_, schema) in TOOL_SPECS.items():
        assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    sub = analysis.submit_schema(PLAYBOOK)

    def check(s):
        if s.get("type") == "object":
            assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
            for v in s["properties"].values():
                check(v)
        if s.get("type") == "array":
            check(s["items"])
    check(sub)


def _reg():
    r = FactRegistry()
    r.add(0.25, "rate", "x", {})
    r.add(0.02, "rate", "y", {})
    return r


def _diag(**over):
    d = {"summary": {"text": "RGN-04 misses at {F1} vs {F2}.", "cites": ["F1", "F2"]},
         "hypotheses": [{"id": "H1", "category": "capacity", "status": "supported", "text": "Capacity fell; {F1}.", "cites": ["F1"]},
                        {"id": "H2", "category": "weather", "status": "rejected", "text": "Not weather; {F2}.", "cites": ["F2"]}],
         "root_cause": {"category": "capacity", "confidence": "medium", "evidence_type": "observational",
                        "text": "Lost Pros in RGN-04 ({F1}).", "cites": ["F1"]},
         "recommendations": [{"action": "recruit_pros", "target": "RGN-04", "priority": "this_week",
                              "text": "Recruit Pros in RGN-04; expected to lift claims.", "cites": ["F1"]}],
         "sample_job_ids": []}
    d.update(over)
    return d


def test_verify_diagnosis_rules():
    known = {"RGN-04", "independent_1099"}
    assert verify_diagnosis(_diag(), _reg(), PLAYBOOK, known) == []
    bad = _diag(summary={"text": "Misses doubled at PRO-0123; this is proven.", "cites": ["F1"]})
    errs = verify_diagnosis(bad, _reg(), PLAYBOOK, known)
    assert any("number word" in e for e in errs)
    assert any("effectiveness claim" in e for e in errs)
    assert any("PRO-0123 was not returned" in e for e in errs)
    errs = verify_diagnosis(_diag(hypotheses=_diag()["hypotheses"][:1]), _reg(), PLAYBOOK, known)
    assert any("at least two" in e for e in errs) and any("rejected" in e for e in errs)
    errs = verify_diagnosis(_diag(recommendations=[{**_diag()["recommendations"][0], "target": "RGN-99"}]),
                            _reg(), PLAYBOOK, known)
    assert any("not a valid region" in e for e in errs)
    errs = verify_diagnosis(_diag(summary={"text": "Uses {F1}.", "cites": ["F2"]}), _reg(), PLAYBOOK, known)
    assert any("does not list it in cites" in e for e in errs)
    # known slice values containing digits are not untraced numbers
    assert untraced_numbers("delivery model independent_1099 in RGN-04", known) == []


def test_fake_run_accepted_for_every_finding(eng, findings):
    assert findings
    for f in findings:
        res = analysis.run(f, eng, FakeAnalyst())
        assert res["status"] == "accepted", (f["finding_id"], res["drafts"])
        assert res["tool_calls"] and all(c["ok"] for c in res["tool_calls"])
        r = analysis.rendered(res)
        assert "{F" not in r["summary"]["html_text"]


def test_retry_then_accept_and_drop_after_two_retries(eng, findings):
    f = findings[0]
    ok = analysis.run(f, eng, FakeAnalyst(bad_drafts=2))
    assert ok["status"] == "accepted" and [bool(d["errors"]) for d in ok["drafts"]] == [True, True, False]
    dropped = analysis.run(f, eng, FakeAnalyst(bad_drafts=3))
    assert dropped["status"] == "dropped" and len(dropped["drafts"]) == 3 and dropped["diagnosis"] is None


class _Scripted:
    """Client that replies with a fixed sequence of responses."""
    name, model = "scripted", "scripted"

    def __init__(self, responses):
        self.responses = list(responses)

    def create(self, system, tools, messages):
        r = self.responses.pop(0)
        return {"model": "scripted", "content": r["content"], "raw_content": r["content"],
                "stop_reason": r["stop_reason"], "usage": {"input_tokens": 10, "output_tokens": 5}}


def test_refusal_and_tool_errors_are_handled(eng, findings):
    res = analysis.run(findings[0], eng, _Scripted([{"stop_reason": "refusal", "content": []}]))
    assert res["status"] == "refused" and res["diagnosis"] is None
    bad_tool = {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t1", "name": "get_pro_profile", "input": {"pro_id": "PRO-9999"}}]}
    res = analysis.run(findings[0], eng, _Scripted([bad_tool, {"stop_reason": "end_turn", "content": []},
                                                    {"stop_reason": "end_turn", "content": []},
                                                    {"stop_reason": "end_turn", "content": []}]))
    assert res["tool_calls"][0]["ok"] is False and res["status"] == "dropped"


def test_recording_roundtrip_and_secret_scan(eng, findings, tmp_path):
    res = analysis.run(findings[0], eng, FakeAnalyst())
    p = recording.save(res, directory=tmp_path)
    back = recording.find(res["finding_id"], res["as_of"], directory=tmp_path)
    assert back["diagnosis"] == res["diagnosis"] and p.exists()
    assert analysis.rendered(back)["summary"]["html_text"] == analysis.rendered(res)["summary"]["html_text"]
    leaky = {**res, "brief": res["brief"] + " Authorization: Bearer dev-marketplace-token"}
    with pytest.raises(recording.SecretInRecording):
        recording.save(leaky, directory=tmp_path)
    assert recording.scan("key sk-ant-api03-abcdefghijkl")


def test_cost_estimate():
    u = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_input_tokens": 1_000_000}
    assert analysis.cost_usd(u, "claude-opus-5-5") == pytest.approx(4.0 + 2.0 + 0.2)
    assert analysis.cost_usd(u, "unknown-model") is None
