"""How the simulated world responds to an executed action (simulator-side only).

When an approved action executes at simulated time `now`, only the affected job's not-yet-happened
future changes. The new branch is played out with the same physics as the generator (claim model,
Pro capacity, hidden drop / quality rates, weather) and the true effects in physics.TRUE_EFFECTS.
Customer-side behaviour already in the timeline (their own cancellations) is kept.

Approximations, documented: customer churn and pending customer reschedules in the original
future are not re-simulated; other jobs' bookings are taken from the original timeline.
Nothing here is served: the API returns only the immediate, observable result of an action.
"""

import random
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from simulators.world import physics as W

TS = "%Y-%m-%dT%H:%M:%SZ"
FAR = datetime(2100, 1, 1)
UNCLAIMED = {"requested", "priced", "offered"}


def iso(t: datetime) -> str:
    return t.strftime(TS)


def _t(s: str) -> datetime:
    return datetime.strptime(s, TS)


class World:
    """Read helpers over the store for one action's play-out."""

    def __init__(self, store, now: datetime, rng: random.Random):
        self.s, self.now, self.rng = store, now, rng
        self.latent = store.private.get("latent_pros", {})
        self.overrides = store.private.get("effective_capacity_overrides", {})
        self.effects = store.private.get("true_effects") or W.TRUE_EFFECTS
        self._booked: Dict[date, Counter] = {}

    def eff_capacity(self, pid: str, d: date) -> int:
        cap = self.s.pros[pid]["stated_capacity_per_day"]
        o = self.overrides.get(pid)
        if o and d >= date.fromisoformat(o["from"]):
            return int(cap * o["factor"] + 0.5)
        return cap

    def booked(self, d: date, exclude_job: str) -> Counter:
        """Jobs held per Pro on date d across the whole (current) timeline, excluding one job."""
        c = Counter()
        lo, hi = (d - timedelta(days=8)).isoformat(), (d + timedelta(days=1)).isoformat()
        for jid, j in self.s.jobs.items():
            if jid == exclude_job or not (lo <= j["original_scheduled_date"] <= hi):
                continue
            st = self.s.job_state(jid, FAR)
            if st and st["pro_id"] and st["scheduled_date"] == d.isoformat() and st["status"] != "cancelled":
                c[st["pro_id"]] += 1
        return c

    def active(self, pid: str, t: datetime) -> bool:
        p = self.s.pros[pid]
        return p["onboarded_at"] <= t.date().isoformat() and (not p.get("churned_at") or t < _t(p["churned_at"]))

    def eligible(self, job: dict, d: date, t: datetime, booked: Counter, exclude=()) -> List[Tuple[str, int]]:
        out = []
        for pid, p in self.s.pros.items():
            if pid in exclude or job["region_id"] not in p["service_areas"] or job["service_type"] not in p["skills"]:
                continue
            day = self.s.pro_days.get((pid, d.isoformat()))
            if not day or not day["available"] or not self.active(pid, t):
                continue
            room = self.eff_capacity(pid, d) - booked[pid]
            if room > 0:
                out.append((pid, room))
        return out

    def drop_rate(self, pid: str) -> float:
        return self.latent.get(pid, {}).get("drop_rate", 0.03)

    def weather(self, region: str, d: date) -> str:
        return self.s.weather.get((region, d.isoformat()), {}).get("alert", "none")


def try_claim(w: World, job: dict, d: date, t: datetime, deadline: datetime, payout: float, speedup: float,
              booked: Counter, exclude=()):
    r = w.rng
    while t < deadline:
        elig = w.eligible(job, d, t, booked, exclude)
        slots = sum(room for _, room in elig)
        if slots <= 0:
            t += timedelta(hours=W.RETRY_H)
            continue
        mean = W.BASE_CLAIM_MEAN_H * W.attract_mult(payout, job["service_type"]) * W.tightness_mult(slots) / speedup
        tc = t + timedelta(hours=r.expovariate(1 / mean))
        if tc >= deadline:
            return None
        elig = w.eligible(job, d, tc, booked, exclude)
        if not elig:
            t = tc
            continue
        weights = [room * w.latent.get(pid, {}).get("propensity", 1.0) for pid, room in elig]
        return r.choices([e[0] for e in elig], weights)[0], tc
    return None


def ticket(job: dict, t: datetime, category: str, severity: str) -> dict:
    subjects = {"no_show": "No Pro arrived for the scheduled job", "late": "Job completed later than promised",
                "quality": "Customer reports work not done to standard", "billing": "Question about a charge"}
    return {"ticket_id": None, "job_id": job["job_id"], "customer_id": job["customer_id"], "created_at": iso(t),
            "category": category, "severity": severity, "status": "open", "subject": subjects[category]}


