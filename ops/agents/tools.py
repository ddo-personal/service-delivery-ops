"""Tools available to the Analysis agent.

Each tool computes its numbers in code from the replica (fed only by the simulators' APIs),
registers every number as a fact, and returns compact JSON where numbers appear as
{"fact": "F12", "display": "21.4%"}. The model selects, explains and phrases these facts; it never
computes a number itself (Rule 3). Identifiers a tool returns (job, Pro, region ids, slice values)
are remembered so the verifier can tell a real identifier from a made-up one.
"""

import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ops.engine import DIMENSIONS, Engine
from ops.facts import FactRegistry
from ops.monitoring import best_split, weekly_series
from ops.stats import binom_sf

TS = "%Y-%m-%dT%H:%M:%SZ"
_DIM_PARAM = {"region": "region_id", "service_type": "service_type", "vertical": "vertical",
              "pro_id": "pro_id", "delivery_model": "delivery_model"}
DONE = {"completed", "paid"}
HELD = {"claimed", "in_progress", "completed", "paid"}


class ToolError(Exception):
    """Bad tool input: returned to the model as an is_error tool_result."""


class ToolContext:
    def __init__(self, engine: Engine, registry: Optional[FactRegistry] = None):
        self.engine = engine
        self.reg = registry or FactRegistry()
        self.known_terms: set = set()      # identifiers / slice values returned by tools

    def note(self, *terms):
        for t in terms:
            if t:
                self.known_terms.add(str(t))
        return terms[0] if terms else None


# ------------------------------------------------------------------ helpers
def _win(eng: Engine, days: Optional[int] = None) -> Tuple[int, datetime, datetime]:
    win = int(days or eng.std_cfg["window_days"])
    win = max(7, min(win, 84))
    return win, eng.now - timedelta(days=win), eng.now


def _src(eng: Engine, endpoint: str, query: dict, computation: str, service: str = "marketplace") -> dict:
    return {"service": service, "endpoint": endpoint, "query": query, "as_of": eng.now.strftime(TS),
            "computation": computation}


def _need_standard(eng: Engine, code: str):
    if code not in eng.standards():
        raise ToolError(f"standard {code} is not available (its data source may be down); available: {eng.standards()}")


def _need_dim(dim: str, allow_all: bool = False):
    ok = list(DIMENSIONS) + (["all"] if allow_all else [])
    if dim not in ok:
        raise ToolError(f"dimension must be one of {ok}")


def _rows(eng: Engine, code: str, lo: datetime, hi: datetime, dim: Optional[str] = None, val: Optional[str] = None):
    out = []
    for o, j in eng.judged(code):
        if lo < j.judged_at <= hi and (dim in (None, "all") or eng.dim_value(o, j, dim) == val):
            out.append((o, j))
    return out


def _check_slice(eng: Engine, code: str, dim: str, val: str, lo, hi):
    if dim == "all":
        return
    vals = {eng.dim_value(o, j, dim) for o, j in _rows(eng, code, lo, hi)}
    if val not in vals:
        sample = sorted(v for v in vals if v)[:20]
        raise ToolError(f"no judged {code} jobs with {dim}={val} in the window; values seen include {sample}")


def _window_ref(reg: FactRegistry, lo: datetime, hi: datetime, win: int, src: dict) -> dict:
    return {"from": reg.ref(lo.strftime(TS), "date", "window start", src),
            "to": reg.ref(hi.strftime(TS), "date", "window end (data as of)", src),
            "days": reg.ref(win, "count", "window length in days", src)}


def _rate(m, n):
    return m / n if n else None


def _q(dim, val, **kw):
    q = dict(kw)
    if dim not in (None, "all"):
        q[_DIM_PARAM[dim]] = val
    return q


def _parse_date(s: Optional[str]) -> Optional[date]:
    return date.fromisoformat(s[:10]) if s else None


# ------------------------------------------------------------------ tools
def get_standard_status(ctx: ToolContext, standard: str) -> Dict:
    """Current rolling-window status of one standard: value vs target, error budget, burn, RAG."""
    eng, reg = ctx.engine, ctx.reg
    _need_standard(eng, standard)
    s = eng.status(standard)
    src = _src(eng, "GET /v1/jobs + GET /v1/events", {"window_days": s["window"]["days"]},
               f"standard status {standard}, rolling {s['window']['days']}d")
    lab = f"{standard} {s['name']}"
    return {
        "standard": standard, "name": s["name"], "definition": s["definition"], "owner": s["owner"],
        "direction": "at least" if s["direction"] == "min" else "at most",
        "window": _window_ref(reg, eng.now - timedelta(days=s["window"]["days"]), eng.now, s["window"]["days"], src),
        "value": reg.ref(s["value"], "rate", f"{lab}, value (rolling window)", src, s["sample_miss_job_ids"]),
        "target": reg.ref(s["target"], "rate", f"{lab}, target", src),
        "jobs_judged": reg.ref(s["n"], "count", f"{lab}, jobs judged in window", src),
        "misses": reg.ref(s["misses"], "count", f"{lab}, misses in window", src, s["sample_miss_job_ids"]),
        "error_budget_remaining": reg.ref(s["budget_remaining"], "rate", f"{lab}, error budget remaining", src),
        "burn_rate_7d": reg.ref(s["burn_rate"], "multiple", f"{lab}, 7-day burn rate (1.00× = on budget)", src),
        "rag": reg.ref(s["rag"], "text", f"{lab}, RAG status", src),
        "sample_miss_job_ids": [ctx.note(x) for x in s["sample_miss_job_ids"]],
    }


