"""Service standards: judge each job against each standard, then roll up into status with an
error budget, burn rate and Red/Amber/Green.

A job is judged only once its outcome is known (maturity): e.g. S1 at the claim cutoff, S2 the day
after the promised date, S5 seven days after completion. Status uses a rolling window of judged
jobs. All numbers here are computed by code and stored unrounded.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set, Tuple

from ops.outcomes import JobOutcome

EPS = 1e-9   # tolerance for threshold comparisons on floating-point ratios

# Which data sources each standard needs
REQUIRES = {"S1": {"marketplace"}, "S3": {"marketplace"}, "S2": {"marketplace", "weather"},
            "S4": {"marketplace", "weather"}, "S5": {"marketplace", "crm"},
            "NS": {"marketplace", "weather", "crm"}}


@dataclass
class Judgement:
    judged_at: datetime
    ok: bool
    pro_id: Optional[str]       # Pro the outcome is attributed to (None if not applicable)


def _day_after(o: JobOutcome) -> datetime:
    d = o.promised_date + timedelta(days=1)
    return datetime(d.year, d.month, d.day)


def judge(code: str, o: JobOutcome, now: datetime, cfg: dict) -> Optional[Judgement]:
    """Return the judgement for job `o` under standard `code`, or None if not judgeable (yet)."""
    if code == "S1":
        if o.cutoff > now or (o.cust_cancelled_at and o.cust_cancelled_at <= o.cutoff):
            return None
        return Judgement(o.cutoff, o.held_at_cutoff is not None, None)
    if o.cust_cancelled_at is not None:
        return None
    after = _day_after(o)
    if code == "S3":
        if not o.claimed_ever or after > now:
            return None
        return Judgement(after, not o.dropped_by, o.dropped_by[0] if o.dropped_by else o.first_claimer)
    if code == "S2":
        if not o.claimed_ever or after > now or o.excused is None:
            return None
        on_time = o.completed_at is not None and o.completed_at.date() <= o.promised_date
        return Judgement(after, on_time or o.excused, o.completing_pro or o.current_pro)
    if code == "S4":
        if not o.claimed_ever or after > now or o.excused is None:
            return None
        bad = [r for r, _ in o.pro_reschedules if not (r == "weather" and o.excused)]
        return Judgement(after, not bad, o.completing_pro or o.current_pro)
    if code == "S5":
        if o.completed_at is None or not o.quality_known:
            return None
        mature = o.completed_at + timedelta(days=cfg["standards"]["S5"].get("maturity_days", 7))
        if mature > now:
            return None
        return Judgement(mature, o.quality_complaint_at is None, o.completing_pro)
    if code == "NS":
        if after > now or o.excused is None or not o.quality_known:
            return None
        if o.sys_cancelled_at is not None:
            return Judgement(after, False, o.first_claimer)
        if o.completed_at is None:
            return Judgement(after, False, o.current_pro)
        mature = max(after, o.completed_at + timedelta(days=7))
        if mature > now:
            return None
        on_time = o.completed_at.date() <= o.promised_date or o.excused
        return Judgement(mature, on_time and o.quality_complaint_at is None, o.completing_pro)
    raise KeyError(code)


def allowed_miss_rate(std: dict) -> float:
    return (1 - std["target"]) if std["direction"] == "min" else std["target"]


def status(code: str, rows: List[Tuple[JobOutcome, Judgement]], now: datetime, cfg: dict) -> dict:
    """Rolling-window status with error budget, burn rate and RAG for one standard."""
    std = cfg["standards"][code]
    win, burn_win = cfg["window_days"], cfg["burn_window_days"]
    lo, blo = now - timedelta(days=win), now - timedelta(days=burn_win)
    in_win = [(o, j) for o, j in rows if lo < j.judged_at <= now]
    in_burn = [(o, j) for o, j in rows if blo < j.judged_at <= now]
    n, misses = len(in_win), sum(1 for _, j in in_win if not j.ok)
    bn, bmiss = len(in_burn), sum(1 for _, j in in_burn if not j.ok)
    allowed = allowed_miss_rate(std)
    miss_rate = misses / n if n else None
    burn_miss_rate = bmiss / bn if bn else None
    budget_used = (miss_rate / allowed) if miss_rate is not None else None
    remaining = (1 - budget_used) if budget_used is not None else None
    burn = (burn_miss_rate / allowed) if burn_miss_rate is not None else None
    rag_cfg = cfg["rag"]
    if remaining is None:
        rag = "Grey"
    elif remaining <= EPS or (burn is not None and burn >= rag_cfg["red_burn_rate"] - EPS):
        rag = "Red"
    elif remaining > rag_cfg["green_min_budget_remaining"] + EPS and (burn is None or burn <= 1.0 + EPS):
        rag = "Green"
    else:
        rag = "Amber"
    value = None if miss_rate is None else (1 - miss_rate if std["direction"] == "min" else miss_rate)
    weekly = []
    for k in range(12, -1, -1):
        whi = now - timedelta(days=7 * k)
        wlo = whi - timedelta(days=7)
        wk = [j for _, j in rows if wlo < j.judged_at <= whi]
        wm = sum(1 for j in wk if not j.ok)
        weekly.append({"week_ending": whi.strftime("%Y-%m-%d"), "n": len(wk),
                       "value": None if not wk else (1 - wm / len(wk) if std["direction"] == "min" else wm / len(wk))})
    miss_ids = sorted(o.job_id for o, j in in_win if not j.ok)
    return {
        "standard": code, "name": std["name"], "definition": std["definition"], "owner": std["owner"],
        "direction": std["direction"], "target": std["target"],
        "window": {"days": win, "from": lo.strftime("%Y-%m-%dT%H:%M:%SZ"), "to": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "n": n, "misses": misses, "value": value, "miss_rate": miss_rate,
        "allowed_miss_rate": allowed, "budget_used": budget_used, "budget_remaining": remaining,
        "burn_window_days": burn_win, "burn_n": bn, "burn_misses": bmiss, "burn_rate": burn,
        "rag": rag, "rag_rule": rag_cfg, "weekly": weekly, "sample_miss_job_ids": miss_ids[:8],
    }


def enabled_standards(sources: Set[str], cfg: dict) -> List[str]:
    return [c for c in cfg["standards"] if REQUIRES[c] <= sources]