def play_out(w: World, job: dict, d: date, t: datetime, payout: float, price: float, holder: Optional[str],
             speedup: float = 1.0, exclude=()) -> Tuple[List[dict], List[dict]]:
    """Events and tickets for a job from time t: (claim loop if no holder) then service day."""
    r, ev, tk = w.rng, [], []
    start = W.window_start(d)
    stop = start - timedelta(hours=2)
    booked = w.booked(d, job["job_id"])
    jid = job["job_id"]
    while True:
        if holder is None:
            res = try_claim(w, job, d, t, stop, payout, speedup, booked, exclude)
            if res is None:
                tf = max(stop, t + timedelta(minutes=1))
                ev.append({"ts": iso(tf), "job_id": jid, "type": "cancelled", "cancelled_by": "system",
                           "reason": "no_pro_available"})
                if r.random() < 0.6:
                    tk.append(ticket(job, tf + timedelta(hours=r.uniform(1, 30)), "no_show", "high"))
                return ev, tk
            holder, tc = res
            ev.append({"ts": iso(tc), "job_id": jid, "type": "claimed", "pro_id": holder})
            t = tc
        booked[holder] += 1
        if r.random() < w.drop_rate(holder):
            td = max(t + (stop - t) * r.uniform(0.05, 0.95), t + timedelta(minutes=30))
            if td < stop:
                ev.append({"ts": iso(td), "job_id": jid, "type": "pro_cancelled", "pro_id": holder,
                           "reason": "pro_unavailable"})
                ev.append({"ts": iso(td + timedelta(minutes=1)), "job_id": jid, "type": "offered",
                           "scheduled_date": d.isoformat()})
                booked[holder] -= 1
                exclude = tuple(exclude) + (holder,)
                holder, t = None, td + timedelta(minutes=1)
                continue
        break
    # service day (mirrors the generator)
    _, _, dur_h, _ = W.SERVICE_TYPES[job["service_type"]]
    wx = w.weather(job["region_id"], d)
    service_day = d
    if wx == "severe" and r.random() < W.P_WEATHER_RESCHEDULE:
        service_day = W.next_workday(d)
        ev.append({"ts": iso(max(t, start - timedelta(hours=r.uniform(3, 16)))), "job_id": jid, "type": "rescheduled",
                   "from_date": d.isoformat(), "to_date": service_day.isoformat(), "initiated_by": "pro",
                   "reason": "weather"})
    elif r.random() < W.P_PRO_RESCHEDULE:
        service_day = W.next_workday(d, r.randint(1, 2))
        ev.append({"ts": iso(max(t, start - timedelta(hours=r.uniform(1, 20)))), "job_id": jid, "type": "rescheduled",
                   "from_date": d.isoformat(), "to_date": service_day.isoformat(), "initiated_by": "pro",
                   "reason": "pro_schedule_conflict"})
    load = (booked[holder] if service_day == d else w.booked(service_day, jid)[holder] + 1)
    overbooked = load > w.s.pros[holder]["stated_capacity_per_day"]
    p_late = W.P_LATE_BASE + (W.P_LATE_OVERBOOKED if overbooked else 0) + (W.P_LATE_ADVISORY if wx == "advisory" else 0)
    if service_day == d and r.random() < p_late:
        service_day = d + timedelta(days=1)
    started = max(W.window_start(service_day) + timedelta(hours=r.uniform(0, 7)), t + timedelta(minutes=5))
    onsite = max(15.0, dur_h * 60 * r.gauss(1.0, 0.12) * (W.ONSITE_OVERBOOKED_FACTOR if overbooked else 1.0))
    completed = started + timedelta(minutes=onsite)
    ev.append({"ts": iso(started), "job_id": jid, "type": "started", "pro_id": holder})
    ev.append({"ts": iso(completed), "job_id": jid, "type": "completed", "pro_id": holder, "on_site_minutes": onsite})
    ev.append({"ts": iso(completed + timedelta(hours=r.uniform(12, 36))), "job_id": jid, "type": "paid",
               "amount": price, "pro_payout": payout, "commission": round(price - payout, 2)})
    excused = wx == "severe"
    if service_day > d and not excused and r.random() < 0.25:
        tk.append(ticket(job, completed + timedelta(hours=r.uniform(1, 24)), "late", "medium"))
    q = w.latent.get(holder, {}).get("quality_rate", W.P_QUALITY_BASE)
    if overbooked:
        q = max(q, W.P_QUALITY_OVERBOOKED)
    if (completed.date() - date.fromisoformat(w.s.pros[holder]["onboarded_at"])).days < 21:
        q = max(q, W.P_QUALITY_NEW_PRO)
    if r.random() < q:
        tk.append(ticket(job, completed + timedelta(hours=r.uniform(2, 24 * 6)), "quality", r.choice(["medium", "high"])))
    return ev, tk


def _future(store, jid: str, now: datetime) -> List[dict]:
    return [e for e in store.by_job.get(jid, []) if e["_t"] > now]


