"""Ops app: Service Delivery dashboard + JSON API. Reads only through the simulators' APIs.

A background thread syncs the replica from the marketplace event feed every few seconds
(near-real-time monitoring). Simulation-only clock controls call the simulators' /_sim endpoints and
are labelled as simulator controls in the UI.
"""

import json
import os
import threading
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, Optional

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import uuid

from ops import at_risk, claude_code_runs, cli_tools, config, effectiveness, experiments, monitoring, retention, wbr
from ops.agents.tools import ToolContext, ToolError
from ops.candidates import Builder
from ops.agents import analysis, intervention, recording
from ops.clients.actions import ActionsClient
from ops.clients.base import ApiClient, ApiError
from ops.clients.marketplace import MarketplaceClient, SimClockClient
from ops.clients.others import CrmClient, DispatchClient, WeatherClient
from ops.sources import CrmSource, DispatchSource, WeatherSource
from ops.engine import Engine
from ops.facts import fmt
from ops.execution import Executor, NotAllowed, ProposalError
from ops.opsdb import OpsDB
from ops.replica import Replica
from ops.verify import PLACEHOLDER

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TS = "%Y-%m-%dT%H:%M:%SZ"


def sparkline(weekly, target, direction, w=168, h=40, pad=4):
    """Points for a 13-week sparkline; y range spans data and target with a little headroom."""
    vals = [p["value"] for p in weekly if p["value"] is not None]
    if not vals:
        return None
    lo, hi = min(vals + [target]), max(vals + [target])
    span = (hi - lo) or 0.01
    lo, hi = lo - span * 0.15, hi + span * 0.15
    n = len(weekly)
    x = lambda i: pad + i * (w - 2 * pad) / max(1, n - 1)
    y = lambda v: pad + (hi - v) * (h - 2 * pad) / (hi - lo)
    pts = [(x(i), y(p["value"]), p) for i, p in enumerate(weekly) if p["value"] is not None]
    return {"w": w, "h": h, "points": " ".join(f"{a:.1f},{b:.1f}" for a, b, _ in pts),
            "dots": [{"x": a, "y": b, "label": f"Week ending {p['week_ending']}: {fmt(p['value'], 'rate')} (n={p['n']})"}
                     for a, b, p in pts],
            "last": {"x": pts[-1][0], "y": pts[-1][1]}, "target_y": y(target)}


def open_db(path: str, sim_now: Optional[str], world_action_ids=None) -> OpsDB:
    """Open the ops DB. If it no longer matches the simulated world (the simulators were restarted
    and the world reset: its log is ahead of the simulated clock, or it records executed actions the
    actions API does not know), the old file is kept, renamed, and a fresh DB is started. An audit
    log is never edited or deleted."""
    if path == ":memory:" or not sim_now or not os.path.exists(path):
        return OpsDB(path)
    db = OpsDB(path)
    last = db.conn.execute("SELECT MAX(sim_ts) AS t FROM audit").fetchone()["t"]
    ours = {r["sim_action_id"] for r in db.conn.execute(
        "SELECT sim_action_id FROM executions WHERE status = 'executed' AND sim_action_id IS NOT NULL")}
    reason = None
    if last and last > sim_now:
        reason = "the ops log is ahead of the simulated clock"
    elif ours and world_action_ids is not None and not ours <= set(world_action_ids()):
        reason = "the simulated world has no record of actions this log says were executed"
    if reason:
        db.conn.close()
        archived = f"{path}.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.archived"
        os.rename(path, archived)
        db = OpsDB(path)
        db.audit("system", "state_archived", None, {"reason": f"simulated world was reset: {reason}",
                                                     "archived_to": archived}, sim_now)
    return db


