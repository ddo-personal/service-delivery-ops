"""Source syncers: pull weather, support tickets and dispatch capacity through their APIs into the
replica (replica.extra), after each marketplace sync. Each returns True if anything changed."""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Set, Tuple

from ops.clients.others import CrmClient, DispatchClient, WeatherClient

TS = "%Y-%m-%dT%H:%M:%SZ"


def _season_start(replica) -> str:
    dates = [j["original_scheduled_date"] for j in replica.jobs.values()]
    return min(dates) if dates else replica.as_of.date().isoformat()


class WeatherSource:
    name = "weather"

    def __init__(self, client: WeatherClient):
        self.c = client
        self.through = None          # last observed date fetched
        self.obs: Dict[Tuple[str, str], dict] = {}

    def sync(self, replica, now: datetime) -> bool:
        yesterday = (now.date() - timedelta(days=1)).isoformat()
        changed = False
        if self.through != yesterday:
            lo = (datetime.strptime(self.through, "%Y-%m-%d").date() + timedelta(days=1)).isoformat() \
                if self.through else _season_start(replica)
            if lo <= yesterday:
                for w in self.c.history(lo, yesterday):
                    self.obs[(w["region_id"], w["date"])] = w
            self.through = yesterday
            changed = True
        fc = self.c.forecast(days=8)
        ex = replica.extra
        ex["weather_observed"] = self.obs
        ex["severe_days"] = {k for k, w in self.obs.items() if w["alert"] == "severe"}
        ex["weather_forecast"] = {(f["region_id"], f["date"]): f for f in fc}
        new_fc = {(f["region_id"], f["date"]) for f in fc if f["alert"] == "severe"}
        if new_fc != ex.get("severe_forecast"):
            changed = True
        ex["severe_forecast"] = new_fc
        return changed


class CrmSource:
    name = "crm"

    def __init__(self, client: CrmClient):
        self.c = client
        self.tickets: Dict[str, dict] = {}
        self.last = None

    def sync(self, replica, now: datetime) -> bool:
        rows = self.c.tickets(created_from=self.last) if self.last else self.c.tickets()
        for t in rows:
            self.tickets[t["ticket_id"]] = t
        self.last = (now - timedelta(days=4)).strftime(TS)   # refetch recent ones to pick up status changes
        q = defaultdict(list)
        for t in self.tickets.values():
            if t["category"] == "quality":
                q[t["job_id"]].append(datetime.strptime(t["created_at"], TS))
        before = replica.extra.get("quality_ticket_times")
        replica.extra["tickets"] = self.tickets
        replica.extra["quality_ticket_times"] = dict(q)
        return before is None or len(before) != len(q) or bool(rows)


class DispatchSource:
    name = "dispatch"

    def __init__(self, client: DispatchClient, horizon_days: int = 3):
        self.c, self.horizon = client, horizon_days

    def sync(self, replica, now: datetime) -> bool:
        cap, slots = {}, {}
        for k in range(self.horizon + 1):
            d = (now.date() + timedelta(days=k)).isoformat()
            for r in self.c.availability(d):
                cap[(r["pro_id"], d)] = r["capacity_jobs"]
                slots[(r["pro_id"], d)] = r["open_slots"]
        changed = cap != replica.extra.get("capacity") or slots != replica.extra.get("open_slots")
        replica.extra["capacity"] = cap
        replica.extra["open_slots"] = slots
        return changed