def _customer_cancel(fut: List[dict]) -> Optional[dict]:
    return next((e for e in fut if e["type"] == "cancelled" and e.get("cancelled_by") == "customer"), None)


def _keep_customer_cancel(ev: List[dict], tk: List[dict], cc: Optional[dict]):
    """The customer's own cancellation still happens: truncate the branch there."""
    if not cc:
        return ev, tk
    ev = [e for e in ev if e["ts"] < cc["ts"]] + [{k: v for k, v in cc.items() if k not in ("_t", "event_id")}]
    tk = [t for t in tk if t["created_at"] < cc["ts"]]
    return ev, tk


def respond(store, action: dict, state: dict, now: datetime) -> Tuple[List[dict], Optional[List[dict]], dict]:
    """Return (events_at_or_after_now, replacement_tickets or None, observable result) for an action.
    replacement events include the action's own event at `now`; None tickets = leave tickets alone."""
    rng = random.Random(f"action:{action['action_id']}")
    w = World(store, now, rng)
    typ, p = action["type"], action.get("params") or {}
    if typ == "contact_pro":
        ev = {"ts": iso(now), "job_id": state["job_id"], "type": "pro_contacted", "pro_id": action.get("pro_id"),
              "template": p.get("template")} if state else None
        return ([ev] if ev else []), None, {"message_sent": True, "template": p.get("template")}
    jid = state["job_id"]
    job = store.jobs[jid]
    fut = _future(store, jid, now)
    cc = _customer_cancel(fut)
    d = date.fromisoformat(state["scheduled_date"])
    price = state["quoted_price"]
    if typ == "offer_incentive":
        amt = float(p["amount"])
        new_payout = round(state["pro_payout"] + amt, 2)
        own = {"ts": iso(now), "job_id": jid, "type": "incentive_applied", "amount": amt, "new_pro_payout": new_payout}
        eff = w.effects["offer_incentive"]
        speedup = min(1 + eff["k"] * amt / max(state["pro_payout"], 1.0), eff["max_speedup"])
        first_claim = next((i for i, e in enumerate(fut) if e["type"] == "claimed"), None)
        if first_claim is not None and (cc is None or fut[first_claim]["_t"] < cc["_t"]):
            # same Pro and later history, claimed sooner; pre-claim re-offer chatter disappears
            tc = now + (fut[first_claim]["_t"] - now) / speedup
            rest = []
            for e in fut[first_claim:]:
                e2 = {k: v for k, v in e.items() if k not in ("_t", "event_id")}
                if e2["type"] == "claimed" and e is fut[first_claim]:
                    e2["ts"] = iso(tc)
                if e2["type"] == "paid":
                    e2["pro_payout"], e2["commission"] = new_payout, round(price - new_payout, 2)
                rest.append(e2)
            return [own] + rest, None, {"incentive_applied": amt, "new_pro_payout": new_payout}
        ev, tk = play_out(w, job, d, now + timedelta(minutes=1), new_payout, price, None, speedup)
        ev, tk = _keep_customer_cancel(ev, tk, cc)
        return [own] + ev, tk, {"incentive_applied": amt, "new_pro_payout": new_payout}
    if typ == "reassign_job":
        to = p["to_pro_id"]
        own = {"ts": iso(now), "job_id": jid, "type": "reassigned", "pro_id": to, "from_pro_id": state["pro_id"]}
        ev, tk = play_out(w, job, d, now, state["pro_payout"], price, to, exclude=(state["pro_id"],))
        ev, tk = _keep_customer_cancel(ev, tk, cc)
        return [own] + ev, tk, {"reassigned_to": to, "from_pro_id": state["pro_id"]}
    if typ == "contact_customer":
        own = {"ts": iso(now), "job_id": jid, "type": "customer_contacted", "template": p.get("template")}
        eff = w.effects["contact_customer"]
        if cc and w.weather(job["region_id"], d) == "severe" and rng.random() < eff["cancel_reduction"]:
            # the customer reschedules instead of cancelling
            nd = W.next_workday(d)
            t = cc["_t"]
            resched = {"ts": iso(t), "job_id": jid, "type": "rescheduled", "from_date": d.isoformat(),
                       "to_date": nd.isoformat(), "initiated_by": "customer", "reason": "weather_contact"}
            holder = state["pro_id"]
            kept = [{k: v for k, v in e.items() if k not in ("_t", "event_id")} for e in fut if e["_t"] < t]
            for e in kept:
                if e["type"] == "claimed":
                    holder = e["pro_id"]
                elif e["type"] == "pro_cancelled":
                    holder = None
            ev, tk = play_out(w, job, nd, t + timedelta(minutes=1), state["pro_payout"], price, holder)
            return [own] + kept + [resched] + ev, tk, {"message_sent": True, "template": p.get("template")}
        return [own], None, {"message_sent": True, "template": p.get("template")}
    raise ValueError(typ)
