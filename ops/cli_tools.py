"""Tools and verification for the Claude Code layer (ops/cli.py, .claude/skills/service-delivery).

The CLI reaches these through the ops app (/api/cli/...), so they run on the same replica the
dashboard uses, which is built only through the simulators' APIs. Each CLI session has its own fact
registry: every number a tool returns is a fact {"fact": "F12", "display": "..."} with its source,
exactly as for the API agents. verify_text() checks a free-text answer drafted in Claude Code
against that registry with the same rules as ops/verify.py, then renders it with the display values
and a source list. In interactive Claude Code the verify step is required by the skill, not
enforced as a hard gate (it is a hard gate inside the app).
"""

import re
from typing import Callable, Dict, List, Optional

from ops import at_risk, effectiveness, monitoring, retention
from ops.agents.tools import TOOL_SPECS, ToolContext, ToolError, run_tool
from ops.verify import PLACEHOLDER, check_text, render

TS = "%Y-%m-%dT%H:%M:%SZ"
MAX_ROWS = 25


def _src(ctx: ToolContext, endpoint: str, computation: str, query: Optional[dict] = None, service: str = "ops") -> dict:
    return {"service": service, "endpoint": endpoint, "query": query or {}, "as_of": ctx.engine.now.strftime(TS),
            "computation": computation}


# ------------------------------------------------------------------ extra read tools (CLI only)
def list_findings(ctx: ToolContext) -> dict:
    """Current Monitoring findings: which standard misses more often in which slice."""
    reg, mon = ctx.reg, monitoring.run(ctx.engine)
    s = _src(ctx, "monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)", "ops.monitoring.run")
    out = []
    for f in mon["findings"]:
        sl = "all jobs" if f["detector"] == "level_shift" else f"{f['dimension']}={f['slice']}"
        ctx.note(f["finding_id"], f.get("slice"), *f.get("sample_job_ids", [])[:3])
        if f.get("onset"):
            ctx.note(f["onset"]["onset_week_start"])
        out.append({"finding_id": f["finding_id"], "standard": f["standard"], "detector": f["detector"], "slice": sl,
                    "jobs": reg.ref(f["n"], "count", f"{f['standard']} jobs judged, {sl}", s, f.get("sample_job_ids")),
                    "miss_rate": reg.ref(f["miss_rate"], "rate", f"{f['standard']} miss rate, {sl}", s, f.get("sample_job_ids")),
                    "comparison_miss_rate": reg.ref(f["rest_miss_rate"], "rate",
                                                    f"{f['standard']} miss rate, {'before onset' if f['detector'] == 'level_shift' else 'other jobs'}", s),
                    "ratio": reg.ref(f["ratio"], "ratio", f"{f['standard']} miss-rate ratio, {sl}", s),
                    "onset_week": f["onset"]["onset_week_start"] if f.get("onset") else None,
                    "sample_job_ids": f.get("sample_job_ids", [])[:3]})
    return {"as_of": ctx.engine.now.strftime(TS), "findings": out}


def list_at_risk(ctx: ToolContext, rule: Optional[str] = None, region_id: Optional[str] = None,
                 scheduled_date: Optional[str] = None) -> dict:
    """Open jobs at risk in the next few days (R1-R4, W1 watch), optionally filtered."""
    reg, ar = ctx.reg, at_risk.find(ctx.engine)
    s = _src(ctx, "at-risk rules (GET /v1/jobs, /v1/availability, /v1/forecast)", "ops.at_risk.find",
             {"rule": rule, "region_id": region_id, "scheduled_date": scheduled_date})
    jobs = [j for j in ar["jobs"] if (not rule or rule in [x["rule"] for x in j["rules"]])
            and (not region_id or j["region_id"] == region_id) and (not scheduled_date or j["scheduled_date"] == scheduled_date)]
    ctx.note(rule, region_id, scheduled_date)
    rows = []
    for j in jobs[:MAX_ROWS]:
        ctx.note(j["job_id"], j["region_id"], j["service_type"], j.get("pro_id"), j["scheduled_date"])
        rows.append({"job_id": j["job_id"], "rules": [x["rule"] for x in j["rules"]], "scheduled_date": j["scheduled_date"],
                     "region_id": j["region_id"], "service_type": j["service_type"], "status": j["status"],
                     "pro_id": j.get("pro_id"),
                     "hours_to_window": reg.ref(j["hours_to_window"], "hours", f"{j['job_id']} hours until window", s)})
    counts = {}
    for j in jobs:
        for x in j["rules"]:
            counts[x["rule"]] = counts.get(x["rule"], 0) + 1
    return {"as_of": ctx.engine.now.strftime(TS), "horizon_days": ar["horizon_days"],
            "jobs_matching": reg.ref(len(jobs), "count", "at-risk jobs matching the filter", s),
            "by_rule": {k: reg.ref(v, "count", f"at-risk jobs flagged {k}", s) for k, v in sorted(counts.items())},
            "jobs": rows, "shown": reg.ref(len(rows), "count", "at-risk jobs listed", s)}