def compare_slices(ctx: ToolContext, standard: str, dimension: str, window_days: Optional[int] = None,
                   max_slices: int = 10) -> Dict:
    """Miss rate of `standard` for every value of `dimension` in the window, vs all other jobs."""
    eng, reg = ctx.engine, ctx.reg
    _need_standard(eng, standard)
    _need_dim(dimension)
    max_slices = max(1, min(int(max_slices or 10), 25))
    std = eng.std_cfg["standards"][standard]
    win, lo, now = _win(eng, window_days)
    rows = _rows(eng, standard, lo, now)
    groups = defaultdict(list)
    for o, j in rows:
        v = eng.dim_value(o, j, dimension)
        if v is not None:
            groups[v].append((o, j))
    tn = sum(len(g) for g in groups.values())
    tm = sum(1 for g in groups.values() for _, j in g if not j.ok)
    src = _src(eng, "GET /v1/jobs + GET /v1/events",
               {"scheduled_from": lo.date().isoformat(), "scheduled_to": now.date().isoformat()},
               f"compare_slices({standard}, {dimension}, {win}d)")
    label = f"{standard} miss rate"
    out = {
        "standard": standard, "standard_name": std["name"], "definition": std["definition"],
        "miss_means": "the job did not meet the standard",
        "dimension": dimension, "window": _window_ref(reg, lo, now, win, src),
        "overall": {"jobs": reg.ref(tn, "count", f"{standard} judged jobs, all", src),
                    "miss_rate": reg.ref(_rate(tm, tn), "rate", f"{label}, all", src)},
        "slices": [],
    }
    table = []
    for val, g in groups.items():
        n, m = len(g), sum(1 for _, j in g if not j.ok)
        rn, rm = tn - n, tm - m
        rate, rest = m / n, _rate(rm, rn)
        ratio = (rate / rest) if rest else None
        p = binom_sf(m, n, rest) if rest else None
        table.append((val, n, m, rate, rest, ratio, p, g))
    table.sort(key=lambda t: (-(t[5] or 0), t[0]))
    for val, n, m, rate, rest, ratio, p, g in table[:max_slices]:
        ctx.note(val)
        s = {**src, "query": {**src["query"], _DIM_PARAM[dimension]: val}}
        samples = sorted(o.job_id for o, j in g if not j.ok)[:5]
        ctx.note(*samples)
        out["slices"].append({
            "slice": val,
            "jobs": reg.ref(n, "count", f"{standard} judged jobs, {dimension}={val}", s),
            "misses": reg.ref(m, "count", f"{standard} misses, {dimension}={val}", s, samples),
            "miss_rate": reg.ref(rate, "rate", f"{label}, {dimension}={val}", s, samples),
            "rest_miss_rate": reg.ref(rest, "rate", f"{label}, {dimension}!={val}", s),
            "ratio_vs_rest": reg.ref(ratio, "ratio", f"{label} ratio {dimension}={val} vs rest", s),
            "p_value": reg.ref(p, "p_value", f"one-sided binomial p, {dimension}={val}", s),
            "sample_job_ids": samples,
        })
    out["slices_shown"] = reg.ref(len(out["slices"]), "count", f"slices shown, {dimension}", src)
    out["slices_total"] = reg.ref(len(table), "count", f"slices with judged jobs, {dimension}", src)
    return out


def get_trend(ctx: ToolContext, standard: str, dimension: str = "all", slice: str = "all", weeks: int = 13) -> Dict:
    """Weekly miss rate for a standard (optionally one slice), plus the best two-segment change point."""
    eng, reg = ctx.engine, ctx.reg
    _need_standard(eng, standard)
    _need_dim(dimension, allow_all=True)
    weeks = max(4, min(int(weeks or 13), 16))
    _, lo, now = _win(eng, 7 * weeks)
    _check_slice(eng, standard, dimension, slice, lo, now)
    dim = None if dimension == "all" else dimension
    series = weekly_series(eng, standard, dim, slice if dim else None, weeks)
    sl = "all jobs" if not dim else f"{dimension}={slice}"
    ctx.note(slice)
    src = _src(eng, "GET /v1/jobs + GET /v1/events", _q(dim, slice, weeks=weeks),
               f"weekly {standard} miss rate, {sl}, weeks ending at as_of")
    out = {"standard": standard, "slice": sl, "weeks": []}
    for w in series:
        out["weeks"].append({
            "week_start": reg.ref(w["week_start"], "date", f"week start ({standard}, {sl})", src),
            "jobs": reg.ref(w["n"], "count", f"{standard} judged jobs, week of {w['week_start']}, {sl}", src),
            "miss_rate": reg.ref(_rate(w["misses"], w["n"]), "rate",
                                 f"{standard} miss rate, week of {w['week_start']}, {sl}", src),
        })
    sp = best_split(series, eng.det_cfg["level_shift"]["min_side_weeks"], 1)
    if sp:
        out["change_point"] = {
            "method": "two-segment split minimising weighted squared error over weekly miss rates",
            "onset_week_start": reg.ref(sp["onset_week_start"], "date", f"change-point onset week, {standard}, {sl}", src),
            "miss_rate_before": reg.ref(sp["before_rate"], "rate", f"{standard} miss rate before onset, {sl}", src),
            "miss_rate_after": reg.ref(sp["after_rate"], "rate", f"{standard} miss rate from onset, {sl}", src),
            "ratio_after_vs_before": reg.ref(sp["ratio"], "ratio", f"{standard} after/before ratio, {sl}", src),
            "p_value": reg.ref(sp["p_value"], "p_value", f"one-sided binomial p, after vs before, {sl}", src),
        }
    else:
        out["change_point"] = None
    return out


