"""Contract tests: every request the ops clients send, and every response they get, must conform to
the committed OpenAPI spec of that service. Also: committed specs must match the simulators' code."""
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
import yaml
from openapi_core import OpenAPI
from openapi_core.datatypes import RequestParameters
from werkzeug.datastructures import Headers, ImmutableMultiDict

from scripts.export_openapi import SERVICES, dump, spec_for

ROOT = Path(__file__).resolve().parents[1]


class Req:
    def __init__(self, r: httpx.Request):
        u = urlsplit(str(r.url))
        self.host_url = f"{u.scheme}://{u.netloc}"
        self.path = u.path
        self.method = r.method.lower()
        self.body = r.content or None
        self.content_type = r.headers.get("content-type", "application/octet-stream")
        self.parameters = RequestParameters(query=ImmutableMultiDict(parse_qsl(u.query, keep_blank_values=True)),
                                            header=Headers(dict(r.headers)), cookie=ImmutableMultiDict())


class Resp:
    def __init__(self, r: httpx.Response):
        self.status_code = r.status_code
        self.content_type = r.headers.get("content-type", "application/json")
        self.headers = Headers(dict(r.headers))
        self.data = r.content


def load_spec(svc):
    spec = yaml.safe_load((ROOT / "openapi" / f"{svc}.yaml").read_text())
    spec["servers"] = [{"url": "http://testserver"}]
    return OpenAPI.from_dict(spec)


@pytest.mark.parametrize("svc", list(SERVICES))
def test_committed_spec_matches_simulator(svc):
    committed = (ROOT / "openapi" / f"{svc}.yaml").read_text()
    assert committed == dump(spec_for(svc)), f"openapi/{svc}.yaml is stale: run python -m scripts.export_openapi"


def test_ops_clients_conform_to_specs(all_http, fresh_world):
    seen = {svc: [] for svc in all_http}

    def hook(svc):
        def on_response(resp):
            resp.read()
            if resp.request.url.path.startswith("/v1/"):
                seen[svc].append(resp)
        return on_response

    for svc, client in all_http.items():
        client.event_hooks = {"response": [hook(svc)]}
    # exercise the clients: a full replica sync, then single-resource calls
    from tests.conftest import _sim  # noqa
    from ops.clients.base import ApiClient
    from ops.clients.marketplace import MarketplaceClient, SimClockClient
    from ops.clients.others import CrmClient, DispatchClient, WeatherClient
    from ops.replica import Replica
    from ops.sources import CrmSource, DispatchSource, WeatherSource
    api = lambda n: ApiClient(n, "http://testserver", f"dev-{n}-token", http=all_http[n], sleep=lambda s: None)
    mk, wx, dp, cr = api("marketplace"), api("weather"), api("dispatch"), api("crm")
    r = Replica(MarketplaceClient(mk), SimClockClient(mk),
                [WeatherSource(WeatherClient(wx)), CrmSource(CrmClient(cr)), DispatchSource(DispatchClient(dp))])
    r.sync()
    m = MarketplaceClient(mk)
    jid = next(iter(r.jobs))
    m.job(jid), m.job_events(jid), m.payouts(pro_id="PRO-0001"), m.customers(region_id="RGN-01")
    pid = next(iter(r.pros))
    d = DispatchClient(dp)
    d.workload(pid, "2026-07-07"), d.pro_availability(pid, "2026-07-01", "2026-07-08"), d.service_areas()
    w = WeatherClient(wx)
    w.alerts("2026-06-01", "2026-07-10"), w.forecast(region_id="RGN-01", days=3)
    tid = next(iter(r.extra["tickets"]))
    CrmClient(cr).ticket(tid)
    with pytest.raises(Exception):
        m.job("JOB-999999")            # the 404 response is validated against the spec too
    # actions: dry-run, execute (approved), list, get, and the 403 / 422 / 404 error bodies
    from ops.clients.actions import ActionsClient
    ac_api = api("actions")
    ac = ActionsClient(ac_api, simulated=True)
    open_job = next(j for j in r.jobs.values() if j["status"] in ("requested", "priced", "offered")
                    and j["scheduled_date"] > r.as_of.strftime("%Y-%m-%d"))
    done_job = next(j for j in r.jobs.values() if j["status"] in ("completed", "paid"))
    body = {"type": "offer_incentive", "job_id": open_job["job_id"], "params": {"amount": 10}}
    assert ac.dry_run(body)["valid"]
    assert not ac.dry_run({**body, "job_id": done_job["job_id"]})["valid"]
    rec = ac.execute({**body, "approval_id": "PRP-TEST1", "requested_by": "contract test"}, "contract-1")
    assert ac.get(rec["action_id"])["action_id"] == rec["action_id"] and ac.list(job_id=open_job["job_id"])
    for bad in ({**body},                                                        # 403: no approval
                {**body, "job_id": done_job["job_id"], "approval_id": "PRP-TEST2"}):  # 422: invalid now
        with pytest.raises(Exception):
            ac_api.post("/v1/actions", bad, headers={"Idempotency-Key": "contract-bad"})
    with pytest.raises(Exception):
        ac.get("ACT-missing")
    assert {x.status_code for x in seen["actions"]} >= {200, 201, 403, 404, 422}

    checked = 0
    for svc, resps in seen.items():
        oa = load_spec(svc)
        assert resps, f"no calls recorded for {svc}"
        for resp in resps:
            oa.validate_request(Req(resp.request))
            oa.validate_response(Req(resp.request), Resp(resp))
            checked += 1
    assert checked > 20


def test_sync_survives_faults_and_error_bodies_conform(all_http, clock):
    """With seeded 503/429 faults on (raised rate), the replica still syncs completely via retries."""
    from ops.clients.base import ApiClient
    from ops.clients.marketplace import MarketplaceClient, SimClockClient
    from ops.replica import Replica
    mk_http = all_http["marketplace"]
    faults = mk_http.app.state.faults
    faults.enabled, faults.p_503, faults.p_429 = True, 0.10, 0.05
    errors = []
    mk_http.event_hooks = {"response": [lambda r: (r.read(), errors.append(r) if r.status_code in (429, 503) else None)]}
    try:
        api = ApiClient("marketplace", "http://testserver", "dev-marketplace-token", http=mk_http, retries=8,
                        sleep=lambda s: None)
        r = Replica(MarketplaceClient(api), SimClockClient(api))
        r.sync()
    finally:
        faults.enabled, faults.p_503, faults.p_429 = False, 0.02, 0.01
    assert errors, "faults should have fired"
    assert len(r.jobs) > 10000 and sum(len(v) for v in r.events.values()) > 70000
    oa = load_spec("marketplace")
    for resp in errors:
        oa.validate_response(Req(resp.request), Resp(resp))
