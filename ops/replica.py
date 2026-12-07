"""The ops app's local replica of marketplace data, built only through the marketplace API.

Backfills on first sync (reference data, jobs, full event history), then stays current by polling
the event feed and fetching jobs updated since the last sync. Everything downstream (standards,
monitoring, agent tools) reads this replica, never the simulators' data files.
"""

import threading
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from ops.clients.marketplace import TS, MarketplaceClient, SimClockClient


class Replica:
    def __init__(self, marketplace: MarketplaceClient, clock: SimClockClient, sources: Optional[list] = None):
        self.mk, self.clock = marketplace, clock
        self.sources = list(sources or [])   # WeatherSource, CrmSource, DispatchSource (ops/sources.py)
        self.healthy_sources = set()
        self.source_errors: Dict[str, str] = {}
        self.lock = threading.RLock()
        self.regions: Dict[str, dict] = {}
        self.service_types: Dict[str, dict] = {}
        self.pros: Dict[str, dict] = {}
        self.customers: Dict[str, dict] = {}
        self.jobs: Dict[str, dict] = {}
        self.events: Dict[str, List[dict]] = defaultdict(list)
        self.cursor: Optional[str] = None
        self.as_of: Optional[datetime] = None
        self.syncs = 0
        self.version = 0          # bumps whenever data changes; caches key on it
        self.extra: Dict[str, object] = {}   # other sources (weather, tickets, ...) attach here

    def sync(self) -> dict:
        now = self.clock.now()
        with self.lock:
            if not self.regions:
                self.regions = {r["region_id"]: r for r in self.mk.regions()}
                self.service_types = {s["service_type"]: s for s in self.mk.service_types()}
            evs, self.cursor = self.mk.events_since(self.cursor)
            for e in evs:
                self.events[e["job_id"]].append(e)
            since = (self.as_of - timedelta(minutes=1)).strftime(TS) if self.as_of else None
            jobs = self.mk.jobs(updated_since=since) if since else self.mk.jobs()
            for j in jobs:
                self.jobs[j["job_id"]] = j
            self.pros = {p["pro_id"]: p for p in self.mk.pros()}
            self.customers = {c["customer_id"]: c for c in self.mk.customers()}
            changed = bool(evs or jobs) or self.as_of != now
            self.as_of = now
            for src in self.sources:
                try:
                    changed = src.sync(self, now) or changed
                    if src.name not in self.healthy_sources:
                        changed = True
                    self.healthy_sources.add(src.name)
                    self.source_errors.pop(src.name, None)
                except Exception as e:   # degrade: standards needing this source are hidden
                    self.healthy_sources.discard(src.name)
                    self.source_errors[src.name] = f"{type(e).__name__}: {e}"
                    changed = True
            self.syncs += 1
            if changed:
                self.version += 1
            return {"as_of": now.strftime(TS), "new_events": len(evs), "jobs_updated": len(jobs),
                    "jobs_total": len(self.jobs), "sources": sorted(self.healthy_sources | {"marketplace"}),
                    "source_errors": dict(self.source_errors)}