def get_mix_adjusted(ctx: ToolContext, standard: str, dimension: str, slice: str, by: str) -> Dict:
    """Is a slice's high miss rate explained by its mix (e.g. of service types)? Direct
    standardisation: the slice's expected miss rate if each `by` group missed at the rate the
    rest of the fleet has for that group."""
    eng, reg = ctx.engine, ctx.reg
    _need_standard(eng, standard)
    _need_dim(dimension)
    _need_dim(by)
    if by == dimension:
        raise ToolError("`by` must differ from `dimension`")
    win, lo, now = _win(eng)
    _check_slice(eng, standard, dimension, slice, lo, now)
    ctx.note(slice)
    rows = _rows(eng, standard, lo, now)
    ins = [(o, j) for o, j in rows if eng.dim_value(o, j, dimension) == slice]
    rest = [(o, j) for o, j in rows if eng.dim_value(o, j, dimension) != slice]
    def by_group(rs):
        g = defaultdict(lambda: [0, 0])
        for o, j in rs:
            k = eng.dim_value(o, j, by)
            g[k][0] += 1
            g[k][1] += 0 if j.ok else 1
        return g
    gi, gr = by_group(ins), by_group(rest)
    n_in, m_in = len(ins), sum(1 for _, j in ins if not j.ok)
    n_r = len(rest)
    overall_rest = _rate(sum(v[1] for v in gr.values()), n_r)
    expected_misses = 0.0
    for k, (n, _) in gi.items():
        rk = _rate(gr[k][1], gr[k][0]) if gr.get(k) and gr[k][0] else overall_rest
        expected_misses += n * (rk or 0.0)
    exp_rate = _rate(expected_misses, n_in)
    obs_rate = _rate(m_in, n_in)
    src = _src(eng, "GET /v1/jobs + GET /v1/events", _q(dimension, slice, window_days=win),
               f"direct standardisation of {standard} by {by}, {dimension}={slice} vs rest")
    lab = f"{standard}, {dimension}={slice}"
    out = {
        "standard": standard, "slice": f"{dimension}={slice}", "adjusted_by": by,
        "observed_miss_rate": reg.ref(obs_rate, "rate", f"{lab}, observed miss rate", src),
        "expected_miss_rate_given_mix": reg.ref(exp_rate, "rate",
                                                f"{lab}, expected miss rate given its {by} mix at the rest's rates", src),
        "rest_miss_rate": reg.ref(overall_rest, "rate", f"{standard}, {dimension}!={slice}, miss rate", src),
        "observed_vs_expected": reg.ref(_rate(obs_rate, exp_rate) if exp_rate else None, "ratio",
                                        f"{lab}, observed / mix-expected", src),
        "observed_vs_rest": reg.ref(_rate(obs_rate, overall_rest) if overall_rest else None, "ratio",
                                    f"{lab}, observed / rest", src),
        "p_value_vs_expected": reg.ref(binom_sf(m_in, n_in, exp_rate) if exp_rate else None, "p_value",
                                       f"{lab}, one-sided binomial p vs mix-expected rate", src),
        "how_to_read": ("observed_vs_expected near 1 means the slice's mix explains the gap; well above 1 means "
                        "the slice under-performs even within the same groups"),
        "groups": [],
    }
    for k in sorted(set(gi) | set(gr), key=lambda k: -gi.get(k, [0])[0]):
        ctx.note(k)
        ni, mi = gi.get(k, [0, 0])
        nr, mr = gr.get(k, [0, 0])
        out["groups"].append({
            by: k,
            "share_of_slice_jobs": reg.ref(_rate(ni, n_in), "rate", f"{lab}, share of jobs with {by}={k}", src),
            "share_of_rest_jobs": reg.ref(_rate(nr, n_r), "rate", f"{standard}, rest, share of jobs with {by}={k}", src),
            "slice_miss_rate": reg.ref(_rate(mi, ni), "rate", f"{lab}, miss rate for {by}={k}", src),
            "rest_miss_rate": reg.ref(_rate(mr, nr), "rate", f"{standard}, rest, miss rate for {by}={k}", src),
        })
    return out


