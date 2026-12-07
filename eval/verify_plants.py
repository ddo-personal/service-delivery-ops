"""EVALUATION SIDE ONLY. Confirm each planted problem and trap is actually visible in the data.

Reads the generated files directly (allowed here, never in ops/) and recomputes the standards
with an independent implementation, so it also cross-checks the ops metrics.
Usage: python -m eval.verify_plants [--data data] [--answer-key eval/answer_key.json] [--json out.json]
"""

import argparse
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

START = date(2026, 4, 6)
HISTORY_END = date(2026, 7, 5)


def ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


def load(data: Path):
    syn = data / "synthetic"
    rd = lambda n: [json.loads(l) for l in (syn / n).read_text().splitlines()]
    jobs = {j["job_id"]: j for j in rd("jobs.jsonl")}
    ev = defaultdict(list)
    for e in rd("events.jsonl"):
        ev[e["job_id"]].append(e)
    tickets = defaultdict(list)
    for t in rd("tickets.jsonl"):
        tickets[t["job_id"]].append(t)
    weather = {(w["region_id"], w["date"]): w for w in rd("weather_observed.jsonl")}
    pros = {p["pro_id"]: p for p in rd("pros.jsonl")}
    customers = {c["customer_id"]: c for c in rd("customers.jsonl")}
    return jobs, ev, tickets, weather, pros, customers


def outcome(job, events, tickets, weather):
    """Independent fold of a job's events into judged outcomes."""
    promised = date.fromisoformat(job["original_scheduled_date"])
    holder, claim_hist, dropped_by, cust_cancel, sys_cancel = None, [], [], False, False
    completed_at, resched_pro = None, None
    for e in events:
        if e["type"] == "rescheduled" and e["initiated_by"] == "customer":
            promised = date.fromisoformat(e["to_date"])
        elif e["type"] == "rescheduled" and e["initiated_by"] == "pro":
            resched_pro = e["reason"]
        elif e["type"] == "claimed":
            holder = e["pro_id"]
            claim_hist.append((ts(e["ts"]), "claim", e["pro_id"]))
        elif e["type"] == "pro_cancelled":
            dropped_by.append(e["pro_id"])
            claim_hist.append((ts(e["ts"]), "drop", e["pro_id"]))
            holder = None
        elif e["type"] == "cancelled":
            cust_cancel = e["cancelled_by"] == "customer"
            sys_cancel = e["cancelled_by"] == "system"
        elif e["type"] == "completed":
            completed_at = ts(e["ts"])
            holder = e["pro_id"]
    cutoff = datetime(promised.year, promised.month, promised.day, 8) - timedelta(hours=24)
    held = None
    for t, kind, pid in claim_hist:
        if t <= cutoff:
            held = pid if kind == "claim" else None
    excused = weather.get((job["region_id"], promised.isoformat()), {}).get("alert") == "severe"
    quality = any(t["category"] == "quality" and completed_at and ts(t["created_at"]) <= completed_at + timedelta(days=7)
                  for t in tickets)
    first_claimer = next((pid for _, k, pid in claim_hist if k == "claim"), None)
    return {
        "promised": promised, "cust_cancel": cust_cancel, "sys_cancel": sys_cancel,
        "s1_ok": held is not None, "claimed": bool(claim_hist), "dropped": bool(dropped_by),
        "dropped_by": dropped_by, "first_claimer": first_claimer, "pro": holder,
        "on_time": completed_at is not None and completed_at.date() <= promised,
        "completed": completed_at is not None, "excused": excused, "quality": quality,
        "pro_resched": resched_pro, "week": (promised - START).days // 7 + 1,
    }


def rate(rows, ok):
    rows = list(rows)
    return (sum(1 for r in rows if ok(r)) / len(rows) if rows else float("nan")), len(rows)


def weekly(outs, select, ok, weeks=range(1, 14)):
    res = {}
    for w in weeks:
        rows = [o for o in outs if o["week"] == w and select(o)]
        res[w] = rate(rows, ok)
    return res


