"""Weather data vendor simulator: observed history, forecasts issued as of "now", and alerts.

Forecasts are noisy versions of what will be observed, with error growing with lead time, and are
deterministic for a given (region, date, issue date). Severe weather is usually, not always,
forecast; occasional false alarms happen, as with real forecasts.
"""

import random
from datetime import date, datetime, timedelta
from typing import List, Literal, Optional

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel

from simulators.common.service import iso, make_app
from simulators.world import physics as W
from simulators.world.store import get_store

MAX_LEAD_DAYS = 7
AlertLevel = Literal["none", "advisory", "severe"]


class Observation(BaseModel):
    region_id: str
    date: str
    kind: Literal["observed"]
    precip_mm: float
    temp_c: float
    wind_kph: float
    alert: AlertLevel


class Forecast(BaseModel):
    region_id: str
    date: str
    kind: Literal["forecast"]
    issued_at: str
    lead_days: int
    precip_mm: float
    precip_probability: float
    temp_c: float
    wind_kph: float
    alert: AlertLevel


class Alert(BaseModel):
    region_id: str
    date: str
    level: Literal["advisory", "severe"]
    kind: Literal["observed", "forecast"]
    issued_at: str
    headline: str


class ObservationList(BaseModel):
    data: List[Observation]


class ForecastList(BaseModel):
    data: List[Forecast]


class AlertList(BaseModel):
    data: List[Alert]


app = make_app(
    "weather", "Weather Data API (simulator)",
    "Simulated commercial weather vendor: observed daily history, 7-day forecasts issued as of now, and "
    "weather alerts by region. Synthetic data.",
    token_env="WEATHER_TOKEN", default_token="dev-weather-token")


def _regions(region_id: Optional[str]):
    ids = [r["region_id"] for r in get_store().regions]
    if region_id and region_id not in ids:
        raise HTTPException(404, detail={"error": "unknown_region"})
    return [region_id] if region_id else ids


def _date(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, detail={"error": "invalid_date", "value": s})


def forecast_for(region_id: str, d: date, now: datetime) -> Optional[dict]:
    issue = now.date()
    lead = (d - issue).days
    obs = get_store().weather.get((region_id, d.isoformat()))
    if obs is None or lead < 0 or lead > MAX_LEAD_DAYS:
        return None
    r = random.Random(f"{region_id}|{d.isoformat()}|{issue.isoformat()}")
    precip = max(0.0, obs["precip_mm"] + r.gauss(0, 2 + 1.5 * lead))
    prob = 1 / (1 + 2.718281828 ** (-(precip - 3) / 3))
    a = obs["alert"]
    if a == "severe":
        hit = 0.95 if lead <= 2 else 0.8 if lead <= 4 else 0.55
        alert = "severe" if r.random() < hit else "advisory"
    elif a == "advisory":
        alert = "advisory" if r.random() < 0.7 else "none"
    else:
        x = r.random()
        alert = "severe" if x < 0.003 else "advisory" if x < 0.02 else "none"
    return {"region_id": region_id, "date": d.isoformat(), "kind": "forecast",
            "issued_at": iso(datetime.combine(issue, datetime.min.time()) + timedelta(hours=5)),
            "lead_days": lead, "precip_mm": precip, "precip_probability": prob,
            "temp_c": obs["temp_c"] + r.gauss(0, 1 + 0.5 * lead),
            "wind_kph": max(0.0, obs["wind_kph"] + r.gauss(0, 2 + lead)), "alert": alert}


HEADLINES = {"severe": "Severe weather warning: heavy rain and strong winds",
             "advisory": "Weather advisory: heavy rain possible"}


@app.get("/v1/history", response_model=ObservationList, tags=["weather"])
def history(request: Request, date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to"),
            region_id: Optional[str] = None):
    """Observed daily weather. Only complete days (before today) are available."""
    now = request.app.state.clock.now
    lo, hi = _date(date_from), min(_date(date_to), now.date() - timedelta(days=1))
    if (hi - lo).days > 200:
        raise HTTPException(400, detail={"error": "range_too_large", "max_days": 200})
    out, s = [], get_store()
    for g in _regions(region_id):
        d = lo
        while d <= hi:
            w = s.weather.get((g, d.isoformat()))
            if w:
                out.append({**w, "kind": "observed"})
            d += timedelta(days=1)
    return {"data": out}


@app.get("/v1/forecast", response_model=ForecastList, tags=["weather"])
def forecast(request: Request, region_id: Optional[str] = None,
             days: int = Query(MAX_LEAD_DAYS, ge=1, le=MAX_LEAD_DAYS + 1)):
    """Daily forecast for today and the next days, issued as of now."""
    now = request.app.state.clock.now
    out = []
    for g in _regions(region_id):
        for k in range(days):
            f = forecast_for(g, now.date() + timedelta(days=k), now)
            if f:
                out.append(f)
    return {"data": out}


@app.get("/v1/alerts", response_model=AlertList, tags=["weather"])
def alerts(request: Request, date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to"),
           region_id: Optional[str] = None):
    """Alerts by region and day: observed for past days, forecast for today onward (up to 7 days)."""
    now = request.app.state.clock.now
    lo, hi = _date(date_from), _date(date_to)
    out, s = [], get_store()
    for g in _regions(region_id):
        d = lo
        while d <= hi:
            if d < now.date():
                w = s.weather.get((g, d.isoformat()))
                if w and w["alert"] != "none":
                    out.append({"region_id": g, "date": d.isoformat(), "level": w["alert"], "kind": "observed",
                                "issued_at": iso(datetime.combine(d, datetime.min.time()) - timedelta(hours=12)),
                                "headline": HEADLINES[w["alert"]]})
            else:
                f = forecast_for(g, d, now)
                if f and f["alert"] != "none":
                    out.append({"region_id": g, "date": d.isoformat(), "level": f["alert"], "kind": "forecast",
                                "issued_at": f["issued_at"], "headline": HEADLINES[f["alert"]]})
            d += timedelta(days=1)
    return {"data": out}
