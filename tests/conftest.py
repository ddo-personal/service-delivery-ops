import os

os.environ.setdefault("SIM_LATENCY", "off")
os.environ.setdefault("SIM_FAULTS", "off")
os.environ["OPS_STATE_DB"] = ":memory:"      # tests never touch ops_state/

import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)

import pytest
from fastapi.testclient import TestClient

from simulators.common.service import CLOCK
from simulators.world import physics as W

H = {"Authorization": "Bearer dev-marketplace-token"}


@pytest.fixture
def clock():
    CLOCK.set(W.NOW0)
    yield CLOCK
    CLOCK.set(W.NOW0)


@pytest.fixture
def mk_app(clock):
    from simulators.marketplace.app import app
    app.state.faults.enabled = False
    app.state.faults.latency = False
    return app


@pytest.fixture
def mk(mk_app):
    return TestClient(mk_app)


@pytest.fixture
def replica(mk):
    from ops.clients.base import ApiClient
    from ops.clients.marketplace import MarketplaceClient, SimClockClient
    from ops.replica import Replica
    api = ApiClient("marketplace", "http://testserver", "dev-marketplace-token", http=mk, sleep=lambda s: None)
    r = Replica(MarketplaceClient(api), SimClockClient(api))
    r.sync()
    return r


def _sim(module):
    import importlib
    app = importlib.import_module(module).app
    app.state.faults.enabled = False
    app.state.faults.latency = False
    return TestClient(app)


@pytest.fixture
def all_http(mk):
    return {"marketplace": mk, "weather": _sim("simulators.weather.app"),
            "dispatch": _sim("simulators.dispatch.app"), "crm": _sim("simulators.crm.app"),
            "actions": _sim("simulators.actions.app")}


@pytest.fixture
def fresh_world(clock):
    """Reload the simulated world before and after a test that executes actions (they change it)."""
    from simulators.world.store import DEFAULT_DATA, get_store
    get_store(DEFAULT_DATA)
    yield
    get_store(DEFAULT_DATA)


@pytest.fixture
def full_replica(all_http):
    from ops.clients.base import ApiClient
    from ops.clients.marketplace import MarketplaceClient, SimClockClient
    from ops.clients.others import CrmClient, DispatchClient, WeatherClient
    from ops.replica import Replica
    from ops.sources import CrmSource, DispatchSource, WeatherSource
    api = lambda n, tok: ApiClient(n, "http://testserver", tok, http=all_http[n], sleep=lambda s: None)
    mk = api("marketplace", "dev-marketplace-token")
    r = Replica(MarketplaceClient(mk), SimClockClient(mk), [
        WeatherSource(WeatherClient(api("weather", "dev-weather-token"))),
        CrmSource(CrmClient(api("crm", "dev-crm-token"))),
        DispatchSource(DispatchClient(api("dispatch", "dev-dispatch-token")))])
    r.sync()
    return r
