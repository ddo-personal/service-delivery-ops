"""Ties the replica to outcomes and standards, with caching keyed on the replica version."""

from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from ops import config
from ops.outcomes import JobOutcome, attach_quality, attach_weather, fold
from ops.replica import Replica
from ops.standards import Judgement, enabled_standards, judge, status

DIMENSIONS = ("region", "service_type", "vertical", "pro_id", "delivery_model")


class Engine:
    def __init__(self, replica: Replica, std_cfg: Optional[dict] = None, det_cfg: Optional[dict] = None,
                 sources: Optional[Set[str]] = None):
        self.replica = replica
        self.std_cfg = std_cfg or config.standards()
        self.det_cfg = det_cfg or config.detection()
        self._fixed_sources = set(sources) if sources else None
        self._cache_version = -1
        self._outcomes: Dict[str, JobOutcome] = {}
        self._judged: Dict[str, List[Tuple[JobOutcome, Judgement]]] = {}

    @property
    def sources(self) -> Set[str]:
        if self._fixed_sources is not None:
            return self._fixed_sources
        return {"marketplace"} | set(self.replica.healthy_sources)

    @property
    def now(self) -> datetime:
        return self.replica.as_of

    def standards(self) -> List[str]:
        return enabled_standards(self.sources, self.std_cfg)

    def _refresh(self):
        r = self.replica
        key = (r.version, frozenset(self.sources))
        if self._cache_version == key:
            return
        lead = self.std_cfg["standards"]["S1"]["claim_lead_hours"]
        wsh = self.std_cfg["service_window_start_hour"]
        with r.lock:
            outs = {jid: fold(j, r.events.get(jid, []), wsh, lead) for jid, j in r.jobs.items()}
            severe = r.extra.get("severe_days") if "weather" in self.sources else None
            tickets = r.extra.get("quality_ticket_times") if "crm" in self.sources else None
        for o in outs.values():
            if severe is not None:
                attach_weather(o, severe)
            if tickets is not None:
                attach_quality(o, tickets)
        self._outcomes = outs
        self._judged = {}
        self._cache_version = key

    def outcomes(self) -> Dict[str, JobOutcome]:
        self._refresh()
        return self._outcomes

    def judged(self, code: str) -> List[Tuple[JobOutcome, Judgement]]:
        self._refresh()
        if code not in self._judged:
            rows = []
            for o in self._outcomes.values():
                j = judge(code, o, self.now, self.std_cfg)
                if j is not None:
                    rows.append((o, j))
            self._judged[code] = rows
        return self._judged[code]

    def status(self, code: str) -> dict:
        return status(code, self.judged(code), self.now, self.std_cfg)

    def all_status(self) -> List[dict]:
        return [self.status(c) for c in self.standards()]

    def dim_value(self, o: JobOutcome, j: Judgement, dim: str) -> Optional[str]:
        if dim == "region":
            return o.region_id
        if dim == "service_type":
            return o.service_type
        if dim == "vertical":
            return o.vertical
        if dim == "pro_id":
            return j.pro_id
        if dim == "delivery_model":
            p = self.replica.pros.get(j.pro_id) if j.pro_id else None
            return p["delivery_model"] if p else None
        raise KeyError(dim)
