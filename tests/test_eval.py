"""Phase 7: the evaluation harness (hold-out guard, scoring maths, one smoke run). No model calls."""

import json

import pytest

from eval import harness
from eval.score_agents import fit
from eval.score_at_risk import prf


def test_holdout_seeds_need_the_flag_and_run_once(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "HOLDOUT_LOG", tmp_path / "holdout_runs.json")
    assert harness.seeds_from_args("1-3,7", False, "x") == [1, 2, 3, 7]
    with pytest.raises(SystemExit):
        harness.seeds_from_args("1-2,1001", False, "x")             # hold-out seeds only with --holdout
    assert harness.seeds_from_args("1-20", True, "x") == harness.HOLDOUT_SEEDS
    harness.record_holdout("x", "2026-12-07T00:00:00Z")
    with pytest.raises(SystemExit):
        harness.seeds_from_args("1-20", True, "x")                   # second hold-out run refused
    assert harness.seeds_from_args("1-20", True, "y") == harness.HOLDOUT_SEEDS
    assert json.loads((tmp_path / "holdout_runs.json").read_text()) == {"x": "2026-12-07T00:00:00Z"}


def test_precision_recall_lift():
    judged = set(range(10))
    failed = {0, 1, 2, 3}                       # base rate 0.4
    r = prf({0, 1, 5, 42}, failed, judged)      # 42 was never judged, so it is not counted
    assert r["flagged"] == 3 and r["true_positives"] == 2
    assert r["precision"] == pytest.approx(2 / 3)
    assert r["recall"] == pytest.approx(0.5)
    assert r["lift"] == pytest.approx((2 / 3) / 0.4)
    assert prf(set(), failed, judged)["precision"] is None


class _SW:
    def plant(self, pid):
        return {"entity": "PRO-0007"}


def test_intervention_fit_rules():
    c = lambda action, target, kind="action": {"action": action, "target": target, "kind": kind}
    sw = _SW()
    assert fit("T1", sw, [c("contact_customer", "RGN-01", "policy")])
    assert not fit("T1", sw, [c("recruit_pros", "RGN-01", "task")])            # weather: no region action
    assert not fit("T1", sw, [c("contact_pro", "PRO-0001")])
    assert fit("P2", sw, [c("contact_pro", "PRO-0007"), c("limit_pro_capacity", "PRO-0007", "task")])
    assert not fit("P2", sw, [c("contact_pro", "all", "experiment")])          # fleet-wide, not the Pro
    assert fit("P3", sw, [c("none", "", "none")])
    assert not fit("T2", sw, [c("recruit_pros", "RGN-07", "task")])


def test_at_risk_scorer_smoke(tmp_path, clock):
    from eval.score_at_risk import RULE_SETS, score_seed
    try:
        r = score_seed(harness.SeedWorld(3, tmp_path))
    finally:
        harness.SeedWorld.reset_default()
    assert r["population"] >= r["judged"] >= r["failed"] > 0
    for name in RULE_SETS:
        x = r[name]
        assert x["true_positives"] <= x["flagged"]
        assert x["precision"] is None or 0 <= x["precision"] <= 1
    assert r["all_rules"]["flagged"] >= r["claim_only_R1"]["flagged"]     # R1 is a subset of all rules


def test_agents_scorer_stops_on_fatal_api_error(tmp_path, monkeypatch, capsys, clock):
    """A billing or sign-in refusal stops the run at once, prints the reason, writes nothing and
    leaves the hold-out unused when no run reached the model."""
    from eval import score_agents
    from ops.agents import analysis
    from ops.agents.llm import LLMError

    class Refused:
        name, model = "anthropic", "claude-opus-5-5"

        def create(self, system, tools, messages):
            raise LLMError("bad request: 400 Your credit balance is too low to access the Anthropic API.")

    calls = []
    monkeypatch.setattr(analysis, "make_llm", lambda mode: calls.append(mode) or Refused())
    monkeypatch.setattr(harness, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(harness, "HOLDOUT_LOG", tmp_path / "holdout_runs.json")
    try:
        with pytest.raises(SystemExit) as e:
            score_agents.main(["--mode", "live", "--seeds", "3", "--max-runs", "8"])
    finally:
        harness.SeedWorld.reset_default()
    assert e.value.code == 2
    assert len(calls) == 1                                          # stopped at the first refusal
    out = capsys.readouterr()
    assert "credit balance is too low" in out.out and "nothing written" in out.err
    assert not (tmp_path / "results").exists() and not (tmp_path / "holdout_runs.json").exists()
    assert score_agents.FATAL_API_ERROR.search("authentication failed: run `ant auth login`")
    assert not score_agents.FATAL_API_ERROR.search("rate limited after SDK retries; try again later")
