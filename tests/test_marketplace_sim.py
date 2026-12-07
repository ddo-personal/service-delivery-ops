from datetime import datetime

from tests.conftest import H


def test_requires_bearer_token(mk):
    assert mk.get("/v1/jobs").status_code == 401
    assert mk.get("/v1/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert mk.get("/v1/jobs", params={"limit": 1}, headers=H).status_code == 200


def test_pagination_is_complete_and_disjoint(mk):
    ids, cursor = [], None
    while True:
        p = mk.get("/v1/jobs", params={"limit": 997, **({"cursor": cursor} if cursor else {})}, headers=H).json()
        ids += [j["job_id"] for j in p["data"]]
        if not p["has_more"]:
            break
        cursor = p["next_cursor"]
    assert len(ids) == len(set(ids)) > 5000


def test_nothing_from_the_future_is_visible(mk, clock):
    now = clock.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    jobs = mk.get("/v1/jobs", params={"limit": 2000}, headers=H).json()["data"]
    assert all(j["requested_at"] <= now and j["updated_at"] <= now for j in jobs)
    ev = mk.get("/v1/events", params={"limit": 2000}, headers=H).json()["data"]
    assert all(e["ts"] <= now for e in ev)


def test_event_feed_cursor_and_clock_advance(mk, clock):
    cursor, n = None, 0
    while True:
        p = mk.get("/v1/events", params={"limit": 2000, **({"after": cursor} if cursor else {})}, headers=H).json()
        n += len(p["data"])
        cursor = p["next_cursor"]
        if not p["has_more"]:
            break
    empty = mk.get("/v1/events", params={"after": cursor}, headers=H).json()
    assert empty["data"] == [] and empty["next_cursor"] == cursor
    mk.post("/_sim/clock/advance", params={"hours": 24})
    new = mk.get("/v1/events", params={"after": cursor, "limit": 2000}, headers=H).json()["data"]
    assert new, "advancing the clock releases new events"
    assert min(e["ts"] for e in new) >= "2026-07-06T07:00:00Z"


def test_sim_controls_not_in_openapi(mk):
    paths = mk.get("/openapi.json").json()["paths"]
    assert all(p.startswith("/v1/") for p in paths)


def test_bad_cursor_is_400(mk):
    assert mk.get("/v1/events", params={"after": "!!!"}, headers=H).status_code == 400
