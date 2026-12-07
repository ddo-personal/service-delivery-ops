"""The simulated world's data, loaded once per process and shared by all simulators.

Reveals the pre-generated timeline as of the shared clock: records and events dated after "now"
are invisible. Executed actions (actions simulator) can replace a job's not-yet-happened events.
"""

import bisect
import json
import os
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_DATA = Path(os.environ.get("SIM_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))


def _ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


class WorldStore:
    def __init__(self, data_dir: Path = DEFAULT_DATA):
        syn = Path(data_dir) / "synthetic"
        rd = lambda n: [json.loads(l) for l in (syn / n).read_text().splitlines() if l]
        self.meta = json.loads((syn / "meta.json").read_text())
        self.regions = json.loads((syn / "regions.json").read_text())
        self.verticals = json.loads((syn / "verticals.json").read_text())
        self.service_types = json.loads((syn / "service_types.json").read_text())
        self.customers = {c["customer_id"]: c for c in rd("customers.jsonl")}
        self.pros = {p["pro_id"]: p for p in rd("pros.jsonl")}
        self.bookings = {b["booking_id"]: b for b in rd("bookings.jsonl")}
        self.jobs = {j["job_id"]: j for j in rd("jobs.jsonl")}
        self.tickets = rd("tickets.jsonl")
        self.pro_days = {(d["pro_id"], d["date"]): d for d in rd("pro_days.jsonl")}
        self.weather = {(w["region_id"], w["date"]): w for w in rd("weather_observed.jsonl")}
        self.lock = threading.RLock()
        self.events: List[dict] = rd("events.jsonl")
        for e in self.events:
            e["_t"] = _ts(e["ts"])
        self.events.sort(key=lambda e: (e["_t"], e["event_id"]))
        self._keys = [(e["_t"], e["event_id"]) for e in self.events]
        self.by_job: Dict[str, List[dict]] = defaultdict(list)
        for e in self.events:
            self.by_job[e["job_id"]].append(e)
        self.next_event_id = max(e["event_id"] for e in self.events) + 1
        self.job_ids_sorted = sorted(self.jobs)
        self.next_ticket_no = max(int(t["ticket_id"].split("-")[1]) for t in self.tickets) + 1 if self.tickets else 1
        # Hidden world mechanics, simulator-side only (used by the actions simulator; never served)
        priv = Path(data_dir) / "world_private" / "world.json"
        self.private = json.loads(priv.read_text()) if priv.exists() else {"latent_pros": {}, "true_effects": {},
                                                                            "effective_capacity_overrides": {}}
        self.actions: List[dict] = []           # executed action records (actions simulator)
        self.idempotency: Dict[str, dict] = {}

    # ------------------------------------------------------------ events
    def visible_events_after(self, key, now: datetime, limit: int, types=None):
        """Events with key > `key` and ts <= now, in (ts, event_id) order."""
        with self.lock:
            i = bisect.bisect_right(self._keys, key) if key else 0
            out = []
            while i < len(self.events) and len(out) < limit:
                e = self.events[i]
                if e["_t"] > now:
                    break
                if not types or e["type"] in types:
                    out.append(e)
                i += 1
            more = i < len(self.events) and self.events[i]["_t"] <= now
            return out, more

    def job_events(self, job_id: str, now: datetime) -> List[dict]:
        with self.lock:
            return [e for e in self.by_job.get(job_id, []) if e["_t"] <= now]

    def replace_future_events(self, job_id: str, now: datetime, new_events: List[dict]):
        """Used by executed actions: drop the job's events after `now`, add the new branch."""
        with self.lock:
            keep = [e for e in self.events if not (e["job_id"] == job_id and e["_t"] > now)]
            for ne in new_events:
                ne = dict(ne)
                ne["event_id"] = self.next_event_id
                self.next_event_id += 1
                ne["_t"] = _ts(ne["ts"])
                keep.append(ne)
            keep.sort(key=lambda e: (e["_t"], e["event_id"]))
            self.events = keep
            self._keys = [(e["_t"], e["event_id"]) for e in keep]
            self.by_job[job_id] = [e for e in keep if e["job_id"] == job_id]

    def replace_future_tickets(self, job_id: str, now: datetime, new_tickets: List[dict]):
        """Executed actions: drop the job's tickets created after `now`, add the new branch's."""
        nows = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.lock:
            self.tickets = [t for t in self.tickets if not (t["job_id"] == job_id and t["created_at"] > nows)]
            for t in new_tickets:
                t = dict(t, ticket_id=f"TKT-{self.next_ticket_no:05d}")
                self.next_ticket_no += 1
                self.tickets.append(t)
            self.tickets.sort(key=lambda t: t["created_at"])

    # ------------------------------------------------------------ state folding
    def job_state(self, job_id: str, now: datetime) -> Optional[dict]:
        job = self.jobs[job_id]
        if _ts(job["requested_at"]) > now:
            return None
        st = {**job, "status": "requested", "pro_id": None, "scheduled_date": job["original_scheduled_date"],
              "claimed_at": None, "started_at": None, "completed_at": None, "paid_at": None,
              "cancelled_at": None, "cancelled_by": None, "cancel_reason": None,
              "reschedule_count": 0, "pro_drop_count": 0, "incentive_total": 0.0, "updated_at": job["requested_at"]}
        for e in self.job_events(job_id, now):
            t = e["type"]
            if t == "priced":
                st["status"] = "priced"
            elif t == "offered":
                st["status"] = "offered"
            elif t == "claimed":
                st.update(status="claimed", pro_id=e["pro_id"], claimed_at=e["ts"])
            elif t == "reassigned":
                st["pro_id"] = e["pro_id"]
            elif t == "pro_cancelled":
                st.update(status="offered", pro_id=None, claimed_at=None)
                st["pro_drop_count"] += 1
            elif t == "rescheduled":
                st["scheduled_date"] = e["to_date"]
                st["reschedule_count"] += 1
            elif t == "started":
                st.update(status="in_progress", started_at=e["ts"])
            elif t == "completed":
                st.update(status="completed", completed_at=e["ts"])
            elif t == "paid":
                st.update(status="paid", paid_at=e["ts"])
            elif t == "cancelled":
                st.update(status="cancelled", cancelled_at=e["ts"], cancelled_by=e["cancelled_by"],
                          cancel_reason=e["reason"])
            elif t == "incentive_applied":
                st["incentive_total"] += e.get("amount", 0.0)
                st["pro_payout"] = e.get("new_pro_payout", st["pro_payout"])
            st["updated_at"] = e["ts"]
        return st


_STORE: Optional[WorldStore] = None
_STORE_LOCK = threading.Lock()


def get_store(data_dir: Optional[Path] = None) -> WorldStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or data_dir is not None:
            _STORE = WorldStore(data_dir or DEFAULT_DATA)
        return _STORE