def get_retention_summary(ctx: ToolContext) -> dict:
    """Customer and Pro 60-day retention, LTV and LTV at risk from failures (observational)."""
    reg, r = ctx.reg, retention.summary(ctx.engine)
    s = _src(ctx, "GET /v1/customers + /v1/jobs + /v1/events", "ops.retention.summary")
    c, v, a, p = r["customers"], r["ltv"], r["at_risk"], r["pros"]
    out = {"evidence_type": "observational", "caveat": r["caveat"],
           "customer_retention_60d_after_failure": reg.ref(c["failed"]["rate"], "rate", "customer 60-day retention after a failed job", s),
           "customer_retention_60d_no_failure": reg.ref(c["not_failed"]["rate"], "rate", "customer 60-day retention, no failed job", s),
           "customers_with_failure": reg.ref(c["failed"]["n"], "count", "customers with a failed job (full follow-up)", s),
           "customers_without_failure": reg.ref(c["not_failed"]["n"], "count", "customers with no failed job (full follow-up)", s),
           "churn_multiplier_after_failure": reg.ref(c["comparison"]["churn_multiplier"], "multiple", "60-day churn multiplier after a failed job", s),
           "churn_difference_p_value": reg.ref(c["comparison"]["p_value"], "p_value", "p-value, retention after failure vs not", s),
           "ltv_usd": reg.ref(v["ltv_usd"], "usd", "customer LTV (contribution / monthly churn)", s),
           "ltv_at_risk_usd": reg.ref(a["ltv_at_risk_usd"], "usd", f"LTV at risk from failures, last {a['window_days']} days", s),
           "customers_with_recent_failure": reg.ref(a["customers_with_recent_failure"], "count",
                                                    f"active customers with a failed job, last {a['window_days']} days", s),
           "ltv_at_risk_by_region": [{"region_id": x["region_id"],
                                      "customers": reg.ref(x["customers"], "count", f"customers with a recent failure, {x['region_id']}", s),
                                      "ltv_at_risk_usd": reg.ref(x["ltv_at_risk_usd"], "usd", f"LTV at risk, {x['region_id']}", s)}
                                     for x in a["by_region"]]}
    ctx.note(*[x["region_id"] for x in a["by_region"]])
    if p.get("low_payout"):
        out["pro_retention_60d_low_payout"] = reg.ref(p["low_payout"]["rate"], "rate", "Pro 60-day retention, bottom payout quartile", s)
        out["pro_retention_60d_rest"] = reg.ref(p["rest"]["rate"], "rate", "Pro 60-day retention, other Pros", s)
    return out


def list_experiments(ctx: ToolContext, db) -> dict:
    """Experiments and their readouts. Only these are randomized ("proven" when they ship)."""
    reg = ctx.reg
    s = _src(ctx, "ops experiments (ops_state)", "ops.experiments readout")
    out = []
    for x in effectiveness.proven(db) if db else []:
        ctx.note(x["experiment_id"])
        out.append({"experiment_id": x["experiment_id"], "action": x["action"], "metric": x["metric"],
                    "evidence_type": "randomized", "recommendation": x["recommendation"], "decision": x["decision"],
                    "lift": reg.ref(x["lift"], "rate", f"{x['experiment_id']} lift", s),
                    "ci_low": reg.ref(x["ci_low"], "rate", f"{x['experiment_id']} 95% CI low", s),
                    "ci_high": reg.ref(x["ci_high"], "rate", f"{x['experiment_id']} 95% CI high", s),
                    "p_value": reg.ref(x["p_value"], "p_value", f"{x['experiment_id']} p-value", s),
                    "n_treat": reg.ref(x["n_treat"], "count", f"{x['experiment_id']} treatment units", s),
                    "n_control": reg.ref(x["n_control"], "count", f"{x['experiment_id']} control units", s)})
    running = []
    for e in (db.select("experiments", "status IN ('running', 'enrolled')") if db else []):
        ctx.note(e["id"])
        running.append({"experiment_id": e["id"], "action": e["action"], "status": e["status"],
                        "readout_due": e["readout_due_sim"][:10]})
        ctx.note(e["readout_due_sim"][:10])
    return {"read_out": out, "still_running": running,
            "note": "Effects are shown only after a readout; observational comparisons are never 'proven'."}