def get_pro_profile(ctx: ToolContext, pro_id: str) -> Dict:
    """One Pro: profile, workload vs stated capacity, drop rate vs fleet, recent outcomes."""
    eng, reg = ctx.engine, ctx.reg
    r = eng.replica
    p = r.pros.get(pro_id)
    if not p:
        raise ToolError(f"unknown pro_id {pro_id}")
    ctx.note(pro_id, *p["service_areas"], p["home_region_id"], p["delivery_model"])
    win, lo, now = _win(eng)
    src = _src(eng, f"GET /v1/pros/{pro_id} + GET /v1/jobs?pro_id={pro_id}", {"window_days": win},
               f"Pro profile {pro_id}, {win}d")
    # workload: jobs this Pro holds or did, by scheduled date, in the window
    per_day = Counter()
    for j in r.jobs.values():
        if j.get("pro_id") == pro_id and j["status"] in HELD:
            d = _parse_date(j["scheduled_date"])
            if lo.date() < d <= now.date():
                per_day[d] += 1
    cap = p["stated_capacity_per_day"]
    days = len(per_day)
    over = sum(1 for v in per_day.values() if v > cap)
    # outcomes attributed to this Pro
    def pro_rate(code):
        if code not in eng.standards():
            return None, None, None, []
        rows = _rows(eng, code, lo, now)
        mine = [(o, j) for o, j in rows if j.pro_id == pro_id]
        fleet_n, fleet_m = len(rows), sum(1 for _, j in rows if not j.ok)
        n, m = len(mine), sum(1 for _, j in mine if not j.ok)
        return (n, _rate(m, n), _rate(fleet_m, fleet_n),
                sorted(o.job_id for o, j in mine if not j.ok)[:5], m)
    out = {
        "pro_id": pro_id, "home_region_id": p["home_region_id"], "service_areas": p["service_areas"],
        "skills": p["skills"], "delivery_model": p["delivery_model"],
        "crew_size": reg.ref(p["crew_size"], "count", f"{pro_id} crew size", src),
        "stated_capacity_per_day": reg.ref(cap, "count", f"{pro_id} stated capacity (jobs/day)", src),
        "onboarded_at": reg.ref(p["onboarded_at"], "date", f"{pro_id} onboarded", src),
        "churned_at": reg.ref(p["churned_at"], "date", f"{pro_id} churned", src) if p.get("churned_at") else None,
        "workload_window": {
            "days_with_jobs": reg.ref(days, "count", f"{pro_id} days with jobs, {win}d", src),
            "mean_jobs_per_working_day": reg.ref(_rate(sum(per_day.values()), days), "number",
                                                 f"{pro_id} mean jobs per working day, {win}d", src),
            "max_jobs_in_a_day": reg.ref(max(per_day.values()) if per_day else 0, "count",
                                         f"{pro_id} max jobs in one day, {win}d", src),
            "days_over_stated_capacity": reg.ref(over, "count", f"{pro_id} days booked above stated capacity, {win}d", src),
            "share_of_days_over_capacity": reg.ref(_rate(over, days), "rate",
                                                   f"{pro_id} share of working days above stated capacity", src),
        },
        "outcomes_window": {},
    }
    for code, what in (("S3", "drop rate"), ("S2", "late rate (weather-excused jobs count as on time)"),
                       ("S5", "quality complaint rate")):
        res = pro_rate(code)
        if res[0] is None:
            continue
        n, rate, fleet, samples, m = res
        ctx.note(*samples)
        ps = {**src, "endpoint": src["endpoint"] + " + GET /v1/events"}
        out["outcomes_window"][code] = {
            "measure": what,
            "jobs_judged": reg.ref(n, "count", f"{pro_id} {code} judged jobs, {win}d", ps),
            "rate": reg.ref(rate, "rate", f"{pro_id} {code} {what}, {win}d", ps, samples),
            "fleet_rate": reg.ref(fleet, "rate", f"fleet {code} {what}, {win}d", ps),
            "p_value_vs_fleet": reg.ref(binom_sf(m, n, fleet) if n and fleet else None, "p_value",
                                        f"{pro_id} {code} one-sided binomial p vs fleet", ps),
            "sample_miss_job_ids": samples,
        }
    return out