class OpsState:
    def __init__(self, http: Optional[Dict[str, httpx.Client]] = None, sources=None,
                 db_path: Optional[str] = None):
        svcs = config.services()
        ops = config.ops_settings()
        http = http or {}
        self.clients = {
            name: ApiClient(name, s.base_url, s.token, http=http.get(name), retries=ops["retries"],
                            timeout=ops["timeout_s"])
            for name, s in svcs.items()
        }
        self.services = svcs
        mk_api = self.clients["marketplace"]
        self.clock = SimClockClient(mk_api, config.clock_source())
        srcs = [WeatherSource(WeatherClient(self.clients["weather"])),
                CrmSource(CrmClient(self.clients["crm"], ops["page_size"])),
                DispatchSource(DispatchClient(self.clients["dispatch"]),
                               config.detection()["at_risk"]["horizon_days"])]
        self.replica = Replica(MarketplaceClient(mk_api, ops["page_size"]), self.clock, srcs)
        self.engine = Engine(self.replica, sources=sources)
        self.lock = threading.Lock()
        self.last_sync: Optional[dict] = None
        self.last_error: Optional[str] = None
        self._cache = (None, None)
        self.analyses: Dict[str, dict] = {}      # finding_id -> latest analysis result (or running marker)
        self.interventions: Dict[str, dict] = {}  # subject (job id or DX-<finding>) -> latest intervention run
        self.actions = ActionsClient(self.clients["actions"], svcs["actions"].simulated)
        self.db_path = db_path or os.environ.get("OPS_STATE_DB") or ops.get("state_db", ":memory:")
        self.db: Optional[OpsDB] = None
        self.executor: Optional[Executor] = None
        self.last_policy_run: Optional[dict] = None
        self.experiments: Optional[experiments.Experiments] = None
        self.last_experiment_run: Optional[dict] = None
        self._retention = (None, None)
        self.cli_sessions: Dict[str, dict] = {}   # Claude Code CLI sessions: id -> {ctx, candidates}

    def _open_state(self):
        if self.db is None:
            self.db = open_db(self.db_path, self.replica.as_of.strftime(TS),
                              lambda: [a["action_id"] for a in self.actions.list()])
            self.executor = Executor(self.db, self.actions, lambda: self.replica.as_of)
            self.experiments = experiments.Experiments(self.db, self.executor)

    def sync(self):
        with self.lock:
            try:
                self.last_sync = self.replica.sync()
                self.last_error = None
            except Exception as e:  # keep serving the last good replica
                self.last_error = f"{type(e).__name__}: {e}"
                return self.last_sync
            self._open_state()
            try:   # approved policies act on newly eligible jobs, within their caps
                done = self.executor.run_policies(self.replica)
                self.last_policy_run = {"as_of": self.replica.as_of.strftime(TS), "executed": len(done)}
                if done:
                    self.last_sync = self.replica.sync()
            except (ApiError, NotAllowed) as e:
                self.last_policy_run = {"as_of": self.replica.as_of.strftime(TS), "error": str(e)}
            try:   # running experiments enrol newly eligible units and read out when outcomes are known
                out = self.experiments.step(self.engine)
                self.last_experiment_run = {"as_of": self.replica.as_of.strftime(TS), **out}
                if out["treated"]:
                    self.last_sync = self.replica.sync()
            except (ApiError, NotAllowed, ValueError) as e:
                self.last_experiment_run = {"as_of": self.replica.as_of.strftime(TS), "error": str(e)}
        return self.last_sync

    def retention(self) -> dict:
        v = self.replica.version
        if self._retention[0] != v:
            self._retention = (v, retention.summary(self.engine))
        return self._retention[1]

    def snapshot(self) -> dict:
        v = self.replica.version
        if self._cache[0] != v:
            mon = monitoring.run(self.engine)
            mon.pop("checks", None)
            self._cache = (v, {"monitoring": mon, "at_risk": at_risk.find(self.engine)})
        return self._cache[1]


