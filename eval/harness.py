"""EVALUATION SIDE ONLY. Shared set-up for the scorers.

For one seed: generate the world into a temporary folder, point the in-process simulators at it,
and build the ops replica and engine through the simulators' APIs (exactly what the ops app does,
with an in-process transport instead of sockets). The generator object stays in memory, so scorers
can compare what the ops side estimated with what the world actually did (ground truth that ops
code can never see).
"""

import importlib
import json
import os
from pathlib import Path
from typing import Dict, List, Optional

os.environ.setdefault("SIM_FAULTS", "off")
os.environ.setdefault("SIM_LATENCY", "off")

from fastapi.testclient import TestClient  # noqa: E402

from datagen.generate import World  # noqa: E402
from simulators.common.service import CLOCK  # noqa: E402
from simulators.world import physics as W  # noqa: E402
from simulators.world import store as store_mod  # noqa: E402

SERVICES = ["marketplace", "weather", "dispatch", "crm", "actions"]
DEV_SEEDS = list(range(1, 21))
HOLDOUT_SEEDS = list(range(1001, 1006))
RESULTS = Path(__file__).resolve().parent / "results"
HOLDOUT_LOG = RESULTS / "holdout_runs.json"
# The eval harness approves experiments inside its own temporary simulated world, standing in for
# the human approver. It is a named non-agent actor so the executor's human check still applies.
STAND_IN_APPROVER = "eval harness (stand-in approver)"


def parse_seeds(s: str) -> List[int]:
    out = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def seeds_from_args(seeds: str, holdout: bool, scorer: str) -> List[int]:
    """Dev seeds freely; hold-out seeds only with --holdout, and each scorer only once (logged)."""
    if not holdout:
        chosen = parse_seeds(seeds)
        if set(chosen) & set(HOLDOUT_SEEDS):
            raise SystemExit("hold-out seeds 1001-1005 run only with --holdout, once, at the end")
        return chosen
    log = json.loads(HOLDOUT_LOG.read_text()) if HOLDOUT_LOG.exists() else {}
    if scorer in log:
        raise SystemExit(f"{scorer} already ran on the hold-out seeds ({log[scorer]}); results are recorded as-is")
    return HOLDOUT_SEEDS


def record_holdout(scorer: str, when: str):
    log = json.loads(HOLDOUT_LOG.read_text()) if HOLDOUT_LOG.exists() else {}
    log[scorer] = when
    HOLDOUT_LOG.parent.mkdir(parents=True, exist_ok=True)
    HOLDOUT_LOG.write_text(json.dumps(log, indent=2))


class SeedWorld:
    """One generated world, served by the in-process simulators, with an ops replica on top."""

    def __init__(self, seed: int, tmp: Path):
        self.seed = seed
        self.dir = Path(tmp) / f"seed{seed}"
        self.world = World(seed)
        self.world.run()
        self.world.write(self.dir, self.dir / "answer_key.json")
        self.answer_key = json.loads((self.dir / "answer_key.json").read_text())
        self.http: Dict[str, TestClient] = {}
        self.replica = None
        self.engine = None

    # ------------------------------------------------------------------ serve and sync
    def serve(self, at=None):
        """(Re)load this seed's world from disk into the simulators: untouched by any action."""
        store_mod.get_store(self.dir)
        CLOCK.set(at or W.NOW0)
        disp = importlib.import_module("simulators.dispatch.app")
        if hasattr(disp, "_by_orig_date"):
            disp._by_orig_date.clear()
        for n in SERVICES:
            app = importlib.import_module(f"simulators.{n}.app").app
            app.state.faults.enabled = False
            app.state.faults.latency = False
            self.http[n] = TestClient(app)
        return self

    def api(self, name: str):
        from ops.clients.base import ApiClient
        return ApiClient(name, "http://testserver", f"dev-{name}-token", http=self.http[name], sleep=lambda s: None)

    def connect(self):
        """A fresh ops replica and engine over the simulators' APIs."""
        from ops.clients.marketplace import MarketplaceClient, SimClockClient
        from ops.clients.others import CrmClient, DispatchClient, WeatherClient
        from ops.engine import Engine
        from ops.replica import Replica
        from ops.sources import CrmSource, DispatchSource, WeatherSource
        mk = self.api("marketplace")
        self.replica = Replica(MarketplaceClient(mk), SimClockClient(mk), [
            WeatherSource(WeatherClient(self.api("weather"))), CrmSource(CrmClient(self.api("crm"))),
            DispatchSource(DispatchClient(self.api("dispatch")))])
        self.replica.sync()
        self.engine = Engine(self.replica)
        return self.engine

    def executor(self, db_path: str = ":memory:"):
        from ops.clients.actions import ActionsClient
        from ops.execution import Executor
        from ops.opsdb import OpsDB
        db = OpsDB(db_path)
        return db, Executor(db, ActionsClient(self.api("actions"), simulated=True), lambda: self.replica.as_of)

    def advance(self, hours: float):
        CLOCK.advance(hours)
        self.replica.sync()

    @staticmethod
    def reset_default():
        store_mod.get_store(store_mod.DEFAULT_DATA)
        CLOCK.set(W.NOW0)

    # ------------------------------------------------------------------ answer key helpers
    def plant(self, pid: str) -> dict:
        return next(p for p in self.answer_key["plants"] if p["id"] == pid)

    def trap(self, tid: str) -> dict:
        return next(t for t in self.answer_key["traps"] if t["id"] == tid)


def write_result(name: str, seeds: List[int], holdout: bool, summary: dict, per_seed: dict,
                 extra: Optional[dict] = None) -> Path:
    from datetime import datetime, timezone
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = RESULTS / f"{name}_{'holdout' if holdout else 'dev'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"scorer": name, "seeds": seeds, "holdout": holdout, "run_at": when,
                               "as_of": W.NOW0.isoformat(), **(extra or {}), "summary": summary,
                               "per_seed": per_seed}, indent=2, default=str))
    if holdout:
        record_holdout(name, when)
    return out


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None
