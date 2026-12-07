"""Marketplace platform API client (see openapi/marketplace.yaml)."""

from datetime import datetime
from typing import Iterator, List, Optional, Tuple

from ops.clients.base import ApiClient

TS = "%Y-%m-%dT%H:%M:%SZ"


class MarketplaceClient:
    def __init__(self, api: ApiClient, page_size: int = 1000):
        self.api, self.page_size = api, page_size

    def regions(self) -> List[dict]:
        return self.api.get("/v1/regions")["data"]

    def service_types(self) -> List[dict]:
        return self.api.get("/v1/service-types")["data"]

    def pros(self, **filters) -> List[dict]:
        return self.api.paginate("/v1/pros", self.page_size, **filters)

    def customers(self, **filters) -> List[dict]:
        return self.api.paginate("/v1/customers", self.page_size, **filters)

    def jobs(self, **filters) -> List[dict]:
        return self.api.paginate("/v1/jobs", self.page_size, **filters)

    def job(self, job_id: str) -> dict:
        return self.api.get(f"/v1/jobs/{job_id}")

    def job_events(self, job_id: str) -> List[dict]:
        return self.api.get(f"/v1/jobs/{job_id}/events")["data"]

    def events_since(self, cursor: Optional[str], page_size: int = 2000) -> Tuple[List[dict], Optional[str]]:
        """Drain the event feed from `cursor`. Returns (events, new_cursor)."""
        out = []
        while True:
            page = self.api.get("/v1/events", after=cursor, limit=page_size)
            out.extend(page["data"])
            cursor = page["next_cursor"] or cursor
            if not page["has_more"]:
                return out, cursor

    def payouts(self, **filters) -> List[dict]:
        return self.api.paginate("/v1/payouts", self.page_size, **filters)


class SimClockClient:
    """Reads 'now'. With clock source 'simulator' it asks the simulators' shared clock (simulation only);
    with 'system' it uses wall-clock time, as a production deployment would."""

    def __init__(self, api: Optional[ApiClient], source: str = "simulator"):
        self.api, self.source = api, source

    def now(self) -> datetime:
        if self.source == "system" or self.api is None:
            return datetime.utcnow().replace(microsecond=0)
        return datetime.strptime(self.api.http.get("/_sim/clock").json()["now"], TS)

    def advance(self, hours: float) -> datetime:
        if self.source != "simulator":
            raise RuntimeError("clock control exists only for simulators")
        r = self.api.http.post("/_sim/clock/advance", params={"hours": hours})
        r.raise_for_status()
        return datetime.strptime(r.json()["now"], TS)