def get_region_capacity(ctx: ToolContext, region_id: str, weeks: int = 8) -> Dict:
    """Supply vs demand in a region by week: active Pros, jobs, jobs per Pro, Pros lost; plus open
    slots vs unclaimed jobs over the next few days (dispatch API)."""
    eng, reg = ctx.engine, ctx.reg
    r = eng.replica
    if region_id not in r.regions:
        raise ToolError(f"unknown region_id {region_id}; regions: {sorted(r.regions)}")
    ctx.note(region_id, *r.regions[region_id].get("neighbors", []))
    weeks = max(4, min(int(weeks or 8), 16))
    now = eng.now
    src = _src(eng, f"GET /v1/pros + GET /v1/jobs?region_id={region_id}", {"region_id": region_id, "weeks": weeks},
               f"weekly supply/demand, region {region_id}")
    serving = [p for p in r.pros.values() if region_id in p["service_areas"]]
    s1 = _rows(eng, "S1", now - timedelta(days=7 * weeks), now) if "S1" in eng.standards() else []
    out = {"region_id": region_id, "name": r.regions[region_id].get("name"),
           "neighbors": r.regions[region_id].get("neighbors", []), "weeks": []}
    for k in range(weeks - 1, -1, -1):
        hi = now - timedelta(days=7 * k)
        wlo = hi - timedelta(days=7)
        active = [p for p in serving if _parse_date(p["onboarded_at"]) <= hi.date()
                  and (not p.get("churned_at") or _parse_date(p["churned_at"]) > wlo.date())]
        cap = sum(p["stated_capacity_per_day"] for p in active)
        demand = sum(1 for j in r.jobs.values() if j["region_id"] == region_id
                     and wlo.date() < _parse_date(j["original_scheduled_date"]) <= hi.date())
        s1w = [(o, j) for o, j in s1 if o.region_id == region_id and wlo < j.judged_at <= hi]
        wk = wlo.strftime("%Y-%m-%d")
        out["weeks"].append({
            "week_start": reg.ref(wk, "date", f"week start (region {region_id})", src),
            "active_pros": reg.ref(len(active), "count", f"{region_id} active Pros, week of {wk}", src),
            "stated_daily_capacity": reg.ref(cap, "count", f"{region_id} total stated daily capacity of active Pros, week of {wk}", src),
            "jobs_scheduled": reg.ref(demand, "count", f"{region_id} jobs scheduled, week of {wk}", src),
            "jobs_per_active_pro": reg.ref(_rate(demand, len(active)), "number",
                                           f"{region_id} jobs per active Pro, week of {wk}", src),
            "S1_miss_rate": reg.ref(_rate(sum(1 for _, j in s1w if not j.ok), len(s1w)), "rate",
                                    f"{region_id} S1 miss rate (unclaimed at cutoff), week of {wk}", src) if s1 else None,
        })
    lost = sorted((p for p in serving if p.get("churned_at")
                   and _parse_date(p["churned_at"]) > (now - timedelta(days=7 * weeks)).date()),
                  key=lambda p: p["churned_at"])
    out["pros_lost"] = {"count": reg.ref(len(lost), "count", f"{region_id} Pros churned in last {weeks} weeks", src),
                        "pros": [{"pro_id": ctx.note(p["pro_id"]),
                                  "churned_at": reg.ref(p["churned_at"], "date", f"{p['pro_id']} churned", src),
                                  "stated_capacity_per_day": reg.ref(p["stated_capacity_per_day"], "count",
                                                                     f"{p['pro_id']} stated capacity", src)}
                                 for p in lost]}
    if "dispatch" in eng.sources:
        slots = r.extra.get("open_slots", {})
        dsrc = _src(eng, "GET /v1/availability?date&region_id", {"region_id": region_id},
                    "open slots of Pros serving region, next days", service="dispatch")
        ahead = []
        for d in sorted({d for _, d in slots}):
            if d <= now.date().isoformat():
                continue
            open_slots = sum(v for (pid, dd), v in slots.items() if dd == d and pid in {p["pro_id"] for p in serving})
            unclaimed = sum(1 for j in r.jobs.values() if j["region_id"] == region_id and j["scheduled_date"] == d
                            and j["status"] in ("requested", "priced", "offered"))
            ahead.append({"date": reg.ref(d, "date", "date", dsrc),
                          "open_slots": reg.ref(open_slots, "count", f"{region_id} open slots on {d}", dsrc),
                          "unclaimed_jobs": reg.ref(unclaimed, "count", f"{region_id} unclaimed jobs on {d}", dsrc)})
        out["next_days"] = ahead
    return out


def get_weather(ctx: ToolContext, region_id: str) -> Dict:
    """Observed severe-weather days in the window, jobs excused by them, and severe days forecast."""
    eng, reg = ctx.engine, ctx.reg
    if "weather" not in eng.sources:
        raise ToolError("weather API is currently unavailable")
    r = eng.replica
    if region_id not in r.regions:
        raise ToolError(f"unknown region_id {region_id}")
    ctx.note(region_id)
    win, lo, now = _win(eng)
    src = _src(eng, "GET /v1/history + GET /v1/alerts", {"region_id": region_id, "from": lo.date().isoformat(),
                                                         "to": now.date().isoformat()},
               f"severe-alert days, {win}d", service="weather")
    severe = sorted(d for (rg, d) in r.extra.get("severe_days", set())
                    if rg == region_id and lo.date().isoformat() < d <= now.date().isoformat())
    all_reg = defaultdict(int)
    for (rg, d) in r.extra.get("severe_days", set()):
        if lo.date().isoformat() < d <= now.date().isoformat():
            all_reg[rg] += 1
    fc = sorted(d for (rg, d) in r.extra.get("severe_forecast", set()) if rg == region_id)
    out = {"region_id": region_id,
           "severe_days_in_window": reg.ref(len(severe), "count", f"{region_id} severe-alert days, {win}d", src),
           "severe_dates": [reg.ref(d, "date", f"{region_id} severe-alert day", src) for d in severe],
           "fleet_mean_severe_days_per_region": reg.ref(_rate(sum(all_reg.values()), len(r.regions)), "number",
                                                        f"mean severe-alert days per region, {win}d", src),
           "severe_days_forecast": [reg.ref(d, "date", f"{region_id} severe alert forecast", src) for d in fc],
           "note": "S2, S4 and NS excuse misses on severe-alert days in the job's region (config weather_excusal)."}
    for code in ("S2", "S4"):
        if code in eng.standards():
            rows = _rows(eng, code, lo, now, "region", region_id)
            exc = [o.job_id for o, j in rows if o.excused]
            out[f"{code}_jobs_excused"] = reg.ref(len(exc), "count", f"{region_id} {code} jobs excused by weather, {win}d",
                                                  src, exc[:5])
            out[f"{code}_jobs_judged"] = reg.ref(len(rows), "count", f"{region_id} {code} judged jobs, {win}d", src)
    return out


