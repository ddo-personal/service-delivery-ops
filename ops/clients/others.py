"""Clients for the weather, dispatch and support/CRM APIs (see openapi/*.yaml)."""

from typing import List, Optional

from ops.clients.base import ApiClient


class WeatherClient:
    def __init__(self, api: ApiClient):
        self.api = api

    def history(self, date_from: str, date_to: str, region_id: Optional[str] = None) -> List[dict]:
        return self.api.get("/v1/history", **{"from": date_from, "to": date_to, "region_id": region_id})["data"]

    def forecast(self, region_id: Optional[str] = None, days: int = 8) -> List[dict]:
        return self.api.get("/v1/forecast", region_id=region_id, days=days)["data"]

    def alerts(self, date_from: str, date_to: str, region_id: Optional[str] = None) -> List[dict]:
        return self.api.get("/v1/alerts", **{"from": date_from, "to": date_to, "region_id": region_id})["data"]


class DispatchClient:
    def __init__(self, api: ApiClient):
        self.api = api

    def availability(self, date: str, region_id: Optional[str] = None) -> List[dict]:
        return self.api.get("/v1/availability", date=date, region_id=region_id)["data"]

    def pro_availability(self, pro_id: str, date_from: str, date_to: str) -> List[dict]:
        return self.api.get(f"/v1/pros/{pro_id}/availability", **{"from": date_from, "to": date_to})["data"]

    def workload(self, pro_id: str, date: str) -> dict:
        return self.api.get(f"/v1/pros/{pro_id}/workload", date=date)

    def service_areas(self) -> List[dict]:
        return self.api.get("/v1/service-areas")["data"]


class CrmClient:
    def __init__(self, api: ApiClient, page_size: int = 1000):
        self.api, self.page_size = api, page_size

    def tickets(self, **filters) -> List[dict]:
        return self.api.paginate("/v1/tickets", self.page_size, **filters)

    def ticket(self, ticket_id: str) -> dict:
        return self.api.get(f"/v1/tickets/{ticket_id}")