def create_app(http: Optional[Dict[str, httpx.Client]] = None, sync_interval: float = 5.0,
               background: bool = True, sources=None, db_path: Optional[str] = None) -> FastAPI:
    state = OpsState(http, sources, db_path)

    def loop():
        while True:
            state.sync()
            time.sleep(sync_interval)

    @asynccontextmanager
    async def lifespan(app):
        if background:
            threading.Thread(target=loop, daemon=True, name="replica-sync").start()
        else:
            state.sync()
        yield

    app = FastAPI(title="Service Delivery Ops", version="0.1.0", lifespan=lifespan)
    app.state.ops = state

    def ready():
        return state.replica.as_of is not None

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        snap = state.snapshot()
        cards = []
        for s in snap["monitoring"]["standards"]:
            cards.append({**s, "spark": sparkline(s["weekly"], s["target"], s["direction"]),
                          "value_d": fmt(s["value"], "rate"), "target_d": fmt(s["target"], "rate"),
                          "budget_d": fmt(s["budget_remaining"], "rate"), "burn_d": fmt(s["burn_rate"], "multiple"),
                          "budget_fill": max(0.0, min(1.0, s["budget_remaining"] or 0.0))})
        return page(request, "index.html", {
            "sync": state.last_sync,
            "error": state.last_error, "source_errors": state.replica.source_errors, "cards": cards, "findings": snap["monitoring"]["findings"],
            # unclaimed-close-to-window (R1) first: the most urgent, then by date
            "at_risk": {**snap["at_risk"], "jobs": sorted(snap["at_risk"]["jobs"], key=lambda j: (
                "R1" not in j["risk_rules"], j["scheduled_date"], j["job_id"]))}, "fmt": fmt, "sources": sorted(state.engine.sources),
            "clock_simulated": config.clock_source() == "simulator",
        }, "overview")

    @app.get("/api/status")
    def api_status():
        if not ready():
            return JSONResponse({"ready": False, "error": state.last_error}, status_code=503)
        return state.snapshot()["monitoring"]

    @app.get("/api/at-risk")
    def api_at_risk():
        if not ready():
            return JSONResponse({"ready": False}, status_code=503)
        return state.snapshot()["at_risk"]

    @app.post("/api/sync")
    def api_sync():
        return state.sync() or {"error": state.last_error}

    # ---------------------------------------------------------------- Analysis agent
    def finding(fid: str) -> Optional[dict]:
        return next((f for f in state.snapshot()["monitoring"]["findings"] if f["finding_id"] == fid), None)

    def current_result(fid: str, mode: str) -> Optional[dict]:
        res = state.analyses.get(fid)
        if res is None and mode == "replay":
            res = recording.find(fid, state.engine.now.strftime(TS))
            if res:
                res = {**res, "replayed": True}
        return res

    @app.get("/analysis/{fid}", response_class=HTMLResponse)
    def analysis_page(request: Request, fid: str):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        mode = config.agent_mode()
        res = current_result(fid, mode)
        view = analysis.rendered(res) if res and res.get("status") not in (None, "running") else None
        return page(request, "analysis.html", {
            "fid": fid, "finding": finding(fid), "res": res, "view": view, "mode": mode,
            "settings": config.agents()["analysis"],
        }, "analysis")

    @app.post("/analysis/{fid}/run")
    def analysis_run(fid: str):
        mode = config.agent_mode()
        f = finding(fid)
        if f is None:
            return JSONResponse({"error": f"no current finding {fid}"}, status_code=404)
        if mode == "live":
            if (state.analyses.get(fid) or {}).get("status") == "running":
                return RedirectResponse(f"/analysis/{fid}", status_code=303)
            state.analyses[fid] = {"status": "running", "finding_id": fid}
            def work():
                try:
                    state.analyses[fid] = analysis.analyze(f, state.engine, "live")
                except Exception as e:   # surface, never crash the app
                    state.analyses[fid] = {"status": "error", "finding_id": fid, "error": f"{type(e).__name__}: {e}",
                                           "facts": {}, "drafts": []}
            threading.Thread(target=work, daemon=True, name=f"analysis-{fid}").start()
        else:
            res = analysis.analyze(f, state.engine, mode)
            if res is not None:
                state.analyses[fid] = res
        return RedirectResponse(f"/analysis/{fid}", status_code=303)

    @app.get("/api/analysis/{fid}")
    def api_analysis(fid: str):
        res = current_result(fid, config.agent_mode())
        if res is None:
            return JSONResponse({"error": "no analysis for this finding yet"}, status_code=404)
        return {**res, "rendered": analysis.rendered(res) if res.get("status") != "running" else None}

    # ---------------------------------------------------------------- Interventions, approvals, policies
    def page(request: Request, name: str, ctx: dict, active: str):
        state._open_state()
        pending = state.db.conn.execute("SELECT COUNT(*) AS n FROM proposals WHERE status = 'pending'").fetchone()["n"]
        return TEMPLATES.TemplateResponse(request, name, {
            **ctx, "active": active, "pending_n": pending, "fmt": fmt, "kill_switch": state.executor.kill_switch,
            "now": state.replica.as_of.strftime("%a %d %b %Y, %H:%M UTC"), "approver": request.cookies.get("approver", "")})

    def risk_for(job_id: str) -> Optional[dict]:
        return next((j for j in state.snapshot()["at_risk"]["jobs"] if j["job_id"] == job_id), None)

    def start_intervention(subject: str, mode: str, **kw):
        state._open_state()
        if mode == "live":
            if (state.interventions.get(subject) or {}).get("status") == "running":
                return
            state.interventions[subject] = {"status": "running", "subject_id": subject}
            def work():
                try:
                    state.interventions[subject] = intervention.intervene(state.engine, state.executor, "live", **kw)
                except Exception as e:
                    state.interventions[subject] = {"status": "error", "subject_id": subject, "facts": {},
                                                    "error": f"{type(e).__name__}: {e}", "drafts": []}
            threading.Thread(target=work, daemon=True, name=f"intervention-{subject}").start()
            return
        res = intervention.intervene(state.engine, state.executor, mode, **kw)
        state.interventions[subject] = res or {"status": "no_recording", "subject_id": subject, "facts": {}}

    @app.post("/interventions/job/{job_id}")
    def intervene_job(job_id: str):
        risk = risk_for(job_id)
        if risk is None:
            return JSONResponse({"error": f"{job_id} is not currently at risk"}, status_code=404)
        start_intervention(job_id, config.agent_mode(), risk=risk)
        return RedirectResponse(f"/interventions/{job_id}", status_code=303)

    @app.post("/interventions/diagnosis/{fid}")
    def intervene_diagnosis(fid: str):
        res = current_result(fid, config.agent_mode())
        if not res or res.get("status") != "accepted":
            return JSONResponse({"error": "needs an accepted diagnosis for this finding first"}, status_code=409)
        start_intervention(f"DX-{fid}", config.agent_mode(), analysis_result=res)
        return RedirectResponse(f"/interventions/DX-{fid}", status_code=303)

    @app.get("/interventions/{subject}", response_class=HTMLResponse)
    def intervention_page(request: Request, subject: str):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        res = state.interventions.get(subject)
        view = intervention.rendered(res) if res and res.get("status") not in ("running", "no_recording") else None
        risk = risk_for(subject) if not subject.startswith("DX-") else None
        return page(request, "intervention.html", {"subject": subject, "res": res, "view": view, "risk": risk,
                                                   "mode": config.agent_mode()}, "queue")

    @app.get("/api/interventions/{subject}")
    def api_intervention(subject: str):
        res = state.interventions.get(subject)
        if res is None:
            return JSONResponse({"error": "no intervention run for this subject yet"}, status_code=404)
        return res

    def remember(resp, who: str):
        resp.set_cookie("approver", who.strip(), max_age=86400 * 30, samesite="strict")
        return resp

    @app.get("/queue", response_class=HTMLResponse)
    def queue_page(request: Request, msg: str = "", err: str = ""):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        state._open_state()
        pending = state.db.select("proposals", "status = 'pending'", order="id")
        decided = state.db.select("proposals", "status != 'pending'", limit=60)
        execs = state.db.select("executions", limit=60)
        return page(request, "queue.html", {"pending": pending, "decided": decided, "execs": execs,
                                            "msg": msg, "err": err}, "queue")

    @app.post("/queue/{pid}/{decision}")
    def decide(pid: str, decision: str, who: str = Form(""), note: str = Form("")):
        state._open_state()
        try:
            if decision == "approve":
                p = state.executor.approve(pid, who, note)
            elif decision == "reject":
                p = state.executor.reject(pid, who, note)
            else:
                return JSONResponse({"error": "decision must be approve or reject"}, status_code=400)
        except (NotAllowed, ProposalError) as e:
            return remember(RedirectResponse(f"/queue?err={pid}: {e}", status_code=303), who) if who.strip() else \
                RedirectResponse(f"/queue?err={pid}: {e}", status_code=303)
        if p["kind"] == "action":
            state.sync()        # show the simulated world's response right away
        return remember(RedirectResponse(f"/queue?msg={pid} {p['status']}", status_code=303), who)

    @app.get("/api/queue")
    def api_queue():
        state._open_state()
        return {"pending": state.db.select("proposals", "status = 'pending'", order="id"),
                "decided": state.db.select("proposals", "status != 'pending'", limit=200)}

    def policy_rows():
        rows = []
        for pol in state.db.select("policies", order="id DESC"):
            sp = state.executor.policy_spend(pol["id"])
            sp.pop("done_targets")
            rows.append({**pol, **sp, "remaining_usd": pol["spec"]["weekly_budget_usd"] - sp["week_spend_usd"]})
        return rows

    @app.get("/policies", response_class=HTMLResponse)
    def policies_page(request: Request, msg: str = "", err: str = ""):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        state._open_state()
        return page(request, "policies.html", {"policies": policy_rows(), "limits": state.executor.limits,
                                               "last_run": state.last_policy_run, "msg": msg, "err": err}, "policies")

    @app.post("/policies/{pol_id}/status")
    def policy_status(pol_id: str, status: str = Form(...), who: str = Form(""), note: str = Form("")):
        state._open_state()
        try:
            state.executor.set_policy_status(pol_id, status, who, note)
        except NotAllowed as e:
            return RedirectResponse(f"/policies?err={pol_id}: {e}", status_code=303)
        return remember(RedirectResponse(f"/policies?msg={pol_id} {status}", status_code=303), who)

    @app.post("/kill-switch")
    def kill_switch(on: str = Form(...), who: str = Form(""), reason: str = Form("")):
        state._open_state()
        try:
            state.executor.set_kill_switch(on == "on", who, reason)
        except NotAllowed as e:
            return RedirectResponse(f"/policies?err={e}", status_code=303)
        return remember(RedirectResponse(f"/policies?msg=kill switch {on}", status_code=303), who)

    @app.get("/api/policies")
    def api_policies():
        state._open_state()
        return {"kill_switch": state.executor.kill_switch, "limits": state.executor.limits, "policies": policy_rows()}

    @app.get("/audit", response_class=HTMLResponse)
    def audit_page(request: Request, ref: str = ""):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        state._open_state()
        return page(request, "audit.html", {"log": state.db.audit_log(300, ref or None), "chain": state.db.verify_chain(),
                                            "ref": ref}, "audit")

    @app.get("/api/audit")
    def api_audit(ref: str = "", limit: int = 500):
        state._open_state()
        return {"chain": state.db.verify_chain(), "entries": state.db.audit_log(limit, ref or None)}

    # ---------------------------------------------------------------- Experiments, effectiveness, retention
    def design_from(action: str, region_id: str, service_type: str, amount: str) -> dict:
        return experiments.design(state.engine, action, {"region_id": region_id, "service_type": service_type},
                                  float(amount) if amount else None)

    @app.get("/experiments", response_class=HTMLResponse)
    def experiments_page(request: Request, action: str = "", region_id: str = "", service_type: str = "",
                         amount: str = "", msg: str = "", err: str = ""):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        state._open_state()
        preview, perr = None, None
        if action:
            try:
                preview = design_from(action, region_id, service_type, amount)
            except ValueError as e:
                perr = str(e)
        rows = []
        for e in state.db.select("experiments", order="id DESC"):
            rows.append({**e, "interim": state.experiments.interim(e, state.engine)})
        return page(request, "experiments.html", {
            "rows": rows, "preview": preview, "perr": perr, "form": {"action": action, "region_id": region_id,
                                                                    "service_type": service_type, "amount": amount},
            "designs": sorted(config.experiments()["designs"]), "regions": sorted(state.replica.regions),
            "service_types": sorted(state.replica.service_types), "last_run": state.last_experiment_run,
            "msg": msg, "err": err}, "experiments")

    @app.post("/experiments/propose")
    def experiment_propose(action: str = Form(...), region_id: str = Form(""), service_type: str = Form(""),
                           amount: str = Form(""), who: str = Form("")):
        state._open_state()
        if not who.strip():
            return RedirectResponse("/experiments?err=your name is required to propose", status_code=303)
        try:
            spec = design_from(action, region_id, service_type, amount)
            p = state.executor.propose(action, experiments.scope_label(spec["scope"]), spec, source=who.strip(),
                                       rationale={"text": f"Experiment designed on the Experiments page by {who.strip()}.",
                                                  "cites": []}, experiment=True)
        except (ValueError, ProposalError) as e:
            return RedirectResponse(f"/experiments?err={e}", status_code=303)
        return remember(RedirectResponse(f"/queue?msg={p['id']} proposed (experiment)", status_code=303), who)

    @app.get("/experiments/{exp_id}", response_class=HTMLResponse)
    def experiment_page(request: Request, exp_id: str, msg: str = "", err: str = ""):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        state._open_state()
        e = state.db.get("experiments", exp_id)
        if not e:
            return JSONResponse({"error": f"no experiment {exp_id}"}, status_code=404)
        return page(request, "experiment.html", {
            "e": e, "interim": state.experiments.interim(e, state.engine),
            "assignments": state.experiments.assignments(exp_id)[:200], "msg": msg, "err": err}, "experiments")

    @app.post("/experiments/{exp_id}/decide")
    def experiment_decide(exp_id: str, decision: str = Form(...), who: str = Form(""), note: str = Form("")):
        state._open_state()
        try:
            state.experiments.decide(exp_id, decision, who, note)
        except (ValueError, NotAllowed) as e:
            return RedirectResponse(f"/experiments/{exp_id}?err={e}", status_code=303)
        return remember(RedirectResponse(f"/experiments/{exp_id}?msg=decision recorded: {decision}", status_code=303), who)

    @app.post("/experiments/{exp_id}/stop")
    def experiment_stop(exp_id: str, who: str = Form(""), note: str = Form("")):
        state._open_state()
        try:
            state.experiments.stop(exp_id, who, note)
        except (ValueError, NotAllowed) as e:
            return RedirectResponse(f"/experiments/{exp_id}?err={e}", status_code=303)
        return remember(RedirectResponse(f"/experiments/{exp_id}?msg=stopped", status_code=303), who)

    @app.get("/api/experiments")
    def api_experiments():
        state._open_state()
        return {"experiments": [{**e, "interim": state.experiments.interim(e, state.engine)}
                                for e in state.db.select("experiments", order="id DESC")]}

    @app.get("/api/experiments/design")
    def api_experiment_design(action: str, region_id: str = "", service_type: str = "", amount: str = ""):
        try:
            return design_from(action, region_id, service_type, amount)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    @app.get("/api/experiments/{exp_id}")
    def api_experiment(exp_id: str):
        state._open_state()
        e = state.db.get("experiments", exp_id)
        if not e:
            return JSONResponse({"error": f"no experiment {exp_id}"}, status_code=404)
        return {**e, "interim": state.experiments.interim(e, state.engine),
                "assignments": state.experiments.assignments(exp_id)}

    @app.get("/effectiveness", response_class=HTMLResponse)
    def effectiveness_page(request: Request):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        state._open_state()
        return page(request, "effectiveness.html", {"eff": effectiveness.summary(state.engine, state.db)}, "effectiveness")

    @app.get("/api/effectiveness")
    def api_effectiveness():
        state._open_state()
        return effectiveness.summary(state.engine, state.db)

    @app.get("/retention", response_class=HTMLResponse)
    def retention_page(request: Request):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        return page(request, "retention.html", {"ret": state.retention()}, "retention")

    @app.get("/api/retention")
    def api_retention():
        return state.retention()

    # ---------------------------------------------------------------- Weekly Business Review
    def wbr_build():
        state._open_state()
        return wbr.build(state.engine, state.db)

    @app.get("/wbr", response_class=HTMLResponse)
    def wbr_page(request: Request):
        if not ready():
            return TEMPLATES.TemplateResponse(request, "loading.html", {"error": state.last_error})
        d = wbr_build()
        return page(request, "wbr.html", {"memo_html": wbr.to_html(d["rendered"]),
                                          "sources_html": wbr.to_html(d["sources_markdown"]), "wbr": d}, "wbr")

    @app.get("/api/wbr")
    def api_wbr():
        if not ready():
            return JSONResponse({"error": "ops app not ready (replica still syncing)"}, status_code=503)
        return wbr_build()

    # ---------------------------------------------------------------- Claude Code CLI (ops/cli.py)
    MAX_CLI_SESSIONS = 50

    def cli_session(sid: str) -> dict:
        sess = state.cli_sessions.get(sid)
        if sess is None:
            raise ToolError(f"no CLI session {sid} (the ops app may have restarted): run `ops.cli session new`")
        return sess

    def cli_candidates(sess: dict):
        def get(ctx: ToolContext, job_id: Optional[str] = None, finding_id: Optional[str] = None) -> dict:
            if bool(job_id) == bool(finding_id):
                raise ToolError("give exactly one of job_id or finding_id")
            state._open_state()
            if job_id:
                risk = risk_for(job_id)
                if risk is None:
                    raise ToolError(f"{job_id} is not currently at risk")
                with state.replica.lock:
                    cands = Builder(ctx, state.actions).for_job(risk)
                subject = job_id
            else:
                res = current_result(finding_id, config.agent_mode())
                if not res or res.get("status") != "accepted":
                    raise ToolError(f"{finding_id} has no accepted diagnosis in the app yet (run it on /analysis/{finding_id})")
                with state.replica.lock:
                    cands = Builder(ctx, state.actions).for_diagnosis(res)
                subject = f"DX-{finding_id}"
            for c in cands:
                ctx.note(c["candidate_id"])
            sess["candidates"] = {c["candidate_id"]: c for c in cands}
            sess["subject"] = subject
            shown = []
            for c in cands:
                pl = {k: v for k, v in c["payload"].items() if isinstance(v, str)}
                shown.append({k: c[k] for k in ("candidate_id", "kind", "tier", "action", "target", "note", "facts")}
                             | {"payload": pl, "dry_run_valid": bool(c.get("preview"))})
            return {"subject": subject, "candidates": shown,
                    "note": "Options built by code. Proposing one puts it in the approval queue; a named person approves on /queue."}
        return get

    @app.post("/api/cli/sessions")
    def cli_new_session():
        if not ready():
            return JSONResponse({"error": "ops app not ready (replica still syncing)"}, status_code=503)
        while len(state.cli_sessions) >= MAX_CLI_SESSIONS:
            state.cli_sessions.pop(next(iter(state.cli_sessions)))
        sid = "CLI-" + uuid.uuid4().hex[:10]
        state.cli_sessions[sid] = {"ctx": ToolContext(state.engine), "candidates": {}, "subject": None,
                                   "created_sim": state.replica.as_of.strftime(TS), "tool_calls": []}
        return {"session_id": sid, "as_of": state.replica.as_of.strftime(TS), "agent_mode": config.agent_mode()}

    @app.get("/api/cli/tools")
    def cli_tool_list():
        return {"tools": cli_tools.tool_list()}

    @app.post("/api/cli/sessions/{sid}/tools/{name}")
    def cli_run_tool(sid: str, name: str, args: Dict = None):
        try:
            sess = cli_session(sid)
        except ToolError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        log = sess.setdefault("tool_calls", [])
        try:
            state._open_state()
            out = cli_tools.run(sess["ctx"], name, args or {}, db=state.db, candidates=cli_candidates(sess))
        except (ToolError, TypeError, ValueError) as e:
            log.append({"round": len(log), "name": name, "input": args or {}, "ok": False, "error": str(e)})
            return JSONResponse({"error": str(e)}, status_code=400)
        log.append({"round": len(log), "name": name, "input": args or {}, "ok": True,
                    "result_chars": len(json.dumps(out, default=str))})
        return {"tool": name, "session_id": sid, "as_of": state.replica.as_of.strftime(TS), "result": out}

    @app.post("/api/cli/sessions/{sid}/verify")
    def cli_verify(sid: str, body: Dict):
        try:
            sess = cli_session(sid)
        except ToolError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        res = cli_tools.verify_text(body.get("text", ""), sess["ctx"])
        if res["ok"]:
            res["sources_markdown"] = cli_tools.sources_markdown(res["sources"])
        return res

    @app.post("/api/cli/sessions/{sid}/diagnosis")
    def cli_diagnosis(sid: str, body: Dict):
        """Verify a diagnosis written in Claude Code (max 2 retries, then dropped); record it when accepted.
        It proposes and executes nothing."""
        try:
            sess = cli_session(sid)
        except ToolError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        fid = body.get("finding_id") or ""
        f = finding(fid)
        if f is None:
            return JSONResponse({"error": f"no current finding {fid!r}; see the list_findings tool"}, status_code=404)

        def block(ctx):
            with state.replica.lock:
                return analysis.register_finding(ctx, f)
        out = claude_code_runs.submit(sess, sid, f, block, body.get("diagnosis"), body.get("model", ""),
                                      state.engine.now)
        if out["status"] == "error":
            return JSONResponse(out, status_code=400)
        if out["status"] != "accepted":
            return JSONResponse(out, status_code=422)
        res = out.pop("result")
        state.analyses[fid] = res
        if body.get("record", True):
            try:
                path = recording.save(res)
                out["recording_file"] = str(path.relative_to(config.ROOT) if path.is_relative_to(config.ROOT) else path)
            except recording.SecretInRecording as e:
                return JSONResponse({"status": "error", "error": str(e)}, status_code=422)
        out["view"] = f"/analysis/{fid}"
        return out

    @app.post("/api/cli/sessions/{sid}/propose")
    def cli_propose(sid: str, body: Dict):
        """Queue one code-built candidate with a verified rationale. A proposal, not an action."""
        try:
            sess = cli_session(sid)
        except ToolError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        who = (body.get("who") or "").strip()
        c = sess["candidates"].get(body.get("candidate_id"))
        if not who:
            return JSONResponse({"error": "who (the person proposing) is required"}, status_code=400)
        if c is None:
            return JSONResponse({"error": "unknown candidate_id: run get_candidates in this session first"}, status_code=400)
        if c["kind"] == "none":
            return JSONResponse({"error": "no-action needs no proposal"}, status_code=400)
        v = cli_tools.verify_text(body.get("rationale", ""), sess["ctx"])
        if v["ok"]:
            from ops.agents.intervention import candidate_cite_errors
            errs = candidate_cite_errors("rationale", PLACEHOLDER.findall(body["rationale"]), c,
                                         list(sess["candidates"].values()))
            if errs:
                v = {"ok": False, "errors": errs}
        if not v["ok"]:
            return JSONResponse({"error": "rationale rejected by the verifier", "errors": v["errors"]}, status_code=422)
        reg = sess["ctx"].reg
        cites = sorted(set(PLACEHOLDER.findall(body["rationale"])), key=lambda f: int(f[1:]))
        rationale = {"text": v["rendered"], "raw": body["rationale"], "priority": body.get("priority", "this_week"),
                     "cites": [{"id": f, "display": reg.get(f).display, "label": reg.get(f).label, "source": reg.get(f).source}
                               for f in cites], "candidate_note": c["note"], "models": ["claude-code"]}
        state._open_state()
        try:
            p = state.executor.propose(c["action"], c["target"], dict(c["payload"]), source=f"claude_code ({who})",
                                       rationale=rationale, policy=c["kind"] == "policy",
                                       experiment=c["kind"] == "experiment", origin_ref=sess["subject"], run_ref=sid)
        except ProposalError as e:
            return JSONResponse({"error": str(e)}, status_code=422)
        return {"proposal_id": p["id"], "tier": p["tier"], "status": p["status"],
                "note": "Queued for approval on /queue. Nothing executes until a named person approves it."}

    @app.post("/sim/advance")
    def sim_advance(hours: float = 24.0):
        """Simulation control (simulated clock only): advance the simulated clock, then sync."""
        state.clock.advance(hours)
        state.sync()
        return RedirectResponse("/", status_code=303)

    return app