def get_complaints(ctx: ToolContext, dimension: str, slice: str) -> Dict:
    """Support tickets for completed jobs in a slice vs the rest, by category (CRM API)."""
    eng, reg = ctx.engine, ctx.reg
    if "crm" not in eng.sources:
        raise ToolError("CRM API is currently unavailable")
    _need_dim(dimension)
    r = eng.replica
    win, lo, now = _win(eng)
    ctx.note(slice)
    tickets = r.extra.get("tickets", {})
    by_job = defaultdict(list)
    for t in tickets.values():
        by_job[t["job_id"]].append(t)
    outs = eng.outcomes()
    def in_slice(o):
        if dimension == "pro_id":
            return o.completing_pro == slice
        if dimension == "delivery_model":
            p = r.pros.get(o.completing_pro or "")
            return bool(p) and p["delivery_model"] == slice
        return {"region": o.region_id, "service_type": o.service_type, "vertical": o.vertical}[dimension] == slice
    done = [o for o in outs.values() if o.completed_at and lo < o.completed_at <= now]
    ins = [o for o in done if in_slice(o)]
    rest = [o for o in done if not in_slice(o)]
    if not ins:
        raise ToolError(f"no completed jobs with {dimension}={slice} in the window")
    src = _src(eng, "GET /v1/tickets + GET /v1/jobs", _q(dimension, slice, window_days=win),
               f"tickets per completed job, {dimension}={slice} vs rest", service="crm")
    def cats(group):
        c = Counter()
        for o in group:
            for t in by_job.get(o.job_id, []):
                c[t["category"]] += 1
        return c
    ci, cr = cats(ins), cats(rest)
    out = {"slice": f"{dimension}={slice}", "window": _window_ref(reg, lo, now, win, src),
           "completed_jobs": reg.ref(len(ins), "count", f"completed jobs, {dimension}={slice}, {win}d", src),
           "categories": []}
    for cat in sorted(set(ci) | set(cr)):
        ctx.note(cat)
        samples = sorted({o.job_id for o in ins for t in by_job.get(o.job_id, []) if t["category"] == cat})[:5]
        ctx.note(*samples)
        out["categories"].append({
            "category": cat,
            "tickets": reg.ref(ci[cat], "count", f"{cat} tickets, {dimension}={slice}", src, samples),
            "per_completed_job": reg.ref(_rate(ci[cat], len(ins)), "rate", f"{cat} tickets per completed job, {dimension}={slice}", src, samples),
            "rest_per_completed_job": reg.ref(_rate(cr[cat], len(rest)), "rate", f"{cat} tickets per completed job, rest", src),
        })
    return out


def get_service_economics(ctx: ToolContext) -> Dict:
    """Per service type in the window: Pro payout per standard hour, payout share of price,
    time from offer to claim, and S1 miss rate (jobs unclaimed at the cutoff)."""
    eng, reg = ctx.engine, ctx.reg
    r = eng.replica
    win, lo, now = _win(eng)
    src = _src(eng, "GET /v1/service-types + GET /v1/jobs + GET /v1/events",
               {"requested_from": lo.date().isoformat(), "requested_to": now.date().isoformat()},
               f"service-type economics, jobs requested in last {win}d")
    groups = defaultdict(list)
    for j in r.jobs.values():
        t = datetime.strptime(j["requested_at"], TS)
        if lo < t <= now:
            groups[j["service_type"]].append(j)
    s1 = defaultdict(lambda: [0, 0])
    if "S1" in eng.standards():
        for o, jd in _rows(eng, "S1", lo, now):
            s1[o.service_type][0] += 1
            s1[o.service_type][1] += 0 if jd.ok else 1
    all_pph = []
    rows = []
    for st, jobs in groups.items():
        dur = r.service_types.get(st, {}).get("standard_duration_hours")
        pph = [j["pro_payout"] / dur for j in jobs] if dur else []
        all_pph += pph
        share = [j["pro_payout"] / j["quoted_price"] for j in jobs if j["quoted_price"]]
        waits = []
        for j in jobs:
            evs = r.events.get(j["job_id"], [])
            off = next((e["ts"] for e in evs if e["type"] == "offered"), None)
            cl = next((e["ts"] for e in evs if e["type"] == "claimed"), None)
            if off and cl:
                waits.append((datetime.strptime(cl, TS) - datetime.strptime(off, TS)).total_seconds() / 3600)
        rows.append((st, jobs, dur, pph, share, waits))
    fleet_pph = statistics.median(all_pph) if all_pph else None
    out = {"window": _window_ref(reg, lo, now, win, src), "fleet_median_payout_per_hour": reg.ref(fleet_pph, "usd",
                                                                       "median Pro payout per standard hour, all services", src),
           "service_types": []}
    for st, jobs, dur, pph, share, waits in sorted(rows):
        ctx.note(st)
        s = {**src, "query": {**src["query"], "service_type": st}}
        n1, m1 = s1.get(st, [0, 0])
        out["service_types"].append({
            "service_type": st,
            "jobs_requested": reg.ref(len(jobs), "count", f"{st} jobs requested, {win}d", s),
            "median_payout_per_standard_hour": reg.ref(statistics.median(pph) if pph else None, "usd",
                                                       f"{st} median Pro payout per standard hour", s),
            "payout_per_hour_vs_fleet": reg.ref((statistics.median(pph) / fleet_pph) if pph and fleet_pph else None,
                                                "multiple", f"{st} payout per hour / fleet median", s),
            "median_payout_share_of_price": reg.ref(statistics.median(share) if share else None, "rate",
                                                    f"{st} median Pro payout share of quoted price", s),
            "median_hours_offer_to_claim": reg.ref(statistics.median(waits) if waits else None, "hours",
                                                   f"{st} median hours from offer to claim", s),
            "S1_miss_rate": reg.ref(_rate(m1, n1), "rate", f"{st} S1 miss rate (unclaimed at cutoff), {win}d", s),
        })
    return out


