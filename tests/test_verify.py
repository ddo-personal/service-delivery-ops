from ops.facts import FactRegistry
from ops.verify import render, untraced_numbers, verify

SRC = {"service": "marketplace", "endpoint": "GET /v1/jobs"}


def reg():
    r = FactRegistry()
    r.add(0.249, "rate", "S1 miss rate RGN-04", SRC)
    r.add(382, "count", "jobs", SRC)
    return r


def test_clean_output_passes_and_renders():
    r = reg()
    out = {"statements": [{"text": "In RGN-04, {F1} of {F2} jobs missed S1.", "cites": ["F1", "F2"]}]}
    assert verify(out, r) == []
    assert render(out["statements"][0]["text"], r) == "In RGN-04, 24.9% of 382 jobs missed S1."


def test_untraced_numbers_rejected_but_ids_allowed():
    assert untraced_numbers("JOB-000123 and PRO-0069 in RGN-04 under S1 and R3") == []
    assert untraced_numbers("about 25% of jobs") == ["25%"]
    errs = verify({"statements": [{"text": "Roughly 25% missed.", "cites": ["F1"]}]}, reg())
    assert any("untraced number" in e for e in errs)


def test_unknown_placeholder_and_missing_citation():
    errs = verify({"statements": [{"text": "Rate {F9}.", "cites": []}]}, reg())
    assert any("not a registered fact" in e for e in errs)
    assert any("no citation" in e for e in errs)


def test_claims_of_action_rejected():
    for t in ["I have reassigned JOB-000123.", "The incentive has been sent.", "We will now contact the customer."]:
        errs = verify({"statements": [{"text": t, "cites": ["F1"]}]}, reg())
        assert any("claims an action" in e for e in errs), t
    ok = verify({"statements": [{"text": "Recommend reassigning JOB-000123.", "cites": ["F1"]}]}, reg())
    assert ok == []


def test_recommendation_must_be_playbook_action():
    out = {"recommendations": [{"action": "fire_pro", "text": "Recommend removing PRO-0069.", "cites": ["F1"]}]}
    errs = verify(out, reg(), allowed_actions=["reassign_job", "offer_incentive"])
    assert any("not an allowed playbook action" in e for e in errs)