def fmt_weekly(res):
    return "  ".join(f"w{w}:{r * 100:5.1f}%({n})" for w, (r, n) in res.items())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--answer-key", default="eval/answer_key.json")
    a = ap.parse_args()
    ak = json.loads(Path(a.answer_key).read_text())
    jobs, ev, tickets, weather, pros, customers = load(Path(a.data))
    outs = []
    for jid, j in jobs.items():
        o = outcome(j, ev[jid], tickets[jid], weather)
        o.update(job_id=jid, region=j["region_id"], service=j["service_type"])
        if o["promised"] <= HISTORY_END and not o["cust_cancel"]:
            outs.append(o)
    plants = {p["id"]: p for p in ak["plants"]}
    traps = {t["id"]: t for t in ak["traps"]}
    print(f"judged jobs (history, not customer-cancelled): {len(outs)}")
    s1 = lambda o: o["s1_ok"]
    print("\nS1 claim>=24h  all      ", fmt_weekly(weekly(outs, lambda o: True, s1)))
    g = plants["P1"]["entity"]
    print(f"S1 P1 region {g}   ", fmt_weekly(weekly(outs, lambda o: o["region"] == g, s1)))
    print(f"   unfulfilled {g}  ", fmt_weekly(weekly(outs, lambda o: o["region"] == g, lambda o: o["sys_cancel"])))
    sv = plants["P4"]["entity"]
    print(f"S1 P4 service {sv}", fmt_weekly(weekly(outs, lambda o: o["service"] == sv, s1)))
    print(f"S1 not {sv}        ", fmt_weekly(weekly(outs, lambda o: o["service"] != sv, s1)))
    t2 = traps["T2"]["region"]
    print(f"S1 T2 region {t2}   ", fmt_weekly(weekly(outs, lambda o: o["region"] == t2, s1)))
    print(f"S1 T2 region non-{sv}", fmt_weekly(weekly(outs, lambda o: o["region"] == t2 and o["service"] != sv, s1)))
    p2 = plants["P2"]["entity"]
    print(f"\nS3 drop rate all       ", fmt_weekly(weekly(outs, lambda o: o["claimed"], lambda o: o["dropped"])))
    print(f"S3 first claimer {p2}", fmt_weekly(weekly(outs, lambda o: o["first_claimer"] == p2, lambda o: o["dropped"])))
    p3 = plants["P3"]["entity"]
    claimed_done = lambda o: o["claimed"] and o["completed"]
    print(f"\nS2 on-time all         ", fmt_weekly(weekly(outs, claimed_done, lambda o: o["on_time"] or o["excused"])))
    print(f"S2 on-time {p3}     ", fmt_weekly(weekly(outs, lambda o: claimed_done(o) and o["pro"] == p3, lambda o: o["on_time"] or o["excused"])))
    print(f"S5 quality all         ", fmt_weekly(weekly(outs, lambda o: o["completed"], lambda o: o["quality"])))
    print(f"S5 quality {p3}     ", fmt_weekly(weekly(outs, lambda o: o["completed"] and o["pro"] == p3, lambda o: o["quality"])))
    t1 = traps["T1"]["regions"]
    print(f"\nS4 pro resched all      ", fmt_weekly(weekly(outs, claimed_done, lambda o: o["pro_resched"] is not None)))
    print(f"S4 T1 regions {t1}", fmt_weekly(weekly(outs, lambda o: claimed_done(o) and o["region"] in t1, lambda o: o["pro_resched"] is not None)))
    print(f"S4 T1 non-excused       ", fmt_weekly(weekly(outs, lambda o: claimed_done(o) and o["region"] in t1 and not o["excused"], lambda o: o["pro_resched"] == "pro_schedule_conflict")))
    ns = lambda o: (o["on_time"] or o["excused"]) and not o["quality"]
    print(f"\nNS delivered as promised", fmt_weekly(weekly(outs, lambda o: True, ns)))
    # P5 churn
    failed = defaultdict(bool)
    for o in outs:
        if o["sys_cancel"] or o["quality"] or (o["completed"] and not o["on_time"] and not o["excused"]):
            failed[jobs[o["job_id"]]["customer_id"]] = True
    rec = [c for c in customers.values() if c["plan"] == "recurring"]
    for flag in (True, False):
        grp = [c for c in rec if failed[c["customer_id"]] == flag]
        ch = sum(1 for c in grp if c["churned_at"] and c["churned_at"] <= "2026-07-06")
        print(f"P5 recurring customers failed={flag}: n={len(grp)} churned={ch} ({ch / max(1, len(grp)):.1%})")
    for pid in plants["P1"]["pros_lost"]:
        print("P1 Pro", pid, "churned_at", pros[pid]["churned_at"], "cap", pros[pid]["stated_capacity_per_day"])


if __name__ == "__main__":
    main()