def get_retention_impact(ctx: ToolContext, dimension: str, slice: str) -> Dict:
    """Observational: churn of customers who had a failed job (north-star miss) in the slice vs
    customers whose jobs all met the standard. Not causal; there is no randomised comparison."""
    eng, reg = ctx.engine, ctx.reg
    code = "NS" if "NS" in eng.standards() else "S1"
    _need_dim(dimension, allow_all=True)
    r = eng.replica
    win, lo, now = _win(eng, 56)
    rows = _rows(eng, code, lo, now, None if dimension == "all" else dimension, slice)
    if not rows:
        raise ToolError(f"no judged {code} jobs for {dimension}={slice}")
    ctx.note(slice)
    first_fail, seen = {}, {}
    for o, j in sorted(rows, key=lambda t: t[1].judged_at):
        seen.setdefault(o.customer_id, j.judged_at)
        if not j.ok:
            first_fail.setdefault(o.customer_id, j.judged_at)
    def churned_after(cid, t):
        c = r.customers.get(cid)
        if not c or not c.get("churned_at"):
            return False
        ct = datetime.strptime(c["churned_at"], TS)
        return t <= ct <= now
    failed = list(first_fail)
    ok = [c for c in seen if c not in first_fail]
    fc = sum(churned_after(c, first_fail[c]) for c in failed)
    oc = sum(churned_after(c, seen[c]) for c in ok)
    src = _src(eng, "GET /v1/customers + GET /v1/jobs + GET /v1/events", _q(dimension, slice, window_days=win),
               f"customer churn after a {code} miss vs no miss, {win}d (observational)")
    sl = "all" if dimension == "all" else f"{dimension}={slice}"
    fr, orr = _rate(fc, len(failed)), _rate(oc, len(ok))
    samples = sorted(c for c in failed if churned_after(c, first_fail[c]))[:5]
    ctx.note(*samples)
    return {"standard_used": code, "slice": sl, "evidence_type": "observational",
            "customers_with_a_failed_job": reg.ref(len(failed), "count", f"customers with a {code} miss, {sl}", src),
            "churned_after_failure": reg.ref(fc, "count", f"customers churned after a {code} miss, {sl}", src, samples),
            "churn_rate_after_failure": reg.ref(fr, "rate", f"churn rate after a {code} miss, {sl}", src, samples),
            "customers_without_failure": reg.ref(len(ok), "count", f"customers with no {code} miss, {sl}", src),
            "churn_rate_without_failure": reg.ref(orr, "rate", f"churn rate, customers with no {code} miss, {sl}", src),
            "churn_ratio": reg.ref(_rate(fr, orr) if orr else None, "ratio", f"churn ratio failed vs not, {sl}", src),
            "p_value": reg.ref(binom_sf(fc, len(failed), orr) if orr and failed else None, "p_value",
                               f"one-sided binomial p, churn after failure vs no failure, {sl}", src),
            "caveat": "Observational association. Customers with failed jobs may differ in other ways."}


