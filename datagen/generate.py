"""Generate the synthetic marketplace world from a seed.

Writes:
  data/synthetic/        what the simulators serve (customers, Pros, bookings, jobs, events,
                         Pro availability, weather, tickets)
  data/world_private/    hidden world parameters (latent Pro traits, true effects); read only by
                         simulators, never served
  eval/answer_key.json   planted problems, traps and true effects (evaluation side only)

The whole 17-week timeline is generated up front; simulators reveal it as their clock advances.
Usage: python -m datagen.generate --seed 1 [--out data] [--answer-key eval/answer_key.json]
"""

import argparse
import heapq
import json
import math
import random
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from simulators.world import physics as W

N_CUSTOMERS = 2200
N_PROS = 100
RECURRING_SHARE = 0.55
W2_CREW_SIZE = 6

PLANT_ONSET = {
    "P1": date(2026, 6, 1),    # week 9: two high-volume Pros in one region stop claiming
    "P2": date(2026, 5, 18),   # week 7: one Pro starts dropping jobs late
    "P3": date(2026, 5, 25),   # week 8: one Pro books well above capacity
    "P4": date(2026, 5, 11),   # week 6: one service type's Pro payout is cut
}
P2_DROP_RATE = 0.15
P3_OVERBOOK = 2.0
P4_PAYOUT_PER_HOUR_SHARE = 0.68   # P4: payout per hour cut to 68% of the Pros' reference rate
T1_DATES = [date(2026, 6, 9), date(2026, 6, 10)]          # week 10 severe rain
FUTURE_STORM_DATE = date(2026, 7, 15)                      # severe forecast visible at the scenario start
T2_SERVICE_BOOST = 8.0


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def week_of(d: date) -> int:
    return (d - W.START).days // 7 + 1


def season_weight(d: date) -> float:
    """Demand seasonality: ramps up through spring, peaks in June, eases in late July."""
    w = (d - W.START).days / 7.0
    if w < 9:
        return 0.7 + 0.5 * w / 9
    if w < 13:
        return 1.2
    return max(0.95, 1.2 - 0.08 * (w - 13))


SERVICE_SEASON = {  # relative one-off demand by service, by month
    "mow":          {4: 1.0, 5: 1.0, 6: 1.0, 7: 1.0, 8: 1.0},
    "edge_trim":    {4: 0.6, 5: 0.7, 6: 0.7, 7: 0.7, 8: 0.6},
    "fertilize":    {4: 1.2, 5: 1.0, 6: 0.5, 7: 0.3, 8: 0.3},
    "aerate":       {4: 0.9, 5: 0.8, 6: 0.6, 7: 0.5, 8: 0.6},
    "hedge_trim":   {4: 0.4, 5: 0.8, 6: 1.0, 7: 0.9, 8: 0.7},
    "mulch":        {4: 1.0, 5: 0.9, 6: 0.5, 7: 0.3, 8: 0.2},
    "yard_cleanup": {4: 1.0, 5: 0.5, 6: 0.3, 7: 0.3, 8: 0.3},
}


