"""Hand-checked standards: judging rules and error-budget arithmetic."""
from datetime import date, datetime, timedelta

from ops import config
from ops.outcomes import JobOutcome, fold
from ops.standards import Judgement, judge, status

CFG = config.standards()
NOW = datetime(2026, 7, 6, 7, 0)


def ev(i, ts, typ, **kw):
    return {"event_id": i, "ts": ts, "job_id": "JOB-1", "type": typ, **kw}


JOB = {"job_id": "JOB-1", "region_id": "RGN-01", "vertical": "lawn_care", "service_type": "mow",
       "customer_id": "CUS-1", "original_scheduled_date": "2026-07-03"}


def test_s1_held_claim_at_cutoff_passes():
    o = fold(JOB, [ev(1, "2026-06-28T09:00:00Z", "claimed", pro_id="PRO-1")], 8, 24)
    assert o.cutoff == datetime(2026, 7, 2, 8)
    assert judge("S1", o, NOW, CFG).ok


def test_s1_drop_before_cutoff_fails_even_if_reclaimed_late():
    o = fold(JOB, [ev(1, "2026-06-28T09:00:00Z", "claimed", pro_id="PRO-1"),
                   ev(2, "2026-07-01T09:00:00Z", "pro_cancelled", pro_id="PRO-1"),
                   ev(3, "2026-07-02T20:00:00Z", "claimed", pro_id="PRO-2")], 8, 24)
    j = judge("S1", o, NOW, CFG)
    assert not j.ok
    s3 = judge("S3", o, NOW, CFG)
    assert not s3.ok and s3.pro_id == "PRO-1"


def test_customer_reschedule_moves_the_promise():
    o = fold(JOB, [ev(1, "2026-06-27T09:00:00Z", "rescheduled", from_date="2026-07-03", to_date="2026-07-10",
                      initiated_by="customer")], 8, 24)
    assert o.promised_date == date(2026, 7, 10)
    assert judge("S1", o, NOW, CFG) is None      # cutoff not reached yet


def test_customer_cancel_before_cutoff_is_not_judged():
    o = fold(JOB, [ev(1, "2026-06-29T09:00:00Z", "cancelled", cancelled_by="customer", reason="x")], 8, 24)
    assert judge("S1", o, NOW, CFG) is None


def _rows(n, misses, judged_at):
    out = []
    for i in range(n):
        o = JobOutcome(f"JOB-{i}", "RGN-01", "lawn_care", "mow", "CUS-1", date(2026, 7, 1),
                       datetime(2026, 7, 1, 8), datetime(2026, 6, 30, 8), None, True, None, [], None, None, None,
                       None, None)
        out.append((o, Judgement(judged_at, i >= misses, None)))
    return out


def test_error_budget_math_min_standard():
    # 200 jobs judged 10 days ago with 6 misses; 100 jobs judged 2 days ago with 4 misses. Target 95%.
    rows = _rows(200, 6, NOW - timedelta(days=10)) + _rows(100, 4, NOW - timedelta(days=2))
    s = status("S1", rows, NOW, CFG)
    assert s["n"] == 300 and s["misses"] == 10
    assert abs(s["miss_rate"] - 10 / 300) < 1e-12
    assert abs(s["budget_used"] - (10 / 300) / 0.05) < 1e-12          # 0.6667
    assert abs(s["budget_remaining"] - (1 - (10 / 300) / 0.05)) < 1e-12
    assert abs(s["burn_rate"] - (4 / 100) / 0.05) < 1e-12              # 0.8
    assert s["rag"] == "Amber"                                         # remaining 33% <= 50%


def test_rag_red_on_fast_burn_and_green_when_healthy():
    red = status("S1", _rows(100, 0, NOW - timedelta(days=20)) + _rows(100, 10, NOW - timedelta(days=1)), NOW, CFG)
    assert abs(red["burn_rate"] - 2.0) < 1e-9 and red["rag"] == "Red"
    green = status("S1", _rows(400, 4, NOW - timedelta(days=3)), NOW, CFG)
    assert green["rag"] == "Green"


def test_max_standard_value_is_miss_rate():
    s = status("S3", _rows(100, 2, NOW - timedelta(days=3)), NOW, CFG)
    assert abs(s["value"] - 0.02) < 1e-12 and abs(s["budget_remaining"] - (1 - 0.02 / 0.03)) < 1e-12


def test_window_excludes_old_and_future_judgements():
    rows = _rows(50, 50, NOW - timedelta(days=40)) + _rows(10, 0, NOW + timedelta(days=1)) + _rows(20, 1, NOW)
    s = status("S1", rows, NOW, CFG)
    assert s["n"] == 20 and s["misses"] == 1