def sample_jobs(ctx: ToolContext, standard: str, dimension: str, slice: str, misses_only: bool = True,
                limit: int = 5) -> Dict:
    """Job-level detail (event timelines) for a few judged jobs in a slice, to see what happened."""
    eng, reg = ctx.engine, ctx.reg
    _need_standard(eng, standard)
    _need_dim(dimension, allow_all=True)
    limit = max(1, min(int(limit or 5), 8))
    win, lo, now = _win(eng)
    rows = _rows(eng, standard, lo, now, None if dimension == "all" else dimension, slice)
    if misses_only:
        rows = [(o, j) for o, j in rows if not j.ok]
    rows.sort(key=lambda t: t[0].job_id)
    picked = rows[:: max(1, len(rows) // limit)][:limit] if rows else []
    r = eng.replica
    src = _src(eng, "GET /v1/jobs/{id} + GET /v1/jobs/{id}/events", _q(dimension, slice), f"sample of {standard} jobs")
    jobs = []
    for o, j in picked:
        job = r.jobs[o.job_id]
        ctx.note(o.job_id, job.get("pro_id"), job["region_id"], job["service_type"], *o.dropped_by)
        jobs.append({
            "job_id": o.job_id, "met_standard": j.ok, "region_id": job["region_id"], "service_type": job["service_type"],
            "status": job["status"], "pro_id": job.get("pro_id"), "promised_date": o.promised_date.isoformat(),
            "dropped_by": o.dropped_by,
            "timeline": [{k: v for k, v in e.items() if v is not None and k in ("ts", "type", "pro_id", "reason",
                                                                                "cancelled_by", "initiated_by", "to_date")}
                         for e in sorted(r.events.get(o.job_id, []), key=lambda e: e["ts"])],
        })
    return {"standard": standard, "slice": "all" if dimension == "all" else f"{dimension}={slice}",
            "matching_jobs": reg.ref(len(rows), "count", f"{standard} {'misses' if misses_only else 'jobs'} in slice, {win}d",
                                     src, [x["job_id"] for x in jobs]),
            "jobs": jobs,
            "note": "Timelines are evidence to read, not numbers to quote: cite facts for any number."}


# ------------------------------------------------------------------ schemas (sent to the model)
_STD = {"type": "string", "description": "Standard code: S1, S2, S3, S4, S5 or NS"}
_DIM = {"type": "string", "enum": list(DIMENSIONS)}
_DIM_ALL = {"type": "string", "enum": list(DIMENSIONS) + ["all"]}


def _obj(props: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props),
            "additionalProperties": False}


TOOL_SPECS = {
    "get_standard_status": ("Current rolling-window status of one service standard: value, target, error budget "
                            "remaining, 7-day burn rate, RAG and owner.", _obj({"standard": _STD})),
    "compare_slices": ("Miss rate of a standard for every value of one dimension (region, pro_id, service_type, "
                       "vertical, delivery_model) vs all other jobs, with ratio and one-sided binomial p-value. "
                       "Use to locate where misses concentrate.",
                       _obj({"standard": _STD, "dimension": _DIM,
                             "window_days": {"type": "integer", "description": "Days back (7-84); 28 is the standard window"},
                             "max_slices": {"type": "integer", "description": "Max slices to return (1-25)"}})),
    "get_trend": ("Weekly miss rate of a standard for all jobs or one slice, plus the best two-segment change point "
                  "(onset week, before/after rates). Use to date when a problem started.",
                  _obj({"standard": _STD, "dimension": _DIM_ALL,
                        "slice": {"type": "string", "description": "Slice value, or 'all' when dimension is 'all'"},
                        "weeks": {"type": "integer", "description": "Weeks to show (4-16)"}})),
    "get_mix_adjusted": ("Tests whether a slice's high miss rate is explained by its mix: the slice's expected miss "
                         "rate if each group (e.g. each service_type) missed at the rest of the fleet's rate for that "
                         "group. Observed/expected near 1 means mix explains it.",
                         _obj({"standard": _STD, "dimension": _DIM, "slice": {"type": "string"},
                               "by": {**_DIM, "description": "Grouping to adjust for; must differ from dimension"}})),
    "get_pro_profile": ("One Pro: service areas, delivery model, stated capacity, workload vs capacity, and drop, "
                        "late and complaint rates vs fleet with p-values.",
                        _obj({"pro_id": {"type": "string"}})),
    "get_region_capacity": ("Weekly supply vs demand in one region: active Pros, their stated capacity, jobs "
                            "scheduled, jobs per Pro, S1 miss rate, Pros lost; and open slots vs unclaimed jobs over "
                            "the next days.",
                            _obj({"region_id": {"type": "string"},
                                  "weeks": {"type": "integer", "description": "Weeks to show (4-16)"}})),
    "get_weather": ("Severe-weather alert days observed in a region in the window (and the fleet average), jobs "
                    "excused by weather, and severe days forecast.", _obj({"region_id": {"type": "string"}})),
    "get_complaints": ("Support tickets per completed job by category for a slice vs the rest (CRM).",
                       _obj({"dimension": _DIM, "slice": {"type": "string"}})),
    "get_service_economics": ("Per service type: median Pro payout per standard hour (and vs fleet), payout share "
                              "of price, median hours from offer to claim, and S1 miss rate. Use when claim "
                              "problems may be about pay.", _obj({})),
    "get_retention_impact": ("Observational churn of customers after a failed job vs customers with none, for a "
                             "slice or 'all'. Use to size customer impact; it is not causal.",
                             _obj({"dimension": _DIM_ALL, "slice": {"type": "string"}})),
    "sample_jobs": ("Event timelines for a few judged jobs in a slice (misses only by default) to see what "
                    "happened to them.",
                    _obj({"standard": _STD, "dimension": _DIM_ALL, "slice": {"type": "string"},
                          "misses_only": {"type": "boolean"},
                          "limit": {"type": "integer", "description": "1-8"}})),
}

TOOLS = {
    "get_standard_status": get_standard_status, "compare_slices": compare_slices, "get_trend": get_trend,
    "get_mix_adjusted": get_mix_adjusted, "get_pro_profile": get_pro_profile,
    "get_region_capacity": get_region_capacity, "get_weather": get_weather, "get_complaints": get_complaints,
    "get_service_economics": get_service_economics, "get_retention_impact": get_retention_impact,
    "sample_jobs": sample_jobs,
}


def run_tool(ctx: ToolContext, name: str, args: dict) -> Dict:
    """Execute one tool under the replica lock. Raises ToolError for bad input."""
    if name not in TOOLS:
        raise ToolError(f"unknown tool {name}")
    schema = TOOL_SPECS[name][1]
    extra = set(args) - set(schema["properties"])
    if extra:
        raise ToolError(f"unexpected arguments {sorted(extra)}")
    with ctx.engine.replica.lock:
        return TOOLS[name](ctx, **args)