EXTRA_SPECS = {
    "list_findings": ("Current Monitoring findings (standard, slice, miss rate vs comparison, ratio, onset).", {}),
    "list_at_risk": ("Open jobs at risk in the next few days, with rules R1-R4/W1. Optional filters.",
                     {"rule": "R1|R2|R3|R4|W1", "region_id": "RGN-..", "scheduled_date": "YYYY-MM-DD"}),
    "get_retention_summary": ("Customer/Pro 60-day retention, churn multiplier after a failure, LTV, LTV at risk.", {}),
    "list_experiments": ("Experiment readouts (randomized) and experiments still running.", {}),
    "get_candidates": ("Code-built intervention options for an at-risk job (job_id) or a finding with an accepted "
                       "diagnosis in the app (finding_id). Amounts and caps are facts; sim actions are dry-run.",
                       {"job_id": "JOB-..", "finding_id": "FND-.."}),
}


def tool_list() -> List[dict]:
    rows = [{"name": n, "description": spec[0], "input_schema": spec[1], "kind": "agent tool"} for n, spec in TOOL_SPECS.items()]
    rows += [{"name": n, "description": d, "args": a, "kind": "cli tool"} for n, (d, a) in EXTRA_SPECS.items()]
    return rows


def run(ctx: ToolContext, name: str, args: dict, db=None, candidates: Optional[Callable] = None) -> dict:
    if name in TOOL_SPECS:
        return run_tool(ctx, name, args)
    allowed = EXTRA_SPECS.get(name)
    if allowed is None:
        raise ToolError(f"unknown tool {name}; see `ops.cli tools list`")
    extra = set(args) - set(allowed[1])
    if extra:
        raise ToolError(f"{name}: unexpected arguments {sorted(extra)}; allowed {sorted(allowed[1])}")
    with ctx.engine.replica.lock:
        if name == "list_findings":
            return list_findings(ctx)
        if name == "list_at_risk":
            return list_at_risk(ctx, **args)
        if name == "get_retention_summary":
            return get_retention_summary(ctx)
    if name == "list_experiments":
        return list_experiments(ctx, db)
    if name == "get_candidates":
        if candidates is None:
            raise ToolError("candidates are not available here")
        return candidates(ctx, **args)
    raise ToolError(name)


# ------------------------------------------------------------------ free-text verification
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def items(text: str) -> List[dict]:
    """Claims in a markdown answer: each bullet, and each plain paragraph. Headings are checked for
    numbers but need no citation. Blank lines separate paragraphs."""
    out, para = [], []

    def flush():
        if para:
            out.append({"kind": "paragraph", "text": " ".join(para)})
            para.clear()
    for line in text.splitlines():
        if not line.strip():
            flush()
        elif line.lstrip().startswith("#"):
            flush()
            out.append({"kind": "heading", "text": line.strip()})
        elif BULLET.match(line):
            flush()
            out.append({"kind": "bullet", "text": BULLET.sub("", line).strip()})
        elif out and out[-1]["kind"] == "bullet" and not para and line.startswith((" ", "\t")):
            out[-1]["text"] += " " + line.strip()
        else:
            para.append(line.strip())
    flush()
    return out


def verify_text(text: str, ctx: ToolContext) -> dict:
    """Check a drafted answer (numbers only as {F#}; each claim cites by using placeholders)."""
    errs: List[str] = []
    claims = items(text)
    if not claims:
        errs.append("empty answer")
    for i, it in enumerate(claims, 1):
        cites = PLACEHOLDER.findall(it["text"])
        e = check_text(f"{it['kind']} {i}", it["text"], cites, ctx.reg, ctx.known_terms)
        if it["kind"] == "heading":
            e = [x for x in e if "no citation" not in x]
        errs += e
    used = sorted(set(PLACEHOLDER.findall(text)), key=lambda f: int(f[1:]))
    sources = []
    for fid in used:
        if fid in ctx.reg:
            f = ctx.reg.get(fid)
            sources.append({"id": fid, "display": f.display, "label": f.label, "source": f.source,
                            "sample_ids": f.sample_ids[:3] if f.sample_ids else []})
    return {"ok": not errs, "errors": errs, "claims": len(claims), "facts_cited": len(sources),
            "rendered": render(text, ctx.reg) if not errs else None, "sources": sources if not errs else []}


def sources_markdown(sources: List[dict]) -> str:
    lines = ["", "**Sources** (every number above, computed by code from the simulators' APIs):"]
    for s in sources:
        src = s["source"]
        q = f" `{src.get('query')}`" if src.get("query") else ""
        ex = f" · e.g. {', '.join(s['sample_ids'])}" if s.get("sample_ids") else ""
        lines.append(f"- {s['display']}: {s['label']} · {src.get('service')} `{src.get('endpoint')}`{q} · as of {src.get('as_of')}{ex}")
    return "\n".join(lines)