class World:
    def __init__(self, seed: int):
        self.seed = seed
        self.rng = random.Random(seed)
        self.regions = [r[0] for r in W.REGIONS]
        self.events = []            # (ts, job_id, type, payload)
        self.jobs = []
        self.tickets = []
        self.booked = defaultdict(int)          # (pro_id, date) -> claims held
        self.customer_churn = {}                # customer_id -> datetime
        self.pro_churn = {}                     # pro_id -> datetime
        self.completed_payouts = []             # (completed_at, pro_id, payout)
        self.failures = []                      # for the answer key / checks
        self.n_job = 0
        self.n_ticket = 0

    # ------------------------------------------------------------------ setup
    def choose_plants(self):
        r = self.rng
        shuffled = self.regions[:]
        r.shuffle(shuffled)
        self.p1_region, self.t2_region, self.w2_region = shuffled[0], shuffled[1], shuffled[2]
        self.t1_regions = sorted(shuffled[3:5])
        self.storm_region = shuffled[5]
        self.p4_service = r.choice(["aerate", "hedge_trim", "mulch"])
        self.region_weight = {g: r.uniform(0.8, 1.3) for g in self.regions}
        self.neighbors = {
            g: [self.regions[(i - 1) % 8], self.regions[(i + 1) % 8]]
            for i, g in enumerate(self.regions)
        }

    def make_weather(self):
        r = self.rng
        self.weather = {}
        for g in self.regions:
            for i in range(W.DAYS):
                d = W.START + timedelta(days=i)
                rainy = r.random() < 0.25
                precip = r.expovariate(1 / 7.0) if rainy else 0.0
                month_t = {4: 16, 5: 21, 6: 27, 7: 31, 8: 31}[d.month]
                alert = "advisory" if precip > 18 else "none"
                self.weather[(g, d)] = {
                    "region_id": g, "date": d.isoformat(),
                    "precip_mm": precip, "temp_c": r.gauss(month_t, 3.0),
                    "wind_kph": abs(r.gauss(12, 6)), "alert": alert,
                }
        for g in self.t1_regions:
            for d in T1_DATES:
                self.weather[(g, d)].update(precip_mm=r.uniform(55, 80), wind_kph=r.uniform(45, 70),
                                            alert="severe")
        self.weather[(self.storm_region, FUTURE_STORM_DATE)].update(
            precip_mm=r.uniform(55, 75), wind_kph=r.uniform(45, 65), alert="severe")

    def make_pros(self):
        r = self.rng
        self.pros = []
        self.latent = {}
        total_w = sum(self.region_weight.values())
        counts = {g: max(8, round(N_PROS * self.region_weight[g] / total_w)) for g in self.regions}
        counts[self.p1_region] = max(6, round(counts[self.p1_region] * 0.55))   # region leans on two big crews
        n = 0
        for g in self.regions:
            for k in range(counts[g]):
                n += 1
                pid = f"PRO-{n:04d}"
                areas = [g] + ([r.choice(self.neighbors[g])] if r.random() < 0.5 else [])
                skills = ["mow", "edge_trim"] + [s for s, p in
                          [("fertilize", .6), ("aerate", .45), ("hedge_trim", .45),
                           ("mulch", .35), ("yard_cleanup", .4)] if r.random() < p]
                onboarded = (W.START - timedelta(days=r.randint(30, 700)) if r.random() < 0.8
                             else W.START + timedelta(days=r.randint(0, 70)))
                cap = r.choices([1, 2, 3, 4], weights=[2, 4, 4, 2])[0]
                self.pros.append({
                    "pro_id": pid, "display_name": f"Pro {n:04d}", "home_region_id": g,
                    "service_areas": sorted(set(areas)), "skills": skills,
                    "delivery_model": "independent_1099", "crew_size": r.choice([1, 1, 2, 2, 3]),
                    "stated_capacity_per_day": cap, "onboarded_at": onboarded.isoformat(),
                })
                self.latent[pid] = {"drop_rate": r.uniform(0.005, 0.03), "propensity": r.uniform(0.7, 1.3),
                                    "quality_rate": W.P_QUALITY_BASE * r.uniform(0.6, 1.4)}
        # W-2 crew pilot in one region
        for k in range(W2_CREW_SIZE):
            n += 1
            pid = f"PRO-{n:04d}"
            self.pros.append({
                "pro_id": pid, "display_name": f"Crew {k + 1:02d}", "home_region_id": self.w2_region,
                "service_areas": [self.w2_region], "skills": list(W.SERVICE_TYPES),
                "delivery_model": "employed_crew_w2", "crew_size": 3, "stated_capacity_per_day": 4,
                "onboarded_at": (W.START - timedelta(days=14)).isoformat(),
            })
            self.latent[pid] = {"drop_rate": 0.003, "propensity": 1.0, "quality_rate": W.P_QUALITY_W2}
        by_id = {p["pro_id"]: p for p in self.pros}
        # P1: two high-volume crews in the P1 region, who stop claiming at onset
        home = [p for p in self.pros if p["home_region_id"] == self.p1_region
                and p["delivery_model"] == "independent_1099"]
        self.p1_pros = [p["pro_id"] for p in home[:2]]
        for pid in self.p1_pros:
            by_id[pid].update(stated_capacity_per_day=8, service_areas=[self.p1_region],
                              crew_size=4, skills=list(W.SERVICE_TYPES),
                              onboarded_at=(W.START - timedelta(days=400)).isoformat())
            self.latent[pid]["propensity"] = 1.3
            self.pro_churn[pid] = datetime.combine(PLANT_ONSET["P1"], datetime.min.time()) + \
                timedelta(hours=r.uniform(0, 48))
        # P2 / P3: Pros covering two regions, outside the P1 region
        cands = [p for p in self.pros if len(p["service_areas"]) == 2 and p["delivery_model"] == "independent_1099"
                 and self.p1_region not in p["service_areas"] and p["pro_id"] not in self.p1_pros
                 and p["onboarded_at"] < W.START.isoformat()]
        r.shuffle(cands)
        self.p2_pro, self.p3_pro = cands[0]["pro_id"], cands[1]["pro_id"]
        for pid in (self.p2_pro, self.p3_pro):
            by_id[pid].update(stated_capacity_per_day=3, skills=list(W.SERVICE_TYPES))
            self.latent[pid]["propensity"] = 2.5
        # availability
        self.available = {}
        for p in self.pros:
            vac_start = W.START + timedelta(days=r.randint(0, W.DAYS)) if r.random() < 0.3 else None
            for i in range(W.DAYS):
                d = W.START + timedelta(days=i)
                on = d.weekday() != 6 and r.random() > 0.10
                if vac_start and vac_start <= d < vac_start + timedelta(days=7):
                    on = False
                if p["delivery_model"] == "employed_crew_w2":
                    on = d.weekday() < 5 or (d.weekday() == 5 and r.random() < 0.5)
                self.available[(p["pro_id"], d)] = on
        self.pro_by_id = by_id

    def make_customers(self):
        r = self.rng
        self.customers, self.bookings, self.requests = [], [], []
        weights = [self.region_weight[g] for g in self.regions]
        nb = 0
        for i in range(1, N_CUSTOMERS + 1):
            cid = f"CUS-{i:05d}"
            g = r.choices(self.regions, weights)[0]
            if r.random() < 0.45:
                signup = W.START - timedelta(days=r.randint(1, 300))
            else:
                signup = W.START + timedelta(days=int(r.triangular(0, 100, 10)))
            recurring = r.random() < RECURRING_SHARE
            self.customers.append({"customer_id": cid, "region_id": g, "created_at": iso(datetime.combine(signup, datetime.min.time()) + timedelta(hours=r.uniform(7, 21))),
                                   "plan": "recurring" if recurring else "one_off"})
            if recurring:
                nb += 1
                svc = "mow" if r.random() < 0.9 else "edge_trim"
                every = 7 if r.random() < 0.6 else 14
                weekday = r.randint(0, 5)
                first = max(W.START, signup + timedelta(days=2))
                while first.weekday() != weekday:
                    first += timedelta(days=1)
                bid = f"BKG-{nb:05d}"
                self.bookings.append({"booking_id": bid, "customer_id": cid, "service_type": svc,
                                      "recurrence": "weekly" if every == 7 else "biweekly",
                                      "created_at": iso(datetime.combine(signup, datetime.min.time()) + timedelta(hours=9))})
                self.requests.append((self.request_time(first, 5.0), "recurring", bid, cid, g, svc, first, every))
            n_one = r.choices([0, 1, 2], [0.5, 0.35, 0.15])[0] if recurring else r.choices([1, 2, 3], [0.6, 0.3, 0.1])[0]
            for _ in range(n_one):
                d = self.sample_date(max(W.START, signup))
                if d is None:
                    continue
                svc = self.sample_service(g, d)
                nb += 1
                bid = f"BKG-{nb:05d}"
                lead = r.uniform(1.5, 10)
                created = self.request_time(d, lead)
                self.bookings.append({"booking_id": bid, "customer_id": cid, "service_type": svc,
                                      "recurrence": "none", "created_at": iso(created)})
                self.requests.append((created, "one_off", bid, cid, g, svc, d, 0))

    def request_time(self, d: date, lead_days: float) -> datetime:
        base = W.window_start(d) - timedelta(days=lead_days)
        return base.replace(hour=self.rng.randint(7, 20), minute=self.rng.randint(0, 59))

    def sample_date(self, earliest: date):
        r = self.rng
        span = (W.END - earliest).days
        if span < 2:
            return None
        for _ in range(50):
            d = earliest + timedelta(days=r.randint(2, span))
            if d.weekday() != 6 and r.random() < season_weight(d) / 1.2:
                return d
        return None

    def sample_service(self, g: str, d: date) -> str:
        svcs = list(W.SERVICE_TYPES)
        w = [SERVICE_SEASON[s][d.month] * (T2_SERVICE_BOOST if (g == self.t2_region and s == self.p4_service) else 1.0)
             for s in svcs]
        return self.rng.choices(svcs, w)[0]

    # ------------------------------------------------------------------ helpers
    def emit(self, t: datetime, job_id: str, typ: str, **payload):
        self.events.append((t, job_id, typ, payload))

    def pro_active(self, pid: str, t: datetime) -> bool:
        p = self.pro_by_id[pid]
        if p["onboarded_at"] > t.date().isoformat():
            return False
        c = self.pro_churn.get(pid)
        return c is None or t < c

    def eff_capacity(self, pid: str, d: date) -> int:
        cap = self.pro_by_id[pid]["stated_capacity_per_day"]
        if pid == self.p3_pro and d >= PLANT_ONSET["P3"]:
            return math.floor(cap * P3_OVERBOOK + 0.5)
        return cap

    def eligible(self, job, d: date, t: datetime):
        out = []
        for p in self.pros:
            pid = p["pro_id"]
            if job["region_id"] not in p["service_areas"] or job["service_type"] not in p["skills"]:
                continue
            if not self.available.get((pid, d)) or not self.pro_active(pid, t):
                continue
            room = self.eff_capacity(pid, d) - self.booked[(pid, d)]
            if room > 0:
                out.append((pid, room))
        return out

    def drop_rate(self, pid: str, t: datetime) -> float:
        if pid == self.p2_pro and t.date() >= PLANT_ONSET["P2"]:
            return P2_DROP_RATE
        return self.latent[pid]["drop_rate"]

    def try_claim(self, job, d: date, t: datetime, deadline: datetime):
        r = self.rng
        while t < deadline:
            elig = self.eligible(job, d, t)
            slots = sum(room for _, room in elig)
            if slots <= 0:
                t += timedelta(hours=W.RETRY_H)
                continue
            mean = W.BASE_CLAIM_MEAN_H * W.attract_mult(job["pro_payout"], job["service_type"]) * W.tightness_mult(slots)
            tc = t + timedelta(hours=r.expovariate(1 / mean))
            if tc >= deadline:
                return None
            elig = self.eligible(job, d, tc)
            if not elig:
                t = tc
                continue
            weights = [room * self.latent[pid]["propensity"] for pid, room in elig]
            pid = r.choices([e[0] for e in elig], weights)[0]
            return pid, tc
        return None

    # ------------------------------------------------------------------ job lifecycle
    def process(self, created: datetime, kind, bid, cid, g, svc, d: date):
        r = self.rng
        self.n_job += 1
        jid = f"JOB-{self.n_job:06d}"
        vertical, _, dur_h, base_price = W.SERVICE_TYPES[svc]
        price = round(base_price * r.uniform(0.9, 1.15), 2)
        commission = W.BASE_COMMISSION
        if svc == self.p4_service and created.date() >= PLANT_ONSET["P4"]:
            commission = 1 - P4_PAYOUT_PER_HOUR_SHARE * W.REF_PAYOUT_PER_HOUR * dur_h / price
        payout = round(price * (1 - commission), 2)
        job = {"job_id": jid, "booking_id": bid, "customer_id": cid, "region_id": g, "vertical": vertical,
               "service_type": svc, "quoted_price": price, "pro_payout": payout, "commission_rate": commission,
               "requested_at": iso(created), "original_scheduled_date": d.isoformat(),
               "window": f"{W.WINDOW_START_H:02d}:00-{W.WINDOW_START_H + W.WINDOW_HOURS:02d}:00"}
        self.jobs.append(job)
        self.emit(created, jid, "requested", scheduled_date=d.isoformat())
        self.emit(created + timedelta(minutes=1), jid, "priced", quoted_price=price, pro_payout=payout)
        t = created + timedelta(minutes=3)
        self.emit(t, jid, "offered", scheduled_date=d.isoformat())

        # customer-initiated reschedule before anyone claims
        if r.random() < W.P_CUSTOMER_RESCHEDULE and (W.window_start(d) - t) > timedelta(hours=60):
            tr = t + timedelta(hours=r.uniform(1, 20))
            nd = W.next_workday(d, r.randint(2, 6))
            if nd <= W.END:
                self.emit(tr, jid, "rescheduled", from_date=d.isoformat(), to_date=nd.isoformat(),
                          initiated_by="customer", reason="customer_request")
                d, t = nd, tr
        start = W.window_start(d)
        churn_at = self.customer_churn.get(cid)
        cancel_t = None
        if churn_at and churn_at < start:
            cancel_t, cancel_reason = max(churn_at, t + timedelta(minutes=5)), "account_closed"
        elif r.random() < W.P_CUSTOMER_CANCEL:
            cancel_t, cancel_reason = t + (start - t) * r.uniform(0.1, 0.95), "customer_changed_plans"
        stop = min(start - timedelta(hours=2), cancel_t) if cancel_t else start - timedelta(hours=2)

        holder = None
        while True:
            res = self.try_claim(job, d, t, stop)
            if res is None:
                break
            pid, tc = res
            self.emit(tc, jid, "claimed", pro_id=pid)
            self.booked[(pid, d)] += 1
            if r.random() < self.drop_rate(pid, tc):
                if pid == self.p2_pro and tc.date() >= PLANT_ONSET["P2"]:
                    td = start - timedelta(hours=r.uniform(2, 20))
                else:
                    td = tc + (start - timedelta(hours=2) - tc) * r.uniform(0.05, 0.95)
                td = max(td, tc + timedelta(minutes=30))
                if td < stop:
                    self.emit(td, jid, "pro_cancelled", pro_id=pid, reason="pro_unavailable")
                    self.booked[(pid, d)] -= 1
                    t = td + timedelta(minutes=1)
                    self.emit(t, jid, "offered", scheduled_date=d.isoformat())
                    continue
            holder = pid
            break

        if cancel_t and cancel_t < start:
            self.emit(cancel_t, jid, "cancelled", cancelled_by="customer", reason=cancel_reason)
            if holder:
                self.booked[(holder, d)] -= 1
            return
        if holder is None:
            tf = start - timedelta(hours=2)
            self.emit(tf, jid, "cancelled", cancelled_by="system", reason="no_pro_available")
            self.failure(jid, cid, g, d, tf, "unfulfilled")
            if r.random() < 0.6:
                self.ticket(jid, cid, tf + timedelta(hours=r.uniform(1, 30)), "no_show", "high")
            return

        promised = d
        service_day = d
        wx = self.weather.get((g, d), {}).get("alert", "none")
        excused = wx == "severe"
        if wx == "severe" and r.random() < W.P_WEATHER_RESCHEDULE:
            service_day = W.next_workday(d)
            self.emit(start - timedelta(hours=r.uniform(3, 16)), jid, "rescheduled", from_date=d.isoformat(),
                      to_date=service_day.isoformat(), initiated_by="pro", reason="weather")
        elif r.random() < W.P_PRO_RESCHEDULE:
            service_day = W.next_workday(d, r.randint(1, 2))
            self.emit(start - timedelta(hours=r.uniform(1, 20)), jid, "rescheduled", from_date=d.isoformat(),
                      to_date=service_day.isoformat(), initiated_by="pro", reason="pro_schedule_conflict")
        if service_day != d:
            self.booked[(holder, d)] -= 1
            self.booked[(holder, service_day)] += 1
        overbooked = self.booked[(holder, service_day)] > self.pro_by_id[holder]["stated_capacity_per_day"]
        p_late = W.P_LATE_BASE + (W.P_LATE_OVERBOOKED if overbooked else 0) + (W.P_LATE_ADVISORY if wx == "advisory" else 0)
        if service_day == d and r.random() < p_late:
            service_day = d + timedelta(days=1)
        started = W.window_start(service_day) + timedelta(hours=r.uniform(0, 7))
        onsite = max(15.0, dur_h * 60 * r.gauss(1.0, 0.12) * (W.ONSITE_OVERBOOKED_FACTOR if overbooked else 1.0))
        completed = started + timedelta(minutes=onsite)
        self.emit(started, jid, "started", pro_id=holder)
        self.emit(completed, jid, "completed", pro_id=holder, on_site_minutes=onsite)
        self.emit(completed + timedelta(hours=r.uniform(12, 36)), jid, "paid", amount=price, pro_payout=payout,
                  commission=round(price - payout, 2))
        self.completed_payouts.append((completed, holder, payout))

        late = service_day > promised and not excused
        if late:
            self.failure(jid, cid, g, promised, completed, "late")
            if r.random() < 0.25:
                self.ticket(jid, cid, completed + timedelta(hours=r.uniform(1, 24)), "late", "medium")
        q = self.latent[holder]["quality_rate"]
        if overbooked:
            q = max(q, W.P_QUALITY_OVERBOOKED)
        if (completed.date() - date.fromisoformat(self.pro_by_id[holder]["onboarded_at"])).days < 21:
            q = max(q, W.P_QUALITY_NEW_PRO)
        if holder == self.p2_pro and completed.date() >= PLANT_ONSET["P2"]:
            q = max(q, 0.03)
        if r.random() < q:
            tq = completed + timedelta(hours=r.uniform(2, 24 * 6))
            self.ticket(jid, cid, tq, "quality", r.choice(["medium", "high"]))
            self.failure(jid, cid, g, promised, tq, "quality")
        if r.random() < 0.004:
            self.ticket(jid, cid, completed + timedelta(hours=r.uniform(24, 96)), "billing", "low")

    def ticket(self, jid, cid, t: datetime, category: str, severity: str):
        self.n_ticket += 1
        self.tickets.append({"ticket_id": f"TKT-{self.n_ticket:05d}", "job_id": jid, "customer_id": cid,
                             "created_at": iso(t), "category": category, "severity": severity,
                             "status": "open", "subject": TICKET_SUBJECTS[category]})

    def failure(self, jid, cid, g, d, t: datetime, kind: str):
        """Customer-visible failure; may push a recurring customer to churn (P5)."""
        self.failures.append({"job_id": jid, "customer_id": cid, "kind": kind, "at": iso(t)})
        if cid in self.customer_churn:
            return
        if self.recurring_customer.get(cid) and self.rng.random() < W.P_CHURN_AFTER_FAILURE:
            self.customer_churn[cid] = t + timedelta(days=self.rng.uniform(1, 10))

    def weekly_review(self, monday: date):
        """Base churn for recurring customers and Pros; low-earning Pros churn faster (P5)."""
        r = self.rng
        t = datetime.combine(monday, datetime.min.time())
        for c in self.customers:
            cid = c["customer_id"]
            if self.recurring_customer.get(cid) and cid not in self.customer_churn and r.random() < W.CUSTOMER_WEEKLY_CHURN:
                self.customer_churn[cid] = t + timedelta(hours=r.uniform(0, 6 * 24))
        since = t - timedelta(days=28)
        earn = defaultdict(float)
        for ct, pid, pay in self.completed_payouts:
            if since <= ct < t:
                earn[pid] += pay
        active = [p["pro_id"] for p in self.pros if self.pro_active(p["pro_id"], t)
                  and p["delivery_model"] == "independent_1099"
                  and p["onboarded_at"] <= (monday - timedelta(days=28)).isoformat()]
        if not active:
            return
        vals = sorted(earn[pid] for pid in active)
        q1 = vals[len(vals) // 4]
        for pid in active:
            if pid in (self.p2_pro, self.p3_pro) or pid in self.pro_churn:
                continue
            h = W.PRO_WEEKLY_CHURN * (W.PRO_LOW_EARNER_MULT if earn[pid] <= q1 else 1.0)
            if r.random() < h:
                self.pro_churn[pid] = t + timedelta(hours=r.uniform(0, 6 * 24))

    # ------------------------------------------------------------------ run
    def run(self):
        self.choose_plants()
        self.make_weather()
        self.make_pros()
        self.make_customers()
        self.recurring_customer = {c["customer_id"]: c["plan"] == "recurring" for c in self.customers}
        heap = []
        for i, req in enumerate(self.requests):
            heapq.heappush(heap, (req[0], i, req))
        seq = len(self.requests)
        next_review = W.START
        while heap:
            created, _, req = heapq.heappop(heap)
            while next_review <= created.date() and next_review <= W.END:
                self.weekly_review(next_review)
                next_review += timedelta(days=7)
            _, kind, bid, cid, g, svc, d, every = req
            churn = self.customer_churn.get(cid)
            if churn and churn <= created:
                continue
            if d > W.END:
                continue
            self.process(created, kind, bid, cid, g, svc, d)
            if kind == "recurring":
                nd = d + timedelta(days=every)
                if nd <= W.END:
                    seq += 1
                    nreq = (self.request_time(nd, 5.0), kind, bid, cid, g, svc, nd, every)
                    heapq.heappush(heap, (nreq[0], seq, nreq))

    # ------------------------------------------------------------------ output
    def write(self, out: Path, answer_key: Path):
        syn, priv = out / "synthetic", out / "world_private"
        syn.mkdir(parents=True, exist_ok=True)
        priv.mkdir(parents=True, exist_ok=True)
        self.events.sort(key=lambda e: (e[0], e[1]))
        events = [{"event_id": i + 1, "ts": iso(t), "job_id": jid, "type": typ, **pl}
                  for i, (t, jid, typ, pl) in enumerate(self.events)]
        for c in self.customers:
            ch = self.customer_churn.get(c["customer_id"])
            c["churned_at"] = iso(ch) if ch else None
        for p in self.pros:
            ch = self.pro_churn.get(p["pro_id"])
            p["churned_at"] = iso(ch) if ch else None
        meta = {"seed": self.seed, "start": W.START.isoformat(), "end": W.END.isoformat(), "now0": iso(W.NOW0),
                "counts": {"customers": len(self.customers), "pros": len(self.pros), "bookings": len(self.bookings),
                           "jobs": len(self.jobs), "events": len(events), "tickets": len(self.tickets)},
                "note": "Synthetic data. All names, places and people are fictional."}
        (syn / "meta.json").write_text(json.dumps(meta, indent=2))
        (syn / "regions.json").write_text(json.dumps(
            [{"region_id": rid, "name": name, "neighbors": self.neighbors[rid]} for rid, name in W.REGIONS], indent=2))
        (syn / "verticals.json").write_text(json.dumps(
            [{"vertical": k, "name": v} for k, v in W.VERTICALS.items()], indent=2))
        (syn / "service_types.json").write_text(json.dumps(
            [{"service_type": k, "vertical": v[0], "name": v[1], "standard_duration_hours": v[2], "base_price": v[3]}
             for k, v in W.SERVICE_TYPES.items()], indent=2))
        jl = lambda name, rows: (syn / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
        jl("customers.jsonl", self.customers)
        jl("pros.jsonl", self.pros)
        jl("bookings.jsonl", self.bookings)
        jl("jobs.jsonl", self.jobs)
        jl("events.jsonl", events)
        jl("tickets.jsonl", sorted(self.tickets, key=lambda t: t["created_at"]))
        jl("pro_days.jsonl", [{"pro_id": pid, "date": d.isoformat(), "available": on,
                               "capacity_jobs": self.pro_by_id[pid]["stated_capacity_per_day"] if on else 0}
                              for (pid, d), on in self.available.items()])
        jl("weather_observed.jsonl", list(self.weather.values()))
        (priv / "world.json").write_text(json.dumps({
            "seed": self.seed, "latent_pros": self.latent, "true_effects": W.TRUE_EFFECTS,
            "effective_capacity_overrides": {self.p3_pro: {"from": PLANT_ONSET["P3"].isoformat(), "factor": P3_OVERBOOK}},
        }, indent=2))
        answer_key.parent.mkdir(parents=True, exist_ok=True)
        answer_key.write_text(json.dumps(self.answer_key(), indent=2))
        return meta

    def answer_key(self):
        name = dict(W.REGIONS)
        return {
            "_warning": "EVALUATION ONLY. Ops code and agents must never read this file.",
            "seed": self.seed,
            "plants": [
                {"id": "P1", "kind": "regional_capacity_shortfall", "dimension": "region", "entity": self.p1_region,
                 "entity_name": name[self.p1_region], "onset": PLANT_ONSET["P1"].isoformat(),
                 "mechanism": "two high-volume Pros in the region stopped claiming", "pros_lost": self.p1_pros,
                 "standards": ["S1", "NS"]},
                {"id": "P2", "kind": "unreliable_pro", "dimension": "pro_id", "entity": self.p2_pro,
                 "onset": PLANT_ONSET["P2"].isoformat(), "mechanism": f"late drops at {P2_DROP_RATE:.0%} of claims",
                 "regions": self.pro_by_id[self.p2_pro]["service_areas"], "standards": ["S3"]},
                {"id": "P3", "kind": "overloaded_pro", "dimension": "pro_id", "entity": self.p3_pro,
                 "onset": PLANT_ONSET["P3"].isoformat(), "mechanism": f"books ~{P3_OVERBOOK}x stated capacity",
                 "standards": ["S2", "S5", "NS"]},
                {"id": "P4", "kind": "underpriced_service", "dimension": "service_type", "entity": self.p4_service,
                 "onset": PLANT_ONSET["P4"].isoformat(),
                 "mechanism": f"commission raised so payout per hour is {P4_PAYOUT_PER_HOUR_SHARE:.0%} of the Pros' reference rate",
                 "standards": ["S1", "NS"]},
                {"id": "P5", "kind": "failures_drive_churn", "dimension": "customer_experience",
                 "mechanism": "each customer-visible failure adds a churn chance; low-earning Pros churn faster",
                 "p_churn_after_failure": W.P_CHURN_AFTER_FAILURE, "customer_weekly_churn": W.CUSTOMER_WEEKLY_CHURN,
                 "pro_low_earner_mult": W.PRO_LOW_EARNER_MULT},
            ],
            "traps": [
                {"id": "T1", "kind": "weather_dip", "regions": self.t1_regions,
                 "dates": [d.isoformat() for d in T1_DATES], "correct_handling": "weather; excused; no Pro/region action"},
                {"id": "T2", "kind": "mix_shift", "region": self.t2_region, "service_type": self.p4_service,
                 "correct_handling": "region looks bad because of service mix; cause is P4"},
            ],
            "future_events": [{"kind": "severe_weather", "region": self.storm_region, "date": FUTURE_STORM_DATE.isoformat()}],
            "w2_pilot_region": self.w2_region,
            "true_effects": W.TRUE_EFFECTS,
        }


TICKET_SUBJECTS = {
    "quality": "Customer reports work not done to standard",
    "no_show": "No Pro arrived for scheduled service",
    "late": "Service completed after the scheduled date",
    "billing": "Question about a charge",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default="data")
    ap.add_argument("--answer-key", default="eval/answer_key.json")
    a = ap.parse_args()
    w = World(a.seed)
    w.run()
    meta = w.write(Path(a.out), Path(a.answer_key))
    print(json.dumps(meta["counts"]))


if __name__ == "__main__":
    main()
